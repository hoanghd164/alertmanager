"""Project configuration: loading, validation, lint and safe writers (CONFIG module).

A project is a directory ``config/<project>/``::

    main.yml      settings (``default:``), ``datasources:``, optional inline ``rules:``
    rules/*.yml   rule files (or the files listed in ``default.config_files``)
    notify.yml    channels / receivers / groups / contacts

Public API
    load_project(project_dir) -> Project           raises ConfigError (all problems at once)
    lint(project) -> (errors, warnings)            semantic checks on a loaded project
    default_settings() -> dict                     every setting with its default (commented)
    Rule / StateSpec / Override / EndpointSpec / NotifyConfig / Project
    write_rule / delete_rule / set_rule_enabled / write_notify / write_settings /
    write_datasources / dump_rule_yaml             ruamel round-trip, atomic, backup, flock
    signature(project_dir) -> tuple                (path, mtime_ns, size) tuples for hot reload
"""
from __future__ import annotations

import copy
import datetime as _dt
import fcntl
import http
import io
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import yaml

from .util import atomic_write, parse_duration

# --------------------------------------------------------------------------------------
# constants
# --------------------------------------------------------------------------------------

SEVERITIES = ("info", "warning", "error", "critical")
SEV_RANK = {s: i for i, s in enumerate(SEVERITIES)}
WHEN_OPS = (">", ">=", "<", "<=")
BAND_MODES = ("up_only", "improving", "both")
ABSENT_MODES = ("nodata", "resolve")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")          # receiver/group/channel names
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}\.ya?ml$")   # rule file base names
SHARED_DIR = "shared"                                                # ../shared/x.yml is allowed
FAR_FUTURE = 253402300799.0                                          # `maintenance: true`

# keys a rule may carry (anything else -> lint warning, typo catcher)
RULE_KEYS = ("id", "title", "enable", "query", "when", "levels", "unit", "hysteresis", "states", "bad",
             "for", "repeat", "every", "groups", "on_absent", "depends_on", "match_on", "notify",
             "contacts", "runbook", "message", "resolved_message", "drop_labels", "rename_labels",
             "overrides", "band_change", "max_series")
# rule keys that may be given a default in main.yml `rule_defaults`
DEFAULTABLE = ("for", "repeat", "every", "groups", "on_absent", "notify", "contacts", "runbook",
               "drop_labels", "rename_labels", "band_change", "max_series", "hysteresis",
               "message", "resolved_message")
PLACEHOLDERS = ("value", "unit", "state", "labels", "rule", "group", "title", "severity",
                "duration", "flaps", "band", "endpoint")

# channel types: name -> implemented?
CHANNEL_TYPES = {"telegram": True, "slack": False, "email": False, "webhook": False,
                 "discord": False, "teams": False}


class ConfigError(Exception):
    """Raised with ALL problems found (``.problems``, list of strings)."""

    def __init__(self, problems):
        if isinstance(problems, str):
            problems = [problems]
        self.problems = list(problems)
        Exception.__init__(self, "%d config problem(s):\n  - %s" % (len(self.problems), "\n  - ".join(self.problems)))


# --------------------------------------------------------------------------------------
# defaults
# --------------------------------------------------------------------------------------

def default_settings() -> Dict[str, Any]:
    """Return a fresh copy of every ``default:`` setting of main.yml with its default value."""
    return {
        # minimum engine tick in seconds (a rule's `every` cannot run faster than this)
        "interval": 30,
        # on the first evaluation of (rule, group) existing alerts are recorded silently when true
        "startup": {"silence_existing": True},
        # which band changes of an open alert are announced: up_only | improving | both
        "notify_band_change": "up_only",
        # flapping protection: reopen counting window, reopens before muting, mute duration (seconds)
        "flapping": {"window_seconds": 600, "max_reopens": 3, "mute_seconds": 1800},
        # more than `threshold` same rule/kind/severity/receiver messages in a loop -> one digest of max_items lines
        "digest": {"threshold": 5, "max_items": 20},
        # message delivery: master switch, telegram text format (markdown|html|text), queue bounds
        # (size, max age in seconds), sender threads, per-chat messages per minute
        "msg": {"send_msg": True, "form_msg": "markdown", "queue_max_size": 1000,
                "queue_max_age_seconds": 900, "telegram_workers": 8, "per_chat_rate": 20},
        # optional HTTP proxy used to reach Telegram (ipaddr/port are used when enable is true)
        "telegram_proxies": {"enable": False, "ipaddr": "x", "port": 3128},
        # Telegram Bot API base (tests point it at a local fake server)
        "telegram_api_base": "https://api.telegram.org",
        # datasource health/failover policy (durations accept 15s, 5m, ...)
        "datasource_policy": {
            "timeout_seconds": 5,          # HTTP timeout per request
            "max_workers": 16,             # fetch/probe thread pool size
            "probe_interval": "15s",       # health probe period
            "promote_after": 3,            # consecutive good probes before a better endpoint takes over
            "promote_min_seconds": 120,    # ... and it must have been healthy at least this long
            "unhealthy_after": 2,          # consecutive failed probes -> unhealthy
            "nodata_after": 2,             # consecutive canary-empty probes -> nodata
            "latency_ratio": 2.0,          # leader is slow when ewma latency > ratio x best alternative
            "latency_min_diff_ms": 200,    # ... and slower by at least this many ms
            "latency_for": "5m",           # ... for at least this long
            "min_active_seconds": 600,     # minimum time a leader is kept before a latency switch
            "failover_grace_loops": 2,     # loops after a switch in which absent/nodata is not counted
            "max_series": 200000,          # per-query series cap (truncate + flag beyond)
            "proxies": {"enable": False},  # proxy for Prometheus queries
        },
        # notify name (receiver or group) for "Datasource switched/down" messages ('' = nobody)
        "datasource_notify": "",
        # periodic heartbeat message at the HH:MM times below, sent to `notify`
        "healthcheck": {"enable": True, "schedules": ["08:00", "23:00"], "notify": ""},
        # logging: directory, level, rotation (size), max file MB, kept backups, also log to console
        "logging": {"dir": "log", "level": "info", "rotate": "size", "max_mb": 10, "backups": 7, "console": True},
        # SQLite state database; `<project>` is replaced by the project name
        "database": {"path": "db/<project>.sqlite"},
        # rule files relative to the project dir (`../shared/x.yml` allowed); [] = every rules/*.yml
        "config_files": [],
        # values a rule inherits when it does not set the key itself
        "rule_defaults": {
            "for": "2m",                   # pending time before firing
            "every": "30s",                # evaluation period
            "repeat": 0,                   # reminder period (0 = off)
            "notify": "",                  # receiver/group name, or {default:, warning:, critical:}
            "contacts": [],                # mentioned in the message (@user or a name from notify.yml contacts)
            "groups": ".*",                # regex (full match) over datasource group names
            "drop_labels": ["job", "instance", "prometheus", "prometheus_replica", "__replica__"],
            "on_absent": {"mode": "nodata", "expire": "24h"},   # series vanished: nodata | resolve
        },
    }


def _deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


# --------------------------------------------------------------------------------------
# YAML reading (pyyaml, with line numbers and duplicate key detection)
# --------------------------------------------------------------------------------------

class LDict(dict):
    """dict that remembers the 1-based line where it starts in the YAML file."""
    line = 0


class _Loader(yaml.SafeLoader):
    def __init__(self, stream):
        yaml.SafeLoader.__init__(self, stream)
        self.dup_keys = []


def _construct_map(loader, node):
    loader.flatten_mapping(node)
    d = LDict()
    d.line = node.start_mark.line + 1
    for knode, vnode in node.value:
        k = loader.construct_object(knode, deep=True)
        try:
            hash(k)
        except TypeError:
            raise yaml.constructor.ConstructorError(None, None, "unhashable key", knode.start_mark)
        if k in d:
            loader.dup_keys.append((k, knode.start_mark.line + 1))
        d[k] = loader.construct_object(vnode, deep=True)
    return d


_Loader.add_constructor("tag:yaml.org,2002:map", _construct_map)


def _read_text(path, overlay=None):
    path = os.path.abspath(path)
    if overlay and path in overlay:
        return overlay[path]
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None


def _load_yaml(path, rel, errors, overlay=None, required=True):
    """Parse a YAML file into plain data. Problems are appended to `errors`; returns None on failure."""
    text = _read_text(path, overlay)
    if text is None:
        if required:
            errors.append("%s: file not found" % rel)
        return None
    ld = _Loader(text)
    try:
        data = ld.get_single_data()
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = ":%d" % (mark.line + 1) if mark else ""
        errors.append("%s%s: YAML syntax error: %s" % (rel, where, getattr(e, "problem", None) or e))
        return None
    finally:
        ld.dispose()
    for k, line in ld.dup_keys:
        errors.append("%s:%d: duplicate key %r" % (rel, line, k))
    return {} if data is None else data


# --------------------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------------------

def fmt_num(x) -> str:
    """75.0 -> '75', 0.5 -> '0.5' (band keys)."""
    try:
        f = float(x)
    except (TypeError, ValueError):
        return str(x)
    return str(int(f)) if f == int(f) and abs(f) < 1e15 else repr(f)


def _num(x, what="value"):
    if isinstance(x, bool):
        raise ValueError("%s %r must be a number" % (what, x))
    if isinstance(x, (int, float)):
        return float(x)
    try:
        return float(str(x).strip())
    except ValueError:
        raise ValueError("%s %r is not a number" % (what, x))


def _dur_str(sec: int):
    sec = int(sec)
    if sec == 0:
        return 0
    for u, size in (("w", 604800), ("d", 86400), ("h", 3600), ("m", 60)):
        if sec % size == 0:
            return "%d%s" % (sec // size, u)
    return "%ds" % sec


def _dur(v, what, errs, default=0):
    try:
        n = parse_duration(v, default)
    except ValueError as e:
        errs.append("%s: %s" % (what, e))
        return default
    if n < 0:
        errs.append("%s: duration must not be negative" % what)
        return default
    return n


def _str_list(v, what, errs):
    if v is None:
        return []
    if isinstance(v, str):
        return [v]
    if isinstance(v, (list, tuple)):
        out = []
        for x in v:
            if isinstance(x, (dict, list)) or x is None:
                errs.append("%s: items must be strings (got %r)" % (what, x))
            else:
                out.append(str(x))
        return out
    errs.append("%s: must be a list of strings (got %r)" % (what, v))
    return []


def _loc(file, line):
    return " [%s:%d]" % (file, line) if file and line else (" [%s]" % file if file else "")


_LOC_RE = re.compile(r"\s\[[^\]]*\]$")


def _strip_loc(msg):
    return _LOC_RE.sub("", msg)


# --------------------------------------------------------------------------------------
# rule model
# --------------------------------------------------------------------------------------

@dataclass
class StateSpec:
    """One state of a `states` rule. sev None = OK state. Matches lo <= value <= hi."""
    key: str                      # '0', '404', '4xx', '200-299'
    name: str
    sev: Optional[str]
    lo: float
    hi: float

    def matches(self, v) -> bool:
        return self.lo <= v <= self.hi

    @property
    def is_range(self) -> bool:
        return self.lo != self.hi or "x" in self.key or "-" in self.key[1:]


@dataclass
class Override:
    """Different levels for series whose labels match (label -> regex, full match)."""
    match: Dict[str, str]
    levels: List[Tuple[float, str]]
    unit: Optional[str] = None
    hysteresis: Optional[float] = None


@dataclass
class Rule:
    id: str
    title: str = ""
    enable: bool = True
    query: str = ""
    when: str = ">="
    levels: List[Tuple[float, str]] = field(default_factory=list)
    unit: Optional[str] = None
    hysteresis: float = 0.0
    states: List[StateSpec] = field(default_factory=list)
    states_http: bool = False                        # `states: http` was used (specs already expanded)
    states_src: Dict[str, str] = field(default_factory=dict)   # explicit states as written (to_dict)
    bad_src: Dict[str, str] = field(default_factory=dict)      # bad as written, key -> severity
    for_s: int = 0
    repeat_s: int = 0
    every_s: int = 30
    groups: str = ".*"
    on_absent: str = "nodata"
    nodata_expire_s: int = 86400
    depends_on: List[str] = field(default_factory=list)
    match_on: List[str] = field(default_factory=list)
    notify: Dict[str, str] = field(default_factory=dict)       # {'default': name, 'warning'?: name, ...}
    contacts: List[str] = field(default_factory=list)
    runbook: str = ""
    message: str = ""
    resolved_message: str = ""                       # '' = same as message
    drop_labels: List[str] = field(default_factory=list)
    rename_labels: Dict[str, str] = field(default_factory=dict)
    overrides: List[Override] = field(default_factory=list)
    band_change: Optional[str] = None                # None = settings.notify_band_change
    max_series: Optional[int] = None                 # None = datasource_policy.max_series
    file: str = field(default="", compare=False)
    line: int = field(default=0, compare=False)
    unknown_keys: List[str] = field(default_factory=list, compare=False)

    # -- helpers ---------------------------------------------------------------------
    @property
    def kind(self) -> str:
        return "states" if (self.states or self.states_src or self.states_http) else "levels"

    @property
    def bands(self) -> List[Tuple[str, str, str]]:
        """(key, sev, name) of every alerting band, ordered from least to most severe."""
        out = []
        if self.kind == "states":
            for s in self.states:
                if s.sev:
                    out.append((s.key, s.sev, s.name))
            out.sort(key=lambda b: SEV_RANK.get(b[1], 0))
        else:
            lv = sorted(self.levels, key=lambda x: x[0], reverse=self.when in ("<", "<="))
            out = [(fmt_num(t), s, fmt_num(t)) for t, s in lv]
        return out

    def route_name(self, severity: str) -> str:
        """Notify name (group or receiver) for a severity: per-severity entry, else `default`, else ''."""
        return self.notify.get(severity) or self.notify.get("default") or ""

    # -- (de)serialisation ------------------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        """Fully resolved v2 dict (every default filled in). from_dict(to_dict()) == self."""
        d: Dict[str, Any] = {"id": self.id, "title": self.title, "enable": self.enable, "query": self.query}
        if self.kind == "states":
            if self.states_http:
                if self.states_src:
                    st = {"http": True}
                    st.update(self.states_src)
                    d["states"] = st
                else:
                    d["states"] = "http"
            else:
                d["states"] = dict(self.states_src)
            d["bad"] = dict(self.bad_src)
        else:
            d["when"] = self.when
            d["levels"] = {_numkey(t): s for t, s in self.levels}
            d["unit"] = self.unit
            d["hysteresis"] = _numkey(self.hysteresis)
            if self.overrides:
                d["overrides"] = [_override_dict(o) for o in self.overrides]
        d["for"] = _dur_str(self.for_s)
        d["repeat"] = _dur_str(self.repeat_s)
        d["every"] = _dur_str(self.every_s)
        d["groups"] = self.groups
        d["on_absent"] = {"mode": self.on_absent, "expire": _dur_str(self.nodata_expire_s)}
        d["depends_on"] = list(self.depends_on)
        d["match_on"] = list(self.match_on)
        d["notify"] = dict(self.notify)
        d["contacts"] = list(self.contacts)
        d["runbook"] = self.runbook
        d["message"] = self.message
        d["resolved_message"] = self.resolved_message
        d["drop_labels"] = list(self.drop_labels)
        d["rename_labels"] = dict(self.rename_labels)
        if self.band_change:
            d["band_change"] = self.band_change
        if self.max_series is not None:
            d["max_series"] = self.max_series
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Rule":
        """Parse a v2 rule dict (built-in defaults for missing keys). Raises ConfigError."""
        rule, errs = parse_rule(d, default_settings()["rule_defaults"])
        if errs or rule is None:
            raise ConfigError(errs or ["invalid rule"])
        return rule


def _numkey(x):
    f = float(x)
    return int(f) if f == int(f) and abs(f) < 1e15 else f


def _override_dict(o: Override) -> Dict[str, Any]:
    d: Dict[str, Any] = {"match": dict(o.match), "levels": {_numkey(t): s for t, s in o.levels}}
    if o.unit is not None:
        d["unit"] = o.unit
    if o.hysteresis is not None:
        d["hysteresis"] = _numkey(o.hysteresis)
    return d


# -- rule parsing ----------------------------------------------------------------------

_RANGE_X = re.compile(r"^([0-9])xx$", re.I)
_RANGE_DASH = re.compile(r"^(\d+)\s*-\s*(\d+)$")


def _parse_state_key(k):
    """-> (lo, hi, key_str, is_range). Raises ValueError."""
    s = str(k).strip()
    m = _RANGE_X.match(s)
    if m:
        d = int(m.group(1))
        return float(d * 100), float(d * 100 + 99), "%dxx" % d, True
    m = _RANGE_DASH.match(s)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        if lo > hi:
            raise ValueError("range %r: low is greater than high" % s)
        return float(lo), float(hi), "%d-%d" % (lo, hi), True
    v = _num(k, "state")
    return v, v, fmt_num(v), False


def _http_names():
    return {int(st.value): st.phrase for st in http.HTTPStatus}


def _parse_states(raw_states, raw_bad, errs):
    """-> (specs, http_flag, states_src, bad_src)."""
    http_flag = False
    src: Dict[str, str] = {}
    if isinstance(raw_states, str):
        if raw_states.strip().lower() == "http":
            http_flag = True
            raw_states = {}
        else:
            errs.append("`states`: expected a mapping {value: name} or the word `http` (got %r)" % raw_states)
            raw_states = {}
    if not isinstance(raw_states, dict):
        errs.append("`states`: must be a mapping {value: name} or `http`")
        raw_states = {}
    exact: Dict[float, Tuple[str, str]] = {}      # value -> (key, name)
    ranges: List[Tuple[float, float, str, str]] = []
    if http_flag or any(str(k).lower() == "http" and str(v).lower() in ("true", "yes", "1") for k, v in raw_states.items()):
        http_flag = True
        for code, phrase in _http_names().items():
            exact[float(code)] = (str(code), phrase)
    for k, v in raw_states.items():
        if str(k).strip().lower() == "http":
            continue
        try:
            lo, hi, key, is_range = _parse_state_key(k)
        except ValueError as e:
            errs.append("`states`: %s" % e)
            continue
        if isinstance(v, (dict, list)) or v is None:
            errs.append("`states`: name of %r must be a string" % (k,))
            continue
        src[key] = str(v)
        if is_range:
            ranges.append((lo, hi, key, str(v)))
        else:
            exact[lo] = (key, str(v))

    # bad: list | dict | scalar
    bad_items: List[Tuple[float, float, str, bool, str]] = []   # lo, hi, key, is_range, sev
    if raw_bad is None:
        pairs = []
    elif isinstance(raw_bad, (list, tuple)):
        pairs = [(b, "warning") for b in raw_bad]
    elif isinstance(raw_bad, dict):
        pairs = list(raw_bad.items())
    else:
        pairs = [(raw_bad, "warning")]
    bad_src: Dict[str, str] = {}
    for b, sev in pairs:
        sev = str(sev).strip().lower()
        if sev not in SEVERITIES:
            errs.append("`bad`: unknown severity %r for %r (use %s)" % (sev, b, "|".join(SEVERITIES)))
            continue
        try:
            lo, hi, key, is_range = _parse_state_key(b)
        except ValueError as e:
            errs.append("`bad`: %s" % e)
            continue
        bad_items.append((lo, hi, key, is_range, sev))
        bad_src[key] = sev

    def named_range(v):
        for lo, hi, _k, nm in ranges:
            if lo <= v <= hi:
                return nm
        return None

    # bad exact values without a name become specs (named after a covering range if any)
    for lo, hi, key, is_range, sev in bad_items:
        if not is_range and lo not in exact:
            exact[lo] = (key, named_range(lo) or key)
    for lo, hi, key, is_range, sev in bad_items:
        if is_range and not any(r[2] == key for r in ranges):
            ranges.append((lo, hi, key, key))

    def sev_exact(v):
        for lo, hi, key, is_range, sev in bad_items:
            if not is_range and lo == v:
                return sev
        for lo, hi, key, is_range, sev in bad_items:
            if is_range and lo <= v <= hi:
                return sev
        return None

    specs = []
    for v in sorted(exact):
        key, name = exact[v]
        specs.append(StateSpec(key, name, sev_exact(v), v, v))
    for lo, hi, key, nm in ranges:
        sev = None
        for blo, bhi, bkey, bis, bsev in bad_items:
            if bis and (blo, bhi) == (lo, hi):
                sev = bsev
        specs.append(StateSpec(key, nm, sev, lo, hi))
    return specs, http_flag, src, bad_src


def _norm_notify(v, what, errs):
    if v is None or v == "":
        return {}
    if isinstance(v, str):
        return {"default": v.strip()}
    if isinstance(v, dict):
        out = {}
        for k, val in v.items():
            ks = str(k).strip().lower()
            if ks != "default" and ks not in SEVERITIES:
                errs.append("%s: unknown key %r (use default|%s)" % (what, k, "|".join(SEVERITIES)))
                continue
            if not isinstance(val, str) or not val.strip():
                errs.append("%s: %s must be a non-empty receiver/group name" % (what, ks))
                continue
            out[ks] = val.strip()
        return out
    errs.append("%s: must be a name or a mapping {default:, warning:, ...} (got %r)" % (what, v))
    return {}


def _parse_levels(raw, what, errs):
    """dict threshold -> severity => sorted [(float, sev)] (duplicates and emptiness are lint's job)."""
    if raw is None:
        return []
    if not isinstance(raw, dict):
        errs.append("%s: must be a mapping {threshold: severity}" % what)
        return []
    out = []
    for t, s in raw.items():
        try:
            thr = _num(t, "threshold")
        except ValueError as e:
            errs.append("%s: %s" % (what, e))
            continue
        sev = str(s).strip().lower()
        if sev not in SEVERITIES:
            errs.append("%s: unknown severity %r for threshold %s (use %s)" % (what, s, t, "|".join(SEVERITIES)))
            continue
        out.append((thr, sev))
    out.sort(key=lambda x: x[0])
    return out


def _parse_bool(v, what, errs, default=True):
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    if str(v).lower() in ("true", "yes", "on", "1"):
        return True
    if str(v).lower() in ("false", "no", "off", "0"):
        return False
    errs.append("%s: must be true or false (got %r)" % (what, v))
    return default


def parse_rule(raw, defaults=None, file="", line=0) -> Tuple[Optional[Rule], List[str]]:
    """Raw v2 rule dict (+ rule_defaults) -> (Rule, errors). Errors are plain messages without location."""
    errs: List[str] = []
    if not isinstance(raw, dict):
        return None, ["rule must be a mapping (got %s)" % type(raw).__name__]
    defaults = defaults or {}
    merged: Dict[str, Any] = {}
    for k in DEFAULTABLE:
        if defaults.get(k) is not None:
            merged[k] = copy.deepcopy(defaults[k])
    for k, v in raw.items():
        if v is not None:
            merged[k] = v
    unknown = sorted(str(k) for k in raw if k not in RULE_KEYS)

    rid = raw.get("id")
    if rid is None or str(rid).strip() == "":
        return None, ["missing `id` (required, like `ceph-pool-used`)"]
    rid = str(rid).strip()
    errs_rule: List[str] = []
    e = errs_rule.append

    query = merged.get("query")
    if not isinstance(query, str) or not query.strip():
        e("missing `query`")
        query = ""
    title = str(merged.get("title") or rid)
    enable = _parse_bool(merged.get("enable"), "`enable`", errs_rule)

    has_states = merged.get("states") is not None
    when = ">="
    levels: List[Tuple[float, str]] = []
    unit = None
    hyst = 0.0
    overrides: List[Override] = []
    specs: List[StateSpec] = []
    http_flag = False
    states_src: Dict[str, str] = {}
    bad_src: Dict[str, str] = {}
    if has_states:
        specs, http_flag, states_src, bad_src = _parse_states(merged.get("states"), merged.get("bad"), errs_rule)
        if merged.get("levels") is not None:
            e("`levels` and `states` cannot be used together (pick one)")
        if merged.get("overrides"):
            e("`overrides` only works with `levels` rules")
    else:
        w = merged.get("when", ">=")
        w = str(w).strip()
        if w in ("!=", "=="):
            e("`when: %s` no longer exists; use a `states` rule (value -> name) with `bad:`" % w)
        elif w not in WHEN_OPS:
            e("`when` must be one of %s (got %r)" % (" ".join(WHEN_OPS), w))
        else:
            when = w
        levels = _parse_levels(merged.get("levels"), "`levels`", errs_rule)
        if merged.get("unit") is not None:
            unit = str(merged.get("unit"))
        try:
            hyst = _num(merged.get("hysteresis", 0), "hysteresis")
            if hyst < 0:
                e("`hysteresis` must be >= 0")
                hyst = 0.0
        except ValueError as ex:
            e("`hysteresis`: %s" % ex)
        ov_raw = merged.get("overrides")
        if ov_raw is not None and not isinstance(ov_raw, list):
            e("`overrides` must be a list of {match: {label: regex}, levels: {...}}")
            ov_raw = []
        for i, ov in enumerate(ov_raw or []):
            where = "`overrides[%d]`" % i
            if not isinstance(ov, dict):
                e("%s must be a mapping" % where)
                continue
            m = ov.get("match")
            if not isinstance(m, dict) or not m:
                e("%s needs `match: {label: regex}`" % where)
                continue
            lv = _parse_levels(ov["levels"], where + " levels", errs_rule) if ov.get("levels") is not None else list(levels)
            oh = None
            if ov.get("hysteresis") is not None:
                try:
                    oh = _num(ov["hysteresis"], "hysteresis")
                except ValueError as ex:
                    e("%s: %s" % (where, ex))
            overrides.append(Override({str(k): str(v) for k, v in m.items()}, lv,
                                      None if ov.get("unit") is None else str(ov["unit"]), oh))

    for_s = _dur(merged.get("for", 0), "`for`", errs_rule)
    repeat_s = _dur(merged.get("repeat", 0), "`repeat`", errs_rule)
    every_s = _dur(merged.get("every", 30), "`every`", errs_rule, default=30)
    if every_s <= 0:
        e("`every` must be greater than 0")
        every_s = 30

    # on_absent
    d_abs = defaults.get("on_absent")
    exp_default = 86400
    if isinstance(d_abs, dict) and d_abs.get("expire") is not None:
        try:
            exp_default = parse_duration(d_abs.get("expire"), 0)
        except ValueError:
            pass
    oa = merged.get("on_absent", "nodata")
    mode, expire = "nodata", exp_default
    if isinstance(oa, dict):
        mode = str(oa.get("mode", "nodata")).strip().lower()
        if oa.get("expire") is not None:
            expire = _dur(oa.get("expire"), "`on_absent.expire`", errs_rule)
        unk = [k for k in oa if k not in ("mode", "expire")]
        if unk:
            e("`on_absent`: unknown key(s) %s (use mode, expire)" % ", ".join(map(str, unk)))
    elif isinstance(oa, str):
        mode = oa.strip().lower()
    else:
        e("`on_absent` must be nodata|resolve or {mode:, expire:}")
    if mode not in ABSENT_MODES:
        e("`on_absent` mode must be nodata or resolve (got %r)" % mode)
        mode = "nodata"

    nt_what = "`notify`"
    notify = _norm_notify(merged.get("notify"), nt_what, errs_rule)
    dn = _norm_notify(defaults.get("notify"), "rule_defaults.notify", [])
    if notify and "default" not in notify and "default" in dn:
        notify["default"] = dn["default"]

    band = merged.get("band_change")
    if band is not None:
        band = str(band).strip().lower()
        if band not in BAND_MODES:
            e("`band_change` must be one of %s (got %r)" % (", ".join(BAND_MODES), band))
            band = None
    ms = merged.get("max_series")
    if ms is not None:
        try:
            ms = int(ms)
            if ms < 1:
                raise ValueError
        except (TypeError, ValueError):
            e("`max_series` must be a positive integer")
            ms = None

    def text(key):
        v = merged.get(key, "")
        if isinstance(v, (list, tuple)):
            return "\n".join(str(x) for x in v)
        return "" if v is None else str(v)

    groups = merged.get("groups", ".*")
    if not isinstance(groups, str):
        e("`groups` must be a regex string")
        groups = ".*"
    rename = merged.get("rename_labels") or {}
    if not isinstance(rename, dict):
        e("`rename_labels` must be a mapping old: new")
        rename = {}

    if errs_rule:
        return None, errs_rule
    rule = Rule(
        id=rid, title=title, enable=enable, query=query.strip(), when=when, levels=levels, unit=unit,
        hysteresis=hyst, states=specs, states_http=http_flag, states_src=states_src, bad_src=bad_src,
        for_s=for_s, repeat_s=repeat_s, every_s=every_s, groups=groups, on_absent=mode, nodata_expire_s=expire,
        depends_on=_str_list(merged.get("depends_on"), "`depends_on`", errs_rule),
        match_on=_str_list(merged.get("match_on"), "`match_on`", errs_rule),
        notify=notify, contacts=_str_list(merged.get("contacts"), "`contacts`", errs_rule),
        runbook=text("runbook"), message=text("message"), resolved_message=text("resolved_message"),
        drop_labels=_str_list(merged.get("drop_labels"), "`drop_labels`", errs_rule),
        rename_labels={str(k): str(v) for k, v in rename.items()}, overrides=overrides,
        band_change=band, max_series=ms, file=file, line=line, unknown_keys=unknown)
    return rule, errs_rule


# --------------------------------------------------------------------------------------
# datasources
# --------------------------------------------------------------------------------------

@dataclass
class EndpointSpec:
    addr: str
    priority: float = 0.0
    note: str = ""
    maintenance_until: Optional[float] = None

    def to_dict(self):
        d: Dict[str, Any] = {"endpoint": self.addr}
        if self.priority:
            d["priority"] = _numkey(self.priority)
        if self.note:
            d["note"] = self.note
        if self.maintenance_until is not None:
            d["maintenance_until"] = _dt.datetime.fromtimestamp(self.maintenance_until).strftime("%Y-%m-%dT%H:%M:%S")
        return d


def _parse_until(v, what, errs):
    if v in (None, "", False):
        return None
    if isinstance(v, bool):
        return FAR_FUTURE
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, _dt.datetime):
        return v.timestamp()
    if isinstance(v, _dt.date):
        return _dt.datetime(v.year, v.month, v.day).timestamp()
    try:
        return _dt.datetime.fromisoformat(str(v).strip()).timestamp()
    except ValueError:
        errs.append("%s: maintenance_until %r is not an ISO time like 2026-12-06T06:00:00" % (what, v))
        return None


def parse_endpoints(grp, items, errs, file="main.yml"):
    out: List[EndpointSpec] = []
    what = "datasources.prometheus.%s" % grp
    if items is None:
        return out
    if isinstance(items, str):
        items = [items]
    if not isinstance(items, list):
        errs.append("%s: must be a list of endpoints" % what)
        return out
    for i, ep in enumerate(items):
        if isinstance(ep, dict):
            addr = str(ep.get("endpoint") or ep.get("addr") or ep.get("url") or "").strip()
            note = str(ep.get("note") or "")
            try:
                prio = _num(ep.get("priority", 0), "priority")
            except ValueError as e:
                errs.append("%s[%d]: %s" % (what, i, e))
                prio = 0.0
            until = _parse_until(ep.get("maintenance_until"), "%s[%d]" % (what, i), errs)
            if until is None and ep.get("maintenance") is True:
                until = FAR_FUTURE
        elif isinstance(ep, (str, int, float)) and not isinstance(ep, bool):
            addr, note, prio, until = str(ep).strip(), "", 0.0, None
        else:
            errs.append("%s[%d]: endpoint must be 'host:port' or a mapping (got %r)" % (what, i, ep))
            continue
        if not addr or re.search(r"\s", addr):
            errs.append("%s[%d]: empty or invalid endpoint address %r" % (what, i, addr))
            continue
        out.append(EndpointSpec(addr, prio, note, until))
    return out


def _parse_datasources(ds, errs):
    groups: Dict[str, List[EndpointSpec]] = {}
    canary: Dict[str, List[str]] = {}
    if ds is None:
        return groups, canary
    if not isinstance(ds, dict):
        errs.append("main.yml: `datasources` must be a mapping with `prometheus:` (and optional `canary:`)")
        return groups, canary
    prom = ds.get("prometheus")
    if prom is not None and not isinstance(prom, dict):
        errs.append("main.yml: datasources.prometheus must be a mapping group -> [endpoints]")
        prom = {}
    for grp, items in (prom or {}).items():
        groups[str(grp)] = parse_endpoints(str(grp), items, errs)
    can = ds.get("canary")
    if can is not None and not isinstance(can, dict):
        errs.append("main.yml: datasources.canary must be a mapping group -> [queries]")
        can = {}
    for grp, qs in (can or {}).items():
        canary[str(grp)] = _str_list(qs, "datasources.canary.%s" % grp, errs)
    unk = [k for k in ds if k not in ("prometheus", "canary")]
    if unk:
        errs.append("main.yml: datasources: unknown key(s) %s (use prometheus, canary)" % ", ".join(map(str, unk)))
    return groups, canary


# --------------------------------------------------------------------------------------
# notify
# --------------------------------------------------------------------------------------

def check_topic_id(topic_id, where=""):
    """Telegram forum topic ids are small positive integers. Raises ValueError; returns int or None."""
    if topic_id is None or (isinstance(topic_id, str) and topic_id.strip() == ""):
        return None
    if isinstance(topic_id, bool):
        raise ValueError("%stopic_id %r is not a number" % (where, topic_id))
    try:
        t = int(str(topic_id).strip())
    except ValueError:
        raise ValueError("%stopic_id %r is not a number" % (where, topic_id))
    if t <= 0:
        raise ValueError("%stopic_id %s looks like a chat id (negative/zero). Put the forum group's id in "
                         "chat_id and the topic number (from the link t.me/c/<group>/<topic>) in topic_id" % (where, t))
    return t


class NotifyConfig(object):
    """channels / receivers / groups / contacts of notify.yml, validated.

    ``errors`` and ``warnings`` hold what validation found; ``resolve(name)`` returns receiver names."""

    def __init__(self, channels=None, receivers=None, groups=None, contacts=None):
        self.channels: Dict[str, dict] = dict(channels or {})
        self.receivers: Dict[str, dict] = dict(receivers or {})
        self.groups: Dict[str, list] = dict(groups or {})
        self.contacts: Dict[str, str] = dict(contacts or {})
        self.errors: List[str] = []
        self.warnings: List[str] = []
        self._validate()

    @classmethod
    def from_dict(cls, d) -> "NotifyConfig":
        if d is None:
            d = {}
        nc = cls.__new__(cls)
        nc.errors, nc.warnings = [], []
        if not isinstance(d, dict):
            nc.channels, nc.receivers, nc.groups, nc.contacts = {}, {}, {}, {}
            nc.errors.append("notify.yml: top level must be a mapping with channels/receivers/groups/contacts")
            return nc
        parts = {}
        for key in ("channels", "receivers", "groups", "contacts"):
            v = d.get(key)
            if v is None:
                v = {}
            if not isinstance(v, dict):
                nc.errors.append("notify.yml: `%s` must be a mapping" % key)
                v = {}
            parts[key] = {str(k): val for k, val in v.items()}
        unk = [k for k in d if k not in parts]
        if unk:
            nc.warnings.append("notify.yml: unknown top-level key(s) %s" % ", ".join(map(str, unk)))
        nc.channels, nc.receivers, nc.groups, nc.contacts = (parts["channels"], parts["receivers"],
                                                             parts["groups"], parts["contacts"])
        nc._validate()
        return nc

    def to_dict(self):
        return {"channels": copy.deepcopy(self.channels), "receivers": copy.deepcopy(self.receivers),
                "groups": copy.deepcopy(self.groups), "contacts": dict(self.contacts)}

    # -- validation -------------------------------------------------------------------
    def _validate(self):
        err, warn = self.errors, self.warnings
        for cname, ch in self.channels.items():
            w = "channel '%s'" % cname
            if not NAME_RE.match(cname):
                err.append("%s: invalid name (letters, digits, '-', '_', '.')" % w)
            if not isinstance(ch, dict):
                err.append("%s: must be a mapping {type: telegram, bot_token: ...}" % w)
                continue
            typ = str(ch.get("type", "")).strip().lower()
            if typ not in CHANNEL_TYPES:
                err.append("%s: unknown type %r (known: %s)" % (w, ch.get("type"), ", ".join(sorted(CHANNEL_TYPES))))
                continue
            if not CHANNEL_TYPES[typ]:
                warn.append("%s: type '%s' is not implemented yet; receivers using it will not deliver" % (w, typ))
            if typ == "telegram":
                tok = ch.get("bot_token")
                if not isinstance(tok, str) or not tok.strip():
                    warn.append("%s: bot_token is empty; nothing can be sent through it" % w)
            proxy = ch.get("proxy")
            if proxy is not None and not (str(proxy) in ("default", "none") or re.match(r"^(https?|socks5h?)://\S+$", str(proxy))):
                err.append("%s: proxy must be 'default', 'none' or a URL (got %r)" % (w, proxy))
        for rname, r in self.receivers.items():
            w = "receiver '%s'" % rname
            if not NAME_RE.match(rname):
                err.append("%s: invalid name (letters, digits, '-', '_', '.')" % w)
            if not isinstance(r, dict):
                err.append("%s: must be a mapping {channel:, chat_id:, topic_id:}" % w)
                continue
            ch = r.get("channel")
            if ch not in self.channels:
                err.append("%s: channel %r does not exist (channels: %s)" % (w, ch, ", ".join(self.channels) or "none"))
                typ = ""
            else:
                typ = str((self.channels[ch] or {}).get("type", "")).lower() if isinstance(self.channels[ch], dict) else ""
            if typ == "telegram" or (typ == "" and "chat_id" in r):
                cid = r.get("chat_id")
                if isinstance(cid, bool) or cid is None or not re.match(r"^(-?\d+|@[A-Za-z][A-Za-z0-9_]{3,})$", str(cid).strip()):
                    err.append("%s: chat_id %r must be a number like -1001234567890 (or @channelname for a public channel)" % (w, cid))
                try:
                    check_topic_id(r.get("topic_id"), "%s: " % w)
                except ValueError as e:
                    err.append(str(e))
        for gname, members in self.groups.items():
            w = "group '%s'" % gname
            if not NAME_RE.match(gname):
                err.append("%s: invalid name (letters, digits, '-', '_', '.')" % w)
            if gname in self.receivers:
                err.append("%s: name clashes with a receiver of the same name" % w)
            if not isinstance(members, list) or not members:
                err.append("%s: must be a non-empty list of receiver/group names" % w)
                continue
            seen = set()
            for m in members:
                m = str(m)
                if m in seen:
                    err.append("%s: member '%s' is listed twice" % (w, m))
                seen.add(m)
                if m not in self.receivers and m not in self.groups:
                    err.append("%s: member '%s' is neither a receiver nor a group" % (w, m))
        cyc = self._find_cycle()
        if cyc:
            err.append("groups: cycle %s" % " -> ".join(cyc))
        for cn, cv in self.contacts.items():
            if not isinstance(cv, str) or not cv.strip():
                err.append("contact '%s': value must be a non-empty string like \"@user\"" % cn)

    def _find_cycle(self):
        state: Dict[str, int] = {}
        stack: List[str] = []

        def visit(g):
            state[g] = 1
            stack.append(g)
            for m in self.groups.get(g) or []:
                m = str(m)
                if m not in self.groups:
                    continue
                if state.get(m) == 1:
                    return stack[stack.index(m):] + [m]
                if m not in state:
                    c = visit(m)
                    if c:
                        return c
            stack.pop()
            state[g] = 2
            return None

        for g in list(self.groups):
            if g not in state and isinstance(self.groups[g], list):
                c = visit(g)
                if c:
                    return c
        return None

    # -- lookup -----------------------------------------------------------------------
    def has(self, name: str) -> bool:
        return name in self.receivers or name in self.groups

    def names(self) -> List[str]:
        return sorted(set(self.receivers) | set(self.groups))

    def resolve(self, name: str) -> List[str]:
        """Receiver names for a group (nested groups expanded, de-duplicated, ordered) or a single receiver."""
        out: List[str] = []
        seen_groups = set()

        def walk(n):
            n = str(n)
            if n in self.receivers:
                if n not in out:
                    out.append(n)
            elif n in self.groups and n not in seen_groups and isinstance(self.groups[n], list):
                seen_groups.add(n)
                for m in self.groups[n]:
                    walk(m)

        if name:
            walk(name)
        return out

    def receiver_info(self, name: str) -> Optional[Dict[str, Any]]:
        """{name, channel, type, chat_id(str), topic_id(int|None), channel_cfg} or None."""
        r = self.receivers.get(name)
        if not isinstance(r, dict):
            return None
        ch = self.channels.get(r.get("channel")) if isinstance(r.get("channel"), str) else None
        try:
            topic = check_topic_id(r.get("topic_id"))
        except ValueError:
            topic = None
        return {"name": name, "channel": r.get("channel"),
                "type": str((ch or {}).get("type", "")) if isinstance(ch, dict) else "",
                "chat_id": str(r.get("chat_id", "")).strip(), "topic_id": topic,
                "channel_cfg": ch if isinstance(ch, dict) else {}}


# --------------------------------------------------------------------------------------
# settings validation
# --------------------------------------------------------------------------------------

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _validate_settings(s, errs):
    def get(path):
        cur = s
        for p in path.split("."):
            if not isinstance(cur, dict) or p not in cur:
                return None
            cur = cur[p]
        return cur

    def num(path, lo=None, integer=False):
        v = get(path)
        if v is None:
            return
        if isinstance(v, bool) or not isinstance(v, (int, float)) or (integer and int(v) != v):
            errs.append("main.yml: default.%s must be %s (got %r)" % (path, "an integer" if integer else "a number", v))
        elif lo is not None and v < lo:
            errs.append("main.yml: default.%s must be >= %s (got %r)" % (path, lo, v))

    def boolean(path):
        v = get(path)
        if v is not None and not isinstance(v, bool):
            errs.append("main.yml: default.%s must be true or false (got %r)" % (path, v))

    def enum(path, choices):
        v = get(path)
        if v is not None and v not in choices:
            errs.append("main.yml: default.%s must be one of %s (got %r)" % (path, ", ".join(choices), v))

    def string(path):
        v = get(path)
        if v is not None and not isinstance(v, str):
            errs.append("main.yml: default.%s must be a string (got %r)" % (path, v))

    def dur(path, positive=False):
        v = get(path)
        if v is None:
            return
        try:
            n = parse_duration(v, 0)
            if positive and n <= 0:
                errs.append("main.yml: default.%s must be greater than 0" % path)
        except ValueError as e:
            errs.append("main.yml: default.%s: %s" % (path, e))

    for sect in ("startup", "flapping", "digest", "msg", "telegram_proxies", "datasource_policy",
                 "healthcheck", "logging", "database", "rule_defaults"):
        v = get(sect)
        if v is not None and not isinstance(v, dict):
            errs.append("main.yml: default.%s must be a mapping (got %r)" % (sect, v))
            s[sect] = {}
    num("interval", 1)
    boolean("startup.silence_existing")
    enum("notify_band_change", BAND_MODES)
    for k in ("window_seconds", "max_reopens", "mute_seconds"):
        num("flapping." + k, 0, True)
    num("digest.threshold", 1, True)
    num("digest.max_items", 1, True)
    boolean("msg.send_msg")
    enum("msg.form_msg", ("markdown", "html", "text"))
    num("msg.queue_max_size", 1, True)
    num("msg.queue_max_age_seconds", 0)
    num("msg.telegram_workers", 1, True)
    num("msg.per_chat_rate", 0.01)
    boolean("telegram_proxies.enable")
    num("telegram_proxies.port", 1, True)
    v = get("telegram_api_base")
    if v is not None and not (isinstance(v, str) and re.match(r"^https?://\S+$", v)):
        errs.append("main.yml: default.telegram_api_base must be an http(s) URL (got %r)" % (v,))
    num("datasource_policy.timeout_seconds", 0.1)
    num("datasource_policy.max_workers", 1, True)
    dur("datasource_policy.probe_interval", True)
    for k in ("promote_after", "unhealthy_after", "nodata_after"):
        num("datasource_policy." + k, 1, True)
    for k in ("promote_min_seconds", "latency_min_diff_ms", "min_active_seconds", "failover_grace_loops"):
        num("datasource_policy." + k, 0)
    num("datasource_policy.latency_ratio", 1)
    dur("datasource_policy.latency_for")
    num("datasource_policy.max_series", 1, True)
    string("datasource_notify")
    boolean("healthcheck.enable")
    string("healthcheck.notify")
    sch = get("healthcheck.schedules")
    if sch is not None:
        if not isinstance(sch, list) or not all(isinstance(x, str) and _HHMM.match(x) for x in sch):
            errs.append("main.yml: default.healthcheck.schedules must be a list of \"HH:MM\" strings (got %r)" % (sch,))
    enum("logging.level", ("debug", "info", "warning", "error", "critical"))
    enum("logging.rotate", ("size", "daily", "none"))
    num("logging.max_mb", 0.1)
    num("logging.backups", 0, True)
    boolean("logging.console")
    string("logging.dir")
    string("database.path")
    cf = get("config_files")
    if cf is not None and not (isinstance(cf, list) and all(isinstance(x, str) for x in cf)):
        errs.append("main.yml: default.config_files must be a list of file paths (got %r)" % (cf,))


# --------------------------------------------------------------------------------------
# project
# --------------------------------------------------------------------------------------

@dataclass
class Project:
    name: str
    dir: str
    settings: Dict[str, Any]
    rules: List[Rule]
    datasources: Dict[str, List[EndpointSpec]]
    canary: Dict[str, List[str]]
    notify: NotifyConfig
    files: List[str]                       # absolute paths of the rule files that were read
    sig: tuple = ()
    load_warnings: List[str] = field(default_factory=list)

    @property
    def mtime_sig(self):                   # name used in ARCH.md
        return self.sig

    def rule(self, rule_id: str) -> Optional[Rule]:
        for r in self.rules:
            if r.id == rule_id:
                return r
        return None


def _real_inside(base, path):
    try:
        return os.path.commonpath([os.path.realpath(base), os.path.realpath(path)]) == os.path.realpath(base)
    except ValueError:
        return False


def safe_config_path(project_dir, rel, allow_shared=True):
    """Resolve `rel` (relative to the project dir) to an absolute path that stays inside the project dir
    (or the sibling `shared/` dir). Raises ValueError otherwise."""
    if not isinstance(rel, str) or not rel.strip() or "\0" in rel:
        raise ValueError("empty or invalid file path %r" % (rel,))
    if os.path.isabs(rel):
        raise ValueError("file path %r must be relative to the project directory" % rel)
    if not re.search(r"\.ya?ml$", rel):
        raise ValueError("file %r must end with .yml or .yaml" % rel)
    pd = os.path.abspath(project_dir)
    full = os.path.normpath(os.path.join(pd, rel))
    roots = [pd]
    if allow_shared:
        roots.append(os.path.join(os.path.dirname(pd), SHARED_DIR))
    for root in roots:
        if _real_inside(root, full):
            return full
    raise ValueError("file path %r escapes the project directory (only the project dir and ../%s/ are allowed)"
                     % (rel, SHARED_DIR))


def _rel(project_dir, path):
    pd = os.path.abspath(project_dir)
    p = os.path.abspath(path)
    if p.startswith(pd + os.sep):
        return p[len(pd) + 1:]
    return os.path.relpath(p, pd)


def _rule_files(project_dir, main, errs, overlay=None):
    """Absolute rule file paths for a parsed main.yml dict (explicit config_files, else rules/*.yml)."""
    pd = os.path.abspath(project_dir)
    default = (main or {}).get("default") if isinstance(main, dict) else None
    cf = default.get("config_files") if isinstance(default, dict) else None
    out: List[str] = []
    if cf:
        if not isinstance(cf, list):
            errs.append("main.yml: default.config_files must be a list")
            return out
        for rel in cf:
            try:
                p = safe_config_path(pd, rel)
            except ValueError as e:
                errs.append("main.yml: config_files: %s" % e)
                continue
            if p not in out:
                out.append(p)
        return out
    rd = os.path.join(pd, "rules")
    names = set()
    if os.path.isdir(rd):
        names.update(n for n in os.listdir(rd) if FILE_RE.match(n))
    for p in (overlay or {}):
        if os.path.dirname(p) == rd and FILE_RE.match(os.path.basename(p)):
            names.add(os.path.basename(p))
    for n in sorted(names):
        p = os.path.join(rd, n)
        if os.path.isfile(p) or (overlay and p in overlay):
            out.append(p)
    return out


def _load(project_dir, overlay=None) -> Project:
    pd = os.path.abspath(project_dir)
    errors: List[str] = []
    warnings: List[str] = []
    name = os.path.basename(pd.rstrip(os.sep))
    main_path = os.path.join(pd, "main.yml")
    if not os.path.isdir(pd):
        raise ConfigError(["%s: project directory not found" % pd])
    main = _load_yaml(main_path, "main.yml", errors, overlay)
    if main is None:
        raise ConfigError(errors)
    if not isinstance(main, dict):
        raise ConfigError(errors + ["main.yml: top level must be a mapping with `default:` and `datasources:`"])
    for k in main:
        if k not in ("default", "datasources", "rules"):
            warnings.append("main.yml: unknown top-level key %r (known: default, datasources, rules)" % (k,))
    user_default = main.get("default")
    if user_default is None:
        user_default = {}
    if not isinstance(user_default, dict):
        errors.append("main.yml: `default` must be a mapping")
        user_default = {}
    settings = _deep_merge(default_settings(), user_default)
    settings["database"]["path"] = str(settings["database"].get("path", "")).replace("<project>", name)
    unk = [k for k in user_default if k not in default_settings()]
    for k in unk:
        if k in ("datasources", "rules"):
            continue
        warnings.append("main.yml: unknown setting default.%s (typo? it is ignored)" % k)
    _validate_settings(settings, errors)

    # datasources (top-level; the legacy location default.datasources is still read)
    ds = main.get("datasources")
    if ds is None and isinstance(user_default.get("datasources"), dict):
        ds = user_default["datasources"]
    groups, canary = _parse_datasources(ds, errors)

    # rules: inline first, then files
    raw_rules: List[Tuple[Any, str, int]] = []
    inline = main.get("rules")
    if inline is not None:
        if not isinstance(inline, list):
            errors.append("main.yml: `rules` must be a list")
        else:
            for r in inline:
                raw_rules.append((r, "main.yml", getattr(r, "line", 0)))
    files = _rule_files(pd, main, errors, overlay)
    read_files = []
    for p in files:
        rel = _rel(pd, p)
        data = _load_yaml(p, rel, errors, overlay)
        if data is None:
            continue
        read_files.append(p)
        if isinstance(data, list):
            lst = data
        elif isinstance(data, dict):
            lst = data.get("rules")
            for k in data:
                if k != "rules":
                    warnings.append("%s: unknown top-level key %r (only `rules:` is read)" % (rel, k))
            if lst is None:
                lst = []
            if not isinstance(lst, list):
                errors.append("%s: `rules` must be a list" % rel)
                lst = []
        else:
            errors.append("%s: top level must be a mapping with `rules:` or a list" % rel)
            continue
        for r in lst:
            raw_rules.append((r, rel, getattr(r, "line", 0)))

    rules: List[Rule] = []
    defaults = settings.get("rule_defaults") or {}
    for i, (raw, rel, line) in enumerate(raw_rules):
        rule, errs = parse_rule(raw, defaults, rel, line)
        label = "rule '%s'" % (raw.get("id") if isinstance(raw, dict) and raw.get("id") else "#%d" % (i + 1))
        for m in errs:
            errors.append("%s: %s%s" % (label, m, _loc(rel, line)))
        if rule is not None:
            rules.append(rule)

    # notify
    npath = os.path.join(pd, "notify.yml")
    nraw = _load_yaml(npath, "notify.yml", errors, overlay, required=False)
    notify = NotifyConfig.from_dict(nraw)
    errors.extend(notify.errors)

    if errors:
        raise ConfigError(errors)
    proj = Project(name=name, dir=pd, settings=settings, rules=rules, datasources=groups, canary=canary,
                   notify=notify, files=read_files, sig=() if overlay else signature(pd), load_warnings=warnings)
    return proj


def load_project(project_dir) -> Project:
    """Load and validate a project directory. Raises ConfigError carrying ALL problems."""
    return _load(project_dir)


# --------------------------------------------------------------------------------------
# lint
# --------------------------------------------------------------------------------------

_TRAILING_FILTER = re.compile(r"(>=|<=|==|!=|>|<)\s*(bool\s+)?-?\d+(\.\d+)?\s*$")
_PLACEHOLDER = re.compile(r"\{\{\s*([^}]*?)\s*\}\}")


def _check_levels(levels, hysteresis, what, errs, warns):
    if not levels:
        errs.append("%s: `levels` is empty (map at least one threshold to a severity)" % what)
        return
    seen = set()
    for t, _s in levels:
        if t in seen:
            errs.append("%s: duplicate threshold %s in levels" % (what, fmt_num(t)))
        seen.add(t)
    ts = sorted(seen)
    if hysteresis and len(ts) > 1:
        gap = min(b - a for a, b in zip(ts, ts[1:]))
        if hysteresis >= gap:
            warns.append("%s: hysteresis %s is >= the smallest gap between levels (%s); a band may never clear "
                         "before the next one starts" % (what, fmt_num(hysteresis), fmt_num(gap)))


def lint(project: Project) -> Tuple[List[str], List[str]]:
    """Semantic checks. Returns (errors, warnings); location suffix ``[file:line]`` where known."""
    errs: List[str] = []
    warns: List[str] = list(project.load_warnings)
    warns.extend(project.notify.warnings)
    s = project.settings
    nt = project.notify
    ids: Dict[str, Rule] = {}
    group_names = list(project.datasources)

    # settings-level notify names
    dn = s.get("datasource_notify")
    if dn and not nt.has(dn):
        errs.append("main.yml: default.datasource_notify '%s' is not a receiver or group in notify.yml" % dn)
    hc = s.get("healthcheck") or {}
    if hc.get("enable") and hc.get("notify") and not nt.has(hc["notify"]):
        errs.append("main.yml: default.healthcheck.notify '%s' is not a receiver or group in notify.yml" % hc["notify"])
    for k in (s.get("rule_defaults") or {}):
        if k not in DEFAULTABLE:
            warns.append("main.yml: rule_defaults.%s is not a defaultable rule key (ignored; known: %s)"
                         % (k, ", ".join(DEFAULTABLE)))

    # datasources / canary
    for grp, eps in project.datasources.items():
        if not eps:
            warns.append("datasources.prometheus.%s: group has no endpoints" % grp)
        seen = set()
        for ep in eps:
            if ep.addr in seen:
                errs.append("datasources.prometheus.%s: endpoint %s is listed twice" % (grp, ep.addr))
            seen.add(ep.addr)
    for grp in project.canary:
        if grp not in project.datasources:
            warns.append("datasources.canary.%s: canary for unknown datasource group (known: %s)"
                         % (grp, ", ".join(group_names) or "none"))

    for r in project.rules:
        loc = _loc(r.file, r.line)
        w = "rule '%s'" % r.id

        def E(msg, _w=w, _l=loc):
            errs.append("%s: %s%s" % (_w, msg, _l))

        def W(msg, _w=w, _l=loc):
            warns.append("%s: %s%s" % (_w, msg, _l))

        # id
        if r.id in ids:
            E("duplicate rule id (also defined in %s)" % (ids[r.id].file or "?"))
        ids.setdefault(r.id, r)
        if not ID_RE.match(r.id):
            E("invalid id %r (use lowercase letters, digits and '-', 2-41 chars, starting with a letter or digit)" % r.id)
        for key in r.unknown_keys:
            W("unknown key %r (typo? it is ignored)" % key)

        # kind
        if r.kind == "levels":
            sub = []
            _check_levels(r.levels, r.hysteresis, "levels", sub, [])
            for m in sub:
                E(m)
            sub = []
            _check_levels(r.levels, r.hysteresis, "levels", [], sub)
            for m in sub:
                W(m)
            if r.unit is None:
                E("a `levels` rule needs `unit` (e.g. '%', 'ms', or '' for none); it is shown in every message")
            for i, o in enumerate(r.overrides):
                sub_e, sub_w = [], []
                _check_levels(o.levels, o.hysteresis if o.hysteresis is not None else r.hysteresis,
                              "overrides[%d].levels" % i, sub_e, sub_w)
                for m in sub_e:
                    E(m)
                for m in sub_w:
                    W(m)
                for lbl, rx in o.match.items():
                    try:
                        re.compile(rx)
                    except re.error as ex:
                        E("overrides[%d].match.%s: invalid regex %r (%s)" % (i, lbl, rx, ex))
        else:
            if not any(sp.sev for sp in r.states):
                E("states rule has no bad state; add `bad: [value, ...]` (otherwise it never alerts)")

        # notify
        if r.enable and not r.notify:
            E("no notify target; set `notify:` on the rule or `rule_defaults.notify` in main.yml")
        for key, name in r.notify.items():
            if not nt.has(name):
                E("notify %s '%s' is not a receiver or group in notify.yml" % (key, name))
        for c in r.contacts:
            if not c.startswith("@") and c not in nt.contacts:
                W("contact '%s' is not defined in notify.yml contacts (and is not an @handle)" % c)

        # regexes
        try:
            rx = re.compile(r.groups)
            if group_names and not any(rx.fullmatch(g) for g in group_names):
                W("groups regex %r matches no datasource group (known: %s)" % (r.groups, ", ".join(group_names)))
        except re.error as ex:
            E("groups: invalid regex %r (%s)" % (r.groups, ex))

        # query
        if _TRAILING_FILTER.search(r.query):
            W("query ends with a threshold filter (e.g. `> 90`); the series vanishes when OK so RESOLVED cannot "
              "show the value. Prefer `levels`/`states` and remove the filter.")
        if r.on_absent == "resolve":
            W("on_absent=resolve: a vanished series is reported as RESOLVED, which hides a broken exporter; "
              "nodata is usually safer")

        # timing
        if 0 < r.for_s < r.every_s:
            W("`for` (%ds) is shorter than `every` (%ds); it fires after a single evaluation" % (r.for_s, r.every_s))
        elif r.for_s and r.for_s % r.every_s:
            W("`for` (%ds) is not a multiple of `every` (%ds); it rounds up to %d evaluations"
              % (r.for_s, r.every_s, -(-r.for_s // r.every_s)))
        if r.every_s < int(s.get("interval") or 0):
            W("`every` (%ds) is below the engine interval (%ss); it effectively runs every %ss"
              % (r.every_s, s.get("interval"), s.get("interval")))

        # message placeholders
        for fld in ("message", "resolved_message"):
            for m in _PLACEHOLDER.finditer(getattr(r, fld)):
                head = re.split(r"[.|\s\[]", m.group(1), 1)[0]
                if head not in PLACEHOLDERS:
                    W("%s: unknown placeholder {{ %s }} (known: %s)" % (fld, m.group(1), ", ".join(PLACEHOLDERS)))

    # depends_on
    for r in project.rules:
        loc = _loc(r.file, r.line)
        for d in r.depends_on:
            if d == r.id:
                errs.append("rule '%s': depends_on itself%s" % (r.id, loc))
            elif d not in ids:
                errs.append("rule '%s': depends_on unknown rule '%s'%s" % (r.id, d, loc))
        if r.depends_on and not r.match_on:
            warns.append("rule '%s': depends_on without match_on; one parent series will hold ALL child series of "
                         "the same group%s" % (r.id, loc))
    cyc = _dep_cycle(project.rules)
    if cyc:
        errs.append("depends_on cycle: %s" % " -> ".join(cyc))
    return errs, warns


def _dep_cycle(rules):
    graph = {r.id: [d for d in r.depends_on if d != r.id] for r in rules}
    state: Dict[str, int] = {}
    stack: List[str] = []

    def visit(n):
        state[n] = 1
        stack.append(n)
        for m in graph.get(n, []):
            if m not in graph:
                continue
            if state.get(m) == 1:
                return stack[stack.index(m):] + [m]
            if m not in state:
                c = visit(m)
                if c:
                    return c
        stack.pop()
        state[n] = 2
        return None

    for n in graph:
        if n not in state:
            c = visit(n)
            if c:
                return c
    return None


# --------------------------------------------------------------------------------------
# signature (hot reload)
# --------------------------------------------------------------------------------------

def signature(project_dir) -> tuple:
    """((path, mtime_ns, size), ...) for main.yml, notify.yml and every rule file. Missing files -> (path, 0, -1)."""
    pd = os.path.abspath(project_dir)
    paths = [os.path.join(pd, "main.yml"), os.path.join(pd, "notify.yml")]
    try:
        main = _load_yaml(paths[0], "main.yml", [], required=False)
        paths += _rule_files(pd, main, [])
    except Exception:
        pass
    out = []
    for p in paths:
        try:
            st = os.stat(p)
            out.append((p, st.st_mtime_ns, st.st_size))
        except OSError:
            out.append((p, 0, -1))
    return tuple(out)


# --------------------------------------------------------------------------------------
# writers (ruamel round-trip)
# --------------------------------------------------------------------------------------

_RULE_ORDER = list(RULE_KEYS)


def _ry():
    from ruamel.yaml import YAML
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def _plain(o):
    if isinstance(o, dict):
        return {_plain(k): _plain(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_plain(x) for x in o]
    if isinstance(o, bool) or o is None:
        return o
    if isinstance(o, int):
        return int(o)
    if isinstance(o, float):
        return float(o)
    if isinstance(o, str):
        return str(o)
    return o


def _clean(o):
    """Plain, YAML-friendly copy: None dropped from mappings, integral floats -> int, numeric-string keys kept."""
    if isinstance(o, Rule):
        o = o.to_dict()
    if isinstance(o, dict):
        out = {}
        for k, v in o.items():
            if v is None:
                continue
            if isinstance(k, float):
                k = _numkey(k)
            out[k] = _clean(v)
        return out
    if isinstance(o, (list, tuple)):
        return [_clean(x) for x in o]
    if isinstance(o, float) and o == int(o) and abs(o) < 1e15:
        return int(o)
    return o


def _to_rt(o):
    from ruamel.yaml.comments import CommentedMap, CommentedSeq
    if isinstance(o, dict):
        m = CommentedMap()
        for k, v in o.items():
            m[k] = _to_rt(v)
        return m
    if isinstance(o, (list, tuple)):
        s = CommentedSeq()
        for x in o:
            s.append(_to_rt(x))
        return s
    return o


def _sync(old, new):
    """Make the round-trip mapping `old` equal `new`, touching only what differs (keeps comments)."""
    from ruamel.yaml.comments import CommentedMap
    for k in list(old.keys()):
        if k not in new:
            del old[k]
    for k, v in new.items():
        if k in old:
            if isinstance(old[k], CommentedMap) and isinstance(v, dict):
                _sync(old[k], v)
            elif _plain(old[k]) != v:
                old[k] = _to_rt(v)
        else:
            old[k] = _to_rt(v)


def _patch(old, patch):
    """Deep-merge `patch` into the round-trip mapping `old`; a None value deletes the key."""
    from ruamel.yaml.comments import CommentedMap
    for k, v in patch.items():
        if v is None:
            if k in old:
                del old[k]
        elif isinstance(v, dict) and isinstance(old.get(k), CommentedMap):
            _patch(old[k], v)
        elif k not in old or _plain(old[k]) != v:
            old[k] = _to_rt(v)


def _ordered_rule(d: dict) -> dict:
    out = {}
    for k in _RULE_ORDER:
        if k in d:
            out[k] = d[k]
    for k in sorted(d, key=str):
        if k not in out:
            out[k] = d[k]
    return out


def dump_rule_yaml(rule_dict) -> str:
    """One rule as a YAML list item (``- id: ...``), canonical key order, None values dropped."""
    from ruamel.yaml.comments import CommentedSeq
    d = _ordered_rule(_clean(rule_dict))
    seq = CommentedSeq([_to_rt(d)])
    buf = io.StringIO()
    _ry().dump(seq, buf)
    return buf.getvalue()


@contextmanager
def _locked(project_dir):
    pd = os.path.abspath(project_dir)
    if not os.path.isdir(pd):
        raise ConfigError(["%s: project directory not found" % pd])
    fd = os.open(os.path.join(pd, ".lock"), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _problems(project_dir, overlay=None):
    """Errors of the project as (comparable key, message) pairs; never raises."""
    try:
        proj = _load(project_dir, overlay)
    except ConfigError as e:
        return [(_strip_loc(m), m) for m in e.problems]
    errs, _w = lint(proj)
    return [(_strip_loc(m), m) for m in errs]


def _rt_load(path, overlay):
    from ruamel.yaml.comments import CommentedMap
    text = _read_text(path, overlay)
    if text is None:
        return CommentedMap(), False
    try:
        doc = _ry().load(text)
    except Exception as e:
        raise ConfigError(["%s: cannot parse for editing: %s" % (os.path.basename(path), e)])
    return (CommentedMap() if doc is None else doc), True


def _rt_dump(doc) -> str:
    buf = io.StringIO()
    _ry().dump(doc, buf)
    return buf.getvalue()


def _transaction(project_dir, mutate):
    """Run mutate(overlay) under the project lock; validate the result in memory; then write atomically.

    Refuses (ConfigError) when the change introduces a NEW problem; pre-existing problems do not block."""
    pd = os.path.abspath(project_dir)
    with _locked(pd):
        if not os.path.isfile(os.path.join(pd, "main.yml")):
            raise ConfigError(["%s: main.yml not found" % pd])
        before = {k for k, _ in _problems(pd)}
        overlay: Dict[str, str] = {}
        result = mutate(overlay)
        after = _problems(pd, overlay)
        new = [m for k, m in after if k not in before]
        if new:
            raise ConfigError(["change refused, it would break the project:"] + new)
        backup = os.path.join(pd, ".backup")
        for path, text in overlay.items():
            atomic_write(path, text, backup_dir=backup)
        return result


def _list_files_tolerant(pd, overlay):
    main = _load_yaml(os.path.join(pd, "main.yml"), "main.yml", [], overlay, required=False)
    return _rule_files(pd, main if isinstance(main, dict) else {}, [], overlay)


def _find_rule(pd, rule_id, overlay):
    """(path, doc, seq, item) of the rule with this id across main.yml and rule files, else None."""
    paths = [os.path.join(pd, "main.yml")] + _list_files_tolerant(pd, overlay)
    for p in paths:
        doc, existed = _rt_load(p, overlay)
        if not existed or not isinstance(doc, dict):
            continue
        seq = doc if isinstance(doc, list) else doc.get("rules")
        if isinstance(seq, list):
            for item in seq:
                if isinstance(item, dict) and str(item.get("id")) == rule_id:
                    return p, doc, seq, item
    return None


def _check_rule_dict(rule_dict):
    d = _clean(rule_dict)
    if not isinstance(d, dict):
        raise ConfigError(["rule must be a mapping"])
    rid = str(d.get("id") or "").strip()
    if not rid:
        raise ConfigError(["rule: missing `id`"])
    if not ID_RE.match(rid):
        raise ConfigError(["rule '%s': invalid id (lowercase letters, digits, '-'; 2-41 chars)" % rid])
    d["id"] = rid
    rule, errs = parse_rule(d, default_settings()["rule_defaults"])
    if errs:
        raise ConfigError(["rule '%s': %s" % (rid, m) for m in errs])
    return d


def write_rule(project_dir, rule_dict, file=None) -> str:
    """Create or replace (by id) a rule. `file` (relative, e.g. 'rules/common.yml') is used for NEW rules only;
    default = the first config file. Returns the project-relative file that was written."""
    from ruamel.yaml.comments import CommentedMap, CommentedSeq
    d = _ordered_rule(_check_rule_dict(rule_dict))
    pd = os.path.abspath(project_dir)

    def mutate(overlay):
        found = _find_rule(pd, d["id"], overlay)
        if found:
            path, doc, seq, item = found
            _sync(item, d)
            overlay[path] = _rt_dump(doc)
            return _rel(pd, path)
        files = _list_files_tolerant(pd, overlay)
        if file:
            rel = file if "/" in file else "rules/" + file
            try:
                path = safe_config_path(pd, rel)
            except ValueError as e:
                raise ConfigError([str(e)])
            if not FILE_RE.match(os.path.basename(path)):
                raise ConfigError(["file name %r: letters, digits, '-', '_', '.' and a .yml/.yaml extension" % os.path.basename(path)])
        elif files:
            path = files[0]
        else:
            path = os.path.join(pd, "rules", "rules.yml")
        doc, existed = _rt_load(path, overlay)
        if isinstance(doc, list):
            seq = doc
        else:
            seq = doc.get("rules")
            if seq is None:
                seq = CommentedSeq()
                doc["rules"] = seq
        seq.append(_to_rt(d))
        seq.fa.set_block_style()
        overlay[path] = _rt_dump(doc)
        # an explicit config_files list must learn about a new file
        main, _ = _rt_load(os.path.join(pd, "main.yml"), overlay)
        dflt = main.get("default") if isinstance(main, dict) else None
        cf = dflt.get("config_files") if isinstance(dflt, dict) else None
        if cf and path not in files:
            cf.append(_rel(pd, path))
            overlay[os.path.join(pd, "main.yml")] = _rt_dump(main)
        return _rel(pd, path)

    return _transaction(pd, mutate)


def delete_rule(project_dir, rule_id) -> str:
    """Remove a rule by id. Returns the file it was removed from. Raises ConfigError when it does not exist
    or when another rule still depends on it."""
    pd = os.path.abspath(project_dir)

    def mutate(overlay):
        found = _find_rule(pd, rule_id, overlay)
        if not found:
            raise ConfigError(["rule '%s' not found" % rule_id])
        path, doc, seq, item = found
        seq.remove(item)
        overlay[path] = _rt_dump(doc)
        return _rel(pd, path)

    return _transaction(pd, mutate)


def set_rule_enabled(project_dir, rule_id, enabled) -> str:
    """Enable/disable a rule: disabling writes `enable: false`, enabling removes the key."""
    pd = os.path.abspath(project_dir)

    def mutate(overlay):
        found = _find_rule(pd, rule_id, overlay)
        if not found:
            raise ConfigError(["rule '%s' not found" % rule_id])
        path, doc, seq, item = found
        if enabled:
            if "enable" in item:
                del item["enable"]
        else:
            item["enable"] = False
        overlay[path] = _rt_dump(doc)
        return _rel(pd, path)

    return _transaction(pd, mutate)


def write_notify(project_dir, notify_dict) -> None:
    """Replace the content of notify.yml with `notify_dict` (channels/receivers/groups/contacts), keeping
    comments of untouched parts. The file is written 0600 (it holds bot tokens)."""
    pd = os.path.abspath(project_dir)
    if not isinstance(notify_dict, dict):
        raise ConfigError(["notify must be a mapping"])
    new = _clean(notify_dict)

    def mutate(overlay):
        path = os.path.join(pd, "notify.yml")
        doc, _ = _rt_load(path, overlay)
        _sync(doc, new)
        overlay[path] = _rt_dump(doc)

    _transaction(pd, mutate)


def write_settings(project_dir, patch) -> None:
    """Deep-merge `patch` into main.yml `default:` (a None value removes a key)."""
    from ruamel.yaml.comments import CommentedMap
    pd = os.path.abspath(project_dir)
    if not isinstance(patch, dict):
        raise ConfigError(["settings patch must be a mapping"])
    patch = _clean_keep_none(patch)

    def mutate(overlay):
        path = os.path.join(pd, "main.yml")
        doc, _ = _rt_load(path, overlay)
        if not isinstance(doc.get("default"), CommentedMap):
            doc["default"] = CommentedMap()
        _patch(doc["default"], patch)
        overlay[path] = _rt_dump(doc)

    _transaction(pd, mutate)


def _clean_keep_none(o):
    if isinstance(o, dict):
        return {k: _clean_keep_none(v) for k, v in o.items()}
    return _clean(o)


def write_datasources(project_dir, ds_dict) -> None:
    """Replace main.yml `datasources:` ({'prometheus': {grp: [endpoints]}, 'canary': {grp: [queries]}})."""
    pd = os.path.abspath(project_dir)
    if not isinstance(ds_dict, dict):
        raise ConfigError(["datasources must be a mapping"])
    new = _clean(ds_dict)
    errs: List[str] = []
    _parse_datasources(new, errs)
    if errs:
        raise ConfigError(errs)

    def mutate(overlay):
        path = os.path.join(pd, "main.yml")
        doc, _ = _rt_load(path, overlay)
        if isinstance(doc.get("datasources"), dict):
            _sync(doc["datasources"], new)
        else:
            doc["datasources"] = _to_rt(new)
        overlay[path] = _rt_dump(doc)

    _transaction(pd, mutate)
