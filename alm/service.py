"""Service layer: everything the CLI and the web console need. No printing, no Flask, no argparse.

Contract: memory/API.md. Rules of the house:
  * reads open SQLite read-only (``Db(path, readonly=True)``) and never create a database;
  * writes go only to the ``control`` queue, ``silences``, ``users`` and to the YAML through ``alm.config`` writers
    (followed by a ``reload`` control post so the engine picks the change up at once);
  * secrets (bot tokens, password hashes) are never returned;
  * every failure is a ServiceError(code, message, details) with code in
    not_found | invalid | conflict | forbidden | unavailable | internal.
"""
from __future__ import annotations

import copy
import datetime as _dt
import json
import math
import os
import re
import threading
import shutil
import sqlite3
import time
from typing import Any, Dict, List, Optional, Tuple

from . import __version__, auth, paths, projects as projmod
from . import config as cfgmod
from . import dbread, queryapi
from . import trace as tracemod
from .datasource import DatasourceManager, MemoryStore, Policy
from .db import Db
from .statemachine import Settings, classify, simulate as sm_simulate
from .util import Clock, fmt_duration, fmt_ts, mask_secret, parse_age, parse_duration, scrub

SEVERITIES = cfgmod.SEVERITIES
HEARTBEAT_FACTOR = 3
FAR_FUTURE = cfgmod.FAR_FUTURE
RULE_FAIL_LOOPS = 3                       # RULE_QUERY_FAILING after this many consecutive rejected loops
SECRET_KEY_RE = re.compile(r"(token|password|passwd|secret|api[_-]?key|authorization|bearer|credential)", re.I)


class ServiceError(Exception):
    def __init__(self, code: str, message: str, details: Any = None):
        Exception.__init__(self, message)
        self.code = code
        self.message = message
        self.details = details

    def to_dict(self) -> Dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


def _err(code, message, details=None):
    return ServiceError(code, message, details)


def _int_arg(v, name, lo, hi) -> int:
    """Integer argument clamped into [lo, hi]; anything that is not an int (or int-like text) is a ServiceError('invalid')."""
    if isinstance(v, bool) or isinstance(v, float) and v != v:
        raise ServiceError("invalid", "%s must be an integer" % name)
    try:
        n = int(v)
    except (TypeError, ValueError, OverflowError):
        raise ServiceError("invalid", "%s must be an integer" % name)
    return max(lo, min(n, hi))


class YamlError(ValueError):
    """User YAML could not be parsed (message is one short line). `line`/`column` are 1-based when known."""
    line = None
    column = None
    raw = ""


def load_yaml12(text):
    """Parse user YAML with the YAML 1.2 rules the config writer (ruamel) uses.

    PyYAML (1.1) would read `on`/`no`/`NO` as booleans and rewrite unrelated keys wrongly on save."""
    from ruamel.yaml import YAML
    from ruamel.yaml.error import YAMLError
    try:
        return YAML(typ="safe").load(text)
    except YAMLError as e:
        mk = getattr(e, "problem_mark", None) or getattr(e, "context_mark", None)
        what = str(getattr(e, "problem", "") or getattr(e, "context", "") or "").strip()
        if not what:
            what = str(e).strip().splitlines()[0] if str(e).strip() else "YAML error"
        ye = YamlError(what.splitlines()[0][:200])
        ye.raw = ye.args[0]
        if mk is not None:
            ye.line, ye.column = int(mk.line) + 1, int(mk.column) + 1
            ye.args = ("%s (line %d, column %d)" % (ye.args[0], ye.line, ye.column),)
        raise ye
    except (ValueError, OverflowError, TypeError, RecursionError) as e:
        raise YamlError(str(e).splitlines()[0] if str(e) else "YAML error")


def _cfg_error(e: "cfgmod.ConfigError") -> ServiceError:
    probs = list(e.problems)
    code = "internal" if getattr(e, "internal", False) else "invalid"      # unexpected internal failure vs a user config problem
    return ServiceError(code, probs[0] if len(probs) == 1 else "%d problems: %s" % (len(probs), "; ".join(probs[:3])), probs)


# ======================================================================================
# Context
# ======================================================================================

class Context(object):
    """One project of one installation. Cheap to create; caches the parsed project (reloaded when files change)
    and the SQLite connections. Safe to share between threads (Db has its own lock)."""

    def __init__(self, project: Optional[str] = None, base: Optional[str] = None, project_dir: Optional[str] = None,
                 config_dir: Optional[str] = None, clock: Optional[Clock] = None, session_factory=None,
                 control_timeout: float = 30.0):
        self._project_arg = project
        self.base = paths.base(base)
        self._config_dir = config_dir
        self._project_dir = os.path.abspath(project_dir) if project_dir else None
        self.clock = clock or Clock()
        self.session_factory = session_factory
        self.control_timeout = control_timeout
        self._name: Optional[str] = None
        self._proj = None
        self._sig = None
        self._ro: Optional[Db] = None
        self._rw: Optional[Db] = None

    # ---- layout
    @property
    def config_dir(self) -> str:
        return paths.config_dir(self.base, self._config_dir)

    @property
    def projects_file(self) -> str:
        return paths.projects_file(self.base, self._config_dir)

    def now(self) -> float:
        return self.clock.now()

    @property
    def name(self) -> str:
        if self._name is None:
            if self._project_dir:
                self._name = paths.project_name(self._project_dir, self._config_dir)   # must equal config Project.name (the engine's DB path)
            else:
                n = self._project_arg or os.environ.get("ALM_PROJECT") or os.environ.get("TGALERT_PROJECT")
                if not n:
                    n = projmod.load(self.projects_file, create=False).get("default")
                if not n:
                    raise _err("not_found", "no project selected (use -p NAME or create config/projects.yml)")
                self._name = n
        return self._name

    @property
    def dir(self) -> str:
        if self._project_dir:
            return self._project_dir
        try:
            self._project_dir = projmod.project_dir(self.name, self.projects_file)
        except KeyError:
            raise _err("not_found", "project '%s' not found in %s" % (self.name, self.config_dir))
        except ValueError as e:
            raise _err("invalid", str(e))
        return self._project_dir

    # ---- config
    def project(self):
        sig = cfgmod.signature(self.dir)
        if self._proj is None or sig != self._sig:
            try:
                self._proj = cfgmod.load_project(self.dir)
            except cfgmod.ConfigError as e:
                raise _cfg_error(e)
            self._sig = sig
        return self._proj

    def project_or_none(self):
        try:
            return self.project()
        except ServiceError:
            return None

    def settings(self) -> Dict[str, Any]:
        p = self.project_or_none()
        if p is not None:
            return p.settings
        try:
            return settings_raw(self)             # broken project: still honour a custom database.path from main.yml
        except ServiceError:
            return cfgmod.default_settings()

    @property
    def db_file(self) -> str:
        return paths.db_path(self.name, self.settings(), self.base)

    # ---- databases
    def db_ro(self) -> Db:
        if self._ro is None:
            try:
                self._ro = Db(self.db_file, readonly=True)
            except IOError as e:
                raise _err("unavailable", str(e))
            except sqlite3.Error as e:
                raise _err("unavailable", "cannot open the state database: %s" % e)
        return self._ro

    def try_db_ro(self) -> Optional[Db]:
        try:
            return self.db_ro()
        except ServiceError:
            return None

    def db_rw(self) -> Db:
        if self._rw is None:
            self.dir                               # unknown project -> not_found BEFORE any database file is created
            try:
                self._rw = Db(self.db_file)
            except (OSError, sqlite3.Error, RuntimeError) as e:
                raise _err("unavailable", "cannot open the state database for writing: %s" % e)
        return self._rw

    def close(self) -> None:
        for d in (self._ro, self._rw):
            if d is not None:
                d.close()
        self._ro = self._rw = None

    # ---- engine
    def engine_status(self) -> Optional[Dict[str, Any]]:
        db = self.try_db_ro()
        if db is None:
            return None
        try:
            raw = db.get_meta("status")
        except sqlite3.Error:
            return None
        if not raw:
            return None
        try:
            doc = json.loads(raw)
        except ValueError:
            return None
        return doc if isinstance(doc, dict) else None

    def heartbeat_age(self) -> Optional[float]:
        db = self.try_db_ro()
        if db is None:
            return None
        try:
            hb = db.get_meta("heartbeat")
        except sqlite3.Error:
            return None
        if not hb:
            return None
        try:
            return max(0.0, self.now() - float(hb))
        except ValueError:
            return None

    def engine_alive(self) -> bool:
        age = self.heartbeat_age()
        if age is None:
            return False
        st = self.engine_status() or {}
        interval = float(st.get("interval") or 30)
        return age <= HEARTBEAT_FACTOR * max(interval, 1.0)


# ======================================================================================
# small helpers
# ======================================================================================

def _jl(s, default):
    try:
        v = json.loads(s) if s else default
        return v if v is not None else default
    except ValueError:
        return default


def _ro_db(ctx) -> Db:
    return ctx.db_ro()


def _post_reload(ctx) -> Optional[int]:
    """Ask the running engine to reload now. Only when a database exists (the engine has run); never creates one."""
    if not os.path.exists(ctx.db_file):
        return None
    try:
        return ctx.db_rw().control_post("reload", {}, now=ctx.now())
    except Exception:
        return None


def mask_settings(o):
    """Deep copy with secret-looking values masked."""
    if isinstance(o, dict):
        return {k: (mask_secret(v) if SECRET_KEY_RE.search(str(k)) and isinstance(v, (str, int, float)) and not isinstance(v, bool) and v != "" else mask_settings(v)) for k, v in o.items()}
    if isinstance(o, list):
        return [mask_settings(x) for x in o]
    if isinstance(o, str) and "://" in o and "@" in o:          # a URL with user:password@ (proxies, datasources)
        return _URL_CRED.sub(r"\1***@", o)
    return o


def alert_id(rule_id, grp, skey) -> str:
    return "%s~%s~%s" % (rule_id, skey, grp)


def split_alert_id(aid: str) -> Tuple[str, str, str]:
    parts = str(aid).split("~", 2)
    if len(parts) != 3 or not all(parts):
        raise _err("invalid", "bad alert id %r" % aid)
    return parts[0], parts[2], parts[1]        # rule, grp, skey


def parse_when(v, now: float, what="time") -> float:
    """See _parse_when_raw. The result must be a finite time no later than FAR_FUTURE (a huge epoch was saved, then crashed every listing)."""
    ts = _parse_when_raw(v, now, what)
    if not math.isfinite(ts):
        raise _err("invalid", "%s %r is not a finite time" % (what, v))
    if ts > FAR_FUTURE:
        raise _err("invalid", "%s %r is too far in the future (use `forever`)" % (what, v))
    return ts


def _parse_when_raw(v, now: float, what="time") -> float:
    """Absolute time from: epoch number, ISO string, or a relative duration ('2h', '+30m').

    ISO strings with an explicit offset or a trailing 'Z' are absolute (UTC-aware); naive ISO strings are LOCAL time."""
    if v is None or v == "":
        raise _err("invalid", "%s is required" % what)
    if isinstance(v, bool):
        raise _err("invalid", "%s %r is not a time" % (what, v))
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if s.lower() in ("forever", "true", "indefinitely"):
        return FAR_FUTURE
    rel = s[1:] if s.startswith("+") else s
    try:
        if re.match(r"^\d+(\.\d+)?\s*[smhdw]$", rel, re.I):
            return now + parse_duration(rel)
    except ValueError:
        pass
    if s.startswith("+") and re.match(r"^\d+(\.\d+)?$", rel):           # "+90" = 90 seconds from now
        return now + float(rel)
    try:
        iso = s[:-1] + "+00:00" if s[-1:] in ("Z", "z") else s
        return _dt.datetime.fromisoformat(iso).timestamp()      # aware -> absolute; naive -> local time
    except ValueError:
        pass
    if re.match(r"^\d+(\.\d+)?$", s):
        return float(s)
    raise _err("invalid", "%s %r: use an ISO time (2026-12-06T06:00:00), a duration (2h) or an epoch" % (what, v))


def _absolute_when(v, now: float, what: str) -> float:
    """Epoch number or absolute ISO date/datetime only (relative durations and 'forever' are rejected)."""
    if isinstance(v, bool):
        raise _err("invalid", "%s %r is not a time" % (what, v))
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if re.match(r"^[+]?\d+(\.\d+)?\s*[smhdw]$", s, re.I) or s.lower() in ("forever", "true", "indefinitely"):
        raise _err("invalid", "%s must be an absolute date (ISO or epoch), not %r; use `older` for a relative age" % (what, v))
    return parse_when(s, now, what)


def _band_label(rule, band_key):
    return band_key or "-"


def _rule_counts(rows):
    out = {}
    for r in rows:
        c = out.setdefault(r["rule_id"], {"firing": 0, "pending": 0, "nodata": 0})
        if r["state"] in c:
            c[r["state"]] += 1
    return out


_SER_CACHE: Dict[str, Tuple[tuple, List[Dict[str, Any]], Dict[Any, Any]]] = {}
_SER_LOCK = threading.Lock()
_SER_BUILD = threading.Lock()          # single-flight: concurrent requests wait for ONE parse of the table instead of each doing their own


def _db_fingerprint(path, db=None) -> tuple:
    """Changes whenever a commit lands (main file or WAL grows/touched): lets repeated reads reuse the parsed state table.
    Also carries PRAGMA data_version (changes on every commit by another connection) so a same-size commit inside one mtime tick is seen."""
    fp = []
    for suffix in ("", "-wal"):
        try:
            st = os.stat(path + suffix)
            fp.append((st.st_mtime_ns, st.st_size))
        except OSError:
            fp.append(None)
    dv = None
    if db is not None:
        try:
            r = db.q1("PRAGMA data_version")
            dv = int(r[0]) if r else None
        except Exception:
            dv = None
    fp.append(dv)
    return tuple(fp)


def _all_series(db) -> List[Dict[str, Any]]:
    """Every row of the state table, parsed. Cached per database fingerprint: a status/overview/health request calls this several
    times and with tens of thousands of alerts each parse costs hundreds of ms. Callers must treat the rows as read-only."""
    path = getattr(db, "path", None)

    def cached(fp):
        with _SER_LOCK:
            hit = _SER_CACHE.get(path)
            return hit[1] if hit is not None and hit[0] == fp else None
    fp = _db_fingerprint(path, db) if path else None
    if fp is not None:
        got = cached(fp)
        if got is not None:
            return got
    with _SER_BUILD:
        if fp is not None:
            fp = _db_fingerprint(path, db)             # another thread may have rebuilt it while we waited
            got = cached(fp)
            if got is not None:
                return got
        try:
            rows = db.q("SELECT * FROM series")
        except sqlite3.Error as e:
            raise _err("unavailable", "cannot read the state database: %s" % e)
        out = []
        for r in rows:
            d = dict(r)
            d["labels"] = _jl(d.get("labels"), {})
            d["receivers"] = _jl(d.get("receivers"), [])
            out.append(d)
        if fp is not None:
            with _SER_LOCK:
                _SER_CACHE[path] = (fp, out, {})
                if len(_SER_CACHE) > 16:
                    _SER_CACHE.pop(next(iter(_SER_CACHE)))
        return out


def _memo(db, rows, key, fn):
    """Per-snapshot memo (dropped automatically when the database changes): derived data such as the held map or the counts."""
    path = getattr(db, "path", None)
    with _SER_LOCK:
        hit = _SER_CACHE.get(path)
        memo = hit[2] if hit is not None and hit[1] is rows else None
        if memo is not None and key in memo:
            return memo[key]
    val = fn()
    if memo is not None:
        with _SER_LOCK:
            memo[key] = val
    return val


def _held_map(project, rows) -> Dict[Tuple[str, str, str], str]:
    """(rule_id, grp, skey) -> id of the parent rule that currently holds the child series (depends_on/match_on)."""
    if project is None:
        return {}
    idx: Dict[Tuple[str, str, Tuple[str, ...]], str] = {}
    parents = {pid for r in project.rules for pid in r.depends_on}
    by_rule = {r.id: r for r in project.rules}
    for row in rows:
        if row["rule_id"] in parents and row["state"] in ("pending", "firing"):
            for child in project.rules:
                if row["rule_id"] in child.depends_on:
                    vals = tuple(str(row["labels"].get(m, "")) for m in child.match_on)
                    idx[(row["rule_id"], row["grp"], vals)] = row["rule_id"]
    held = {}
    for row in rows:
        rule = by_rule.get(row["rule_id"])
        if not rule or not rule.depends_on or row["state"] not in ("pending", "firing", "nodata"):
            continue
        vals = tuple(str(row["labels"].get(m, "")) for m in rule.match_on)
        if rule.match_on and not all(vals):
            continue
        for pid in rule.depends_on:
            if (pid, row["grp"], vals) in idx:
                held[(row["rule_id"], row["grp"], row["skey"])] = pid
                break
    return held


ACK_MAX_REASON = 500


def _live_acks(db, now) -> Dict[Tuple[str, str, str], Dict[str, Any]]:
    """(rule, grp, skey) -> ack, for acknowledgements that still apply: same episode (`since`), alert not closed, not expired.
    One indexed lookup per ack (acks are few); never a scan of the series table."""
    if db is None:
        return {}
    out: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for a in db.acks():
        try:
            rule_id, grp, skey = split_alert_id(a["id"])
        except ServiceError:
            continue
        r = db.q1("SELECT state, since, sev FROM series WHERE rule_id=? AND grp=? AND skey=?", (rule_id, grp, skey))
        if not r or r["state"] == "closed" or abs((r["since"] or 0) - (a["since"] or 0)) >= 0.001:
            continue
        if a["until"] and a["until"] <= now:
            continue
        rk = SEVERITIES.index
        if a.get("sev") in SEVERITIES and r["sev"] in SEVERITIES and rk(r["sev"]) > rk(a["sev"]):
            continue                                            # it got WORSE since it was acknowledged: it needs eyes again
        out[(rule_id, grp, skey)] = dict(a, state=r["state"], sev=r["sev"])
    return out


def _ack_view(a) -> Optional[Dict[str, Any]]:
    return None if a is None else {"reason": a["reason"], "by": a["created_by"], "ts": a["created"], "until": a["until"] or 0}


def _ack_reason(reason) -> str:
    if not isinstance(reason, str):
        raise _err("invalid", "reason must be text")
    reason = "".join(ch for ch in reason if ch >= " " or ch in "\n\t").strip()
    if not reason:
        raise _err("invalid", "a reason is required")
    if len(reason) > ACK_MAX_REASON:
        raise _err("invalid", "reason is longer than %d characters" % ACK_MAX_REASON)
    return reason


def _ack_until(until, now) -> float:
    if until in (None, "", 0):
        return 0.0
    ts = parse_when(until, now, "until")
    if ts <= now:
        raise _err("invalid", "until is in the past")
    return 0.0 if ts >= FAR_FUTURE else ts


def alert_ack(ctx, id, reason, by, until=None, prune=True) -> Dict[str, Any]:
    """Mark ONE alert as known: it leaves the Alerts/Firing lists (shown under Acknowledged) until it recovers, `until` passes or it is
    un-acknowledged. A display mark only: it never changes what the engine sends (use a silence for that)."""
    reason = _ack_reason(reason)
    if not str(by or "").strip():
        raise _err("invalid", "`by` is required")
    rule_id, grp, skey = split_alert_id(id)
    db = ctx.db_rw()
    r = db.q1("SELECT state, since, sev FROM series WHERE rule_id=? AND grp=? AND skey=?", (rule_id, grp, skey))
    if not r or r["state"] == "closed":
        raise _err("not_found", "alert %s is not open" % id)
    now = ctx.now()
    ts = _ack_until(until, now)
    if prune:
        db.prune_acks()
    db.put_ack(id, r["since"], reason, str(by), ts, now=now, rule_id=rule_id, grp=grp, skey=skey, sev=r["sev"] or "")
    return {"id": id, "acked": True, "until": ts}


def alert_unack(ctx, id) -> Dict[str, Any]:
    split_alert_id(id)
    n = ctx.db_rw().delete_ack(id)
    if not n:
        raise _err("not_found", "alert %s is not acknowledged" % id)
    return {"id": id, "acked": False}


def _alert_item(row, project, held, ack=None) -> Dict[str, Any]:
    rule = project.rule(row["rule_id"]) if project is not None else None
    title = rule.title if rule else row["rule_id"]
    if rule is not None and "{{" in title:                  # show the title as the message header does: placeholders filled from this series
        from types import SimpleNamespace
        from .notify import render_template
        title = render_template(title, SimpleNamespace(value=row["value"], grp=row["grp"], severity=row["sev"], band=row["band"],
                                                       labels=row["labels"], vars={}), rule) or title
    return {"id": alert_id(row["rule_id"], row["grp"], row["skey"]), "rule": row["rule_id"],
            "title": title, "group": row["grp"], "labels": row["labels"],
            "state": row["state"], "severity": row["sev"], "band": row["band"], "value": row["value"],
            "since": row["since"], "notified_at": row["notified_at"], "receivers": row["receivers"],
            "quiet": bool(row["quiet"]), "held_by": held.get((row["rule_id"], row["grp"], row["skey"])),
            "nodata_since": row["nodata_since"], "flaps": row["flaps"], "pend_n": row["pend_n"], "ack": _ack_view(ack),
            "history": bool(row.get("history")), "ended": row.get("ended") or row.get("closed_at") or None}


# ======================================================================================
# alerts / events
# ======================================================================================

ALERT_SORTS = ("severity", "rule", "group", "value", "since")


def rule_category(rule_id: str) -> str:
    """The first word of a rule id (net-rx-drop -> net): the same suggestion the Rules page offers."""
    return str(rule_id).split("-")[0]


def _sort_alerts(rows, key: str, descending: bool):
    """Stable sort on top of the default order (so ties keep worst-first); rows without the value go last in both directions."""
    def num(v):
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return f if f == f else None
    get = {"severity": lambda r: SEVERITIES.index(r["sev"]) if r["sev"] in SEVERITIES else None,
           "rule": lambda r: r["rule_id"].lower(), "group": lambda r: r["grp"].lower(),
           "value": lambda r: num(r["value"]), "since": lambda r: num(r["since"])}[key]
    keyed = [(get(r), r) for r in rows]
    have = sorted((p for p in keyed if p[0] is not None), key=lambda p: p[0], reverse=descending)
    return [r for _, r in have] + [r for k, r in keyed if k is None]


def _resolved_history(db) -> List[Dict[str, Any]]:
    """Resolved episodes with a kept timeline, shaped like rows of the state table. Their state is gone: only reading is possible."""
    return [{"rule_id": t["rule_id"], "grp": t["grp"], "skey": t["skey"], "labels": _jl(t["labels"], {}), "state": "closed", "sev": t["sev"] or "",
             "band": "", "value": t["value"], "since": t["episode"], "ended": t["ts"], "notified_at": 0, "receivers": [], "quiet": 0,
             "nodata_since": 0, "flaps": 0, "pend_n": 0, "history": True} for t in db.resolved_traces()]


def alerts(ctx, state=None, severity=None, rule=None, group=None, q=None, limit=200, offset=0, cat=None, sort=None, direction=None) -> Dict[str, Any]:
    """state: firing|pending|nodata|closed|quiet|silenced|inhibited|all (default: everything except closed).
    cat: first word of the rule id. sort: one of ALERT_SORTS (default: worst first, then newest); direction: asc|desc."""
    if sort and sort not in ALERT_SORTS:
        raise ServiceError("invalid", "sort must be one of: %s" % ", ".join(ALERT_SORTS))
    if direction and direction not in ("asc", "desc"):
        raise ServiceError("invalid", "dir must be asc or desc")
    db = ctx.try_db_ro()
    rows = _all_series(db) if db is not None else []
    project = ctx.project_or_none()
    psig = getattr(project, "sig", None) if project is not None else None
    held = _memo(db, rows, ("held", psig), lambda: _held_map(project, rows))

    def count():
        c = {"state": {}, "severity": {}, "extra": {"silenced": 0, "inhibited": 0, "closed": 0}}     # extra: chips that are not raw states
        for r in rows:
            if r["state"] == "closed":
                c["extra"]["closed"] += 1
            else:
                if r["quiet"]:
                    c["extra"]["silenced"] += 1
                if held.get((r["rule_id"], r["grp"], r["skey"])):
                    c["extra"]["inhibited"] += 1
                c["state"][r["state"]] = c["state"].get(r["state"], 0) + 1
                if r["state"] == "firing" and r["sev"]:
                    c["severity"][r["sev"]] = c["severity"].get(r["sev"], 0) + 1
        return c
    counts = _memo(db, rows, ("counts", psig), count)
    counts = {"state": dict(counts["state"]), "severity": dict(counts["severity"]), "extra": dict(counts["extra"])}     # copy: the memo is shared
    acks = _live_acks(db, ctx.now())
    if acks:                                                   # acknowledged alerts leave the state/severity counts and get their own chip
        by_key = {(r["rule_id"], r["grp"], r["skey"]): r for r in rows}
        for k, a in acks.items():
            row = by_key.get(k)
            if row is not None and row["state"] != "closed":
                if row["quiet"]:
                    counts["extra"]["silenced"] = max(0, counts["extra"]["silenced"] - 1)
                if held.get(k):
                    counts["extra"]["inhibited"] = max(0, counts["extra"]["inhibited"] - 1)
            counts["state"][a["state"]] = max(0, counts["state"].get(a["state"], 0) - 1)
            if a["state"] == "firing" and a["sev"]:
                counts["severity"][a["sev"]] = max(0, counts["severity"].get(a["sev"], 0) - 1)
    # Closed = what the state table still holds as closed PLUS every resolved episode whose timeline is kept (timeline_keep)
    past = _resolved_history(db) if db is not None else []
    listed = {(p["rule_id"], p["grp"], p["skey"], round(p["since"], 3)) for p in past}
    leftover = [r for r in rows if r["state"] == "closed" and (r["rule_id"], r["grp"], r["skey"], round(r["since"] or 0, 3)) not in listed]
    closed_rows = leftover + past
    counts["extra"] = dict(counts["extra"], acked=len(acks), closed=len(closed_rows))
    titles = {r.id: r.title for r in project.rules} if project is not None else {}

    def hk(r):
        return held.get((r["rule_id"], r["grp"], r["skey"]))
    sel = rows
    if state == "acked":
        sel = [r for r in sel if (r["rule_id"], r["grp"], r["skey"]) in acks]
    elif state in (None, "", "firing", "pending", "nodata") and acks:
        sel = [r for r in sel if (r["rule_id"], r["grp"], r["skey"]) not in acks]            # known alerts are hidden from the working lists
        if state in (None, ""):
            sel = [r for r in sel if r["state"] != "closed"]
        else:
            sel = [r for r in sel if r["state"] == state]
    elif state in (None, ""):
        sel = [r for r in sel if r["state"] != "closed"]
    elif state == "all":
        pass
    elif state in ("quiet", "silenced"):
        sel = [r for r in sel if r["quiet"] and r["state"] != "closed"]
    elif state == "inhibited":
        sel = [r for r in sel if hk(r)]
    elif state == "closed":
        sel = closed_rows
    else:
        sel = [r for r in sel if r["state"] == state]
    if severity:
        sel = [r for r in sel if r["sev"] == severity]
    if rule:
        sel = [r for r in sel if r["rule_id"] == rule]
    if q:
        ql = str(q).lower()
        sel = [r for r in sel if ql in r["rule_id"].lower() or ql in titles.get(r["rule_id"], r["rule_id"]).lower() or ql in r["grp"].lower()
               or any(ql in str(k).lower() or ql in str(v).lower() for k, v in r["labels"].items())]
    # quick-filter buttons: each list is counted with every OTHER filter applied, so a count is what a click would show
    cats: Dict[str, int] = {}
    groups: Dict[str, int] = {}
    for r in sel:
        c = rule_category(r["rule_id"])
        if not group or r["grp"] == group:
            cats[c] = cats.get(c, 0) + 1
        if not cat or c == cat:
            groups[r["grp"]] = groups.get(r["grp"], 0) + 1
    if group:
        sel = [r for r in sel if r["grp"] == group]
    if cat:
        sel = [r for r in sel if rule_category(r["rule_id"]) == cat]
    rank = {"firing": 0, "pending": 1, "nodata": 2, "closed": 3}
    sev_rank = {sv: i for i, sv in enumerate(reversed(SEVERITIES))}
    sel = sorted(sel, key=lambda r: (rank.get(r["state"], 9), sev_rank.get(r["sev"], 9), -(r.get("ended") or r["since"] or 0), r["rule_id"], r["grp"]))
    if state == "closed":                                  # history reads best newest first, whatever the severity
        sel = sorted(sel, key=lambda r: -(r.get("ended") or r.get("closed_at") or r["since"] or 0))
    if sort:
        sel = _sort_alerts(sel, sort, direction == "desc")
    total = len(sel)
    limit = _int_arg(limit, "limit", 1, 5000)
    offset = _int_arg(offset, "offset", 0, 10 ** 9)
    return {"total": total, "counts": counts, "facets": {"cat": cats, "group": groups},
            "items": [_alert_item(r, project, held, acks.get((r["rule_id"], r["grp"], r["skey"]))) for r in sel[offset:offset + limit]]}


def _event_row(r) -> Dict[str, Any]:
    d = dict(r)
    d["labels"] = _jl(d.get("labels"), {})
    d["receivers"] = _jl(d.get("receivers"), [])
    return d


# ---------------------------------------------------------------- notification bell (per user, display only)
BELL_KINDS = ("alert", "band_up", "nodata", "flapping", "ds_group_down", "resolved")
BELL_SHOW = ("all", "active", "critical", "warning", "info", "nodata", "resolved")
BELL_SCAN = 3000                 # newest events looked at
BELL_FIRST_S = 86400             # a user who never marked anything sees the last 24 h as unread
BELL_SEEN_MAX = 2000


def _bell_state(ctx, db, user) -> Tuple[int, Dict[str, int], int]:
    """(everything up to this event id is read, {alert id: read up to event id}, newest event id)"""
    last = int(db.q1("SELECT COALESCE(MAX(id),0) FROM events")[0])
    st = _jl(db.get_meta("bell:%s" % user), {})
    if "upto" in st:
        upto = min(int(st["upto"]), last)              # never beyond the newest id (a recreated database starts again at 1)
    else:
        upto = int(db.q1("SELECT COALESCE(MAX(id),0) FROM events WHERE ts < ?", (ctx.now() - BELL_FIRST_S,))[0])
    return upto, dict(st.get("seen") or {}), last


def _bell_match(item, show) -> bool:
    """`active` = still a problem: no Resolved entry and the series has not recovered."""
    if show == "all":
        return True
    if show == "active":
        return item["category"] != "resolved" and item["state"] != "closed"
    return item["category"] == show


def _bell_category(item) -> str:
    """Which filter button of the bell an entry belongs to."""
    if item["kind"] in ("resolved", "nodata"):
        return item["kind"]
    if item["kind"] == "ds_group_down" or item["severity"] in ("critical", "error"):
        return "critical"
    return "warning" if item["severity"] == "warning" else "info"


def _bell_entries(ctx, db, user) -> Tuple[List[Dict[str, Any]], int]:
    """(every unread entry of this user, newest first; newest event id)"""
    upto, seen, last = _bell_state(ctx, db, user)
    marks = ",".join("?" * (len(BELL_KINDS) + 1))
    rows = db.q("SELECT id,ts,kind,rule_id,grp,skey,severity,title,labels,value,receivers FROM events WHERE id>? AND kind IN (%s) "
                "ORDER BY id DESC LIMIT ?" % marks, [upto] + list(BELL_KINDS) + ["silenced", BELL_SCAN])
    found: Dict[str, Dict[str, Any]] = {}
    muted = None
    for r in reversed([dict(x) for x in rows]):
        key = (r["rule_id"], r["grp"], r["skey"])
        if r["kind"] == "silenced":                    # the engine writes it right before the event it muted
            muted = (r["id"] + 1, key)
            continue
        if muted == (r["id"], key):
            continue
        if r["kind"] in ("alert", "band_up", "flapping") and not _jl(r["receivers"], []):
            continue                                   # tracked silently (baseline / up_only)
        ds = r["kind"] == "ds_group_down"
        aid = "ds~~%s" % r["grp"] if ds else alert_id(*key)
        if r["id"] <= int(seen.get(aid, 0)):
            continue
        found[aid] = {"id": aid, "event": r["id"], "ts": r["ts"], "kind": r["kind"], "rule": r["rule_id"], "group": r["grp"],
                      "severity": r["severity"], "title": r["title"], "labels": _jl(r["labels"], {}), "value": r["value"], "key": key, "ds": ds}
    if found:
        acks = _live_acks(db, ctx.now())
        state = {(s["rule_id"], s["grp"], s["skey"]): s["state"] for s in _all_series(db)}
        for aid, it in list(found.items()):
            key = it.pop("key")
            if key in acks:
                del found[aid]
                continue
            it["state"] = "" if it["ds"] else state.get(key, "closed")       # gone from the state table = recovered
    for it in found.values():
        it["category"] = _bell_category(it)
    return sorted(found.values(), key=lambda x: -x["event"]), last


def _bell_show(show) -> str:
    show = show or "all"
    if show not in BELL_SHOW:
        raise _err("invalid", "show must be one of: %s" % ", ".join(BELL_SHOW))
    return show


def bell(ctx, user, limit=50, show=None) -> Dict[str, Any]:
    """Alerts that are new for this user: one entry per alert (its latest event). Silenced, baseline-quiet and acknowledged ones never ring.
    `show` narrows the returned items to one category; unread, ids and counts always cover everything."""
    show = _bell_show(show)
    db = ctx.try_db_ro()
    if db is None:
        return {"unread": 0, "items": [], "last": 0, "ids": [], "counts": {}, "matched": 0}
    items, last = _bell_entries(ctx, db, user)
    counts: Dict[str, int] = {}
    for it in items:
        counts[it["category"]] = counts.get(it["category"], 0) + 1
    counts["active"] = sum(1 for x in items if _bell_match(x, "active"))
    sel = [x for x in items if _bell_match(x, show)]
    return {"unread": len(items), "items": sel[:max(1, min(int(limit), 500))], "ids": [x["id"] for x in items], "last": last,
            "counts": counts, "matched": len(sel)}


def bell_read(ctx, user, alert=None, event=None, upto=None, show=None) -> None:
    """Mark one alert (up to `event`) or everything up to `upto` as read for this user; with `show`, only that category."""
    show = _bell_show(show)
    def num(v, what):
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise _err("invalid", "%s must be a non-negative event id" % what)
        return v
    if alert is None:
        num(upto, "upto")
    else:
        num(event, "event")
        if not isinstance(alert, str) or not alert or len(alert) > 2000:
            raise _err("invalid", "id must be an alert id")
    db = ctx.db_rw()
    cur, seen, last = _bell_state(ctx, db, user)
    if alert is None and show == "all":
        cur = max(cur, min(upto, last))
    elif alert is None:                                # one category: the others stay unread
        for it in _bell_entries(ctx, db, user)[0]:
            if _bell_match(it, show) and it["event"] <= upto:
                seen[it["id"]] = it["event"]
    else:
        seen[alert] = max(int(seen.get(alert, 0)), min(event, last))
    seen = {k: v for k, v in seen.items() if v > cur}
    if len(seen) > BELL_SEEN_MAX:
        seen = dict(sorted(seen.items(), key=lambda kv: kv[1])[-BELL_SEEN_MAX:])
    db.set_meta("bell:%s" % user, json.dumps({"upto": cur, "seen": seen}))


def events(ctx, limit=100, kind=None, rule=None, group=None, before_id=None, since=None) -> List[Dict[str, Any]]:
    db = ctx.try_db_ro()
    if db is None:
        return []
    limit = _int_arg(limit, "limit", 1, 2000)
    return [_event_row(r) for r in db.recent_events(limit=limit, kind=kind, rule_id=rule, grp=group, since=since, before_id=before_id)]


def events_after(ctx, after_id: int, limit=500, kind=None, rule=None, group=None) -> List[Dict[str, Any]]:
    """Events with id > after_id, oldest first (used by `alm watch`)."""
    db = ctx.try_db_ro()
    if db is None:
        return []
    w, a = ["id>?"], [_int_arg(after_id, "after_id", 0, 2 ** 62)]
    for col, v in (("kind", kind), ("rule_id", rule), ("grp", group)):
        if v:
            w.append(col + "=?")
            a.append(v)
    rows = db.q("SELECT * FROM events WHERE " + " AND ".join(w) + " ORDER BY id LIMIT ?", a + [_int_arg(limit, "limit", 1, 2000)])
    return [_event_row(r) for r in rows]


def last_event_id(ctx) -> int:
    db = ctx.try_db_ro()
    if db is None:
        return 0
    r = db.q1("SELECT COALESCE(MAX(id),0) FROM events")
    return int(r[0]) if r else 0


def loops_after(ctx, after_id: int, limit=200) -> List[Dict[str, Any]]:
    db = ctx.try_db_ro()
    if db is None:
        return []
    return [dict(r) for r in db.q("SELECT * FROM loops WHERE id>? ORDER BY id LIMIT ?", (_int_arg(after_id, "after_id", 0, 2 ** 62), _int_arg(limit, "limit", 1, 2000)))]


def last_loop_id(ctx) -> int:
    db = ctx.try_db_ro()
    if db is None:
        return 0
    r = db.q1("SELECT COALESCE(MAX(id),0) FROM loops")
    return int(r[0]) if r else 0


def alert_reset(ctx, id, dry=False) -> Dict[str, Any]:
    """Forget one tracked alert (its state row), keeping the rule and the baseline: a way to test alerting. The engine does it on its next
    loop (queued, never awaited); if the metric is still bad the series comes back as a new alert and is sent after the rule's `for`.
    No message is sent for the forgotten one (no Resolved). dry=True validates and posts nothing."""
    rule_id, grp, skey = split_alert_id(id)
    row = ctx.db_ro().q1("SELECT state FROM series WHERE rule_id=? AND grp=? AND skey=?", (rule_id, grp, skey))
    if not row:
        raise _err("not_found", "alert %s not found" % id)
    rule = ctx.project().rule(rule_id) if ctx.project_or_none() is not None else None
    out = {"id": id, "rule": rule_id, "state": row["state"], "dry": bool(dry), "rule_exists": rule is not None,
           "will_realert_after": fmt_duration(rule.for_s) if rule is not None and rule.enable else None}
    if dry:
        return out
    res = _control(ctx, "alert_reset", {"rule": rule_id, "group": grp, "skey": skey}, False)
    out.update({"queued": True, "request_id": res.get("request_id"), "engine_alive": res.get("engine_alive")})
    return out


def alert_query(ctx, id, run=False) -> Dict[str, Any]:
    """The rule's query narrowed to ONE alert (every label of the series added as `label="value"` to each metric selector), so it can be
    pasted into Grafana or run here. run=True also executes it once on the alert's datasource group (read only). -> {query, rule, group, endpoint?,
    took_ms?, series?, error?}. Labels created inside the query (label_join, label_replace) may make the narrowed query return nothing."""
    rule_id, grp, skey = split_alert_id(id)
    row = ctx.db_ro().q1("SELECT labels FROM series WHERE rule_id=? AND grp=? AND skey=?", (rule_id, grp, skey))
    if not row:
        raise _err("not_found", "alert %s not found" % id)
    rule = _rule_or_404(ctx, rule_id)
    q = rule.query
    for k, v in sorted(_jl(row["labels"], {}).items()):
        if k not in ("__name__", "datasource_group") and isinstance(k, str) and re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", k):
            q = promql_add_matcher(q, str(k), "=", str(v))["query"]
    out: Dict[str, Any] = {"rule": rule_id, "group": grp, "query": q, "original": rule.query}
    if run:
        res = query_api_run(ctx, "query", {"query": q, "group": grp, "limit": 20})
        data = res.get("data")
        items = data.get("result", []) if isinstance(data, dict) else []
        out.update({"endpoint": res.get("endpoint"), "took_ms": res.get("took_ms"), "error": res.get("error"), "series_count": res.get("series_count"),
                    "series": [{"labels": x.get("metric", {}), "value": (x.get("value") or [None, None])[1]} for x in items if isinstance(x, dict)]})
    return out


def alert(ctx, id) -> Dict[str, Any]:
    rule_id, grp, skey = split_alert_id(id)
    db = ctx.db_ro()
    r = db.q1("SELECT * FROM series WHERE rule_id=? AND grp=? AND skey=?", (rule_id, grp, skey))
    if not r:
        raise _err("not_found", "alert %s not found" % id)
    row = dict(r)
    row["labels"] = _jl(row.get("labels"), {})
    row["receivers"] = _jl(row.get("receivers"), [])
    project = ctx.project_or_none()
    held = _held_map(project, _all_series(db))
    out = _alert_item(row, project, held, _live_acks(db, ctx.now()).get((rule_id, grp, skey)))
    out.update({"cand": row["cand"], "cand_n": row["cand_n"], "rec_n": row["rec_n"], "abs_n": row["abs_n"],
                "announced": bool(row["announced"]), "closed_at": row["closed_at"], "last_seen": row["last_seen"]})
    ev = db.q("SELECT * FROM events WHERE rule_id=? AND grp=? AND skey=? ORDER BY id DESC LIMIT 50", (rule_id, grp, skey))
    out["timeline"] = [_event_row(e) for e in reversed(ev)]
    return out


# ---------------------------------------------------------------- the timeline of one alert (recorded by the engine, alm/trace.py)
_EVENT_AS_TRACE = {"alert": "fired", "band_up": "level", "band_down": "level", "improving": "level", "nodata": "nodata", "resolved": "resolved",
                   "reminder": "notice", "flapping": "fired"}


def _timeline_source(ctx, id, episode):
    """(rule_id, grp, skey, series row or None, labels, trace rows, episodes newest first, chosen episode)"""
    rule_id, grp, skey = split_alert_id(id)
    db = ctx.db_ro()
    r = db.q1("SELECT * FROM series WHERE rule_id=? AND grp=? AND skey=?", (rule_id, grp, skey))
    row = dict(r) if r else None
    rows = db.traces(rule_id, grp, skey)
    labels = _jl(row["labels"], {}) if row else None
    if labels is None:
        e = db.q1("SELECT labels FROM events WHERE rule_id=? AND grp=? AND skey=? AND labels IS NOT NULL ORDER BY id DESC LIMIT 1", (rule_id, grp, skey))
        labels = _jl(e["labels"], {}) if e else {}
    open_since = row["since"] if row and row["state"] in ("firing", "nodata") else None
    episodes = {x["episode"] for x in rows}
    if open_since is not None:
        episodes.add(open_since)
    episodes = sorted(episodes, reverse=True)
    if not episodes:
        raise _err("not_found", "no timeline for alert %s (not firing, or older than timeline_keep)" % id)
    chosen = episodes[0]
    if episode not in (None, ""):
        try:
            want = float(episode)
        except (TypeError, ValueError):
            raise _err("invalid", "episode must be a number")
        chosen = next((x for x in episodes if abs(x - want) < 0.001), None)
        if chosen is None:
            raise _err("not_found", "episode not found")
    return rule_id, grp, skey, row, labels, rows, episodes, chosen


def alert_timeline(ctx, id, episode=None) -> Dict[str, Any]:
    """Steps of one episode, oldest first. An episode that predates the recording is rebuilt from the events table (confirmed steps only)."""
    rule_id, grp, skey, row, labels, rows, episodes, chosen = _timeline_source(ctx, id, episode)
    mine = [x for x in rows if abs(x["episode"] - chosen) < 0.001]
    steps = [{k: x[k] for k in ("ts", "kind", "value", "band", "sev", "n", "need", "msg")} for x in mine]
    for s, x in zip(steps, mine):
        if s["kind"] == "rule":
            s["change"] = _jl(x["labels"], None)
    full = any(x["kind"] == "start" for x in mine)
    if not full:                                          # opened before this version (or trimmed): fill in from the events
        newer = min([x for x in episodes if x > chosen], default=None)
        have = min([s["ts"] for s in steps], default=None)
        end = have if have is not None else newer
        old = ctx.db_ro().q("SELECT ts,kind,value,severity,receivers FROM events WHERE rule_id=? AND grp=? AND skey=? AND ts>=? ORDER BY id LIMIT 500",
                            (rule_id, grp, skey, chosen - 1))
        past = [{"ts": e["ts"], "kind": _EVENT_AS_TRACE[e["kind"]], "value": e["value"], "band": "", "sev": e["severity"] or "", "n": 0, "need": 0,
                 "msg": e["kind"] if _jl(e["receivers"], []) and e["kind"] != "band_down" else ""}
                for e in old if e["kind"] in _EVENT_AS_TRACE and (end is None or e["ts"] < end - 0.5)]
        steps = past + steps
    tracemod.mark_explained(steps)
    project = ctx.project_or_none()
    rule = project.rule(rule_id) if project is not None else None
    now = ctx.now()
    done = next((s["ts"] for s in reversed(steps) if s["kind"] == "resolved"), None)
    is_open = row is not None and row["state"] in ("firing", "nodata") and abs((row["since"] or 0) - chosen) < 0.001
    out: Dict[str, Any] = {
        "id": alert_id(rule_id, grp, skey), "rule": rule_id, "group": grp, "labels": labels, "episode": chosen, "episodes": episodes,
        "open": is_open, "state": row["state"] if is_open else "resolved", "ended": None if is_open else done, "now": now, "full": full,
        "value": row["value"] if is_open else (steps[-1]["value"] if steps else None), "severity": row["sev"] if is_open else "",
        "steps": steps, "sent": sum(1 for s in steps if s["msg"]), "title": rule_id, "unit": "", "kind": "levels", "levels": [], "states": {},
        "need": 0, "every_s": 0, "for_s": 0, "when": ">="}
    if rule is not None:
        out.update({"title": rule.title, "unit": getattr(rule, "unit", "") or "", "kind": _rule_kind(rule), "every_s": rule.every_s, "for_s": rule.for_s,
                    "when": getattr(rule, "when", ">=") or ">=", "need": max(1, -(-rule.for_s // max(rule.every_s, 1)))})
        for b in rule.bands:
            band = list(b)
            if out["kind"] == "levels":
                try:
                    out["levels"].append({"value": float(band[0]), "sev": band[1]})
                except (TypeError, ValueError):
                    pass
            else:
                out["states"][str(band[0])] = band[2] if len(band) > 2 and band[2] else str(band[0])
    return out


def alert_values(ctx, id, episode=None) -> Dict[str, Any]:
    """The rule's query for THIS series over the episode, asked from Prometheus now (nothing is stored). Best effort: -> {points, error}."""
    rule_id, grp, skey, row, labels, rows, episodes, chosen = _timeline_source(ctx, id, episode)
    rule = _rule_or_404(ctx, rule_id)
    ended = next((x["ts"] for x in reversed(rows) if x["kind"] == "resolved" and abs(x["episode"] - chosen) < 0.001), None)
    end = min(ctx.now(), ended + max(rule.for_s, 300)) if ended else ctx.now()
    start = chosen - max(2 * rule.for_s, 900)
    start = max(start, end - queryapi.MAX_RANGE_S)
    step = max(float(rule.every_s or 30), float(math.ceil((end - start) / 300.0)))
    labels = {k: v for k, v in labels.items() if k not in ("__name__", "datasource_group")}
    try:
        q = rule.query
        for k, v in sorted(labels.items()):
            q = promql_add_matcher(q, str(k), "=", str(v))["query"]
        res = query_api_run(ctx, "query_range", {"query": q, "group": grp, "start": start, "end": end, "step": step, "limit": 20})
    except ServiceError as e:
        return {"points": [], "error": e.message, "start": start, "end": end}
    data = res.get("data")
    found = data.get("result", []) if isinstance(data, dict) else []
    mine = [x for x in found if isinstance(x, dict) and all(labels.get(k, v) == v for k, v in (x.get("metric") or {}).items() if k != "__name__")]
    points = []
    for ts, v in (mine[0].get("values") or [] if mine else []):
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f):
            points.append([float(ts), f])
    return {"points": points, "error": res.get("error"), "start": start, "end": end}


# ======================================================================================
# rules
# ======================================================================================

def _rule_kind(rule) -> str:
    return "state" if rule.kind == "states" else "levels"


def _rule_lint_map(project) -> Dict[str, List[str]]:
    errs, warns = cfgmod.lint(project)
    out: Dict[str, List[str]] = {}
    for m in errs + warns:
        mm = re.match(r"rule '([^']+)'", m)
        if mm:
            out.setdefault(mm.group(1), []).append(m)
    return out


def rules(ctx) -> List[Dict[str, Any]]:
    project = ctx.project()
    db = ctx.try_db_ro()
    counts = _rule_counts(_all_series(db)) if db is not None else {}
    st = ctx.engine_status() or {}
    failing = st.get("rule_errors") or {}
    lm = _rule_lint_map(project)
    out = []
    for r in project.rules:
        c = counts.get(r.id, {})
        out.append({"id": r.id, "title": r.title, "enable": r.enable, "kind": _rule_kind(r), "query": r.query, "groups": r.groups,
                    "every": fmt_duration(r.every_s), "every_s": r.every_s, "for": fmt_duration(r.for_s), "for_s": r.for_s,
                    "repeat": fmt_duration(r.repeat_s) if r.repeat_s else "", "repeat_s": r.repeat_s,       # "" = no reminders
                    "file": r.file, "line": r.line, "firing": c.get("firing", 0), "pending": c.get("pending", 0),
                    "nodata": c.get("nodata", 0), "lint": lm.get(r.id, []), "depends_on": list(r.depends_on),
                    "failing": int(failing.get(r.id, 0)), "has_state": r.id in counts})
    return out


def _rule_or_404(ctx, rule_id):
    r = ctx.project().rule(rule_id)
    if r is None:
        raise _err("not_found", "rule '%s' not found" % rule_id)
    return r


def rule(ctx, id) -> Dict[str, Any]:
    project = ctx.project()
    r = _rule_or_404(ctx, id)
    d = r.to_dict()
    db = ctx.try_db_ro()
    rows = [x for x in (_all_series(db) if db is not None else []) if x["rule_id"] == id]
    held = _held_map(project, _all_series(db)) if db is not None and r.depends_on else {}
    sample = [_alert_item(x, project, held) for x in rows if x["state"] != "closed"]
    sample.sort(key=lambda i: ({"firing": 0, "pending": 1, "nodata": 2}.get(i["state"], 9), -(i["since"] or 0)))
    ev = []
    if db is not None:
        ev = [_event_row(e) for e in db.q("SELECT * FROM events WHERE rule_id=? AND kind IN ('alert','band_up','resolved','nodata') ORDER BY id DESC LIMIT 5", (id,))]
    n_loops = max(1, -(-r.for_s // max(r.every_s, 1))) if r.for_s else 1
    return {"rule": d, "yaml": cfgmod.dump_rule_yaml(d), "series_sample": sample[:20], "series_total": len(sample), "file": r.file,
            "line": r.line, "kind": _rule_kind(r), "bands": [list(b) for b in r.bands], "verify_loops": n_loops,
            "counts": _rule_counts(rows).get(id, {"firing": 0, "pending": 0, "nodata": 0}), "last_events": ev,
            "inhibited": sum(1 for x in sample if x["held_by"]), "unknown_keys": list(r.unknown_keys),
            "groups_matched": [g for g in project.datasources if re.fullmatch(r.groups or ".*", g)]}


def rule_find(ctx, text) -> List[Dict[str, Any]]:
    """Search rules (id, title, query, file) and labels of current series."""
    t = str(text or "").strip().lower()
    if not t:
        raise _err("invalid", "search text is empty")
    project = ctx.project()
    db = ctx.try_db_ro()
    rows = _all_series(db) if db is not None else []
    by_rule: Dict[str, List[Dict[str, Any]]] = {}
    for x in rows:
        by_rule.setdefault(x["rule_id"], []).append(x)
    out = []
    for r in project.rules:
        where, sample = [], ""
        for name, val in (("id", r.id), ("title", r.title), ("query", r.query), ("file", r.file)):
            if t in str(val).lower():
                where.append(name)
                sample = sample or str(val)
        for x in by_rule.get(r.id, []):
            hit = next(("%s=%s" % (k, v) for k, v in x["labels"].items() if t in str(v).lower() or t in str(k).lower()), None)
            if hit:
                where.append("label value (current series)")
                sample = sample or hit
                break
        out.append({"id": r.id, "matched_in": where, "text": sample or "(no match)", "matched": bool(where)})
    out.sort(key=lambda x: (not x["matched"], x["id"]))
    return out


def _rule_from_dict(project, d):
    if not isinstance(d, dict):
        raise _err("invalid", "rule must be a mapping")
    d = cfgmod._clean(d)
    rid = str(d.get("id") or "").strip()
    if not rid:
        raise _err("invalid", "rule: missing `id`")
    if not cfgmod.ID_RE.match(rid):
        raise _err("invalid", "rule '%s': invalid id (lowercase letters, digits, '-'; 2-41 chars)" % rid)
    d["id"] = rid
    defaults = (project.settings.get("rule_defaults") if project is not None else None) or cfgmod.default_settings()["rule_defaults"]
    rule_obj, errs = cfgmod.parse_rule(d, defaults)
    if errs or rule_obj is None:
        raise _err("invalid", "rule '%s': %s" % (rid, "; ".join(errs)), errs)
    return d, rule_obj


def rule_lint(ctx, rule_dict, orig_id=None) -> Dict[str, Any]:
    """Validate a rule dict without saving. -> {errors, warnings, yaml}."""
    project = ctx.project()
    try:
        d, new_rule = _rule_from_dict(project, rule_dict)
    except ServiceError as e:
        return {"errors": list(e.details or [e.message]), "warnings": [], "yaml": ""}
    base_e, base_w = cfgmod.lint(project)
    probe = copy.copy(project)
    others = [r for r in project.rules if r.id not in (new_rule.id, orig_id)]
    probe.rules = others + [new_rule]
    errs, warns = cfgmod.lint(probe)
    errs = [m for m in errs if m not in base_e or ("rule '%s'" % new_rule.id) in m]
    warns = [m for m in warns if m not in base_w or ("rule '%s'" % new_rule.id) in m]
    if orig_id is None and project.rule(new_rule.id) is not None:
        errs.append("rule id '%s' already exists" % new_rule.id)
    return {"errors": errs, "warnings": warns, "yaml": cfgmod.dump_rule_yaml(d)}


def _raw_rule_exists(ctx, rid) -> bool:
    """Does a rule with this id exist in the YAML files? (works when the project does not load)"""
    try:
        return cfgmod._find_rule(ctx.dir, rid, cfgmod._Docs(None)) is not None
    except cfgmod.ConfigError as e:
        raise _cfg_error(e)


def rule_save(ctx, rule_dict, orig_id=None) -> Dict[str, Any]:
    project = ctx.project_or_none()           # a broken project must stay repairable: the transaction only refuses NEW problems
    d, new_rule = _rule_from_dict(project, rule_dict)
    renaming = bool(orig_id and orig_id != new_rule.id)
    if project is None and renaming:
        ctx.project()                          # renaming needs the dependency check: report the load error
    exists_new = (project.rule(new_rule.id) is not None) if project is not None else _raw_rule_exists(ctx, new_rule.id)
    if orig_id is None and exists_new:
        raise _err("conflict", "rule id '%s' already exists" % new_rule.id)
    file = None
    if renaming:
        old = project.rule(orig_id)
        if old is None:
            raise _err("not_found", "rule '%s' not found" % orig_id)
        if exists_new:
            raise _err("conflict", "rule id '%s' already exists" % new_rule.id)
        deps = [r.id for r in project.rules if orig_id in r.depends_on]
        if deps:
            raise _err("conflict", "cannot rename '%s': rules %s depend on it" % (orig_id, ", ".join(deps)), deps)
        file = old.file if old.file and old.file != "main.yml" else None
    elif orig_id and not exists_new:
        raise _err("not_found", "rule '%s' not found" % orig_id)
    try:
        written = cfgmod.write_rule(ctx.dir, d, file=file)
        merge_warns = cfgmod.last_write_warnings()
        if orig_id and orig_id != new_rule.id:
            try:
                cfgmod.delete_rule(ctx.dir, orig_id)
            except cfgmod.ConfigError as e:
                try:
                    cfgmod.delete_rule(ctx.dir, new_rule.id)
                except cfgmod.ConfigError:
                    pass
                raise _cfg_error(e)
    except cfgmod.ConfigError as e:
        raise _cfg_error(e)
    _post_reload(ctx)
    warns = list(rule_lint(ctx, d, orig_id=new_rule.id)["warnings"]) if ctx.project_or_none() is not None else []
    warns.extend(merge_warns)
    if orig_id and orig_id != new_rule.id:
        db = ctx.try_db_ro()
        for sl in (db.silences() if db is not None else []):
            try:
                hit = re.fullmatch(sl["rule"] or ".*", orig_id) and not re.fullmatch(sl["rule"] or ".*", new_rule.id)
            except re.error:
                hit = False
            if hit:
                warns.append("silence %s matched the old id '%s' and no longer matches '%s'" % (sl["id"], orig_id, new_rule.id))
    return {"id": new_rule.id, "file": written, "warnings": warns}


def rule_delete(ctx, id, purge=False) -> Dict[str, Any]:
    """Delete a rule (open alerts close silently). purge=True also deletes its history: events, baselines and silences aimed at exactly it.

    The purge runs in the engine (the only writer of events), queued right after the reload, so it sees the rule as gone."""
    project = ctx.project()
    if project.rule(id) is None:
        raise _err("not_found", "rule '%s' not found" % id)
    deps = [r.id for r in project.rules if id in r.depends_on]
    if deps:
        raise _err("conflict", "rules %s depend on '%s'; change them first" % (", ".join(deps), id), deps)
    db = ctx.try_db_ro()
    closed = sum(1 for x in (_all_series(db) if db is not None else []) if x["rule_id"] == id and x["state"] in ("firing", "pending", "nodata"))
    try:
        cfgmod.delete_rule(ctx.dir, id)
    except cfgmod.ConfigError as e:
        raise _cfg_error(e)
    _post_reload(ctx)
    out = {"closed_alerts": closed, "dependents": deps}
    if purge:                                              # queued, never awaited: the engine runs it on its next loop (up to ~30 s)
        res = _control(ctx, "rule_purge", {"rule": id}, False)
        out["purge"] = {"queued": True, "request_id": res.get("request_id"), "engine_alive": res.get("engine_alive")}
    return out


def _check_yaml_aliases(text: str, max_aliases: int = 20) -> None:
    """Reject YAML that expands anchors/aliases beyond a small bound (billion-laughs style)."""
    import yaml
    n = 0
    try:
        for ev in yaml.parse(text):
            if isinstance(ev, yaml.events.AliasEvent):
                n += 1
                if n > max_aliases:
                    raise _err("invalid", "YAML uses too many aliases (max %d)" % max_aliases)
    except yaml.YAMLError as e:
        raise _err("invalid", "YAML error: %s" % str(e).splitlines()[0][:200])


def rule_import(ctx, text, overwrite=False) -> Dict[str, Any]:
    """Import rules from YAML text ({rules: [...]} or a bare list) with ONE lock, ONE backup, one write per file and ONE reload."""
    text = str(text or "")
    if not text.strip() or len(text) > 500000:
        raise _err("invalid", "text is empty or too large")
    _check_yaml_aliases(text)
    try:
        doc = load_yaml12(text)
    except YamlError as e:
        raise _err("invalid", "YAML error: %s" % str(e)[:200])
    items = doc.get("rules") if isinstance(doc, dict) else doc
    if not isinstance(items, list) or not items or len(items) > 500 or not all(isinstance(x, dict) for x in items):
        raise _err("invalid", "expected a list of rules (or a `rules:` key)")
    try:
        out = cfgmod.write_rules(ctx.dir, items, overwrite=bool(overwrite))
    except cfgmod.ConfigError as e:
        raise _cfg_error(e)
    if out["imported"]:
        _post_reload(ctx)
    errors = [dict(e, code="conflict" if re.search(r"duplicate rule id|already exists", str(e.get("error"))) else "invalid")
              for e in out["errors"]]
    return {"imported": list(out["imported"]), "skipped": list(out["skipped"]), "errors": errors}


def rule_check_text(ctx, text, with_rules=False) -> Dict[str, Any]:
    """Validate pasted rules YAML without saving: {ok, count, rules:[{id, errors, warnings}]} or {ok: false, yaml_error}."""
    if not isinstance(text, str):
        raise _err("invalid", "text must be a string")
    if len(text) > 500000:
        raise _err("invalid", "text is too large")
    if not text.strip():
        return {"ok": False, "count": 0, "rules": [], "yaml_error": {"message": "empty text", "line": 1, "column": 1}}
    try:
        _check_yaml_aliases(text)
        doc = load_yaml12(text)
    except ServiceError as e:
        ye = {"message": str(e.message)[:200], "line": None, "column": None}
        if "too many aliases" not in e.message:             # a plain syntax error: the YAML 1.2 loader knows the position
            try:
                load_yaml12(text)
            except YamlError as y:
                ye = {"message": (y.raw or str(y))[:200], "line": y.line, "column": y.column}
        return {"ok": False, "count": 0, "rules": [], "yaml_error": ye}
    except YamlError as e:
        return {"ok": False, "count": 0, "rules": [],
                "yaml_error": {"message": (e.raw or str(e))[:200], "line": e.line, "column": e.column}}
    if isinstance(doc, dict) and "rules" in doc:
        items = doc.get("rules")
    elif isinstance(doc, dict):
        items = [doc]
    else:
        items = doc
    if not isinstance(items, list) or not items or not all(isinstance(x, dict) for x in items):
        raise _err("invalid", "expected a list of rules, a `rules:` key or a single rule mapping")
    if len(items) > 500:
        raise _err("invalid", "too many rules (max 500)")
    project = ctx.project()
    out, seen, ok = [], set(), True
    for rd in items:
        rid = str(rd.get("id") or "?")
        exists = project.rule(rid) is not None
        try:
            res = rule_lint(ctx, rd, orig_id=rid if exists else None)
            errs, warns = list(res["errors"]), list(res["warnings"])
        except ServiceError as e:
            errs, warns = list(e.details or [e.message]), []
        if exists:
            warns.append("exists: will be skipped unless overwrite")
        if rid in seen:
            errs.append("duplicate rule id '%s' in this text" % rid)
        seen.add(rid)
        ok = ok and not errs
        item = {"id": rid, "errors": errs, "warnings": warns}
        if with_rules:
            item["rule"] = rd                                # the parsed mapping, so the editor can fill its form
        out.append(item)
    return {"ok": ok, "count": len(out), "rules": out}


def rule_samples(ctx) -> Dict[str, str]:
    """Ready-to-edit manifests of both rule types (levels, states). They use this project's first notify group, so they lint clean."""
    n = ctx.project().notify
    to = next(iter(n.groups), None) or next(iter(n.receivers), None) or "team"
    levels = (
        "# type: levels - a number compared with thresholds (CPU %, disk %, days left ...)\n"
        "- id: cpu-used                      # stable id; state follows it, not the title\n"
        "  title: \"CPU used on {{ labels.hostname }}\"\n"
        "  enable: true\n"
        "  query: 100 - avg by (hostname) (rate(node_cpu_seconds_total{mode=\"idle\"}[5m])) * 100   # one value per series; no `> 90` filter\n"
        "  when: \">=\"                       # \">=\" \">\" \"<=\" \"<\"  (use <= or < when LOW is bad: days left, free space)\n"
        "  levels:                            # threshold -> severity (info|warning|error|critical)\n"
        "    \"85\": warning\n"
        "    \"95\": critical\n"
        "  unit: \"%\"                        # printed after the value (add a leading space for words: \" days\")\n"
        "  hysteresis: 0                      # leave a band only below (threshold - h)\n"
        "  for: 5m                            # must stay bad this long before the first message\n"
        "  every: 30s\n"
        "  repeat: 0                          # reminder period, 0 = off\n"
        "  groups: \".*\"                     # regex over datasource group names\n"
        "  on_absent:\n"
        "    mode: nodata                     # nodata | resolve\n"
        "    expire: 1d\n"
        "  notify: @NOTIFY@\n"
        "  contacts: []\n"
        "  runbook: \"\"\n"
        "  message: \"CPU {{ labels.hostname }} {{ value }}{{ unit }}\"\n"
        "  resolved_message: \"\"\n"
        "  hide_labels: []                    # labels left out of the MESSAGE only, e.g. [job]; always safe to edit\n"
        "  show_labels: []                    # labels printed as their own line, e.g. [path] gives `Path: /etc/...`\n"
        "  rename_labels: {}\n").replace("@NOTIFY@", to)
    states = (
        "# type: states - a code or status mapped to a name and a severity (up/down, HTTP 4xx/5xx ...)\n"
        "- id: node-up\n"
        "  title: \"Node {{ labels.hostname }}\"\n"
        "  enable: true\n"
        "  query: up{job=\"node\"}\n"
        "  states:                            # value -> name (ranges like 4xx / 5xx are allowed)\n"
        "    1: up\n"
        "    0: down\n"
        "  bad:                               # which values alert, and how severe\n"
        "    0: critical\n"
        "  for: 2m\n"
        "  every: 30s\n"
        "  repeat: 0\n"
        "  groups: \".*\"\n"
        "  on_absent:\n"
        "    mode: nodata\n"
        "    expire: 1d\n"
        "  notify: @NOTIFY@\n"
        "  contacts: []\n"
        "  runbook: \"\"\n"
        "  message: \"{{ labels.hostname }} is {{ state }}\"\n"
        "  resolved_message: \"\"\n"
        "  hide_labels: []\n"
        "  rename_labels: {}\n").replace("@NOTIFY@", to)
    return {"levels": levels, "states": states}


def rule_set_enabled(ctx, id, enabled) -> Dict[str, Any]:
    if not _raw_rule_exists(ctx, id):          # read from the YAML so a broken project can still be repaired
        raise _err("not_found", "rule '%s' not found" % id)
    try:
        f = cfgmod.set_rule_enabled(ctx.dir, id, bool(enabled))
    except cfgmod.ConfigError as e:
        raise _cfg_error(e)
    _post_reload(ctx)
    return {"id": id, "enable": bool(enabled), "file": f}


_VAL_TOKEN = re.compile(r"^(-|down|[-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?)(?:\s*x\s*(\d+))?$", re.I)


def parse_values(text: str) -> List[Optional[float]]:
    """'60, 76x4, -x2, DOWN' -> [60.0, 76.0 x4, None x2, 'DOWN']. None = series absent, the string 'DOWN' = datasource dead."""
    out: List[Any] = []
    for tok in re.split(r"[,\s]+", str(text or "").strip()):
        if not tok:
            continue
        m = _VAL_TOKEN.match(tok)
        if not m:
            raise _err("invalid", "bad value token %r (use 60, 76x4, - for absent, DOWN for datasource down)" % tok)
        v, n = m.group(1), int(m.group(2) or 1)
        if n < 1 or n > 10000:
            raise _err("invalid", "repeat count in %r must be 1..10000" % tok)
        x: Any = None if v == "-" else ("DOWN" if v.lower() == "down" else float(v))
        if isinstance(x, float) and not math.isfinite(x):
            raise _err("invalid", "value %r is not a finite number" % tok)
        out.extend([x] * n)
    if not out:
        raise _err("invalid", "no values given")
    if len(out) > 20000:
        raise _err("invalid", "too many values (max 20000)")
    return out


def _parse_hold(spec, n) -> Dict[int, str]:
    """hold: 'inhibited' | 'parent_pending' (all loops) | '3-5:parent_pending,6-8:inhibited' (1-based loops)."""
    if not spec:
        return {}
    spec = str(spec).strip()
    if spec in ("inhibited", "parent_pending"):
        return {i: spec for i in range(n)}
    out = {}
    for part in spec.split(","):
        m = re.match(r"^\s*(\d+)(?:\s*-\s*(\d+))?\s*:\s*(inhibited|parent_pending)\s*$", part)
        if not m:
            raise _err("invalid", "bad hold spec %r (use inhibited, parent_pending or 3-5:parent_pending)" % part)
        lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
        for i in range(lo - 1, min(hi, n)):
            out[i] = m.group(3)
    return out


def _sm_settings(project) -> Settings:
    s = project.settings if project is not None else cfgmod.default_settings()
    fl = s.get("flapping") or {}
    return Settings(int(fl.get("window_seconds", 600)), int(fl.get("max_reopens", 3)), int(fl.get("mute_seconds", 1800)),
                    str(s.get("notify_band_change", "up_only")))


def rule_simulate(ctx, rule_dict_or_id, values, interval=30, hold=None, route=True) -> Dict[str, Any]:
    project = ctx.project_or_none()
    if isinstance(rule_dict_or_id, str):
        if project is None:
            ctx.project()
        r = _rule_or_404(ctx, rule_dict_or_id)
    else:
        _d, r = _rule_from_dict(project, rule_dict_or_id)
    vals = values if isinstance(values, list) else parse_values(values)
    try:
        interval = int(interval)
    except (TypeError, ValueError):
        raise _err("invalid", "interval must be a number of seconds")
    if interval < 1:
        raise _err("invalid", "interval must be >= 1")
    holds = _parse_hold(hold, len(vals))
    real = [(i, v) for i, v in enumerate(vals) if v != "DOWN"]
    nc = project.notify if project is not None else None
    rt = (lambda sev, x=None: nc.resolve(r.route_name(sev))) if (route and nc is not None) else None
    sim = sm_simulate(r, [v for _i, v in real], interval, _sm_settings(project), route=rt,
                      hold_for={k: holds[i] for k, (i, _v) in enumerate(real) if i in holds} or None) if real else []
    rows, k = [], 0
    for i, v in enumerate(vals):
        if v == "DOWN":
            rows.append({"loop": i + 1, "t": i * interval, "value": None, "band": "-", "state": "ds down (skipped)", "messages": [],
                         "down": True})
            continue
        row = sim[k]
        k += 1
        rows.append({"loop": i + 1, "t": i * interval, "value": v, "band": row.band, "state": row.state, "messages": list(row.messages),
                     "down": False})
    return {"rows": rows, "n_loops": len(rows), "n_messages": sum(len(x["messages"]) for x in rows),
            "rule": r.id, "interval": interval}


def rule_send_test(ctx, rule_id, target, band=None, preview=False, kind="alert", labels=None, value=None, grp=None, live=False,
                   rule_obj=None) -> Dict[str, Any]:
    """Render the real alert message of a rule (sample host, a value inside `band`) and send it to `target` now.

    An admin action: it is delivered even when send_msg is false (send_msg only gates alerts). The text starts with [TEST].
    preview=True renders only. band = a key of rule.bands (default: the most severe one).
    kind = "alert" or "resolved" (the Resolved message carries a sample Duration of 3h25m).
    labels/value/grp (all given by alert_send_test) replace the made-up host, value and group with a real series' data."""
    from .events import Event
    from .notify import Notifier
    project = ctx.project()
    r = rule_obj if rule_obj is not None else _rule_or_404(ctx, rule_id)      # rule_obj: an unsaved rule (the editor's Preview)
    if not isinstance(target, str):
        raise _err("invalid", "target must be a string")
    if not preview and not target:
        raise _err("invalid", "no target: pick a receiver or group")
    if not preview and not project.notify.has(target):
        raise _err("not_found", "'%s' is not a receiver or group" % target)
    bands = r.bands
    if not bands:
        raise _err("invalid", "rule '%s' has no alerting band to test" % r.id)
    keys = [b[0] for b in bands]
    source = "sample"
    if live and labels is None and value is None:          # a real series of the live query (labels dropped like the engine does)
        from .util import skey as mk_skey
        chosen, res, _t = _live_fetch(ctx, project, r, None, need_series=True)
        drop = set(cfgmod.IDENTITY_DROP)
        best, first = None, None
        for lab0, v0 in res.series:
            lab = {k: x for k, x in lab0.items() if k not in drop}
            b0 = classify(r, lab, v0)
            first = first or (lab, v0)
            if b0 is not None and (best is None or b0.rank > best[2].rank):
                best = (lab, v0, b0)
        if first is None:
            raise _err("invalid", "the query of rule '%s' returns no series right now, so there is no real message to render" % r.id)
        grp = chosen
        if best is not None:
            labels, value, source = best[0], best[1], "live"
        else:
            labels, source = first[0], "live-labels"          # healthy series: real labels, sample value of the chosen band
    real = value is not None
    if real and source == "sample" and rule_obj is not None and labels is not None:
        # the editor's preview of a real series: when it is healthy right now (no band), keep its labels but show the sample value of
        # the chosen band instead of failing (a healthy cert, a quiet disk ... still tells how the alert would look)
        if classify(r, labels, float(value)) is None:
            value, real, source = None, False, "live-labels"
    if real:                                               # a real series: its own value decides the band
        value = float(value)
        rb = classify(r, labels or {}, value)
        if rb is None:
            raise _err("invalid", "this series is OK right now (value %s is in no alerting band), so there is no alert message to render" % ("%g" % value))
        band = rb.key
    else:
        band = str(band) if band not in (None, "") else keys[-1]
    if band not in keys and not real:
        raise _err("invalid", "band '%s' is not one of: %s" % (band, ", ".join(keys)))
    if real:
        pass
    elif r.kind == "states":
        spec = next(x for x in r.states if x.key == band)
        value = spec.lo
    else:
        value = float(band)
        if r.when in (">", "<"):                           # strict operators: the threshold itself is NOT in the band
            eps = max(abs(value) * 1e-6, 1e-6)
            value = value + eps if r.when == ">" else value - eps
    if kind not in ("alert", "resolved"):
        raise _err("invalid", "kind must be alert or resolved")
    sb = classify(r, labels or {}, value)
    if sb is None or sb.key != band:
        raise _err("invalid", "cannot build a sample value for band '%s' of rule '%s' (got %s)" % (band, r.id, sb.key if sb else "no band"))
    n_bad = max(1, int(-(-((getattr(r, "for_s", 0) or 0)) // 30))) + 1
    seq = [value] * n_bad
    if kind == "resolved":
        if r.kind == "states":
            ok = next((x for x in r.states if not x.sev), None)
            if ok is not None:
                okv = ok.lo
            else:                                          # OK is implicit: any value outside every state range
                top = max(x.hi for x in r.states)
                bot = min(x.lo for x in r.states)
                okv = next((c for c in (top + 1, bot - 1, top + 1000.5, bot - 1000.5) if not any(x.matches(c) for x in r.states)), None)
                if okv is None:
                    raise _err("invalid", "rule '%s': no sample value outside its states to resolve into" % r.id)
        else:
            thr = [t for t, _s in r.levels]
            h = float(getattr(r, "hysteresis", 0) or 0)
            okv = (min(thr) - h - 1) if r.when in (">", ">=") else (max(thr) + h + 1)
        seq += [okv] * (n_bad + 1)
    sim = sm_simulate(r, seq, 30, _sm_settings(project))
    kinds = ("resolved",) if kind == "resolved" else ("alert", "band_up")
    ev = next((e for row in sim for e in row.events if e.kind in kinds and not e.quiet), None)
    if ev is None:
        raise _err("invalid", "rule '%s' does not %s with value %s" % (r.id, "alert" if kind == "alert" else "resolve", value))
    if kind == "alert" and ev.band != band:
        raise _err("invalid", "simulated band %s differs from the requested band %s" % (ev.band, band))
    if kind == "resolved":
        ev.vars["duration_s"] = 3 * 3600 + 25 * 60                   # a sample duration: the simulated loops last only minutes
    ev.grp = grp or next((g for g in project.datasources if re.fullmatch(r.groups or ".*", g)), "TEST")
    ev.labels = dict(labels) if labels is not None else {"hostname": "test-host-01"}
    n = Notifier(project.notify, project.settings, ctx.clock)
    text = n.render(ev, r)
    out = {"rule": r.id, "kind": kind, "band": band, "severity": ev.severity, "value": value, "text": text, "default_target": r.route_name(ev.severity),
           "bands": keys, "sent": False, "results": [], "source": source if labels is None or source != "sample" else ("live" if real else "live-labels")}
    if not preview:
        out["results"] = [{"receiver": a, "ok": bool(b), "detail": scrub(c)} for a, b, c in n.send_test(target, text)]
        out["sent"] = any(x["ok"] for x in out["results"])
    return out


def rule_detect_labels(ctx, query, groups=".*") -> Dict[str, Any]:
    """Run `query` once on a live leader (nothing stored) and list the label names of the returned series, so the editor can offer
    them for hide_labels / show_labels: [{name, sample, count}], plus one real series (labels + value) for the message preview."""
    if not isinstance(query, str) or not query.strip():
        raise _err("invalid", "query is empty")
    if not isinstance(groups, str):
        raise _err("invalid", "groups must be a regex string")
    try:
        re.compile(groups or ".*")
    except re.error as e:
        raise _err("invalid", "groups is not a valid regex: %s" % e)
    from types import SimpleNamespace
    project = ctx.project()
    chosen, res, took = _live_fetch(ctx, project, SimpleNamespace(id="(editor)", query=query.strip(), groups=groups or ".*"), None, need_series=True)
    names: Dict[str, Dict[str, Any]] = {}
    for lab, _v in res.series[:2000]:                              # the first 2000 series are plenty to learn the label names
        for k, x in lab.items():
            if k == "__name__":
                continue
            e = names.setdefault(k, {"name": k, "sample": str(x)[:80], "count": 0})
            e["count"] += 1
    first = res.series[0] if res.series else None
    example = ""
    if first is None:           # nothing right now (typical for alert-only metrics): borrow real labels from the past, for display only
        chosen, first, example = _example_series(ctx, project, query.strip(), groups or ".*", chosen)
        for k, x in (first[0].items() if first else ()):
            if k != "__name__":
                names.setdefault(k, {"name": k, "sample": str(x)[:80], "count": 1})
    return {"group": chosen, "series_count": len(res.series), "took_ms": round(took), "example": example,
            "labels": sorted(names.values(), key=lambda e: e["name"]),
            "sample": {"labels": {k: str(x) for k, x in first[0].items() if k != "__name__"},
                       "value": None if example else first[1]} if first else None}


TEST_QUERY_TIMEOUT_S = 30          # the editor's Test query waits this long, so a slow query shows its real time instead of failing at the engine's limit


def rule_test_query(ctx, rule_dict, limit=10) -> Dict[str, Any]:
    """Run the query of an unsaved rule once and show a few real series (alerting ones first), each with the level the rule would give it,
    plus the labels the rule refers to that no series has. A rule that does not validate yet still shows its series (no levels).
    Read only. An empty answer shows example series from the past (`example` = history | metric)."""
    if not isinstance(rule_dict, dict):
        raise _err("invalid", "rule must be a mapping")
    query, groups = rule_dict.get("query"), rule_dict.get("groups") or ".*"
    if not isinstance(query, str) or not query.strip():
        raise _err("invalid", "query is empty")
    if not isinstance(groups, str):
        raise _err("invalid", "groups must be a regex string")
    try:
        re.compile(groups)
    except re.error as e:
        raise _err("invalid", "groups is not a valid regex: %s" % e)
    from types import SimpleNamespace
    project = ctx.project()
    try:
        _d, rule = _rule_from_dict(project, rule_dict)
    except ServiceError:
        rule = None
    drop0 = set(cfgmod.IDENTITY_DROP)
    try:
        engine_limit = float((project.settings.get("datasource_policy") or {}).get("timeout_seconds", 5))
    except (TypeError, ValueError):
        engine_limit = 5.0

    def alerting(got):          # a group whose answer holds at least one series in an alerting level wins over one that only has healthy series
        return rule is not None and any(classify(rule, {k: x for k, x in lab.items() if k not in drop0}, v) is not None for lab, v in got.series)
    chosen, res, took = _live_fetch(ctx, project, SimpleNamespace(id="(editor)", query=query.strip(), groups=groups), None, need_series=True,
                                    prefer=alerting if rule is not None else None, timeout=TEST_QUERY_TIMEOUT_S, budget_s=45)
    series, example = res.series, ""
    if not series:
        chosen, first, example = _example_series(ctx, project, query.strip(), groups, chosen)
        series = [first] if first else []
    drop = set(cfgmod.IDENTITY_DROP)
    rows, counts, names = [], {}, set()
    for lab0, value in series:
        lab = {k: str(x) for k, x in lab0.items() if k not in drop}
        names.update(lab)
        b = classify(rule, lab, value) if rule is not None and not example else None
        sev = b.sev if b is not None else ("" if rule is None or example else "ok")
        if sev:
            counts[sev] = counts.get(sev, 0) + 1
        rows.append((-(b.rank + 1) if b is not None else 0, {"labels": lab, "value": None if example else value, "severity": sev}))
    rows.sort(key=lambda x: x[0])
    used = re.findall(r"\{\{\s*labels\.(\w+)", "%s %s" % (rule_dict.get("title") or "", rule_dict.get("message") or ""))
    for key in ("show_labels", "match_on"):          # hiding a label that does not exist is harmless: not reported
        val = rule_dict.get(key)
        used += [str(x) for x in val] if isinstance(val, list) else []
    missing = sorted({u for u in used if u != "datasource_group" and u not in names}) if series else []
    return {"group": chosen, "took_ms": round(took), "series_count": len(res.series), "example": example, "counts": counts,
            "rows": [r for _k, r in rows[:max(1, int(limit))]], "missing_labels": missing, "rule_ok": rule is not None,
            "limit_s": engine_limit, "slow": took > engine_limit * 1000.0}


_PROMQL_WORDS = frozenset(("by", "without", "on", "ignoring", "group_left", "group_right", "and", "or", "unless", "offset", "bool",
                           "inf", "nan", "start", "end", "atan2", "sum", "avg", "min", "max", "count", "group", "stddev", "stdvar", "topk",
                           "bottomk", "quantile", "count_values", "limitk", "limit_ratio"))


def promql_add_matcher(query, label, op, value) -> Dict[str, Any]:
    """Add `label op "value"` to EVERY metric selector of a PromQL expression (`m` -> `m{label!="v"}`, `m{a="1"}` -> `m{a="1", label!="v"}`).

    op: != (exclude), = (only), !~ (exclude regex), =~ (only regex). Strings, comments, durations, label lists of by/without/on/ignoring/
    group_left/group_right and function names are left alone. -> {query, selectors}; the count lets the caller tell that nothing matched."""
    if op not in ("=", "!=", "=~", "!~"):
        raise _err("invalid", "op must be one of = != =~ !~")
    if not isinstance(label, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", label):
        raise _err("invalid", "label is not a valid label name")
    if not isinstance(value, str) or len(value) > 500:
        raise _err("invalid", "value must be a string")
    if not isinstance(query, str) or not query.strip() or len(query) > 20000:
        raise _err("invalid", "query is empty or too long")
    if op in ("=~", "!~"):
        try:
            re.compile(value)
        except re.error as e:
            raise _err("invalid", "value is not a valid regex: %s" % e)
    matcher = '%s%s"%s"' % (label, op, value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r"))
    q, n, i, out, count = query, len(query), 0, [], 0
    labels_list = []            # stack of paren states: True while inside a by()/without()/on()... label list
    prev_word = ""
    while i < n:
        c = q[i]
        if c in "\"'`":                                          # a string
            j = i + 1
            while j < n and q[j] != c:
                j += 2 if (q[j] == "\\" and c != "`") else 1
            out.append(q[i:j + 1]); i = j + 1; prev_word = ""; continue
        if c == "#":                                             # a comment to the end of the line
            j = q.find("\n", i); j = n if j < 0 else j
            out.append(q[i:j]); i = j; continue
        if c == "[":                                             # range / subquery: durations only
            j = q.find("]", i); j = n if j < 0 else j + 1
            out.append(q[i:j]); i = j; prev_word = ""; continue
        if c == "(":
            labels_list.append(prev_word in ("by", "without", "on", "ignoring", "group_left", "group_right"))
            out.append(c); i += 1; prev_word = ""; continue
        if c == ")":
            if labels_list:
                labels_list.pop()
            out.append(c); i += 1; prev_word = ""; continue
        if c == "{":                                             # a selector without a metric name: {job="x"}
            j, depth = i + 1, 0
            while j < n and not (q[j] == "}" and depth == 0):
                if q[j] in "\"'`":
                    k = j + 1
                    while k < n and q[k] != q[j]:
                        k += 2 if (q[k] == "\\" and q[j] != "`") else 1
                    j = k
                j += 1
            body = q[i + 1:j]
            body = body.rstrip().rstrip(",").rstrip()                    # x{a="1",} is valid PromQL: no double comma
            out.append("{" + (body + ", " if body else "") + matcher + "}"); count += 1
            i = j + 1; prev_word = ""; continue
        if c.isdigit() or (c == "." and i + 1 < n and q[i + 1].isdigit()):     # a number or a duration such as 5m
            j = i + 1
            while j < n and (q[j].isalnum() or q[j] in "._"):
                j += 1
            out.append(q[i:j]); i = j; prev_word = ""; continue
        m = re.match(r"[A-Za-z_:][A-Za-z0-9_:]*", q[i:])
        if m:
            word = m.group(0); j = i + len(word)
            rest = q[j:].lstrip()
            in_list = bool(labels_list and labels_list[-1])
            lw = word.lower()                                    # PromQL keywords are case-insensitive (BY, AND, OFFSET, Inf, NaN)
            if lw in _PROMQL_WORDS or in_list or rest.startswith("("):
                out.append(word); i = j; prev_word = lw; continue
            if rest.startswith("{"):                             # m{...}: the block is handled by the "{" branch with the name before it
                out.append(word); i = j; prev_word = lw; continue
            out.append(word + "{" + matcher + "}"); count += 1; i = j; prev_word = lw; continue
        out.append(c); i += 1
        if not c.isspace():
            prev_word = ""
    return {"query": "".join(out), "selectors": count}


def _metric_names(query: str) -> List[str]:
    """Best guess of the metric names inside a PromQL expression (only used to find an example series)."""
    q = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', '""', query)
    found = re.findall(r"([a-zA-Z_:][a-zA-Z0-9_:]*)\s*\{", q)
    q = re.sub(r"\{[^}]*\}|\[[^\]]*\]|\b(?:by|without|on|ignoring|group_left|group_right)\s*\([^)]*\)", " ", q)
    found += [n for n in re.findall(r"\b([a-zA-Z_:][a-zA-Z0-9_:]*)\b(?!\s*[({])", q) if "_" in n or ":" in n]
    return [n for i, n in enumerate(found) if n not in found[:i] and n not in ("by", "without")]


def _example_series(ctx, project, query, groups, chosen):
    """-> (group, (labels, value) or None, "history" | "metric" | ""): what the query returned in the last 7 days, else any series of its metric."""
    from types import SimpleNamespace
    tries = [("history", "last_over_time((%s)[7d:10m])" % query)]
    tries += [("metric", "last_over_time(%s[7d])" % n) for n in _metric_names(query)[:2]]
    for how, q in tries:
        try:
            grp, res, _t = _live_fetch(ctx, project, SimpleNamespace(id="(editor)", query=q, groups=groups), None, need_series=True)
        except ServiceError:
            continue
        if res.series:
            return grp, res.series[0], how
    return chosen, None, ""


def _made_up_labels(rule) -> Dict[str, str]:
    """No real series at all: a fake host, the query's equality matchers, and example-<name> for every label the message refers to."""
    out = {"hostname": "test-host-01"}
    out.update({k: v for k, v in re.findall(r'([a-zA-Z_]\w*)\s*=\s*"([^"\\]*)"', rule.query) if v and k != "__name__"})
    wanted = re.findall(r"\{\{\s*labels\.(\w+)", "%s %s" % (rule.title or "", getattr(rule, "message", "") or ""))
    for k in wanted + list(rule.show_labels or []):
        out.setdefault(k, "example-%s" % k)
    return out


def rule_preview(ctx, rule_dict, labels=None, value=None, grp=None, kind="alert") -> Dict[str, Any]:
    """The message an alert of this (unsaved) rule would carry: -> {ok, text} or {ok: false, errors}. Nothing is sent or stored.

    labels/value/grp = a real series (from rule_detect_labels); without them made-up example labels are used.
    messages = the alert of every level of the rule, then the Resolved of every level (the editor shows one level's pair at a time)."""
    project = ctx.project()
    try:
        _d, rule = _rule_from_dict(project, rule_dict)
    except ServiceError as e:
        return {"ok": False, "errors": list(e.details or [e.message]), "text": ""}
    if labels is not None and not isinstance(labels, dict):
        raise _err("invalid", "labels must be a mapping")
    if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
        raise _err("invalid", "value must be a number")
    made_up = not labels
    labs = _made_up_labels(rule) if made_up else {str(k): str(x) for k, x in labels.items()}
    try:
        out = rule_send_test(ctx, rule.id, "", preview=True, kind=kind, labels=labs, value=value, grp=grp, rule_obj=rule)
    except ServiceError as e:
        return {"ok": False, "errors": [e.message], "text": ""}
    now_band = classify(rule, labs, float(value)) if value is not None else None
    keys = [b[0] for b in rule.bands][-12:]
    messages = []
    for knd, band in [("alert", k) for k in keys] + [("resolved", k) for k in keys if rule.send_resolved]:
        real = float(value) if knd == "alert" and now_band is not None and now_band.key == band else None
        try:
            one = rule_send_test(ctx, rule.id, "", band=band, preview=True, kind=knd, labels=labs, value=real, grp=grp, rule_obj=rule)
        except ServiceError as e:
            messages.append({"kind": knd, "band": band, "severity": "", "value": None, "text": e.message})
            continue
        messages.append({"kind": knd, "band": band, "severity": one["severity"], "value": one["value"], "text": one["text"]})
    return {"ok": True, "text": out["text"], "severity": out["severity"], "value": out["value"], "band": out["band"],
            "source": "sample" if made_up else out["source"], "messages": messages}


def alert_send_test(ctx, alert_id_, target, preview=False, kind="alert") -> Dict[str, Any]:
    """Render the message of a REAL tracked series (its labels, value and group) and send it to `target` as [TEST].

    Read only: the series table and the outbox are never touched, so no state or history changes. An admin action,
    delivered even when send_msg is false. A series that is OK / has no band cannot be rendered (an error says so)."""
    rule_id, grp, skey = split_alert_id(alert_id_)
    row = ctx.db_ro().q1("SELECT labels, value, state FROM series WHERE rule_id=? AND grp=? AND skey=?", (rule_id, grp, skey))
    if not row:
        raise _err("not_found", "alert %s not found" % alert_id_)
    labels = _jl(row["labels"], {})
    value = row["value"]
    if value is None:
        raise _err("invalid", "this series has no value yet, so there is no alert message to render")
    # Prefer the series as Prometheus returns it NOW (the same labels a live alert carries): the stored row can predate a rule or
    # label change and then lacks labels such as hostname/instance. The stored labels must all be present in the live series.
    source = "stored"
    try:
        project = ctx.project()
        r = _rule_or_404(ctx, rule_id)
        chosen, res, _t = _live_fetch(ctx, project, r, grp if grp in project.datasources else None)
        drop = set(cfgmod.IDENTITY_DROP)
        cands = []
        for lab0, v0 in res.series:
            lab = {k: x for k, x in lab0.items() if k not in drop}
            if all(lab.get(k) == x for k, x in labels.items()):
                cands.append((lab, v0, classify(r, lab, v0)))
        if cands:
            cands.sort(key=lambda c: (len(c[0]) != len(labels), -(c[2].rank if c[2] is not None else -1)))     # exact identity first, then the worst
            lab, v0, b0 = cands[0]
            labels, grp, source = lab, chosen, "live"
            if b0 is not None:
                value = v0                                     # still alerting: its current value; otherwise keep the stored one
    except ServiceError:
        pass                                                   # Prometheus unreachable / rule gone: fall back to the stored series
    out = rule_send_test(ctx, rule_id, target, preview=preview, kind=kind, labels=labels, value=value, grp=grp)
    out["source"] = source
    out["stale"] = source == "stored" and row["state"] in ("nodata", "closed")
    return out


def _throwaway_manager(ctx, groups: Dict[str, Any], project):
    dp = project.settings.get("datasource_policy") or {}
    pol = Policy.from_settings(dp)
    can = {g: project.canary.get(g, []) for g in groups}
    return DatasourceManager(groups, can, pol, MemoryStore(), ctx.clock, session_factory=ctx.session_factory,
                             group_policy=(dp.get("groups") or None))                 # the same per-group overrides the engine uses


# ======================================================================================
# read-only query API (outside clients, Bearer token) - see alm/queryapi.py
# ======================================================================================

def _qapi(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except queryapi.QueryApiError as e:
        raise ServiceError(e.code, e.message)


def query_api_enabled(ctx) -> bool:
    project = ctx.project_or_none()
    return bool(project is not None and (project.settings.get("query_api") or {}).get("enable") is True)


def query_tokens(ctx) -> Dict[str, Any]:
    return {"enabled": query_api_enabled(ctx), "debug_enabled": query_debug_enabled(ctx), "max_hours": queryapi.MAX_HOURS, "tokens": _qapi(queryapi.tokens_list, ctx.try_db_ro(), ctx.now())}


def query_debug_enabled(ctx) -> bool:
    project = ctx.project_or_none()
    return bool(project is not None and (project.settings.get("query_api") or {}).get("debug_enable") is True)


def query_token_create(ctx, name, hours, created_by="", scope="query") -> Dict[str, Any]:
    return _qapi(queryapi.token_create, ctx.db_rw(), name, hours, created_by, ctx.now(), scope)


def debug_db_tables(ctx) -> List[Dict[str, Any]]:
    """Readable tables of the state database with columns and row counts (credential tables are listed as not readable)."""
    ctx.db_ro()                                       # a project without a database yet answers "unavailable", not a crash
    try:
        return dbread.tables(ctx.db_file)
    except dbread.DbReadError as e:
        raise ServiceError(e.code, e.message)
    except sqlite3.Error as e:
        raise _err("unavailable", "state database error: %s" % e)


def debug_db_select(ctx, sql, limit=500) -> Dict[str, Any]:
    """One read-only SELECT on the state database, bounded in rows, time and cell size (alm/dbread.py)."""
    ctx.db_ro()
    try:
        return dbread.select(ctx.db_file, sql, limit)
    except dbread.DbReadError as e:
        raise ServiceError(e.code, e.message)
    except sqlite3.Error as e:
        raise _err("unavailable", "state database error: %s" % e)


def debug_db_rows(ctx, table, limit=100, before_id=None, where=None) -> Dict[str, Any]:
    """Newest rows of one table (by rowid), optionally narrowed by a column filter `where` = {column: value}."""
    known = {t["table"]: t for t in debug_db_tables(ctx)}
    t = known.get(table) if isinstance(table, str) else None
    if t is None:
        raise _err("not_found", "table not found: %s" % (table if isinstance(table, str) else ""))
    if not t["readable"]:
        raise _err("forbidden", "table %s holds credentials and cannot be read" % table)
    sql, args = 'SELECT rowid AS _rowid, * FROM "%s"' % table, []
    conds = []
    if before_id not in (None, ""):
        try:
            conds.append("rowid < %d" % int(before_id))
        except (TypeError, ValueError):
            raise _err("invalid", "before_id must be an integer")
    if where is not None and not isinstance(where, dict):
        raise _err("invalid", "where must be a mapping {column: value}")
    for col, val in sorted((where or {}).items(), key=lambda kv: str(kv[0])):
        if col not in t["columns"]:
            raise _err("invalid", "unknown column %s (columns: %s)" % (col, ", ".join(t["columns"])))
        conds.append('"%s" = %s' % (col, "'" + str(val).replace("'", "''") + "'"))        # the authorizer + query_only keep this read-only
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    sql += " ORDER BY rowid DESC"
    return debug_db_select(ctx, sql, limit)


def query_token_revoke(ctx, token_id) -> Dict[str, Any]:
    return _qapi(queryapi.token_revoke, ctx.db_rw(), token_id)


def query_token_check(ctx, token, need="query") -> Dict[str, Any]:
    """Authenticate a client request -> {id, name}. The token is checked before the switch, so strangers learn nothing."""
    project = ctx.project_or_none()
    rate = ((project.settings.get("query_api") or {}).get("rate_per_min") if project is not None else None)
    row = _qapi(queryapi.token_check, ctx.try_db_ro(), token, ctx.now(), rate, need)
    if not query_api_enabled(ctx):
        raise _err("forbidden", "the query API is switched off (Settings > Query API)")
    if need == "debug" and not query_debug_enabled(ctx):
        raise _err("forbidden", "the debug API is switched off (Settings > Query API > Allow debug tokens)")
    try:
        queryapi.token_touch(ctx.db_rw(), row["id"], ctx.now())
    except (sqlite3.Error, ServiceError):
        pass                                          # "last used" is a convenience only
    return {"id": row["id"], "name": row.get("name", ""), "scope": row.get("scope") or "query"}


def query_api_groups(ctx) -> Dict[str, Any]:
    return {"project": ctx.name, "groups": sorted(ctx.project().datasources)}


def query_api_run(ctx, kind, args) -> Dict[str, Any]:
    """One bounded GET on a group's leader: kind = query | query_range | series. -> {group, took_ms, status, series_count, data}.

    Without `group` the groups are tried in order until one returns something. Prometheus errors (bad PromQL) come back as `error`."""
    project = ctx.project()
    req = _qapi(queryapi.build_request, kind, args, ctx.now())
    limit = int(_qapi(queryapi._num, args.get("limit"), "limit", 100, 1, queryapi.MAX_SERIES))
    timeout = _qapi(queryapi._num, args.get("timeout"), "timeout", 10, 1, queryapi.MAX_TIMEOUT_S)
    group = args.get("group") or ""
    if group and group not in project.datasources:
        raise _err("not_found", "datasource group '%s' not found" % group)
    cands = [group] if group else list(project.datasources)
    mgr = _throwaway_manager(ctx, {g: project.datasources[g] for g in cands}, project)
    best = None
    try:
        mgr.probe_all(ctx.now(), force=True)
        deadline = time.time() + max(2 * timeout, 45)          # one request may not hold a console thread for groups x timeout
        for g in cands:
            if best is not None and time.time() > deadline:
                break
            leader = mgr.leader(g)
            if not leader:
                continue
            out = _query_upstream(mgr._sess[(g, leader)], leader, req, timeout, limit)
            out["group"] = g
            if best is None or out.get("series_count") or (best.get("error") and not out.get("error")):
                best = out
            if best.get("series_count"):
                break
    finally:
        mgr.close()
    if best is None:
        raise _err("unavailable", "no usable Prometheus endpoint in group(s) %s" % ", ".join(cands))
    return dict(best, kind=kind, params=req["params"])


def _query_upstream(sess, addr, req, timeout, limit) -> Dict[str, Any]:
    base = addr.rstrip("/") if "://" in addr else "http://" + addr
    out: Dict[str, Any] = {"endpoint": scrub(addr), "took_ms": 0, "status": None, "series_count": 0, "truncated": False, "data": None, "error": None}
    t0 = time.time()
    try:
        r = sess.get(base + req["path"], params=req["params"], timeout=timeout, stream=True)
        out["status"] = r.status_code
        buf = bytearray()
        for chunk in r.iter_content(65536):
            buf += chunk
            if len(buf) > queryapi.MAX_BYTES:
                r.close()
                out["error"] = "answer larger than %d MB: narrow the query" % (queryapi.MAX_BYTES // 1048576)
                break
            if time.time() - t0 > timeout:
                r.close()
                out["error"] = "timed out after %g s" % timeout
                break
    except Exception as e:
        out["error"] = scrub("%s: %s" % (type(e).__name__, str(e)[:200]))
    out["took_ms"] = round((time.time() - t0) * 1000)
    if out["error"]:
        return out
    out["bytes"] = len(buf)
    try:
        obj = json.loads(bytes(buf).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        out["error"] = "HTTP %s: not a JSON answer" % out["status"]
        return out
    if not isinstance(obj, dict) or obj.get("status") != "success":
        out["error"] = scrub(str(obj.get("error") if isinstance(obj, dict) else "")[:500] or "HTTP %s" % out["status"])
        return out
    data = obj.get("data")
    if obj.get("warnings"):
        out["warnings"] = [scrub(str(w)[:300]) for w in obj["warnings"][:10]]
    items = data.get("result") if isinstance(data, dict) and data.get("resultType") in ("vector", "matrix") else (data if isinstance(data, list) else None)
    if items is None:                                   # scalar / string
        out["series_count"], out["data"] = (1 if data else 0), data
        return out
    out["series_count"], out["truncated"] = len(items), len(items) > limit
    out["data"] = dict(data, result=items[:limit]) if isinstance(data, dict) else items[:limit]
    return out


def _live_fetch(ctx, project, r, group=None, need_series=False, prefer=None, timeout=None, budget_s=None):
    """One live query of rule `r` on the first usable group's leader -> (group, result, took_ms). Raises ServiceError.

    need_series=True (preview / detect / send-test): a group whose answer is empty or failed does not end the search; the first
    group that really has the metric wins, else the first successful (empty) answer."""
    id = r.id
    cands = [g for g in project.datasources if re.fullmatch(r.groups or ".*", g)]
    if group:
        if group not in project.datasources:
            raise _err("not_found", "datasource group '%s' not found" % group)
        if group not in cands:
            raise _err("invalid", "rule '%s' does not apply to group '%s' (groups: %s)" % (id, group, r.groups))
        cands = [group]
    if not cands:
        raise _err("invalid", "rule '%s' matches no datasource group (groups: %s)" % (id, r.groups))
    mgr = _throwaway_manager(ctx, {g: project.datasources[g] for g in cands}, project)
    try:
        chosen, res, took, best = None, None, 0.0, -1
        mgr.probe_all(ctx.now(), force=True)
        started = time.time()
        for g in cands:
            if not mgr.leader(g):
                continue
            if budget_s and best >= 0 and time.time() - started > budget_s:
                break                       # a slow query must not be repeated on every group of a long list
            t0 = time.time()
            got = mgr.fetch_all([(g, r.query)], timeout=timeout, max_series=int(project.settings["datasource_policy"].get("max_series", 200000)))[(g, r.query)]
            has = got.ok is True and bool(got.series)
            # 3 = has series that satisfy `prefer` (e.g. match a level), 2 = has series, 1 = empty answer, 0 = failed; the first best one wins
            score = (3 if (prefer is None or prefer(got)) else 2) if has else (1 if got.ok is True else 0)
            if score > best:
                chosen, res, took, best = g, got, (time.time() - t0) * 1000.0, score
            if not need_series or score == 3:
                break
        if not chosen:
            raise _err("unavailable", "no usable Prometheus endpoint in group(s) %s" % ", ".join(cands))
    finally:
        mgr.close()
    if res.ok is not True:
        raise _err("unavailable" if res.ok is False else "invalid", "query failed on %s: %s" % (res.endpoint, scrub(res.err or "no answer")))
    return chosen, res, took


def rule_test(ctx, id, group=None, limit=50) -> Dict[str, Any]:
    """One live query on the group's leader. No state change, nothing sent, nothing stored."""
    project = ctx.project()
    r = _rule_or_404(ctx, id)
    chosen, res, took = _live_fetch(ctx, project, r, group)
    drop = set(cfgmod.IDENTITY_DROP)
    db = ctx.try_db_ro()
    ent = {}
    if db is not None:
        for x in db.q("SELECT skey, state, since, notified_at, announced, quiet FROM series WHERE rule_id=? AND grp=?", (r.id, chosen)):
            ent[x["skey"]] = dict(x)
    from .util import skey as mk_skey
    n_loops = max(1, -(-r.for_s // max(r.every_s, 1))) if r.for_s else 1
    rows, counts, collapsed = [], {}, {}
    is_ge = r.when in (">", ">=") if r.kind == "levels" else True
    for labels, value in res.series:
        lab = {k: v for k, v in labels.items() if k not in drop}
        sk = mk_skey(r.id, chosen, lab)
        old = collapsed.get(sk)
        if old is not None:
            if math.isnan(value):                        # same rule as the engine: a NaN replica never replaces a sample (Inf compares normally)
                continue
            if not math.isnan(old[1]) and ((is_ge and value <= old[1]) or (not is_ge and value >= old[1])):
                continue
        collapsed[sk] = (lab, value)
    for sk, (lab, value) in collapsed.items():
        b = classify(r, lab, value)
        key = b.key if b is not None else "ok"
        counts[key] = counts.get(key, 0) + 1
        e = ent.get(sk)
        if b is None:
            todo = "nothing" if e is None else ("resolve after %d loops" % n_loops if e["state"] == "firing" else "forget (recovered)")
            now_state = e["state"] if e else "ok"
        else:
            now_state = e["state"] if e else "new"
            if e is None:
                todo = "alert after %d loops (%s)" % (n_loops, fmt_duration(r.for_s)) if n_loops > 1 else "alert now"
            elif e["state"] == "firing":
                todo = "nothing (already notified)" if e["announced"] else "nothing (quiet, only an escalation announces)"
            else:
                todo = "continue " + e["state"]
        rows.append({"labels": lab, "value": value, "band": b.key if b is not None else "", "severity": b.sev if b is not None else "",
                     "now_state": now_state, "would_do": todo, "ok": b is None})
    def _row_key(x):                                     # NaN / None values sort last (deterministic), then worst value first
        try:
            v = float(x["value"])
        except (TypeError, ValueError):
            v = float("nan")
        return (x["ok"], math.isnan(v), 0.0 if math.isnan(v) else (-v if is_ge else v))
    rows.sort(key=_row_key)
    shown = rows[:max(1, int(limit))]
    return {"group": chosen, "endpoint": res.endpoint, "took_ms": round(took, 1), "series_count": len(collapsed),
            "raw_series": len(res.series), "truncated": bool(res.truncated), "counts_by_band": counts, "rows": shown,
            "hidden": len(rows) - len(shown), "labels_dropped": sorted(drop - {"__name__"})}


# ======================================================================================
# datasource endpoints
# ======================================================================================

def _ds_snapshot(ctx) -> Dict[str, Any]:
    st = ctx.engine_status() or {}
    return st.get("ds") or {}


def endpoints(ctx) -> Dict[str, Any]:
    project = ctx.project()
    now = ctx.now()
    db = ctx.try_db_ro()
    states = db.load_endpoint_states() if db is not None else {}
    snap = _ds_snapshot(ctx) if ctx.engine_alive() else {}
    groups = []
    for g, specs in project.datasources.items():
        sg = snap.get(g) or {}
        leader = sg.get("leader")
        leader_since = sg.get("leader_since")
        if not sg:                                   # engine not running (or just started): last persisted leader
            best = [(v.get("leader_since") or 0, sp.addr) for sp in specs for v in [states.get((g, sp.addr)) or {}] if (v.get("leader_since") or 0) > 0]
            if best:
                leader_since, leader = max(best)
        snap_eps = {e.get("name"): e for e in (sg.get("endpoints") or [])}
        eps = []
        for sp in specs:
            s = dict(states.get((g, sp.addr)) or {})
            live = snap_eps.get(sp.addr) or {}
            maint_until = sp.maintenance_until if sp.maintenance_until else s.get("disabled_until")
            in_maint = bool(maint_until and maint_until > now)
            state = live.get("state") or s.get("state") or "unknown"
            if in_maint:
                role = "maint"
            elif sp.addr == leader:
                role = "active"
            elif state == "down":
                role = "cooldown"
            else:
                role = "standby"
            eps.append({"addr": sp.addr, "role": role, "state": state, "latency_ms": live.get("latency_ms", s.get("latency_ms")),
                        "ewma_ms": live.get("ewma_ms", s.get("ewma_ms")), "priority": sp.priority, "note": sp.note,
                        "maintenance_until": maint_until if in_maint else None, "canary_ok": live.get("canary_ok", s.get("canary_ok")),
                        "canary_total": live.get("canary_total", s.get("canary_total")), "fails": live.get("fails", s.get("fails")),
                        "last_ok": live.get("last_ok", s.get("last_ok")), "ok_streak": live.get("ok_streak", s.get("ok_streak")),
                        "last_err": live.get("last_err") or "", "nodata_n": live.get("nodata_n") or 0})
        groups.append({"name": g, "leader": leader, "leader_since": leader_since, "canary": list(project.canary.get(g, [])),
                       "endpoints": eps})
    return {"groups": groups, "engine_alive": bool(snap) or ctx.engine_alive()}


def endpoint_history(ctx, since=None, group=None, limit=500) -> List[Dict[str, Any]]:
    db = ctx.try_db_ro()
    if db is None:
        return []
    ts = None
    if since not in (None, ""):
        if re.match(r"^\d+(\.\d+)?\s*[smhdw]$", str(since).strip(), re.I):
            ts = ctx.now() - parse_duration(since)
        else:
            ts = parse_when(since, ctx.now(), "since")
    return db.endpoint_events(since=ts, grp=group, limit=max(1, min(int(limit), 5000)))


def _pctl(vals, p):
    vals = sorted(vals)
    if not vals:
        return None
    k = (len(vals) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(vals) - 1)
    return vals[lo] + (vals[hi] - vals[lo]) * (k - lo)


def endpoint_stats(ctx, days=30) -> List[Dict[str, Any]]:
    db = ctx.try_db_ro()
    if db is None:
        return []
    days = max(1, int(days))
    since = time.strftime("%Y-%m-%d", time.gmtime(ctx.now() - days * 86400))      # UTC: the stored `day` is UTC
    rows = db.endpoint_stats(since_day=since)
    agg: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for r in rows:
        a = agg.setdefault((r["grp"], r["ep"]), {"probes": 0, "ok": 0, "leader_secs": 0.0, "nodata": 0, "switches": 0, "lat": []})
        a["probes"] += r["probes"] or 0
        a["ok"] += r["ok"] or 0
        a["leader_secs"] += r["leader_secs"] or 0
        a["nodata"] += r["nodata"] or 0
        a["switches"] += r["switches"] or 0
        if r["lat_n"]:
            a["lat"].append(r["lat_sum"] / r["lat_n"])
    tot_leader: Dict[str, float] = {}
    for (g, _e), a in agg.items():
        tot_leader[g] = tot_leader.get(g, 0.0) + a["leader_secs"]
    out = []
    for (g, e), a in sorted(agg.items()):
        avail = (100.0 * a["ok"] / a["probes"]) if a["probes"] else None
        lead = (100.0 * a["leader_secs"] / tot_leader[g]) if tot_leader.get(g) else 0.0
        if avail is not None and avail < 97.0:
            verdict = "flapping"
        elif a["nodata"] >= 3 or a["switches"] >= 5:
            verdict = "data moves"
        elif a["probes"] == 0:
            verdict = "no data"
        else:
            verdict = "stable"
        out.append({"group": g, "endpoint": e, "leader_pct": round(lead, 1), "avail_pct": None if avail is None else round(avail, 2),
                    "switches": a["switches"], "nodata": a["nodata"], "probes": a["probes"],
                    "lat_p50": _pctl(a["lat"], 0.5), "lat_p95": _pctl(a["lat"], 0.95), "verdict": verdict})
    return out


def endpoint_probe(ctx, group=None) -> Dict[str, Any]:
    """Live one-shot probe of every endpoint (/-/ready, query=1, canaries). Nothing is stored."""
    project = ctx.project()
    if group and group not in project.datasources:
        raise _err("not_found", "datasource group '%s' not found" % group)
    sel = {g: project.datasources[g] for g in project.datasources if not group or g == group}
    if not sel:
        return {"groups": []}
    mgr = _throwaway_manager(ctx, sel, project)
    try:
        mgr.probe_all(ctx.now(), force=True)
        snap = mgr.snapshot()
    finally:
        mgr.close()
    out = []
    for g, specs in sel.items():
        s = snap.get(g) or {}
        by = {e["name"]: e for e in s.get("endpoints", [])}
        eps = []
        for sp in specs:
            e = by.get(sp.addr, {})
            eps.append({"addr": sp.addr, "ok": e.get("state") == "up", "state": e.get("state", "unknown"), "latency_ms": e.get("latency_ms"),
                        "canary_ok": e.get("canary_ok"), "canary_total": e.get("canary_total"), "err": scrub(e.get("last_err") or ""),
                        "priority": sp.priority})
        out.append({"name": g, "leader": s.get("leader"), "endpoints": eps})
    return {"groups": out}


def _ds_dict(project) -> Dict[str, Any]:
    prom = {}
    for g, specs in project.datasources.items():
        prom[g] = [(sp.addr if (not sp.priority and not sp.note and sp.maintenance_until is None) else sp.to_dict()) for sp in specs]
    d = {"prometheus": prom}
    can = {g: list(q) for g, q in project.canary.items() if q}
    if can:
        d["canary"] = can
    return d


def _update_ds(ctx, fn):
    """Read-modify-write of main.yml `datasources:` inside the project lock; reloads the engine afterwards."""
    try:
        res = cfgmod.update_datasources(ctx.dir, fn)
    except cfgmod.ConfigError as e:
        raise _cfg_error(e)
    if _post_reload(ctx) is not None:                       # a new/changed endpoint should be probed and a leader elected right away,
        try:                                                # not after the next probe_interval
            ctx.db_rw().control_post("probe_now", {}, now=ctx.now())
        except Exception:
            pass
    return res


_CATCH_ALL_GROUPS = (".*", ".+", "(.*)", "(.+)", "^.*$", "^.+$")


def group_rule_refs(ctx, group_name, new_name=None, deleting=False) -> List[str]:
    """Ids of rules whose `groups` regex fully matches `group_name` and is narrower than a catch-all (`.*`, `.+`, empty).
    A catch-all rule is never counted as "pointing at" a group. The single source for the dry-run list, the real-run
    refusal and the web/CLI messages.

    new_name (rename): a rule that also matches the NEW name keeps working, so it is not a reference.
    deleting: a rule that still matches another existing group keeps working, so it is not a reference."""
    project = ctx.project()
    others = [g for g in project.datasources if g != group_name] if deleting else []
    out = []
    for r in project.rules:
        pat = (r.groups or ".*").strip()
        if pat in _CATCH_ALL_GROUPS:
            continue
        try:
            if not re.fullmatch(pat, str(group_name)):
                continue
            if new_name is not None and re.fullmatch(pat, str(new_name)):
                continue
            if deleting and any(re.fullmatch(pat, str(g)) for g in others):
                continue
            out.append(r.id)
        except re.error:
            continue
    return out


def _group_refs_check(ctx, name, force, dry, what, new_name=None):
    refs = group_rule_refs(ctx, name, new_name=new_name, deleting=(what == "delete"))
    if refs and not force and not dry:
        raise _err("conflict", "cannot %s group '%s': rules %s reference it via `groups` (use force to override)"
                   % (what, name, ", ".join(refs[:8])), refs)
    return refs


def _ep_item(ep, now=None) -> Any:
    if isinstance(ep, str):
        if not ep.strip() or re.search(r"\s", ep.strip()):
            raise _err("invalid", "empty or invalid endpoint address %r" % ep)
        return ep.strip()
    if not isinstance(ep, dict):
        raise _err("invalid", "endpoint must be an address or a mapping")
    addr = str(ep.get("addr") or ep.get("endpoint") or "").strip()
    if not addr or re.search(r"\s", addr):
        raise _err("invalid", "empty or invalid endpoint address %r" % addr)
    d: Dict[str, Any] = {"endpoint": addr}
    try:
        prio = float(ep.get("priority") or 0)
    except (TypeError, ValueError):
        raise _err("invalid", "priority %r is not a number" % ep.get("priority"))
    if prio:
        d["priority"] = int(prio) if prio.is_integer() else prio
    if ep.get("note"):
        d["note"] = str(ep["note"])
    mu = ep.get("maintenance_until")
    if mu not in (None, "", False):
        ts = float(mu) if isinstance(mu, (int, float)) and not isinstance(mu, bool) else parse_when(mu, time.time() if now is None else now, "maintenance_until")
        if ts >= FAR_FUTURE:
            ts = _dt.datetime(2099, 12, 31).timestamp()
        d["maintenance_until"] = _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%dT%H:%M:%S")
    return d if len(d) > 1 else addr


def group_save(ctx, name, endpoints, canary=None, orig_name=None, force=False, dry=False) -> Dict[str, Any]:
    name = str(name or "").strip()
    if not name or re.search(r"\s", name):
        raise _err("invalid", "group name must be non-empty without spaces")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", name):         # it is a URL path segment and a YAML key: no / ? # < > quotes
        raise _err("invalid", "group name may contain letters, digits and _ . : - only (max 64)")
    if not isinstance(endpoints, list) or not endpoints:
        raise _err("invalid", "a group needs at least one endpoint")
    items = [_ep_item(e, ctx.now()) for e in endpoints]
    refs: List[str] = []
    if orig_name and orig_name != name:
        refs = _group_refs_check(ctx, orig_name, force, dry, "rename", new_name=name)

    def fn(ds):
        prom = ds.setdefault("prometheus", {})
        if orig_name is None and name in prom:
            raise _err("conflict", "group '%s' already exists" % name)
        if orig_name and orig_name not in prom:
            raise _err("not_found", "group '%s' not found" % orig_name)
        if orig_name and orig_name != name and name in prom:
            raise _err("conflict", "group '%s' already exists" % name)
        new_prom = {}
        for g, v in prom.items():                      # keep order; rename in place
            new_prom[name if g == (orig_name or name) else g] = items if g == (orig_name or name) else v
        if (orig_name or name) not in prom:
            new_prom[name] = items
        ds["prometheus"] = new_prom
        can = ds.get("canary") or {}
        if orig_name and orig_name != name and orig_name in can:
            can[name] = can.pop(orig_name)
        if canary is not None:
            can[name] = [str(q) for q in canary if str(q).strip()]
            if not can[name]:
                can.pop(name)
        if can:
            ds["canary"] = can
        else:
            ds.pop("canary", None)
        return None, None

    if dry:
        fn(_ds_dict(ctx.project()))                    # same validation on a snapshot, nothing written
        return {"name": name, "dry": True, "rules": refs}
    _update_ds(ctx, fn)
    return {"name": name, "rules": refs} if refs else {"name": name}


def group_delete(ctx, name, force=False, dry=False) -> Dict[str, Any]:
    refs = _group_refs_check(ctx, name, force, dry, "delete")

    def fn(ds):
        if name not in ds.get("prometheus", {}):
            raise _err("not_found", "group '%s' not found" % name)
        ds["prometheus"].pop(name)
        ds.get("canary", {}).pop(name, None)
        if not ds.get("canary"):
            ds.pop("canary", None)
        return None, None

    if dry:
        fn(_ds_dict(ctx.project()))
        return {"deleted": name, "dry": True, "rules": refs}
    _update_ds(ctx, fn)
    return {"deleted": name, "rules": refs} if refs else {"deleted": name}


def endpoint_save(ctx, group, ep_dict, orig_addr=None) -> Dict[str, Any]:
    item = _ep_item(ep_dict, ctx.now())
    addr = item if isinstance(item, str) else item["endpoint"]

    def a_of(x):
        return x if isinstance(x, str) else x["endpoint"]

    def fn(ds):
        if group not in ds.get("prometheus", {}):
            raise _err("not_found", "group '%s' not found" % group)
        lst = ds["prometheus"][group]
        addrs = [a_of(x) for x in lst]
        if orig_addr is None:
            if addr in addrs:
                raise _err("conflict", "endpoint %s already exists in %s" % (addr, group))
            lst.append(item)
        else:
            if orig_addr not in addrs:
                raise _err("not_found", "endpoint %s not found in %s" % (orig_addr, group))
            if addr != orig_addr and addr in addrs:
                raise _err("conflict", "endpoint %s already exists in %s" % (addr, group))
            lst[addrs.index(orig_addr)] = item
        return None, None

    _update_ds(ctx, fn)
    return {"group": group, "addr": addr}


def endpoint_delete(ctx, group, addr) -> Dict[str, Any]:
    def fn(ds):
        if group not in ds.get("prometheus", {}):
            raise _err("not_found", "group '%s' not found" % group)
        lst = ds["prometheus"][group]
        keep = [x for x in lst if (x if isinstance(x, str) else x["endpoint"]) != addr]
        if len(keep) == len(lst):
            raise _err("not_found", "endpoint %s not found in %s" % (addr, group))
        if not keep:
            raise _err("conflict", "cannot remove the last endpoint of '%s' (delete the group instead)" % group)
        ds["prometheus"][group] = keep
        return None, None

    _update_ds(ctx, fn)
    return {"group": group, "deleted": addr}


def endpoint_maintenance(ctx, group, addr, until=None) -> Dict[str, Any]:
    """until=None clears maintenance; otherwise epoch | ISO | duration ('2h') | 'forever'. Stored in main.yml (maintenance_until)."""
    ts = None
    if until not in (None, "", False):
        ts = parse_when(until, ctx.now(), "until")
        if ts <= ctx.now():
            raise _err("invalid", "maintenance end time is in the past")
    until_iso = None
    if ts is not None:
        t2 = _dt.datetime(2099, 12, 31).timestamp() if ts >= FAR_FUTURE else ts
        until_iso = _dt.datetime.fromtimestamp(t2).strftime("%Y-%m-%dT%H:%M:%S")

    def fn(ds):
        lst = ds.get("prometheus", {}).get(group)
        if lst is None:
            raise _err("not_found", "group '%s' not found" % group)
        for i, x in enumerate(lst):
            if (x if isinstance(x, str) else x["endpoint"]) == addr:
                d = {"endpoint": addr} if isinstance(x, str) else dict(x)
                d.pop("maintenance_until", None)
                d.pop("maintenance", None)
                if until_iso:
                    d["maintenance_until"] = until_iso
                lst[i] = d if len(d) > 1 else addr
                return None, None
        raise _err("not_found", "endpoint %s not found in %s" % (addr, group))

    _update_ds(ctx, fn)
    return {"group": group, "addr": addr, "until": ts}


# ======================================================================================
# targets
# ======================================================================================

def _target_item(grp, t) -> Dict[str, Any]:
    lab = t.get("labels") or {}
    inst = lab.get("instance", "")
    host = lab.get("hostname") or lab.get("host") or (inst.rsplit(":", 1)[0] if inst and not inst.startswith("http") else "")
    return {"group": grp, "job": lab.get("job", ""), "instance": inst, "hostname": host, "health": t.get("health", "unknown"),
            "last_error": scrub(t.get("lastError") or ""), "last_scrape": t.get("lastScrape"), "scrape_interval": t.get("scrapeInterval"),
            "scrape_url": scrub(t.get("scrapeUrl") or ""), "labels": lab}


def _targets_source(ctx, group, refresh):
    project = ctx.project()
    if group and group not in project.datasources:
        raise _err("not_found", "datasource group '%s' not found" % group)
    names = [g for g in project.datasources if not group or g == group]
    data, ts = {}, {}
    if refresh:
        mgr = _throwaway_manager(ctx, {g: project.datasources[g] for g in names}, project)
        try:
            mgr.probe_all(ctx.now(), force=True)
            for g in names:
                if mgr.leader(g):
                    data[g] = mgr.targets(g)
                    ts[g] = ctx.now()
        finally:
            mgr.close()
        return data, ts, "live"
    db = ctx.try_db_ro()
    cache = db.get_targets() if db is not None else {}
    for g in names:
        if g in cache:
            data[g] = cache[g]["data"] if isinstance(cache[g]["data"], list) else []
            ts[g] = cache[g]["ts"]
    return data, ts, "cache" if data else "none"


_JOB_MATCHER = re.compile(r'\bjob\s*(=~|!~|!=|=)\s*("((?:[^"\\]|\\.)*)"|\'((?:[^\'\\]|\\.)*)\')')

def _job_coverage(query: str, job: str) -> Optional[bool]:
    """True/False when the query has a `job` matcher that does / does not select `job`; None when it has no job matcher."""
    ms = _JOB_MATCHER.findall(query or "")
    if not ms:
        return None
    if re.search(r"\b(label_replace|label_join)\s*\(", query or ""):
        return None                            # job may be rewritten: the structure is not understood
    hits = []
    for op, _q, dq, sq in ms:
        val = dq if _q.startswith('"') else sq
        if op == "=":
            hit = val == job
        elif op == "!=":
            hit = val != job
        else:
            try:
                m = bool(re.fullmatch(val, job))
            except re.error:
                return None
            hit = m if op == "=~" else not m
        hits.append(hit)
    return any(hits)                           # several selectors (`up{job="a"}==0 or up{job="b"}==0`): covered when ANY matches


def _rule_applies(r, group) -> bool:
    """Enabled, and (when a group is given) its `groups` regex fully matches that group."""
    if not getattr(r, "enable", True):
        return False
    if group is None:
        return True
    try:
        return re.fullmatch(getattr(r, "groups", None) or ".*", group) is not None
    except re.error:
        return True


def _unscoped_rules(project, group=None) -> List[str]:
    """Ids of enabled rules (applying to `group` when given) whose query has no `job` matcher: they may or may not
    cover a job (coverage 'unknown')."""
    return [r.id for r in project.rules if _rule_applies(r, group) and _job_coverage(r.query, "") is None]


def _has_unscoped_rule(project) -> bool:
    return bool(_unscoped_rules(project))


def _watched(parents, unscoped):
    """True (some rule covers the job), None (unknown: unscoped rules may apply) or False (definitely not watched)."""
    return True if parents else (None if unscoped else False)


def _parent_rules(project, job, group=None) -> List[str]:
    """Rules that cover a scrape job: the query has a matching `job` matcher (exact for =, fullmatch for =~), or it is an
    `up`-style rule (metric token `up` / `absent(up`) whose job matcher selects the job. A query without a job matcher is
    NOT counted as covering every job (the caller reports 'unknown')."""
    out = []
    if not job:
        return out
    for r in project.rules:
        if not _rule_applies(r, group):                  # disabled, or scoped to other datasource groups
            continue
        cov = _job_coverage(r.query, job)
        if cov:
            out.append(r.id)
    return out


def targets(ctx, group=None, down_only=False, host=None, refresh=False, job=None) -> Dict[str, Any]:
    project = ctx.project()
    data, ts, source = _targets_source(ctx, group, refresh)
    items = []
    for g, lst in data.items():
        for t in lst:
            items.append(_target_item(g, t))
    if job:
        items = [i for i in items if i["job"] == job]
    all_items = items
    if host:
        h = str(host).lower()
        items = [i for i in items if h in i["hostname"].lower() or h in i["instance"].lower()]
    if down_only:
        items = [i for i in items if i["health"] != "up"]
    db = ctx.try_db_ro()
    series = _all_series(db) if db is not None else []
    summ: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for i in all_items:
        s = summ.setdefault((i["group"], i["job"]), {"group": i["group"], "job": i["job"], "total": 0, "up": 0, "down": 0})
        s["total"] += 1
        if i["health"] == "up":
            s["up"] += 1
        else:
            s["down"] += 1
    summary = []
    unscoped = _unscoped_rules(project)
    for (g, j), s in sorted(summ.items()):
        parents = _parent_rules(project, j, g)
        g_unscoped = _unscoped_rules(project, g)
        s["watched_by"] = parents
        s["watched"] = _watched(parents, g_unscoped)
        s["unscoped_rules"] = g_unscoped if not parents else []
        s["parent_firing"] = sum(1 for x in series if x["rule_id"] in parents and x["grp"] == g and x["state"] == "firing")
        summary.append(s)
    cov: Dict[str, Dict[str, Any]] = {}
    for i in all_items:
        c = cov.setdefault(i["job"], {"job": i["job"], "groups": set(), "targets": 0})
        c["groups"].add(i["group"])
        c["targets"] += 1
    coverage = []
    for j, c in sorted(cov.items()):
        parents = sorted({p for g in c["groups"] for p in _parent_rules(project, j, g)})
        c_unscoped = sorted({u for g in c["groups"] for u in _unscoped_rules(project, g)})
        coverage.append({"job": j, "groups": len(c["groups"]), "targets": c["targets"], "parent_rules": parents,
                         "watched": _watched(parents, c_unscoped), "unscoped_rules": c_unscoped if not parents else []})
    return {"summary": summary, "items": items, "coverage": coverage, "unscoped_rules": unscoped, "source": source, "ts": max(ts.values()) if ts else None,
            "total": sum(s["total"] for s in summary), "up": sum(s["up"] for s in summary)}


def target_show(ctx, host, group=None, refresh=True) -> Dict[str, Any]:
    t = targets(ctx, group=group, host=host, refresh=refresh)
    if not t["items"]:
        raise _err("not_found", "no target matches '%s'" % host)
    project = ctx.project()
    db = ctx.try_db_ro()
    series = _all_series(db) if db is not None else []
    held = _held_map(project, series)
    names = {i["hostname"] for i in t["items"] if i["hostname"]}
    grp_names = {i["group"] for i in t["items"]}
    parents = sorted({p for i in t["items"] for p in _parent_rules(project, i["job"], i["group"])})
    firing = [_alert_item(x, project, held) for x in series if x["rule_id"] in parents and x["grp"] in grp_names and x["state"] in ("firing", "pending")
              and (not names or any(str(v) in names for v in x["labels"].values()))]
    children = [_alert_item(x, project, held) for x in series if (x["rule_id"], x["grp"], x["skey"]) in held
                and (not names or any(str(v) in names for v in x["labels"].values()))]
    unscoped = sorted({u for g in grp_names for u in _unscoped_rules(project, g)})
    return {"host": host, "items": t["items"], "parent_rules": parents, "watched": _watched(parents, unscoped),
            "unscoped_rules": unscoped if not parents else [], "parent_alerts": firing, "held_children": children}


# ======================================================================================
# notify
# ======================================================================================

def _notify_users(project, ns: Optional[str] = None) -> Dict[str, List[str]]:
    """name -> who references it. ns='bot' limits to channel references (receiver -> bot), ns='recv' to receiver/group
    references (rules, settings, group members); None merges both (used by the UI)."""
    used: Dict[str, List[str]] = {}

    def add(name, who):
        if name:
            used.setdefault(str(name), [])
            if who not in used[str(name)]:
                used[str(name)].append(who)
    if ns in (None, "recv"):
        for r in project.rules:
            for n in (r.notify or {}).values():
                add(n, "rule:" + r.id)
        add(project.settings.get("datasource_notify"), "setting:datasource_notify")
        hc = project.settings.get("healthcheck") or {}
        add(hc.get("notify"), "setting:healthcheck")           # counted even when the healthcheck is disabled
        rd = (project.settings.get("rule_defaults") or {}).get("notify")
        if isinstance(rd, str):
            add(rd, "setting:rule_defaults")
        elif isinstance(rd, dict):
            for v in rd.values():
                if isinstance(v, str):
                    add(v, "setting:rule_defaults")
        for g, members in project.notify.groups.items():
            for m in members or []:
                add(m, "group:" + g)
    if ns in (None, "bot"):
        for rn, rv in project.notify.receivers.items():
            if isinstance(rv, dict):
                add(rv.get("channel"), "receiver:" + rn)
    return used


def _mask_channel(c):
    c = dict(c) if isinstance(c, dict) else {}
    if "bot_token" in c:
        c["has_token"] = bool(c.get("bot_token"))
        c["bot_token"] = mask_secret(c["bot_token"]) if c.get("bot_token") else ""
    return c


_URL_CRED = re.compile(r"(://[^/:@\s]+:)(?!\d+[/?#])\S*@")


def _mask_secrets(c):
    """Mask bot tokens and passwords embedded in proxy URLs, on a channel OR a receiver dict (receivers may override channel keys)."""
    c = dict(c) if isinstance(c, dict) else {}
    for k in ("bot_token", "token", "api_key", "password", "secret"):
        if c.get(k) and not c.get("has_" + k) and not (k == "bot_token" and c.get("has_token")):       # not already masked
            c["has_" + k] = True
            c[k] = mask_secret(c[k])
    for k, v in list(c.items()):
        if isinstance(v, str) and _URL_CRED.search(v):
            c[k] = _URL_CRED.sub(r"\1***@", v)
    return c


def notify_get(ctx) -> Dict[str, Any]:
    project = ctx.project()
    nc = project.notify
    return {"channels": {k: _mask_secrets(_mask_channel(v)) for k, v in nc.channels.items()},
            "receivers": {k: _mask_secrets(v) for k, v in nc.receivers.items()},
            "groups": {g: list(m or []) for g, m in nc.groups.items()},
            "groups_expanded": {g: nc.resolve(g) for g in nc.groups},
            "contacts": dict(nc.contacts), "used_by": _notify_users(project), "warnings": list(nc.warnings)}


_KINDS = {"bot": "channels", "receiver": "receivers", "group": "groups", "contact": "contacts"}


def _update_notify(ctx, fn):
    """Read-modify-write of notify.yml inside the project lock; reloads the engine afterwards."""
    try:
        res = cfgmod.update_notify(ctx.dir, fn)
    except cfgmod.ConfigError as e:
        raise _cfg_error(e)
    _post_reload(ctx)
    return res


def notify_raw_item(ctx, kind, name):
    """The stored (unmasked) value of one notify.yml entry, read from the file so a project that does not load can
    still be repaired. Raises not_found."""
    if kind not in _KINDS:
        raise _err("invalid", "kind must be one of bot, receiver, group, contact")
    try:
        doc, _ex = cfgmod._rt_map(os.path.join(ctx.dir, "notify.yml"), None)
    except cfgmod.ConfigError as e:
        raise _cfg_error(e)
    sect = cfgmod._plain(doc).get(_KINDS[kind]) or {}
    if not isinstance(sect, dict) or name not in sect:
        raise _err("not_found", "%s '%s' not found" % (kind, name))
    return copy.deepcopy(sect[name])


def _section_warnings(section) -> List[str]:
    try:
        return list(cfgmod.NotifyConfig.from_dict(section).warnings)
    except Exception:
        return []


def _members_of(section, g) -> List[str]:
    m = (section.get("groups") or {}).get(g)
    return [str(x) for x in m] if isinstance(m, list) else []


def _notify_refs(project, section, kind, name) -> List[str]:
    """Users of `name` for a receiver/group/bot: rules and settings come from the loaded project, group membership and
    receiver->bot links from the FRESH section."""
    if kind == "bot":
        return ["receiver:" + rn for rn, rv in (section.get("receivers") or {}).items()
                if isinstance(rv, dict) and rv.get("channel") == name]
    out = [u for u in _notify_users(project, "recv").get(name, []) if not u.startswith("group:")]
    for g in (section.get("groups") or {}):
        if name in _members_of(section, g):
            out.append("group:" + g)
    return out


def notify_save(ctx, kind, item, orig_id=None) -> Dict[str, Any]:
    if kind not in _KINDS:
        raise _err("invalid", "kind must be one of bot, receiver, group, contact")
    if not isinstance(item, dict):
        raise _err("invalid", "item must be a mapping")
    project = ctx.project_or_none()           # None = broken project: saving stays possible, renames need the reference check
    item = dict(item)
    nid = str(item.pop("id", None) or item.pop("name", None) or "").strip()
    if not nid:
        raise _err("invalid", "%s: missing id/name" % kind)
    if not cfgmod.NAME_RE.match(nid):
        raise _err("invalid", "%s '%s': invalid name (letters, digits, '-', '_', '.')" % (kind, nid))
    if kind == "bot":
        item.pop("has_token", None)
        item.setdefault("type", "telegram")
        if item.get("proxy") in (None, ""):
            item.pop("proxy", None)
        val: Any = item
    elif kind == "receiver":
        if item.get("topic_id") in (None, ""):
            item.pop("topic_id", None)
        else:
            try:
                item["topic_id"] = cfgmod.check_topic_id(item["topic_id"])
            except ValueError as e:
                raise _err("invalid", str(e))
        if "chat_id" in item and item["chat_id"] is not None:
            try:
                item["chat_id"] = int(str(item["chat_id"]).strip())
            except ValueError:
                raise _err("invalid", "chat_id %r must be a number like -1001234567890" % item["chat_id"])
        val = item
    elif kind == "group":
        members = item.get("members", item.get("receivers"))
        if not isinstance(members, list) or not members:
            raise _err("invalid", "group '%s': members must be a non-empty list" % nid)
        val = [str(m) for m in members]
    else:
        v = item.get("value", item.get("handle"))
        if not isinstance(v, str) or not v.strip():
            raise _err("invalid", "contact '%s': value must be a non-empty string like @user" % nid)
        val = v.strip()

    def fn(d):
        sect = d[_KINDS[kind]]
        if orig_id is None and nid in sect:
            raise _err("conflict", "%s '%s' already exists" % (kind, nid))
        if orig_id and orig_id not in sect:
            raise _err("not_found", "%s '%s' not found" % (kind, orig_id))
        renaming = bool(orig_id and orig_id != nid)
        if renaming:
            if nid in sect:
                raise _err("conflict", "%s '%s' already exists" % (kind, nid))
            if project is None:
                ctx.project()                                   # raises the load error: references cannot be checked
            if kind == "contact":
                users = [r.id for r in project.rules if orig_id in r.contacts]
            else:
                users = _notify_refs(project, d, kind, orig_id)
                if kind in ("receiver", "group"):               # membership in groups is rewritten below
                    users = [u for u in users if not u.startswith("group:")]
                else:
                    users = []                                  # a bot rename rewrites the receivers' channel link
            if users:
                raise _err("conflict", "cannot rename %s '%s': used by %s" % (kind, orig_id, ", ".join(users)), users)
        cur = val
        if kind == "bot":
            old = sect.get(orig_id or nid) or {}
            tok = cur.get("bot_token")
            cur = dict(cur)
            if not tok or "..." in str(tok) or str(tok) == "***":
                if isinstance(old, dict) and old.get("bot_token"):
                    cur["bot_token"] = old["bot_token"]
                else:
                    cur.pop("bot_token", None)
            px = cur.get("proxy")
            if isinstance(px, str) and ":***@" in px:        # the edit form echoed the masked proxy: keep the stored password
                oldpx = old.get("proxy") if isinstance(old, dict) else None
                if isinstance(oldpx, str) and oldpx and scrub(oldpx) == px:
                    cur["proxy"] = oldpx
                else:
                    raise _err("invalid", "the proxy password is masked (***): re-type the full proxy URL")
        new_sect = {}
        for k, v in sect.items():
            new_sect[nid if k == (orig_id or nid) else k] = cur if k == (orig_id or nid) else v
        if (orig_id or nid) not in sect:
            new_sect[nid] = cur
        if renaming and kind == "bot":
            for rv in (d.get("receivers") or {}).values():
                if isinstance(rv, dict) and rv.get("channel") == orig_id:
                    rv["channel"] = nid
        if renaming and kind in ("receiver", "group"):
            for g, members in (d.get("groups") or {}).items():
                if isinstance(members, list):
                    d["groups"][g] = [nid if m == orig_id else m for m in members]
            if kind == "group":
                new_sect = {k: ([nid if m == orig_id else m for m in v] if isinstance(v, list) else v) for k, v in new_sect.items()}
        d[_KINDS[kind]] = new_sect
        return None, _section_warnings(d)

    warnings = _update_notify(ctx, fn)
    return {"id": nid, "warnings": warnings}


def notify_delete(ctx, kind, id, dry=False) -> Dict[str, Any]:
    """dry=True runs the same checks on the current file and writes nothing: -> {deleted, dry, used_by}."""
    if kind not in _KINDS:
        raise _err("invalid", "kind must be one of bot, receiver, group, contact")
    project = ctx.project()

    def users_of(d):
        if kind != "contact":
            return _notify_refs(project, d, kind, id)
        return [r.id for r in project.rules if id in r.contacts]

    def check(d):
        sect = d[_KINDS[kind]]
        if id not in sect:
            raise _err("not_found", "%s '%s' not found" % (kind, id))
        users = users_of(d)
        if users and kind != "contact":
            raise _err("conflict", "%s '%s' is in use by %s" % (kind, id, ", ".join(users[:8])), users)
        if users:
            raise _err("conflict", "contact '%s' is used by rules %s" % (id, ", ".join(users[:8])), users)
        return sect

    if dry:
        try:
            doc, _ex = cfgmod._rt_map(os.path.join(ctx.dir, "notify.yml"), None)
        except cfgmod.ConfigError as e:
            raise _cfg_error(e)
        d = cfgmod._plain(doc)
        for k in cfgmod._NOTIFY_KEYS:
            if d.get(k) is None:
                d[k] = {}
        if id not in d[_KINDS[kind]]:
            raise _err("not_found", "%s '%s' not found" % (kind, id))
        return {"deleted": id, "dry": True, "used_by": users_of(d)}

    def fn(d):
        del check(d)[id]
        return None, None

    _update_notify(ctx, fn)
    return {"deleted": id}


def notify_test(ctx, name, text=None) -> List[Tuple[str, bool, str]]:
    from .notify import Notifier
    project = ctx.project()
    if not isinstance(name, str):
        raise _err("invalid", "name must be a string")
    if not project.notify.has(name):
        raise _err("not_found", "'%s' is not a receiver or group" % name)
    n = Notifier(project.notify, project.settings, ctx.clock)
    return [(a, bool(b), scrub(c)) for a, b, c in n.send_test(name, text or "alm notify test from %s" % ctx.name)]


def receiver_info(ctx, name) -> Dict[str, Any]:
    project = ctx.project()
    info = project.notify.receiver_info(name)
    if info is None:
        raise _err("not_found", "receiver '%s' not found" % name)
    cfg = dict(info.pop("channel_cfg", {}))
    info["channel_cfg"] = _mask_secrets(_mask_channel(cfg))
    return info


def bot_check(ctx, id) -> Dict[str, Any]:
    project = ctx.project()
    ch = project.notify.channels.get(id)
    if not isinstance(ch, dict):
        raise _err("not_found", "bot/channel '%s' not found" % id)
    if str(ch.get("type", "telegram")) != "telegram":
        raise _err("invalid", "channel '%s' is not a telegram bot" % id)
    from .channels.telegram import getMe
    cfg = dict(ch)
    res = getMe(cfg, project.settings)
    return {"id": id, "ok": bool(res.ok), "detail": scrub(res.detail)}


# ======================================================================================
# silences
# ======================================================================================

def _silence_view(s, now):
    d = dict(s)
    d["active"] = bool((s["until"] or 0) > now)
    d["remaining_s"] = max(0, int((s["until"] or 0) - now))
    return d


def silences(ctx, active_only=False) -> List[Dict[str, Any]]:
    db = ctx.try_db_ro()
    if db is None:
        return []
    now = ctx.now()
    return [_silence_view(s, now) for s in db.silences(active_only=active_only, now=now)]


def _check_regex(v, what):
    try:
        re.compile(v)
    except re.error as e:
        raise _err("invalid", "%s: bad regex %r (%s)" % (what, v, e))


def _rule_rx(rule) -> str:
    if rule is not None and not isinstance(rule, str):
        raise _err("invalid", "rule must be a string (regex)")
    return (rule or ".*").strip() or ".*"


def silence_save(ctx, id=None, rule=None, match=None, until=None, reason="", by="") -> Dict[str, Any]:
    rule = _rule_rx(rule)
    if match is not None and not isinstance(match, dict):
        raise _err("invalid", "match must be a mapping")
    _check_regex(rule, "rule")
    match = dict(match or {})
    for k, v in match.items():
        if not isinstance(v, str):
            raise _err("invalid", "match %s: regex must be a string" % k)
        _check_regex(v, "match %s" % k)
    now = ctx.now()
    ts = parse_when(until, now, "until")
    if not str(by or "").strip():
        raise _err("invalid", "`by` (who creates the silence) is required")
    db = ctx.db_rw()
    stored = next((s for s in db.silences() if s["id"] == id), None) if id else None
    if id and stored is None:
        raise _err("not_found", "silence '%s' not found" % id)
    if ts <= now and not (stored is not None and abs(float(stored.get("until") or 0) - ts) < 1):
        raise _err("invalid", "silence end time is in the past")      # an unchanged `until` of an expired silence may be edited (reason, match)
    if id:
        sid = id
        db.add_silence(sid, rule, match, ts, str(reason or ""), str(by), now=now)
    else:
        sid = db.create_silence(rule, match, ts, str(reason or ""), str(by), now=now)
    db.control_post("silence_changed", {"id": sid}, now=now)
    return {"id": sid, "until": ts}


def silence_delete(ctx, id) -> Dict[str, Any]:
    db = ctx.db_rw()
    if not db.delete_silence(id):
        raise _err("not_found", "silence '%s' not found" % id)
    db.control_post("silence_changed", {"id": id}, now=ctx.now())
    return {"deleted": id}


def silence_expire(ctx, id) -> Dict[str, Any]:
    db = ctx.db_rw()
    s = next((x for x in db.silences() if x["id"] == id), None)
    if s is None:
        raise _err("not_found", "silence '%s' not found" % id)
    db.x("UPDATE silences SET until=? WHERE id=?", (ctx.now(), id))
    db.control_post("silence_changed", {"id": id}, now=ctx.now())
    return {"expired": id}


def silence_preview(ctx, rule, match) -> Dict[str, Any]:
    rule = _rule_rx(rule)
    if match is not None and not isinstance(match, dict):
        raise _err("invalid", "match must be a mapping")
    _check_regex(rule, "rule")
    rx = {}
    for k, v in (match or {}).items():
        _check_regex(str(v), "match %s" % k)
        rx[k] = re.compile(str(v))
    rrx = re.compile(rule)
    db = ctx.try_db_ro()
    n, sample = 0, []
    for r in (_all_series(db) if db is not None else []):
        if r["state"] == "closed" or not rrx.fullmatch(r["rule_id"]):
            continue
        lab = dict(r["labels"])
        lab.setdefault("group_name", r["grp"])
        lab.setdefault("group", r["grp"])
        if all(x.fullmatch(str(lab.get(k, ""))) for k, x in rx.items()):
            n += 1
            if len(sample) < 10:
                sample.append({"rule": r["rule_id"], "group": r["grp"], "labels": r["labels"], "state": r["state"]})
    return {"matches": n, "sample": sample}


# ======================================================================================
# state maintenance
# ======================================================================================

def state_orphans(ctx, older_s=0, state=None) -> List[Dict[str, Any]]:
    """Series entries nobody evaluates any more: nodata older than `older_s`, rule removed/disabled, group removed."""
    db = ctx.try_db_ro()
    if db is None:
        return []
    project = ctx.project_or_none()
    now = ctx.now()
    out = []
    for r in _all_series(db):
        reason = None
        since = r["nodata_since"] if r["state"] == "nodata" and r["nodata_since"] else r["since"]
        age = max(0.0, now - (since or now))
        if project is not None:
            rl = project.rule(r["rule_id"])
            if rl is None:
                reason = "rule removed"
            elif not rl.enable:
                reason = "rule disabled"
            elif r["grp"] not in project.datasources:
                reason = "group removed"
        if reason is None and r["state"] == "nodata" and age >= older_s:
            reason = "nodata"
        if reason is None or (state and r["state"] != state):
            continue
        out.append({"rule": r["rule_id"], "group": r["grp"], "labels": r["labels"], "state": r["state"], "since": since, "age_s": age,
                    "reason": reason, "skey": r["skey"]})
    out.sort(key=lambda x: -x["age_s"])
    return out


def _control(ctx, kind, args, wait) -> Dict[str, Any]:
    db = ctx.db_rw()
    cid = db.control_post(kind, args, now=ctx.now())
    alive = ctx.engine_alive()
    res: Dict[str, Any] = {"request_id": cid, "status": "new", "result": None, "engine_alive": alive}
    if wait and alive:
        r = db.control_wait(cid, timeout=ctx.control_timeout)
        if r:
            res["status"] = r["status"]
            res["result"] = r["result"]
            res["done_ts"] = r.get("done_ts")
        if res["status"] == "error":
            raise _err("internal", "engine reported an error: %s" % ((res["result"] or {}).get("error") or "unknown"), res)
    return res


def _engine_lock_held(ctx) -> bool:
    """True when an engine process holds <db dir>/<name>.engine.lock (a probe flock that is released at once). A missing lock file = no engine."""
    try:
        import fcntl
        lp = os.path.join(os.path.dirname(os.path.abspath(ctx.db_file)), "%s.engine.lock" % ctx.name)
        if not os.path.exists(lp):
            return False
        fd = os.open(lp, os.O_RDONLY)
    except (OSError, ImportError, ServiceError):
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, IOError):
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def state_prune(ctx, older_s, dry=True, wait=True) -> Dict[str, Any]:
    try:
        older_s = float(older_s)
    except (TypeError, ValueError):
        raise _err("invalid", "older_s must be a number")
    if not math.isfinite(older_s) or older_s < 0:
        raise _err("invalid", "older_s must be a finite number >= 0")
    ents = [e for e in state_orphans(ctx, older_s=older_s) if e["state"] == "nodata" and e["age_s"] >= older_s]
    if dry:
        return {"dry": True, "count": len(ents), "entries": ents[:500]}
    res = _control(ctx, "state_prune", {"older_s": older_s, "dry": False, "state": "nodata"}, wait)
    res.update({"dry": False, "count": len(ents), "entries": ents[:500]})
    return res


def state_reset(ctx, rule=None, wait=True, dry=False) -> Dict[str, Any]:
    """dry=True validates (unknown rule -> not_found, like the real run) and posts nothing."""
    if rule and ctx.project().rule(rule) is None:
        raise _err("not_found", "rule '%s' not found" % rule)
    if dry:
        return {"dry": True, "rule": rule}
    return _control(ctx, "state_reset", {"rule": rule}, wait)


def engine_control(ctx, kind, wait=True) -> Dict[str, Any]:
    if kind not in ("reload", "pause", "resume", "probe_now"):
        raise _err("invalid", "kind must be reload, pause, resume or probe_now")
    return _control(ctx, kind, {}, wait)


# ======================================================================================
# settings
# ======================================================================================

def settings_get(ctx) -> Dict[str, Any]:
    project = ctx.project()
    s = mask_settings(project.settings)
    return {"default": s, "sections": sorted(s.keys()), "defaults_builtin": mask_settings(cfgmod.default_settings())}


def settings_raw(ctx) -> Dict[str, Any]:
    """Built-in defaults overlaid with the `default:` section of main.yml read from the file (no validation)."""
    try:
        doc, _ex = cfgmod._rt_map(os.path.join(ctx.dir, "main.yml"), None)
    except cfgmod.ConfigError as e:
        raise _cfg_error(e)
    d = cfgmod._plain(doc).get("default")
    return cfgmod._deep_merge(cfgmod.default_settings(), d if isinstance(d, dict) else {})


def settings_save(ctx, patch) -> Dict[str, Any]:
    if not isinstance(patch, dict) or not patch:
        raise _err("invalid", "settings patch must be a non-empty mapping")
    for k in ("datasources", "rules"):
        if k in patch:
            raise _err("invalid", "`%s` is not a setting (use the dedicated calls)" % k)

    def has_masked(o, secret=False):
        if isinstance(o, dict):
            return any(has_masked(v, bool(SECRET_KEY_RE.search(str(k)))) for k, v in o.items())
        if isinstance(o, list):
            return any(has_masked(x, secret) for x in o)
        if isinstance(o, str) and ("***:***@" in o or re.search(r"://[^/:@\s]+:\*\*\*@", o)):                 # masked URL credentials (user:***@host, any key): never write them back
            return True
        return secret and isinstance(o, str) and bool(re.search(r"^.{0,6}\.\.\..{0,4}$|^\*\*\*$", o))
    if has_masked(patch):
        raise _err("invalid", "the patch contains a masked secret (xxx...yyy or user:***@host); send the real value or leave the key out")
    p0 = ctx.project_or_none()
    before = cfgmod.lint(p0)[1] if p0 is not None else []
    try:
        cfgmod.write_settings(ctx.dir, patch)
    except cfgmod.ConfigError as e:
        raise _cfg_error(e)
    _post_reload(ctx)
    p1 = ctx.project_or_none()
    after = cfgmod.lint(p1)[1] if p1 is not None else []
    return {"warnings": [w for w in after if w not in before] + [w for w in cfgmod.last_write_warnings() if w not in after]}


# ======================================================================================
# projects
# ======================================================================================

def _pcall(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except KeyError as e:
        raise _err("not_found", str(e.args[0]) if e.args else "not found")
    except FileExistsError as e:
        raise _err("conflict", str(e))
    except ValueError as e:
        raise _err("invalid", str(e))
    except OSError as e:
        raise _err("internal", str(e))


def projects(ctx) -> Dict[str, Any]:
    data = projmod.load(ctx.projects_file)
    out = []
    for n, p in data["projects"].items():
        out.append({"name": n, "enabled": bool((p or {}).get("enabled")), "default": n == data.get("default")})
    return {"default": data.get("default"), "projects": out, "web": projmod.web_options(ctx.projects_file)}


def project_enable(ctx, name):
    _pcall(projmod.set_enabled, name, True, ctx.projects_file)
    return {"name": name, "enabled": True}


def project_disable(ctx, name):
    _pcall(projmod.set_enabled, name, False, ctx.projects_file)
    return {"name": name, "enabled": False}


def project_set_default(ctx, name):
    _pcall(projmod.set_default, name, ctx.projects_file)
    return {"default": name}


def project_create(ctx, name, copy_from=None):
    _pcall(projmod.create, name, copy_from, ctx.projects_file)
    return {"name": name, "enabled": False, "notes": [str(n) for n in list(projmod.create_notes)]}


def project_delete(ctx, name):
    _pcall(projmod.delete, name, ctx.projects_file)
    return {"deleted": name}


# ======================================================================================
# users / authentication
# ======================================================================================

def _user_view(u) -> Dict[str, Any]:
    now = time.time()
    return {"name": u["name"], "role": u["role"], "must_change": bool(u["must_change"]), "locked": bool((u["locked_until"] or 0) > now),
            "locked_until": u["locked_until"] or 0, "fails": u["fails"] or 0, "last_login": u["last_login"] or 0, "created": u["created"] or 0}


def users(ctx) -> List[Dict[str, Any]]:
    db = ctx.try_db_ro()
    if db is None:
        return []
    return [_user_view(u) for u in db.users()]


def _check_user_name(name):
    if not isinstance(name, str) or not auth.USER_RE.match(name):
        raise _err("invalid", "user name: letters, digits, '.', '_', '-', '@' (max 64)")


def _policy(new, old=None, name=None):
    probs = auth.check_policy(new, old, name)
    if probs:
        raise _err("invalid", "; ".join(probs), probs)


def user_add(ctx, name, password, role="viewer", must_change=False) -> Dict[str, Any]:
    _check_user_name(name)
    if role not in auth.ROLES:
        raise _err("invalid", "role must be one of %s" % ", ".join(auth.ROLES))
    _policy(password, None, name)
    db = ctx.db_rw()
    if db.get_user(name):
        raise _err("conflict", "user '%s' already exists" % name)
    db.put_user(name, auth.hash_password(password), role, 1 if must_change else 0, now=ctx.now())
    return _user_view(db.get_user(name))


def _user_or_404(db, name):
    u = db.get_user(name)
    if not u:
        raise _err("not_found", "user '%s' not found" % name)
    return u


def user_passwd(ctx, name, password, must_change=False) -> Dict[str, Any]:
    db = ctx.db_rw()
    u = _user_or_404(db, name)
    _policy(password, None, name)
    db.put_user(name, auth.hash_password(password), u["role"], 1 if must_change else 0, now=ctx.now())
    db.update_user(name, locked_until=u["locked_until"] or 0, last_login=u["last_login"] or 0)       # a manual lock survives a password reset
    return _user_view(db.get_user(name))


def user_delete(ctx, name) -> Dict[str, Any]:
    db = ctx.db_rw()
    u = _user_or_404(db, name)
    if u["role"] == "admin" and sum(1 for x in db.users() if x["role"] == "admin") <= 1:
        raise _err("conflict", "cannot delete the last admin")
    db.delete_user(name)
    return {"deleted": name}


def user_lock(ctx, name) -> Dict[str, Any]:
    db = ctx.db_rw()
    u = _user_or_404(db, name)
    if u["role"] == "admin" and sum(1 for x in db.users() if x["role"] == "admin" and (x["locked_until"] or 0) <= time.time()) <= 1 \
            and (u["locked_until"] or 0) <= time.time():
        raise _err("conflict", "cannot lock the last active admin")
    db.update_user(name, locked_until=FAR_FUTURE)
    return _user_view(db.get_user(name))


def user_unlock(ctx, name) -> Dict[str, Any]:
    db = ctx.db_rw()
    _user_or_404(db, name)
    db.update_user(name, locked_until=0, fails=0)
    auth.THROTTLE.ok_user(name)
    return _user_view(db.get_user(name))


def ensure_admin(ctx) -> bool:
    return auth.ensure_default_admin(ctx.db_rw())


_DUMMY_HASH = None


def authenticate(ctx, name, password, ip=None):
    """-> user dict (name, role, must_change, fp) | None for wrong credentials.
    Raises ServiceError('forbidden', ..., {'retry_after': s}) while the user or the client ip is throttled/locked."""
    global _DUMMY_HASH
    th = auth.THROTTLE
    name = str(name or "")
    password = str(password or "")
    pkey = auth.pair_key(name, ip)
    for kind, key in (("pair", pkey), ("ip", ip or "")):
        if key:
            left = th.locked(kind, key)
            if left > 0:
                raise _err("forbidden", "too many failed attempts, try again in %d s" % int(left + 0.999), {"retry_after": int(left + 0.999)})
    # The per-user bucket (if it is configured to lock at all; by default it only counts) must not let strangers' wrong guesses lock the
    # real owner out: it only refuses WRONG passwords, the correct one still gets in.
    user_left = th.locked("user", name) if name else 0.0
    db = ctx.db_rw()
    # No admin/admin is created here: an empty users table (default project switched, database restored) must not turn the next
    # anonymous login attempt into an admin login. The default admin is created at web start only (ensure_admin).
    u = db.get_user(name) if name else None
    if u is None:
        if _DUMMY_HASH is None:
            _DUMMY_HASH = auth.hash_password("dummy-password-for-timing")
        auth.verify_password(password, _DUMMY_HASH)
        ok = False
    else:
        ok = auth.verify_password(password, u["pw_hash"])
    if ok and (u["locked_until"] or 0) > time.time():
        ok = False                                     # manually locked: same answer as a wrong password (no oracle)
    if not ok and user_left > 0:
        raise _err("forbidden", "too many failed attempts, try again in %d s" % int(user_left + 0.999), {"retry_after": int(user_left + 0.999)})
    if not ok:
        th.fail("pair", pkey)
        th.fail("user", name)
        if ip:
            th.fail("ip", ip)
        if u is not None:
            db.update_user(name, fails=(u["fails"] or 0) + 1)
        return None
    th.ok("pair", pkey)                        # the per-ip counter is NOT reset: it must expire by window (else 4 guesses + 1 valid login loops forever)
    db.update_user(name, fails=0, last_login=time.time())
    return {"name": u["name"], "role": u["role"], "must_change": bool(u["must_change"]), "fp": auth.fingerprint(u["pw_hash"])}


def session_user(ctx, name, fp) -> Optional[Dict[str, Any]]:
    """Revalidate a session: None when the user is gone/locked or the password changed since the session started."""
    db = ctx.db_rw()
    u = db.get_user(name)
    if not u or (u["locked_until"] or 0) > time.time():
        return None
    if auth.fingerprint(u["pw_hash"]) != fp:
        return None
    return {"name": u["name"], "role": u["role"], "must_change": bool(u["must_change"]), "fp": fp}


def change_password(ctx, name, old, new) -> Dict[str, Any]:
    db = ctx.db_rw()
    u = db.get_user(name)
    th = auth.THROTTLE
    pkey = auth.pair_key(str(name), "chpw")
    left = max(th.locked("pair", pkey), th.locked("user", name))
    if left > 0:
        raise _err("forbidden", "too many failed attempts, try again in %d s" % int(left + 0.999), {"retry_after": int(left + 0.999)})
    if not u or not auth.verify_password(old or "", u["pw_hash"]):
        th.fail("pair", pkey)
        raise _err("forbidden", "current password is wrong")
    _policy(new, old, name)
    db.put_user(name, auth.hash_password(new), u["role"], 0, now=ctx.now())
    db.update_user(name, locked_until=u["locked_until"] or 0, last_login=u["last_login"] or 0)
    nu = db.get_user(name)
    out = _user_view(nu)
    out["fp"] = auth.fingerprint(nu["pw_hash"])
    return out


# ======================================================================================
# logs
# ======================================================================================

_LOG_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:,\d+)? (DEBUG|INFO|WARNING|ERROR|CRITICAL) (\S+) (.*)$")
LOG_LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
_TAIL_BYTES = 2 * 1024 * 1024


def log_file(ctx, source="engine") -> str:
    if source not in ("engine", "supervisor", "web"):
        raise _err("invalid", "source must be engine, supervisor or web")
    d = paths.log_dir(ctx.base, ctx.settings())
    proj = ctx.project_or_none() if source == "engine" else None
    ident = getattr(proj, "ident", None) or ctx.name              # the engine logs under the project ident
    fn = "%s.log" % ident if source == "engine" else "%s.log" % source
    return os.path.join(d, fn)


def _tail_lines(path, max_bytes=_TAIL_BYTES) -> List[str]:
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()                       # drop the partial first line
            data = f.read()
    except OSError:
        return []
    return data.decode("utf-8", "replace").splitlines()


def _log_epoch(text, prev) -> float:
    """Epoch seconds of a local log timestamp (no offset in the line). tm_isdst=-1 lets the C library decide; during the DST
    fall-back hour the wall clock repeats, so when the result jumps back against the previous line try both DST flags and
    keep the one that continues forward in time (so the live-tail cursor never goes backwards and skips an hour)."""
    st = time.strptime(text, "%Y-%m-%d %H:%M:%S")
    base = [st.tm_year, st.tm_mon, st.tm_mday, st.tm_hour, st.tm_min, st.tm_sec, 0, 0]
    ts = time.mktime(tuple(base + [-1]))
    if time.daylight:
        cands = set()
        for flag in (1, 0):                             # a wall time that exists with both flags is the repeated hour
            try:
                c = time.mktime(tuple(base + [flag]))
            except (ValueError, OverflowError):
                continue
            if time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(c)) == text:
                cands.add(c)
        if len(cands) > 1:                              # ambiguous: continue forward from the previous line
            fwd = [c for c in cands if c >= prev - 1]
            return min(fwd) if fwd else max(cands)
    return ts


def _parse_log(lines) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    prev = 0.0
    for ln in lines:
        m = _LOG_RE.match(ln)
        if m:
            try:
                ts = _log_epoch(m.group(1), prev)
                prev = ts
            except (ValueError, OverflowError):
                ts = 0.0
            out.append({"ts": ts, "time": m.group(1), "level": m.group(2), "logger": m.group(3), "msg": scrub(m.group(4))})
        elif out:
            out[-1]["msg"] += "\n" + scrub(ln)
        else:
            out.append({"ts": 0.0, "time": "", "level": "INFO", "logger": "", "msg": scrub(ln)})
    seen: Dict[float, int] = {}
    for it in out:                                  # (ts, seq) is a stable key for lines of the same second (live tail de-duplication)
        it["seq"] = seen.get(it["ts"], 0)
        seen[it["ts"]] = it["seq"] + 1
    return out


_LOG_STOP_NAMES = frozenset(("default", "web", "engine", "error", "info", "warning", "p"))


def logs(ctx, source="engine", level=None, q=None, limit=300, before=None, all_projects=False) -> List[Dict[str, Any]]:
    """The supervisor and web logs are shared by every project: unless all_projects=True (admin callers only) the lines that name another
    project are dropped, so a viewer of project A cannot read project B's events."""
    path = log_file(ctx, source)
    lines: List[str] = []
    for p in (path + ".1", path):                  # the previous rotation first, then the live file
        lines.extend(_tail_lines(p, _TAIL_BYTES // 2 if p != path else _TAIL_BYTES))
    items = _parse_log(lines)
    if source != "engine" and not all_projects:
        try:
            known = list(projmod.load(ctx.projects_file, create=False).get("projects", {}))
            # a healthy registry exists on disk AND lists this project; a missing / empty one (or one that hides this project)
            # proves nothing about the other projects, so it fails closed like an unreadable one
            others = [n for n in known if n != ctx.name] if (ctx.name in known and os.path.exists(ctx.projects_file)) else None
        except Exception:
            others = None
        if others is None:
            # fail closed: the registry is unreadable, so keep only the lines that name THIS project
            mine = re.compile(r"(?<![A-Za-z0-9_.-])%s(?![A-Za-z0-9_.-])" % re.escape(ctx.name))
            items = [i for i in items if mine.search(i["msg"]) or mine.search(i["logger"])]
        elif others:
            # names that are common words (or too short) would drop unrelated lines: those only filter in an explicit
            # project=<name>, [<name>] or quoted form
            strong = [n for n in others if len(n) >= 3 and n.lower() not in _LOG_STOP_NAMES]
            weak = [n for n in others if n not in strong]
            parts = []
            if strong:
                parts.append(r"(?<![A-Za-z0-9_.-])(?:%s)(?![A-Za-z0-9_.-])" % "|".join(re.escape(n) for n in sorted(strong, key=len, reverse=True)))
            if weak:
                w = "|".join(re.escape(n) for n in sorted(weak, key=len, reverse=True))
                parts.append(r"(?:project[=:]\s*|\[|[\"'])(?:%s)(?:\]|[\"']|(?![A-Za-z0-9_.-]))" % w)
            rx = re.compile("|".join(parts), re.I)
            items = [i for i in items if not rx.search(i["msg"]) and not rx.search(i["logger"])]
    if level:
        lv = LOG_LEVELS.get(str(level).upper())
        if lv is None:
            raise _err("invalid", "level must be one of %s" % ", ".join(LOG_LEVELS))
        items = [i for i in items if LOG_LEVELS.get(i["level"], 20) >= lv]
    if q:
        ql = str(q).lower()
        items = [i for i in items if ql in i["msg"].lower() or ql in i["logger"].lower()]
    if before not in (None, ""):
        try:
            bf = float(before)
        except (TypeError, ValueError):
            raise _err("invalid", "before must be an epoch number")
        items = [i for i in items if i["ts"] and i["ts"] < bf]
    try:
        limit = max(1, min(int(limit), 5000))
    except (TypeError, ValueError):
        raise _err("invalid", "limit must be an integer")
    return items[-limit:]


# ======================================================================================
# config check / db
# ======================================================================================

def config_check(ctx, network=True) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []

    def add(status, name, detail):
        out.append({"status": status, "name": name, "detail": detail})
    try:
        reg = projmod.load(ctx.projects_file, create=False)
        en = [n for n, p in reg["projects"].items() if (p or {}).get("enabled")]
        add("PASS" if reg["projects"] else "WARN", "projects.yml", "%d projects, %d enabled (%s)" % (len(reg["projects"]), len(en), ", ".join(en) or "none"))
    except Exception as e:
        add("FAIL", "projects.yml", str(e))
    try:
        pdir = ctx.dir
    except ServiceError as e:
        add("FAIL", "project", e.message)
        return out
    try:
        project = cfgmod.load_project(pdir)
    except cfgmod.ConfigError as e:
        for p in e.problems:
            add("FAIL", "config", p)
        return out
    add("PASS", "main.yml", "loaded, interval %ss" % project.settings.get("interval"))
    errs, warns = cfgmod.lint(project)
    add("PASS" if not errs else "FAIL", "rules", "%d rules (%d enabled), %d errors" % (len(project.rules), sum(1 for r in project.rules if r.enable), len(errs)))
    for m in errs:
        add("FAIL", "lint", m)
    for m in warns:
        add("WARN", "lint", m)
    nc = project.notify
    add("PASS", "notify", "%d channels, %d receivers, %d groups; every rule's notify resolves" % (len(nc.channels), len(nc.receivers), len(nc.groups)))
    if network:
        for cid, ch in nc.channels.items():
            if isinstance(ch, dict) and str(ch.get("type", "")) == "telegram" and ch.get("bot_token"):
                try:
                    res = bot_check(ctx, cid)
                    add("PASS" if res["ok"] else "FAIL", "bot %s" % cid, "getMe: %s" % res["detail"])
                except ServiceError as e:
                    add("FAIL", "bot %s" % cid, e.message)
        try:
            pr = endpoint_probe(ctx)
            tot = ok = 0
            lat = []
            for g in pr["groups"]:
                for e in g["endpoints"]:
                    tot += 1
                    if e["ok"]:
                        ok += 1
                        if e["latency_ms"] is not None:
                            lat.append(e["latency_ms"])
                    else:
                        add("FAIL", "datasource %s" % g["name"], "%s %s" % (e["addr"], e["err"] or "not ready"))
            if tot:
                add("PASS" if ok == tot else "WARN", "datasources", "%d/%d endpoints answer%s" % (ok, tot, (" (avg %d ms)" % (sum(lat) / len(lat))) if lat else ""))
        except ServiceError as e:
            add("FAIL", "datasources", e.message)
    try:
        info = db_info(ctx)
        if info.get("exists") is False:
            add("WARN", "state db", "%s not found yet (normal before the first run of the engine)" % info["path"])
            info = None
    except ServiceError as e:
        add("WARN", "state db", e.message)
        info = None
    try:
        if info is not None:
            add("PASS" if info["integrity"] == "ok" else "FAIL", "state db", "%s  %s  %.1f MB  integrity %s" % (info["path"], info["journal_mode"], info["size_mb"], info["integrity"]))
    except ServiceError as e:
        add("WARN", "state db", e.message)
    try:
        ld = paths.log_dir(ctx.base, project.settings)
        du = shutil.disk_usage(ctx.base)
        add("PASS" if du.free > 512 * 1024 * 1024 else "WARN", "disk", "log dir %s, free %.1f GB" % (ld, du.free / 1e9))
    except OSError as e:
        add("WARN", "disk", str(e))
    return out


def db_info(ctx) -> Dict[str, Any]:
    db = ctx.try_db_ro()
    if db is None:                                    # a project whose engine never ran has no database yet: not an error
        empty = {t: 0 for t in ("series", "events", "loops", "endpoint_events", "endpoint_state", "endpoint_stats", "silences", "control", "users")}
        return {"path": ctx.db_file, "size": 0, "size_mb": 0.0, "wal_size": 0, "journal_mode": "-", "schema_version": 0,
                "integrity": "no database yet (the engine has not run for this project)", "tables": empty, "page_count": 0, "exists": False}
    p = db.path
    try:
        size = os.path.getsize(p)
        wal = os.path.getsize(p + "-wal") if os.path.exists(p + "-wal") else 0
        tables = {}
        for t in ("series", "events", "loops", "endpoint_events", "endpoint_state", "endpoint_stats", "silences", "control", "users"):
            tables[t] = db.q1("SELECT COUNT(*) FROM %s" % t)[0]
        return {"path": p, "size": size, "size_mb": size / 1048576.0, "wal_size": wal,
                "journal_mode": str(db.q1("PRAGMA journal_mode")[0]).upper(), "schema_version": db.q1("PRAGMA user_version")[0],
                "integrity": db.integrity(), "tables": tables, "page_count": db.q1("PRAGMA page_count")[0]}
    except sqlite3.Error as e:
        raise _err("unavailable", "state database error: %s" % e)


def db_backup(ctx, dest=None) -> Dict[str, Any]:
    db = ctx.db_ro()
    if dest is None:
        d = os.path.join(os.path.dirname(db.path), "backup")
        try:
            os.makedirs(d, mode=0o700, exist_ok=True)
        except OSError as e:
            raise _err("internal", "cannot create the backup directory %s: %s" % (d, e.strerror or e))
        try:
            os.chmod(d, 0o700)                 # the backup holds password hashes
        except OSError:
            pass
        dest = os.path.join(d, "%s-%s.sqlite" % (ctx.name, time.strftime("%Y%m%d-%H%M%S", time.localtime(ctx.now()))))
    dest = os.path.abspath(dest)
    if os.path.exists(dest):
        raise _err("conflict", "%s already exists" % dest)
    try:
        os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
    except OSError as e:
        raise _err("internal", "cannot create the backup directory %s: %s" % (os.path.dirname(dest), e.strerror or e))
    old_umask = os.umask(0o077)
    try:
        db.backup(dest)
        os.chmod(dest, 0o600)
    except (sqlite3.Error, OSError) as e:
        raise _err("internal", "backup failed: %s" % e)
    finally:
        os.umask(old_umask)
    return {"path": dest, "size": os.path.getsize(dest)}


_EXPORT_SKIP = (".backup", ".lock", ".trash")


def config_export(ctx) -> Tuple[str, bytes]:
    """The project's configuration as one .tar.gz: main.yml (settings, datasources), notify.yml (channels, receivers, contacts),
    every rule file, plus a MANIFEST.txt. Never the state database (alert state, users, tokens). The files are copied verbatim, so the
    archive holds secrets (bot tokens, datasource credentials): the web route is admin-only and audited."""
    import io
    import tarfile
    pd = os.path.abspath(ctx.dir)
    if not os.path.isfile(os.path.join(pd, "main.yml")):
        raise _err("not_found", "project has no main.yml")
    entries: List[Tuple[str, str]] = []            # (archive name, absolute path)
    seen = set()

    def add(arc, path):
        if arc not in seen and os.path.isfile(path):
            seen.add(arc)
            entries.append((arc, path))

    for dp, dns, fns in os.walk(pd):
        dns[:] = sorted(d for d in dns if d not in _EXPORT_SKIP and not d.startswith("."))
        for fn in sorted(fns):
            if fn.startswith("._") or fn.endswith(".tmp") or fn.startswith(".tmp-") or fn in _EXPORT_SKIP:
                continue
            p = os.path.join(dp, fn)
            add(os.path.relpath(p, pd), p)             # a symlinked file is archived by its content (add() needs a regular file)
    try:                                           # rule files listed in default.config_files that live outside the project dir
        doc, _ex = cfgmod._rt_map(os.path.join(pd, "main.yml"), None)
        for p in cfgmod._rule_files(pd, cfgmod._plain(doc), []):
            if os.path.commonpath([pd, p]) != pd:
                add(os.path.join("external", os.path.basename(os.path.dirname(p)) + "-" + os.path.basename(p)), p)
    except (cfgmod.ConfigError, ValueError, OSError):
        pass
    extra: List[Tuple[str, bytes]] = []            # projects.yml: enabled flags, default project, console title/language/theme
    try:                                           # the legacy console login (web.auth) is an account: never exported
        import yaml
        reg = cfgmod._plain(projmod.load(ctx.projects_file, create=False))
        if isinstance(reg.get("web"), dict):
            reg["web"].pop("auth", None)
        extra.append(("projects.yml", yaml.safe_dump(reg, sort_keys=False, allow_unicode=True).encode("utf-8")))
    except Exception:
        pass
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(ctx.now()))
    top = "%s-config-%s" % (ctx.name, stamp)
    manifest = ("alm configuration export\nproject: %s\nversion: %s\ncreated: %s\n\nfiles:\n%s\n\n"
                "NOT included: the state database (alert state, events, users, query tokens).\n"
                "WARNING: notify.yml and main.yml can hold bot tokens and datasource credentials. Keep this archive private.\n"
                "projects.yml (project registry, no console login) goes to <config dir>/, the other files to <config dir>/%s/.\n"
                % (ctx.name, __version__, fmt_ts(ctx.now()), "\n".join("  " + a for a in [e[0] for e in extra] + [a for a, _p in entries]),
                   ctx.name))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        mi = tarfile.TarInfo(top + "/MANIFEST.txt")
        mb = manifest.encode("utf-8")
        mi.size, mi.mtime, mi.mode = len(mb), int(ctx.now()), 0o600
        tf.addfile(mi, io.BytesIO(mb))
        for arc, data in extra:
            ti = tarfile.TarInfo(top + "/" + arc)
            ti.size, ti.mtime, ti.mode = len(data), int(ctx.now()), 0o600
            tf.addfile(ti, io.BytesIO(data))
        for arc, p in entries:
            with open(p, "rb") as f:
                data = f.read()
            ti = tarfile.TarInfo(top + "/" + arc.replace(os.sep, "/"))
            ti.size, ti.mtime, ti.mode = len(data), int(os.path.getmtime(p)), 0o600
            tf.addfile(ti, io.BytesIO(data))
    return top + ".tar.gz", buf.getvalue()


_IMPORT_MAX_FILE = 1024 * 1024
_IMPORT_MAX_TOTAL = 8 * 1024 * 1024
_IMPORT_MAX_FILES = 300


def config_import(ctx, data, dry=True) -> Dict[str, Any]:
    """Restore a config_export() archive into THIS project: main.yml, notify.yml and the rule files replace the current ones (a backup
    of everything that changes goes to <project>/.backup), the console options (title, language, theme) of projects.yml are applied.
    Which projects are enabled / the default project are NOT touched, and neither is the database. dry=True only reports."""
    import io
    import tarfile
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise _err("invalid", "no file received")
    raw: Dict[str, bytes] = {}
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(bytes(data)), mode="r:gz") as tf:
            seen_members = 0
            for m in tf:                                   # headers are checked BEFORE any data is read: a gzip bomb stops here
                seen_members += 1
                if len(raw) >= _IMPORT_MAX_FILES or seen_members > 4 * _IMPORT_MAX_FILES:
                    raise _err("invalid", "the archive has too many files")
                if not m.isfile():
                    continue
                if m.size > _IMPORT_MAX_FILE or total + m.size > _IMPORT_MAX_TOTAL:
                    raise _err("invalid", "the archive is too large (file %s)" % m.name[:80])
                parts = [p for p in m.name.replace("\\", "/").split("/") if p not in ("", ".")]
                if m.name.startswith("/") or ".." in parts or not parts:
                    raise _err("invalid", "refused file name %r in the archive" % m.name[:80])
                f = tf.extractfile(m)
                if f is None:
                    continue
                total += m.size
                raw["/".join(parts)] = f.read(m.size + 1)[:m.size]
    except (tarfile.TarError, EOFError, OSError) as e:
        raise _err("invalid", "not a valid .tar.gz file (%s)" % str(e)[:100])
    mains = sorted((k for k in raw if k == "main.yml" or k.endswith("/main.yml")), key=lambda k: k.count("/"))
    if not mains or mains[0].count("/") > 1:
        raise _err("invalid", "the archive has no main.yml (is it an export of this tool?)")
    prefix = mains[0][:-len("main.yml")]
    files: Dict[str, str] = {}
    skipped: List[str] = []
    registry = None
    manifest_project = ""
    for k, b in sorted(raw.items()):
        if not k.startswith(prefix):
            skipped.append(k)
            continue
        rel = k[len(prefix):]
        if rel == "MANIFEST.txt":
            mm = re.search(r"^project:\s*(\S+)", b.decode("utf-8", "replace"), re.M)
            manifest_project = mm.group(1) if mm else ""
            continue
        if rel == "projects.yml":
            registry = b
            continue
        if rel.startswith("external/") or not re.search(r"\.ya?ml$", rel):
            skipped.append(rel)
            continue
        try:
            text = b.decode("utf-8")
        except UnicodeDecodeError:
            raise _err("invalid", "%s is not UTF-8 text" % rel)
        _check_yaml_aliases(text)
        files[rel] = text
    try:
        res = cfgmod.import_files(ctx.dir, files, dry=bool(dry))
    except cfgmod.ConfigError as e:
        raise _cfg_error(e)
    web = None
    if registry:
        try:
            import yaml
            w = (yaml.safe_load(registry) or {}).get("web")
            if isinstance(w, dict):
                web = {k: w.get(k) for k in ("title", "language", "theme") if w.get(k)}
        except Exception:
            web = None
    res.update({"skipped": skipped, "project_in_archive": manifest_project, "console": web or {}})
    if not dry:
        if web:
            try:
                projmod.set_web(path=ctx.projects_file, **web)
            except ValueError as e:
                res["skipped"].append("projects.yml (%s)" % e)
                res["console"] = {}
        _post_reload(ctx)
    return res


_DEFAULT_MAIN = """## Default configuration (restored). Add datasources and notify.yml receivers, then enable the rule.
default:
  rule_defaults:
    for: 2m
    every: 30s
    notify: ''

datasources: {}
"""
_DEFAULT_NOTIFY = """## channels -> receivers -> groups. Rules refer to a group or receiver name.
channels: {}
receivers: {}
groups: {}
contacts: {}
"""
_DEFAULT_RULES = """# The one built-in rule: a target that Prometheus cannot scrape (`up` is 0).
# It is disabled until a receiver exists: set `notify:` to one, then enable it.
rules:
  - id: node-down
    title: Target down
    enable: false
    query: up
    states:
      "0": down
      "1": up
    bad:
      "0": critical
    for: 3m
    every: 30s
    groups: .*
    on_absent:
      mode: nodata
      expire: 1d
    notify: ''
    message: "{{ labels.instance }} is {{ state }} (scrape failed)"
"""


def config_reset(ctx, dry=True) -> Dict[str, Any]:
    """Put THIS project back to a factory configuration: default settings, no datasources, empty notify.yml, and a single (disabled)
    `up` rule; every other rule file is removed (backed up in <project>/.backup). Also clears the alert state (baseline included),
    and this project's engine log. The console options (shared by all projects), users, query tokens and which projects are enabled are untouched; the project
    keeps its name (the database and log names derive from it). dry=True only reports."""
    files = {"main.yml": _DEFAULT_MAIN, "notify.yml": _DEFAULT_NOTIFY, "rules/common.yml": _DEFAULT_RULES}
    try:
        res = cfgmod.import_files(ctx.dir, files, dry=bool(dry))
    except cfgmod.ConfigError as e:
        raise _cfg_error(e)
    lf = log_file(ctx, "engine")
    res["log_cleared"] = [p for p in (lf, lf + ".1") if os.path.exists(p)]
    if dry:
        return res
    cleared = []
    for p in res["log_cleared"]:
        try:
            if p == lf:
                os.truncate(p, 0)                       # the engine appends: it keeps writing at the new end
            else:
                os.remove(p)
            cleared.append(p)
        except OSError:
            pass
    res["log_cleared"] = cleared
    _post_reload(ctx)                                   # the reload row goes first: state_reset then runs against the NEW (default) rules
    res["state_cleared"] = False
    if ctx.engine_alive() or _engine_lock_held(ctx):    # a stale heartbeat is not proof the engine is gone: only the lock is
        try:
            r = _control(ctx, "state_reset", {"rule": None}, True)
            res["state_cleared"] = r.get("status") == "done"       # honest: only when the engine really applied it
            if not res["state_cleared"]:
                res["state_reset_queued"] = True                    # the engine will apply it when it next polls
        except Exception as e:
            res["state_reset_error"] = scrub(str(e))[:200]
    elif os.path.exists(ctx.db_file):                   # no engine process (lock free): nobody else writes the state, clear it directly
        try:
            db = ctx.db_rw()
            db.x("DELETE FROM series")
            db.x("DELETE FROM traces")
            db.prune_acks()
            db.x("DELETE FROM baseline")
            res["state_cleared"] = True
        except sqlite3.Error:
            pass
    return res


def db_prune_history(ctx, before=None, older=None, dry=True) -> Dict[str, Any]:
    """Delete endpoint switch history older than a time. History is otherwise kept forever. Dry run by default."""
    now = ctx.now()
    if (before in (None, "")) == (older in (None, "")):
        raise _err("invalid", "give exactly one of before (date) or older (duration like 90d)")
    if before not in (None, ""):
        cutoff = _absolute_when(before, now, "before")
    else:
        try:
            cutoff = now - parse_age(older)
        except (ValueError, TypeError):
            raise _err("invalid", "older %r is not a duration (use e.g. 90d)" % (older,))
    if cutoff > now:
        raise _err("invalid", "cutoff is in the future (a prune must never delete recent history)")
    if dry:                                           # a dry run must never create a missing database
        ro = ctx.try_db_ro()
        n = ro.q1("SELECT COUNT(*) FROM endpoint_events WHERE ts<?", (cutoff,))[0] if ro is not None else 0
        return {"cutoff": cutoff, "matched": n, "deleted": 0, "dry": True}
    db = ctx.db_rw()
    n = db.q1("SELECT COUNT(*) FROM endpoint_events WHERE ts<?", (cutoff,))[0]
    if not dry and n:
        db.prune_endpoint_events(cutoff)
    return {"cutoff": cutoff, "matched": n, "deleted": 0 if dry else n, "dry": bool(dry)}


def db_vacuum(ctx) -> Dict[str, Any]:
    if ctx.engine_alive():                            # the engine is the only writer: ask it (a long VACUUM here would lock it out)
        r = _control(ctx, "db_vacuum", {}, True)
        res = (r or {}).get("result") or {}
        if isinstance(res, dict) and "before" in res:
            return {"before": res["before"], "after": res["after"]}
        raise _err("unavailable", "the engine did not confirm the vacuum: %s" % (res,))
    db = ctx.db_rw()
    before = os.path.getsize(db.path)
    try:
        db.vacuum()
    except sqlite3.Error as e:
        raise _err("unavailable", "vacuum failed (is the engine writing? retry): %s" % e)
    return {"before": before, "after": os.path.getsize(db.path)}


# ======================================================================================
# status / health
# ======================================================================================

def _ep_role_counts(ds, now) -> Dict[str, int]:
    c = {"groups": 0, "endpoints": 0, "active": 0, "standby": 0, "cooldown": 0, "maintenance": 0, "nodata": 0}
    for g, sg in (ds or {}).items():
        c["groups"] += 1
        for e in sg.get("endpoints") or []:
            c["endpoints"] += 1
            if e.get("maintenance") or (e.get("disabled_until") and e["disabled_until"] > now):
                c["maintenance"] += 1
            elif e.get("name") == sg.get("leader"):
                c["active"] += 1
            elif e.get("state") == "down":
                c["cooldown"] += 1
            elif (e.get("nodata_n") or 0) > 0:
                c["nodata"] += 1
            else:
                c["standby"] += 1
    return c


def _loop_stats(db) -> Dict[str, Any]:
    if db is None:
        return {}
    try:
        rows = db.recent_loops(100)
    except sqlite3.Error:
        return {}
    durs = [r["dur"] for r in rows if r["dur"] is not None]
    return {"p95_s": _pctl(durs, 0.95), "max_s": max(durs) if durs else None, "n": len(durs)}


def status(ctx) -> Dict[str, Any]:
    st = ctx.engine_status() or {}
    now = ctx.now()
    alive = ctx.engine_alive()
    age = ctx.heartbeat_age()
    project = ctx.project_or_none()
    db = ctx.try_db_ro()
    loop = dict(st.get("loop") or {})
    loop.update(_loop_stats(db))
    rows = _all_series(db) if db is not None else []
    held = _held_map(project, rows)
    al = {"firing": 0, "critical": 0, "warning": 0, "pending": 0, "nodata": 0, "inhibited": len(held), "silenced": 0, "quiet": 0}
    for r in rows:
        if r["state"] in ("firing", "pending", "nodata"):
            al[r["state"]] += 1
        if r["state"] == "firing" and r["sev"] in ("critical", "warning"):
            al[r["sev"]] += 1
        if r["quiet"] and r["state"] != "closed":
            al["quiet"] += 1
    al["silenced"] = al["quiet"]
    acked = _live_acks(db, now)                                 # known alerts do not count as work to do (nav badge, KPIs)
    for a in acked.values():
        if a["state"] in ("firing", "pending", "nodata"):
            al[a["state"]] = max(0, al[a["state"]] - 1)
        if a["state"] == "firing" and a["sev"] in ("critical", "warning"):
            al[a["sev"]] = max(0, al[a["sev"]] - 1)
    al["acked"] = len(acked)
    if rows or not st:
        pass
    else:
        al.update({k: (st.get("alerts") or {}).get(k, 0) for k in ("firing", "critical", "warning", "pending", "nodata", "quiet")})
    ds = st.get("ds") or {}
    data = _ep_role_counts(ds, now)
    if not ds and project is not None:
        data["groups"] = len(project.datasources)
        data["endpoints"] = sum(len(v) for v in project.datasources.values())
    nrules = {"enabled": 0, "disabled": 0, "total": 0}
    if project is not None:
        nrules = {"enabled": sum(1 for r in project.rules if r.enable), "disabled": sum(1 for r in project.rules if not r.enable), "total": len(project.rules)}
    tg = {}
    try:
        tg = targets(ctx) if db is not None else {}
    except ServiceError:
        tg = {}
    h = health(ctx, _prefetched={"st": st, "alive": alive, "age": age, "project": project, "loop": loop, "rows": rows, "targets": tg})
    return {"project": ctx.name,
            "engine": {"alive": alive, "pid": st.get("pid") if alive else None, "up_s": (now - st["started"]) if alive and st.get("started") else None,
                       "version": st.get("version") or __version__, "paused": bool(st.get("paused")), "heartbeat_age_s": age,
                       "interval": st.get("interval") or (project.settings.get("interval") if project else None), "cfg_error": st.get("cfg_error")},
            "loop": loop, "sender": st.get("notifier") or {}, "data": data, "rules": nrules, "alerts": al,
            "targets": {"total": tg.get("total", 0), "up": tg.get("up", 0), "source": tg.get("source", "none")} if tg else {},
            "health": {"status": h["status"], "checks": h["checks"]}}


_TG_HIST: Dict[str, List[Tuple[float, int, int, int]]] = {}       # project -> [(ts, failed, sent, rate_limited)] health() snapshots, last 15 min
_TG_WINDOW_S = 900


def _tg_window(ctx, ns, now, started=None) -> Tuple[int, int, int]:
    """(failed, sent, rate_limited) over the last 15 minutes. The notifier's own sent_15m/failed_15m/rate_limited_15m win when present;
    otherwise the delta between health() snapshots kept in memory (lifetime counters would flag an old, long-fixed outage forever)."""
    if all(k in ns for k in ("sent_15m", "failed_15m", "rate_limited_15m")):
        return int(ns["failed_15m"] or 0), int(ns["sent_15m"] or 0), int(ns["rate_limited_15m"] or 0)
    cur = (int(ns.get("failed") or 0), int(ns.get("sent") or 0), int(ns.get("rate_limited") or 0))
    key = str(getattr(ctx, "name", "") or ctx.db_file)
    with _SER_LOCK:
        hist = [h for h in _TG_HIST.get(key, []) if 0 <= now - h[0] <= _TG_WINDOW_S]
        base = hist[0] if hist else None
        if base is not None and any(c < b for c, b in zip(cur, base[1:])):       # engine restarted: counters went back to zero
            hist, base = [], None
        if not hist or now - hist[-1][0] >= 5:
            hist.append((now,) + cur)
        _TG_HIST[key] = hist[-200:]
    if base is None:                                  # first snapshot: the lifetime counters ARE the window only for a young engine
        try:
            young = now - float(started) <= _TG_WINDOW_S
        except (TypeError, ValueError):
            young = False
        return cur if young else (0, 0, 0)
    return cur[0] - base[1], cur[1] - base[2], cur[2] - base[3]


def health(ctx, _prefetched=None) -> Dict[str, Any]:
    pf = _prefetched or {}
    st = pf["st"] if "st" in pf else (ctx.engine_status() or {})
    alive = pf["alive"] if "alive" in pf else ctx.engine_alive()
    age = pf["age"] if "age" in pf else ctx.heartbeat_age()
    project = pf["project"] if "project" in pf else ctx.project_or_none()
    checks: List[Dict[str, Any]] = []
    now = ctx.now()

    def add(code, sev, summary, detail=None):
        checks.append({"code": code, "severity": sev, "summary": summary, "detail": list(detail or [])})
    interval = float(st.get("interval") or (project.settings.get("interval") if project else 30) or 30)
    db = ctx.try_db_ro()
    if db is None:
        if os.path.exists(ctx.db_file):
            add("STATE_DB_ERROR", "ERR", "cannot open the state database", [ctx.db_file])
        add("ENGINE_DOWN", "ERR", "engine is not running (no state database yet)", ["start it: alm engine run  (or alm supervisor)"])
    else:
        try:
            db.q1("SELECT 1 FROM meta LIMIT 1")
        except sqlite3.Error as e:
            add("STATE_DB_ERROR", "ERR", "state database is not readable", [str(e)])
        if age is None or not st:
            add("ENGINE_DOWN", "ERR", "engine is not running (no heartbeat)", ["start it: alm engine run  (or alm supervisor)"])
        elif not alive:
            add("ENGINE_STALLED", "ERR", "engine heartbeat is %ds old (limit %ds)" % (age, HEARTBEAT_FACTOR * interval),
                ["pid %s may be hung; the supervisor restarts it, or kill and start it again" % st.get("pid")])
    if alive:
        lp = pf.get("loop") or (st.get("loop") or {})
        dur = (st.get("loop") or {}).get("dur")
        if dur is not None and dur > interval:
            add("LOOP_OVERRUN", "WRN", "last loop took %.1fs, longer than the %ds interval" % (dur, interval),
                ["reduce queries (rule every:), raise datasource_policy.max_workers or split the project"])
        if st.get("paused"):
            add("ENGINE_PAUSED", "WRN", "sending is paused (rules still evaluate)", ["resume: alm engine resume"])
        if st.get("cfg_error"):
            add("CONFIG_RELOAD_FAILED", "WRN", "config on disk is invalid; engine runs the previous config", [str(st["cfg_error"])[:300]])
        te = st.get("tick_errors")
        if isinstance(te, int) and not isinstance(te, bool) and te > 0:
            add("ENGINE_DEGRADED", "WRN", "engine loop failed %d tick(s) in a row" % te, ["see the engine log: alm logs --source engine"])
        down, degraded, maint = [], [], []
        for g, sg in (st.get("ds") or {}).items():
            eps = sg.get("endpoints") or []
            if not sg.get("leader") and eps:
                down.append(g)
            bad = [e for e in eps if e.get("state") == "down" and not e.get("maintenance")]
            if bad:
                degraded.append((g, bad, len(eps)))
            for e in eps:
                if e.get("maintenance") or (e.get("disabled_until") and e["disabled_until"] > now):
                    maint.append("%s %s until %s" % (g, e.get("name"), fmt_ts(e.get("disabled_until"))))
        if down:
            add("DS_GROUP_DOWN", "ERR", "%d datasource group(s) have no usable endpoint: %s" % (len(down), ", ".join(down)),
                ["rules of these groups are not evaluated (state is kept)"])
        for g, bad, n in degraded:
            if g in down:
                continue
            add("DS_GROUP_DEGRADED", "WRN", "%s has %d/%d endpoints down" % (g, len(bad), n),
                ["%s  %s (%s fails)" % (e.get("name"), e.get("last_err") or "down", e.get("fails")) for e in bad])
        if maint:
            add("DS_MAINTENANCE", "INF", "%d endpoint(s) in maintenance" % len(maint), maint)
        missing = []
        for g, sg in (st.get("ds") or {}).items():
            ld = sg.get("leader")
            le = [e for e in (sg.get("endpoints") or []) if e.get("name") == ld]
            if le and (le[0].get("canary_total") or 0) and (le[0].get("canary_ok") or 0) < le[0]["canary_total"]:
                missing.append("%s: leader %s passes %s/%s canary queries" % (g, ld, le[0].get("canary_ok"), le[0]["canary_total"]))
        if missing:
            add("DS_DATA_MISSING", "WRN", "%d group(s) have no replica with all metrics (best one is used)" % len(missing), missing)
        capped = sorted(st.get("rule_capped") or [])
        if capped:
            add("RULE_SERIES_CAPPED", "WRN", "%d rule(s) hit the series limit (extra series are ignored): %s" % (len(capped), ", ".join(capped)),
                ["raise datasource_policy.max_series or the rule's max_series, or aggregate in the query"])
        re_ = {k: v for k, v in (st.get("rule_errors") or {}).items() if v >= RULE_FAIL_LOOPS}
        for rid, n in sorted(re_.items()):
            detail = []
            r = project.rule(rid) if project else None
            if db is not None:
                e = db.q1("SELECT message FROM events WHERE kind='rule_error' AND rule_id=? ORDER BY id DESC LIMIT 1", (rid,))
                if e and e[0]:
                    detail.append(e[0])
            if r is not None:
                detail.append("file: %s:%s   fix then: alm rule lint" % (r.file, r.line))
            add("RULE_QUERY_FAILING", "WRN", "rule %s: query rejected for %d loops (%s)" % (rid, n, fmt_duration(n * interval)), detail)
        ns = st.get("notifier") or {}
        qmax = int(((project.settings.get("msg") or {}) if project else {}).get("queue_max_size", 1000)) or 1000
        if (ns.get("queued") or 0) > qmax * 0.5:
            add("TG_QUEUE_BACKLOG", "WRN", "send queue is at %d/%d" % (ns.get("queued", 0), qmax), ["check Telegram reachability and per_chat_rate"])
        failed, sent, rl = _tg_window(ctx, ns, now, st.get("started"))
        if failed >= 5 and failed >= sent:
            add("TG_SEND_FAILING", "ERR", "sending keeps failing (%d failed, %d sent in 15 min)" % (failed, sent), [scrub(ns.get("last_error", "") or "")])
        elif rl >= 10:
            add("TG_SEND_FAILING", "WRN", "Telegram is rate limiting us (%d x 429 in 15 min)" % rl, ["lower msg.per_chat_rate or use more chats"])
    elif st.get("cfg_error"):
        add("CONFIG_RELOAD_FAILED", "WRN", "config on disk is invalid", [str(st["cfg_error"])[:300]])
    if project is None:
        try:
            ctx.project()
        except ServiceError as e:
            if not any(c["code"] == "CONFIG_RELOAD_FAILED" for c in checks):
                add("CONFIG_RELOAD_FAILED", "WRN", "config on disk is invalid", [str(x)[:300] for x in (e.details or [e.message])][:5])
    rows = pf["rows"] if "rows" in pf else (_all_series(db) if db is not None else [])
    nodata = sum(1 for r in rows if r["state"] == "nodata")
    if nodata:
        add("ALERTS_NODATA", "INF", "%d alert(s) in No data state" % nodata, ["alm alert list --nodata"])
    tg = pf["targets"] if "targets" in pf else (targets(ctx) if db is not None else {})
    if tg and tg.get("summary"):
        down_t = sum(s["down"] for s in tg["summary"])
        if down_t:
            add("TARGETS_DOWN", "INF", "%d scrape target(s) down" % down_t, ["alm target list --down"])
        unw = [c["job"] for c in tg.get("coverage", []) if c["watched"] is False]
        if unw:
            add("TARGET_JOB_UNWATCHED", "WRN", "%d scrape job(s) without a parent rule: %s" % (len(unw), ", ".join(unw)), ["alm target coverage"])
    order = {"ERR": 0, "WRN": 1, "INF": 2}
    checks.sort(key=lambda c: order[c["severity"]])
    sev = {c["severity"] for c in checks}
    return {"status": "HEALTH_ERR" if "ERR" in sev else ("HEALTH_WARN" if "WRN" in sev else "HEALTH_OK"), "checks": checks}
