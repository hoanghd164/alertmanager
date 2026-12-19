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
import hashlib
import io
import logging
import math
import os
import tempfile
import threading
import time
import re
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import yaml

from . import paths
from .util import atomic_write, backup_sort_key, backup_stamp, parse_duration

log = logging.getLogger("alm.config")

# --------------------------------------------------------------------------------------
# constants
# --------------------------------------------------------------------------------------

SEVERITIES = ("info", "warning", "error", "critical")
SEV_RANK = {s: i for i, s in enumerate(SEVERITIES)}
WHEN_OPS = (">", ">=", "<", "<=")
LOG_LEVEL_NAMES = ("debug", "info", "warning", "error", "critical")
# labels never part of a series identity (nor of the stored labels): the metric name and Prometheus HA replica labels, so a leader
# switch between replicas does not re-key every alert. Everything else (job, instance, ...) is part of the identity.
IDENTITY_DROP = frozenset({"__name__", "prometheus", "prometheus_replica", "__replica__"})
BAND_MODES = ("up_only", "improving", "both")
ABSENT_MODES = ("nodata", "resolve")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}\Z")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")         # receiver/group/channel names
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}\.ya?ml\Z")  # rule file base names
_HYST_MAX = 1e15                                                     # larger hysteresis values are never meant
SHARED_DIR = "shared"                                                # ../shared/x.yml is allowed
FAR_FUTURE = 253402300799.0                                          # `maintenance: true`

# keys a rule may carry (anything else -> lint warning, typo catcher)
RULE_KEYS = ("id", "title", "enable", "query", "when", "levels", "unit", "hysteresis", "states", "bad",
             "for", "repeat", "every", "groups", "on_absent", "depends_on", "match_on", "notify",
             "contacts", "runbook", "message", "resolved_message", "drop_labels", "hide_labels", "show_labels", "rename_labels",
             "overrides", "band_change", "max_series", "send_resolved")
# rule keys that may be given a default in main.yml `rule_defaults`
DEFAULTABLE = ("for", "repeat", "every", "groups", "on_absent", "notify", "contacts", "runbook",
               "drop_labels", "hide_labels", "show_labels", "rename_labels", "band_change", "max_series", "hysteresis",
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
        self.internal = False                  # True: an unexpected failure (I/O, bug), not a user mistake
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
        # how long the step-by-step timeline of an alert is kept after it resolved (0 = delete right away, up to 90d)
        "timeline_keep": "7d",
        # which band changes of an open alert are announced: up_only | improving | both
        "notify_band_change": "up_only",
        # flapping protection: reopen counting window, reopens before muting, mute duration (seconds)
        "flapping": {"window_seconds": 600, "max_reopens": 3, "mute_seconds": 1800},
        # more than `threshold` same rule/kind/severity/receiver messages in a loop -> one digest of max_items lines
        "digest": {"threshold": 5, "max_items": 20},
        # message delivery: master switch, telegram text format (markdown|html|text), queue bounds
        # (size, max age in seconds), sender threads, per-chat messages per minute
        "msg": {"send_msg": True, "form_msg": "markdown", "queue_max_size": 1000,
                "queue_max_age_seconds": 900, "telegram_workers": 8, "per_chat_rate": 20,
                "show_group": True},                    # False = no "Datasource_group:" line in alert messages
        # read-only PromQL API for outside clients (Bearer token, see Settings > Query API). Off = every token is refused.
        "query_api": {"enable": False, "rate_per_min": 60, "debug_enable": False},     # requests per token per minute; 0 = unlimited; debug_enable = tokens of scope debug (alm's own logs/state/DB, read only)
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
        # `levels` (a list of debug|info|warning|error|critical) wins when it is not empty: exactly those levels are written.
        # Empty = the older threshold `level` (that level and everything above it).
        "logging": {"dir": "log", "level": "info", "levels": [], "rotate": "size", "max_mb": 10, "backups": 7, "console": True},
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


class _Unreadable(Exception):
    """File exists but cannot be read as UTF-8 text."""


class _Loader(yaml.SafeLoader):
    def __init__(self, stream):
        yaml.SafeLoader.__init__(self, stream)
        self.dup_keys = []


def _construct_map(loader, node):
    own = [(kn, vn) for kn, vn in node.value if kn.tag != "tag:yaml.org,2002:merge"]
    loader.flatten_mapping(node)               # `<<: *base` entries first; explicit keys override them
    d = LDict()
    d.line = node.start_mark.line + 1
    seen = set()
    own_ids = set(id(kn) for kn, _ in own)
    for knode, vnode in node.value:
        k = loader.construct_object(knode, deep=True)
        try:
            hash(k)
        except TypeError:
            raise yaml.constructor.ConstructorError(None, None, "unhashable key", knode.start_mark)
        if id(knode) in own_ids:               # duplicates are only reported among the node's OWN keys
            if k in seen:
                loader.dup_keys.append((k, knode.start_mark.line + 1))
            seen.add(k)
        d[k] = loader.construct_object(vnode, deep=True)
    return d


_Loader.add_constructor("tag:yaml.org,2002:map", _construct_map)


def _read_text(path, overlay=None, raw=False):
    """File text (None when missing). raw=True keeps CR/LF bytes as they are (the writer needs the EOL style)."""
    path = os.path.abspath(path)
    if overlay and path in overlay:
        return overlay[path]
    try:
        with open(path, "r", encoding="utf-8", newline="" if raw else None) as f:
            return f.read()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        raise _Unreadable("%s" % e)


def _load_yaml(path, rel, errors, overlay=None, required=True):
    """Parse a YAML file into plain data. Problems are appended to `errors`; returns None on failure."""
    try:
        text = _read_text(path, overlay)
    except _Unreadable as e:
        errors.append("%s: cannot read file: %s" % (rel, e))
        return None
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
    except (ValueError, OverflowError, TypeError, RecursionError) as e:
        errors.append("%s: YAML error: %s" % (rel, e))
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
    except (TypeError, ValueError, OverflowError):
        return str(x)
    if not math.isfinite(f):
        return repr(f)
    return str(int(f)) if f == int(f) and abs(f) < 1e15 else repr(f)


def _num(x, what="value"):
    if isinstance(x, bool):
        raise ValueError("%s %r must be a number" % (what, x))
    try:
        f = float(x) if isinstance(x, (int, float)) else float(str(x).strip())
    except ValueError:
        raise ValueError("%s %r is not a number" % (what, x))
    except OverflowError:
        raise ValueError("%s is too large" % what)
    if not math.isfinite(f):
        raise ValueError("%s %r must be a finite number (nan/inf are not allowed)" % (what, x))
    return f


def _dur_str(sec: int):
    sec = int(sec)
    if sec == 0:
        return 0
    for u, size in (("w", 604800), ("d", 86400), ("h", 3600), ("m", 60)):
        if sec % size == 0:
            return "%d%s" % (sec // size, u)
    return "%ds" % sec


def _pdur(v, default=0):
    """parse_duration that only ever raises ValueError (nan/inf/huge numbers included)."""
    if isinstance(v, float) and not math.isfinite(v):
        raise ValueError("bad duration %r (must be a finite number)" % (v,))
    try:
        return parse_duration(v, default)
    except OverflowError:
        raise ValueError("bad duration %r (too large)" % (v,))


def _dur(v, what, errs, default=0):
    if v is True:                               # `false` is how a YAML 1.1 loader reads `off`; `true` is never a duration
        errs.append("%s: must be a duration such as 30s or 2m (got true)" % what)
        return default
    try:
        n = _pdur(v, default)
    except ValueError as e:
        errs.append("%s: %s" % (what, e))
        return default
    if n < 0:
        errs.append("%s: duration must not be negative" % what)
        return default
    if n > 3650 * 86400:
        errs.append("%s: duration is longer than 10 years" % what)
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
            if isinstance(x, (dict, list, bool)) or x is None:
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
    send_resolved: bool = True                       # False = the alert still closes (state + history), no Resolved message is sent
    hide_labels: List[str] = field(default_factory=list)     # hidden from the message only; series identity and stored labels keep them (legacy `drop_labels` is folded in)
    show_labels: List[str] = field(default_factory=list)     # labels printed as their own `Name: value` line in the message
    rename_labels: Dict[str, str] = field(default_factory=dict)
    overrides: List[Override] = field(default_factory=list)
    band_change: Optional[str] = None                # None = settings.notify_band_change
    max_series: Optional[int] = None                 # None = datasource_policy.max_series
    notify_plain: bool = False                       # the rule's own `notify` was a plain string (no merge)
    file: str = field(default="", compare=False)
    line: int = field(default=0, compare=False)
    unknown_keys: List[str] = field(default_factory=list, compare=False)
    deprecated_keys: List[str] = field(default_factory=list, compare=False)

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
        if self.notify_plain and set(self.notify) == {"default"}:
            d["notify"] = self.notify["default"]   # plain string: re-parsing must not merge rule_defaults.notify
        else:
            d["notify"] = dict(self.notify)
        d["contacts"] = list(self.contacts)
        d["runbook"] = self.runbook
        d["message"] = self.message
        d["resolved_message"] = self.resolved_message
        d["hide_labels"] = list(self.hide_labels)
        d["show_labels"] = list(self.show_labels)
        d["rename_labels"] = dict(self.rename_labels)
        if not self.send_resolved:
            d["send_resolved"] = False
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
    try:
        f = float(x)
    except (OverflowError, TypeError, ValueError):
        raise ConfigError(["number %r is not a usable finite number" % (str(x)[:40],)])
    if not math.isfinite(f):
        raise ConfigError(["number %r must be finite (nan/inf are not allowed)" % (x,)])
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
    errs.append("%s: must be true or false (got %r)" % (what, v))          # strict: "no", "false" (strings) and 0/1 are not booleans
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
    send_resolved = _parse_bool(merged.get("send_resolved"), "`send_resolved`", errs_rule)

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
            elif hyst > _HYST_MAX:
                e("`hysteresis` %s is absurdly large (max %s)" % (fmt_num(hyst), fmt_num(_HYST_MAX)))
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
                    if oh < 0:
                        e("%s: `hysteresis` must be >= 0" % where)
                        oh = None
                    elif oh > _HYST_MAX:
                        e("%s: `hysteresis` %s is absurdly large (max %s)" % (where, fmt_num(oh), fmt_num(_HYST_MAX)))
                        oh = None
                except ValueError as ex:
                    e("%s: %s" % (where, ex))
            overrides.append(Override({str(k): str(v) for k, v in m.items()}, lv,
                                      None if ov.get("unit") is None else str(ov["unit"]), oh))

    for_s = _dur(merged.get("for", 0), "`for`", errs_rule)
    repeat_s = _dur(merged.get("repeat", 0), "`repeat`", errs_rule)
    n_before = len(errs_rule)
    every_s = _dur(merged.get("every", 30), "`every`", errs_rule, default=0)   # "0"/"off"/numeric 0 -> 0 -> error
    if every_s <= 0:
        if len(errs_rule) == n_before:
            e("`every` must be greater than 0")
        every_s = 30

    # on_absent
    d_abs = defaults.get("on_absent")
    exp_default = 86400
    if isinstance(d_abs, dict) and d_abs.get("expire") is not None:
        try:
            exp_default = _pdur(d_abs.get("expire"), 0)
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
    notify_plain = bool(notify) and isinstance(raw.get("notify"), str)
    if notify and isinstance(raw.get("notify"), dict):   # a plain-string notify is the rule's single target: no merge
        for k, v in dn.items():                 # whole rule_defaults.notify map; the rule's own keys win
            notify.setdefault(k, v)

    band = merged.get("band_change")
    if band is not None:
        band = str(band).strip().lower()
        if band not in BAND_MODES:
            e("`band_change` must be one of %s (got %r)" % (", ".join(BAND_MODES), band))
            band = None
    ms = merged.get("max_series")
    if ms is not None:
        try:
            if isinstance(ms, bool) or (isinstance(ms, float) and ms != int(ms)):
                raise ValueError
            ms = int(ms)
            if ms < 1:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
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
    hide = _str_list(merged.get("hide_labels"), "`hide_labels`", errs_rule)
    for x in _str_list(merged.get("drop_labels"), "`drop_labels`", errs_rule):      # removed key: now only hides the label (what it was mostly used for)
        if x not in hide:
            hide.append(x)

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
        hide_labels=hide, show_labels=_str_list(merged.get("show_labels"), "`show_labels`", errs_rule),
        rename_labels={str(k): str(v) for k, v in rename.items()}, overrides=overrides,
        send_resolved=send_resolved, band_change=band, max_series=ms, notify_plain=notify_plain, file=file, line=line, unknown_keys=unknown,
        deprecated_keys=["drop_labels"] if raw.get("drop_labels") else [])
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
        mu = self.maintenance_until
        if mu is not None:
            iso = None
            if isinstance(mu, (int, float)) and math.isfinite(mu) and mu < FAR_FUTURE:
                try:
                    iso = _dt.datetime.fromtimestamp(mu).strftime("%Y-%m-%dT%H:%M:%S")
                except (OverflowError, OSError, ValueError):
                    iso = None
            if iso is None:                       # FAR_FUTURE / out of range -> the `maintenance: true` form
                d["maintenance"] = True
            else:
                d["maintenance_until"] = iso
        return d


def _parse_until(v, what, errs):
    if v in (None, "", False):
        return None
    if isinstance(v, bool):
        return FAR_FUTURE
    bad = "%s: maintenance_until %r is not an ISO time like 2026-12-06T06:00:00" % (what, v)
    try:
        if isinstance(v, (int, float)):
            f = float(v)
            if not math.isfinite(f):
                errs.append(bad)
                return None
            return min(f, FAR_FUTURE)
        if isinstance(v, _dt.datetime):
            return min(v.timestamp(), FAR_FUTURE)
        if isinstance(v, _dt.date):
            return min(_dt.datetime(v.year, v.month, v.day).timestamp(), FAR_FUTURE)
        return min(_dt.datetime.fromisoformat(str(v).strip()).timestamp(), FAR_FUTURE)
    except (ValueError, OverflowError, OSError):
        errs.append(bad)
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
        for cname, ch in list(self.channels.items()):      # one place: `type: Telegram` works at send time too
            if isinstance(ch, dict) and isinstance(ch.get("type"), str) and ch["type"] != ch["type"].strip().lower():
                ch = dict(ch)
                ch["type"] = ch["type"].strip().lower()
                self.channels[cname] = ch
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
            if not isinstance(ch, str) or ch not in self.channels:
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
                "type": str((ch or {}).get("type", "")).strip().lower() if isinstance(ch, dict) else "",
                "chat_id": str(r.get("chat_id", "")).strip(), "topic_id": topic,
                "channel_cfg": ch if isinstance(ch, dict) else {}}


# --------------------------------------------------------------------------------------
# settings validation
# --------------------------------------------------------------------------------------

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


_SECTION_EXTRA_KEYS = {
    # keys read by datasource.Policy.from_settings (settings.yml names + short aliases), engine (targets_refresh)
    "datasource_policy": ("groups", "targets_refresh", "targets_ttl", "targets_ttl_s", "flap_window", "flap_min_samples",
                          "flap_error_rate", "ewma_alpha", "probe_interval_s", "promote_min_s", "latency_for_s",
                          "min_active_s", "timeout_s"),
    "logging": (),
}
_PROXY_KEYS = ("enable", "http", "https", "ipaddr", "port")


def _warn_unknown_setting_keys(s, warns):
    """WARNING (never an error) for keys inside a settings section that nothing reads (typo catcher)."""
    base = default_settings()
    for sect, dv in base.items():
        if not isinstance(dv, dict) or sect == "rule_defaults":
            continue
        cur = s.get(sect)
        if not isinstance(cur, dict):
            continue
        known = set(dv) | set(_SECTION_EXTRA_KEYS.get(sect, ()))
        for k in cur:
            if k not in known:
                warns.append("main.yml: unknown setting default.%s.%s (typo? it is ignored; known: %s)"
                             % (sect, k, ", ".join(sorted(known))))
    px = (s.get("datasource_policy") or {}).get("proxies") if isinstance(s.get("datasource_policy"), dict) else None
    if isinstance(px, dict):
        for k in px:
            if k not in _PROXY_KEYS:
                warns.append("main.yml: unknown setting default.datasource_policy.proxies.%s (known: %s)"
                             % (k, ", ".join(_PROXY_KEYS)))


def _validate_settings(s, errs, warns=None):
    def get(path, root=None):
        cur = s if root is None else root
        for p in path.split("."):
            if not isinstance(cur, dict) or p not in cur:
                return None
            cur = cur[p]
        return cur

    def num(path, lo=None, integer=False, root=None, label=None):
        v = get(path, root)
        label = label or "default." + path
        if v is None:
            return
        if (isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                or (integer and int(v) != v)):
            errs.append("main.yml: %s must be %s (got %r)" % (label, "an integer" if integer else "a finite number", v))
        elif lo is not None and v < lo:
            errs.append("main.yml: %s must be >= %s (got %r)" % (label, lo, v))
        elif v > 1e9:                                           # 1e20 s loops, 1e20 workers: never meant
            errs.append("main.yml: %s must be <= 1000000000 (got %r)" % (label, v))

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

    def dur(path, positive=False, root=None, label=None):
        v = get(path, root)
        label = label or "default." + path
        if v is None:
            return
        try:
            n = _pdur(v, 0)
            if positive and n <= 0:
                errs.append("main.yml: %s must be greater than 0" % label)
        except ValueError as e:
            errs.append("main.yml: %s: %s" % (label, e))

    for sect in ("startup", "flapping", "digest", "msg", "telegram_proxies", "datasource_policy",
                 "healthcheck", "logging", "database", "rule_defaults", "query_api"):
        v = get(sect)
        if v is not None and not isinstance(v, dict):
            errs.append("main.yml: default.%s must be a mapping (got %r)" % (sect, v))
            s[sect] = {}
    num("interval", 1)
    boolean("startup.silence_existing")
    keep = get("timeline_keep")
    if keep is not None:
        try:
            if isinstance(keep, bool) or not 0 <= _pdur(keep, 0) <= 90 * 86400:
                raise ValueError("must be between 0 and 90d")
        except ValueError as e:
            errs.append("main.yml: default.timeline_keep: %s" % e)
    enum("notify_band_change", BAND_MODES)
    for k in ("window_seconds", "max_reopens", "mute_seconds"):
        num("flapping." + k, 0, True)
    num("digest.threshold", 1, True)
    num("digest.max_items", 1, True)
    boolean("query_api.enable")
    boolean("query_api.debug_enable")
    num("query_api.rate_per_min", 0, True)
    boolean("msg.send_msg")
    boolean("msg.show_group")
    enum("msg.form_msg", ("markdown", "html", "text"))
    num("msg.queue_max_size", 1, True)
    num("msg.queue_max_age_seconds", 0)
    num("msg.telegram_workers", 1, True)
    num("msg.per_chat_rate", 0.01)
    boolean("telegram_proxies.enable")
    num("telegram_proxies.port", 1, True)
    pxv = get("telegram_proxies.port")
    if isinstance(pxv, (int, float)) and not isinstance(pxv, bool) and pxv > 65535:
        errs.append("main.yml: default.telegram_proxies.port must be <= 65535 (got %r)" % (pxv,))
    pxh = get("telegram_proxies.ipaddr")
    if isinstance(pxh, str) and not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?|\[[0-9A-Fa-f:.]+\]", pxh):
        errs.append("main.yml: default.telegram_proxies.ipaddr must be a host name or an IP address (got %r)" % (pxh,))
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
    grp = get("datasource_policy.groups")
    if grp is not None and not isinstance(grp, dict) and grp != []:     # `groups: []` = no overrides (runtime: `or None`)
        errs.append("main.yml: default.datasource_policy.groups must be a mapping group -> overrides (got %r)" % (grp,))
    elif grp:
        for g, ov in grp.items():              # per-group overrides: same validators as the global keys
            lab = "default.datasource_policy.groups.%s" % g
            if ov is None or ov == []:         # all keys commented out / empty: runtime treats it as {}
                continue
            if not isinstance(ov, dict):
                errs.append("main.yml: %s must be a mapping (got %r)" % (lab, ov))
                continue
            for k in ("timeout_seconds", "latency_ratio"):
                num(k, 0.1 if k == "timeout_seconds" else 1, False, ov, lab + "." + k)
            for k in ("promote_after", "unhealthy_after", "nodata_after", "max_series", "max_workers"):
                num(k, 1, True, ov, lab + "." + k)
            for k in ("promote_min_seconds", "latency_min_diff_ms", "min_active_seconds", "failover_grace_loops"):
                num(k, 0, False, ov, lab + "." + k)
            for k in ("probe_interval",):
                dur(k, True, ov, lab + "." + k)
            dur("latency_for", False, ov, lab + ".latency_for")
    string("datasource_notify")
    boolean("healthcheck.enable")
    string("healthcheck.notify")
    sch = get("healthcheck.schedules")
    if sch is not None:
        if not isinstance(sch, list) or not all(isinstance(x, str) and _HHMM.match(x) for x in sch):
            errs.append("main.yml: default.healthcheck.schedules must be a list of \"HH:MM\" strings (got %r)" % (sch,))
    enum("logging.level", ("debug", "info", "warning", "error", "critical"))
    lv = get("logging.levels")
    if lv is not None and (not isinstance(lv, list) or not all(isinstance(x, str) and x.lower() in LOG_LEVEL_NAMES for x in lv)):
        errs.append("main.yml: default.logging.levels must be a list of %s (got %r)" % ("|".join(LOG_LEVEL_NAMES), lv))
    enum("logging.rotate", ("size", "daily", "none"))
    num("logging.max_mb", 0.1)
    num("logging.backups", 0, True)
    boolean("logging.console")
    string("logging.dir")
    string("database.path")
    cf = get("config_files")
    if cf is not None and not (isinstance(cf, list) and all(isinstance(x, str) for x in cf)):
        errs.append("main.yml: default.config_files must be a list of file paths (got %r)" % (cf,))
    dpx = get("datasource_policy.proxies")
    if dpx is not None and not isinstance(dpx, dict):
        errs.append("main.yml: default.datasource_policy.proxies must be a mapping (got %r)" % (dpx,))
    elif isinstance(dpx, dict):
        boolean("datasource_policy.proxies.enable")
        if dpx.get("enable") is True and str(dpx.get("ipaddr", "")).strip().lower() == "x":
            errs.append("main.yml: default.datasource_policy.proxies.ipaddr is the placeholder 'x'; set a real host")
    if get("telegram_proxies.enable") is True and str(get("telegram_proxies.ipaddr")).strip().lower() == "x":
        errs.append("main.yml: default.telegram_proxies.ipaddr is the placeholder 'x' while enable is true; set a real host")
    if warns is not None:
        _warn_unknown_setting_keys(s, warns)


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
    ident: str = ""                         # name for the default DB/lock/log files (see paths.project_name)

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


def _clean_user_default(user_default, errors):
    """Drop null scalars (the built-in default stays) and reject non-mapping values for mapping sections."""
    base = default_settings()
    out = {}
    for k, v in user_default.items():
        dv = base.get(k)
        if isinstance(dv, dict):
            if not isinstance(v, dict):
                errors.append("main.yml: default.%s must be a mapping (got %s)"
                              % (k, "empty/null" if v is None else repr(v)))
                continue
            sub = {}
            for k2, v2 in v.items():
                if k != "rule_defaults" and isinstance(dv.get(k2), dict) and not isinstance(v2, dict):
                    errors.append("main.yml: default.%s.%s must be a mapping (got %s)"
                                  % (k, k2, "empty/null" if v2 is None else repr(v2)))
                    continue
                if v2 is None:
                    continue
                sub[k2] = v2
            out[k] = sub
        elif v is None and k in base:
            continue
        else:
            out[k] = v
    return out


def _load(project_dir, overlay=None) -> Project:
    proj, errors = _load_core(project_dir, overlay)
    if errors or proj is None:
        raise ConfigError(errors)
    return proj


def _load_core(project_dir, overlay=None):
    """-> (Project or None, errors). The project is built from whatever loaded (partial when errors exist);
    None only when main.yml itself is unusable."""
    pd = os.path.abspath(project_dir)
    errors: List[str] = []
    warnings: List[str] = []
    name = os.path.basename(pd.rstrip(os.sep))
    main_path = os.path.join(pd, "main.yml")
    if not os.path.isdir(pd):
        return None, ["%s: project directory not found" % pd]
    main = _load_yaml(main_path, "main.yml", errors, overlay)
    if main is None:
        return None, errors
    if not isinstance(main, dict):
        return None, errors + ["main.yml: top level must be a mapping with `default:` and `datasources:`"]
    for k in main:
        if k not in ("default", "datasources", "rules"):
            warnings.append("main.yml: unknown top-level key %r (known: default, datasources, rules)" % (k,))
    user_default = main.get("default")
    if user_default is None:
        user_default = {}
    if not isinstance(user_default, dict):
        errors.append("main.yml: `default` must be a mapping")
        user_default = {}
    settings = _deep_merge(default_settings(), _clean_user_default(user_default, errors))
    unk = [k for k in user_default if k not in default_settings()]
    for k in unk:
        if k in ("datasources", "rules"):
            continue
        warnings.append("main.yml: unknown setting default.%s (typo? it is ignored)" % k)
    _validate_settings(settings, errors, warnings)
    dbp = settings["database"].get("path")
    if isinstance(dbp, str):
        settings["database"]["path"] = dbp.replace("<project>", paths.project_name(pd))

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

    proj = Project(name=name, dir=pd, settings=settings, rules=rules, datasources=groups, canary=canary,
                   notify=notify, files=read_files, sig=() if overlay or errors else signature(pd),
                   load_warnings=warnings, ident=paths.project_name(pd))
    return proj, errors


def load_project(project_dir) -> Project:
    """Load and validate a project directory. Raises ConfigError carrying ALL problems."""
    return _load(project_dir)


# --------------------------------------------------------------------------------------
# lint
# --------------------------------------------------------------------------------------

_TRAILING_FILTER = re.compile(r"(>=|<=|==|!=|>|<)\s*(bool\s+)?-?\d+(\.\d+)?\s*$")
_PLACEHOLDER = re.compile(r"\{\{\s*([^}]*?)\s*\}\}")
_GROUP_KW = re.compile(r"(?<![\w:.])(by|without|on|ignoring|group_left|group_right)\s*\(")
_LABEL_LIST = re.compile(r"""\s*(?:(?:[A-Za-z_][\w.]*|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')(?:\s*,\s*(?:[A-Za-z_][\w.]*|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'))*\s*,?)?\s*\Z""")


def _snip(text: str, pos: int, n: int = 36) -> str:
    return " ".join(text[pos:pos + n].split())


def template_brace_problems(text: str) -> List[str]:
    """Unbalanced `{{ ... }}` in a message template. Literal single braces (JSON-like text) are fine."""
    out: List[str] = []
    s = str(text or "")
    i, n, lit = 0, len(s), 0
    while i < n:
        two = s[i:i + 2]
        if two == "{{":
            j = s.find("}", i + 2)
            if j < 0:
                out.append("`%s` has no closing `}}`" % _snip(s, i))
                break
            inner = s[i + 2:j]
            if "{{" in inner:
                out.append("`%s` is not closed with `}}` before the next `{{`" % _snip(s, i, j - i + 1))
                i = i + 2
                continue
            if s[j:j + 2] != "}}":
                out.append("`%s` is not closed with `}}`" % _snip(s, i, j - i + 1))
                i = j + 1
                continue
            i = j + 2
            continue
        c = s[i]
        if c == "{":
            lit += 1
        elif c == "}":
            if lit > 0:
                lit -= 1
            elif two == "}}":
                out.append("`}}` at position %d has no opening `{{` (near `%s`)" % (i, _snip(s, max(0, i - 15), 30)))
                i += 2
                continue
        i += 1
    return out


def promql_structure_problem(q: str) -> Optional[str]:
    """Lightweight structural PromQL check (NOT a parser): empty query, closed strings, balanced () [] {},
    and the label list after by/without/on/ignoring/group_left/group_right. First problem or None."""
    s = str(q or "")
    if not s.strip():
        return "query is empty"
    stack: List[Tuple[str, int]] = []
    pairs = {")": "(", "]": "[", "}": "{"}
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == "#":
            j = s.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if c in "\"'`":
            j = i + 1
            while j < n and s[j] != c:
                j += 2 if (s[j] == "\\" and c != "`") else 1
            if j >= n:
                return "unclosed %s at position %d near `%s`" % (c, i, _snip(s, i))
            i = j + 1
            continue
        if c in "([{":
            stack.append((c, i))
        elif c in ")]}":
            if not stack:
                return "unexpected `%s` at position %d near `%s`" % (c, i, _snip(s, max(0, i - 20), 30))
            o, p = stack.pop()
            if o != pairs[c]:
                return "`%s` at position %d does not match `%s` opened at position %d near `%s`" % (c, i, o, p, _snip(s, max(0, i - 20), 30))
        i += 1
    if stack:
        o, p = stack[-1]
        return "unclosed `%s` at position %d near `%s`" % (o, p, _snip(s, p))
    # label lists: contents of by (...) etc. must be comma separated names, so a forgotten `)` is caught even
    # when the total parenthesis count still balances (e.g. `avg by (host rate(x[5m]))`)
    depth_brace = 0
    i = 0
    while i < n:
        c = s[i]
        if c == "#":
            j = s.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if c in "\"'`":
            j = i + 1
            while j < n and s[j] != c:
                j += 2 if (s[j] == "\\" and c != "`") else 1
            i = j + 1
            continue
        if c == "{":
            depth_brace += 1
        elif c == "}":
            depth_brace -= 1
        elif depth_brace <= 0 and c.isalpha():
            m = _GROUP_KW.match(s, i)
            if m and (i == 0 or not (s[i - 1].isalnum() or s[i - 1] in "_:.")):
                k = m.end()
                j = k
                while j < n and s[j] != ")":
                    if s[j] in "\"'":
                        q = s[j]
                        j += 1
                        while j < n and s[j] != q:
                            j += 2 if s[j] == "\\" else 1
                    j += 1
                if j >= n or not _LABEL_LIST.match(s[k:j]):
                    return "malformed `%s (...)` label list at position %d near `%s`: expected comma separated label names closed by `)`" % (m.group(1), i, _snip(s, i, 40))
                i = j
                continue
            while i < n and (s[i].isalnum() or s[i] in "_:."):
                i += 1
            continue
        i += 1
    return None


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


def _check_level_order(levels, when, what, warns):
    """Warn when a higher-severity band sits on the 'wrong' side of a lower-severity one."""
    lv = sorted(levels, key=lambda x: x[0], reverse=when in ("<", "<="))     # least -> most extreme threshold
    ranks = [SEV_RANK.get(sv, 0) for _t, sv in lv]
    if any(b < a for a, b in zip(ranks, ranks[1:])):
        warns.append("%s: severity order contradicts the thresholds (with `when: %s` the more extreme threshold "
                     "should carry the higher severity): %s" % (what, when, ", ".join(
                         "%s: %s" % (fmt_num(t), sv) for t, sv in lv)))


def _rule_severities(r):
    sev = {sv for _t, sv in r.levels} if r.kind == "levels" else {sp.sev for sp in r.states if sp.sev}
    if r.kind == "levels":
        for o in r.overrides:
            sev.update(sv for _t, sv in o.levels)
    return sev


def shared_database_problems(project: Project, warns: Optional[List[str]] = None) -> List[str]:
    """Errors for ENABLED sibling projects (same config dir) whose resolved database.path is the same file as this
    project's: two engines on one SQLite state corrupt each other's alerts. A disabled sibling only adds a warning
    (to `warns` when given) so a healthy enabled engine is never refused because of a retired project."""
    out: List[str] = []
    pd = project.dir
    parent = os.path.dirname(pd)
    reg = os.path.join(parent, "projects.yml")
    on = None                                           # None = no readable registry: treat every sibling as enabled
    if os.path.isfile(reg):
        try:
            from . import projects as _projects
            on = set(_projects.enabled(reg, create=False))
        except Exception:
            on = None
    try:
        mine = os.path.realpath(paths.db_path(project.ident, project.settings))
        names = sorted(os.listdir(parent))
    except OSError:
        return out
    for n in names:
        sd = os.path.join(parent, n)
        if (n == os.path.basename(pd) or n.startswith(".") or n.lower() == SHARED_DIR or not NAME_RE.match(n)
                or not os.path.isfile(os.path.join(sd, "main.yml"))):
            continue
        try:
            with open(os.path.join(sd, "main.yml"), encoding="utf-8") as f:
                raw = yaml.safe_load(f)
            dflt = raw.get("default") if isinstance(raw, dict) else None
            p = ((dflt or {}).get("database") or {}).get("path") if isinstance(dflt, dict) else None
            sset = {"database": {"path": str(p).replace("<project>", paths.project_name(sd))}} if p else None
            other = os.path.realpath(paths.db_path(paths.project_name(sd), sset))
        except Exception:
            continue
        if other == mine:
            if on is not None and n not in on:
                if warns is not None:
                    warns.append("main.yml: default.database.path resolves to %s, the same database file as the disabled "
                                 "project '%s'; do not enable both" % (mine, n))
                continue
            out.append("main.yml: default.database.path resolves to %s, the same database file as project '%s'; two projects "
                       "must never share one database" % (mine, n))
    return out


def lint(project: Project) -> Tuple[List[str], List[str]]:
    """Semantic checks. Returns (errors, warnings); location suffix ``[file:line]`` where known."""
    errs: List[str] = []
    warns: List[str] = list(project.load_warnings)
    warns.extend(project.notify.warnings)
    s = project.settings
    nt = project.notify
    errs.extend(shared_database_problems(project, warns))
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
        if r.deprecated_keys:
            W("`drop_labels` was removed: its labels are now only hidden from the message (same as `hide_labels`) and no longer "
              "merge series; rename the key to `hide_labels`, and use `max by (...)` in the query to merge series")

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
            _sub = []
            _check_level_order(r.levels, r.when, "levels", _sub)
            for i, o in enumerate(r.overrides):
                _check_level_order(o.levels, r.when, "overrides[%d].levels" % i, _sub)
            for m in _sub:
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
        if r.enable and r.notify and "default" not in r.notify:
            missing = sorted(_rule_severities(r) - set(r.notify), key=lambda x: SEV_RANK.get(x, 0))
            if missing:
                E("notify has no `default` and no entry for severit%s %s; those alerts would go nowhere"
                  % ("y" if len(missing) == 1 else "ies", ", ".join(missing)))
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

        if r.repeat_s > 0 and (r.repeat_s < r.every_s or r.repeat_s < int(s.get("interval") or 0)):
            W("`repeat` (%ds) is shorter than `every` (%ds) / the engine interval (%ss); a reminder is sent at most once per "
              "loop, so it effectively repeats every %ds"
              % (r.repeat_s, r.every_s, s.get("interval"), max(r.every_s, int(s.get("interval") or 0))))

        # query structure (not a PromQL parser)
        qp = promql_structure_problem(getattr(r, "query", ""))
        if qp:
            E("query: %s" % qp)

        # message placeholders
        for fld in ("message", "resolved_message"):
            for bp in template_brace_problems(getattr(r, fld) or ""):
                E("%s: unbalanced template braces: %s" % (fld, bp))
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
        for d in r.depends_on:
            par = ids.get(d)
            if par is None or d == r.id:
                continue
            if not par.enable:
                warns.append("rule '%s': depends_on '%s' which is disabled; the parent never fires, so it "
                             "suppresses nothing%s" % (r.id, d, loc))
            if group_names:
                try:
                    cg = {g for g in group_names if re.fullmatch(r.groups, g)}
                    pg = {g for g in group_names if re.fullmatch(par.groups, g)}
                except re.error:
                    continue
                if cg and pg and not (cg & pg):
                    warns.append("rule '%s': depends_on '%s' but their `groups` regexes match no common datasource "
                                 "group (child %s, parent %s); the parent can never suppress it%s"
                                 % (r.id, d, ",".join(sorted(cg)), ",".join(sorted(pg)), loc))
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


def _ry(fmt=None):
    """ruamel round-trip emitter; `fmt` = (mapping, sequence, offset) sampled from the file being rewritten."""
    from ruamel.yaml import YAML
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    m, sq, off = fmt or (2, 4, 2)
    y.indent(mapping=m, sequence=sq, offset=off)
    return y


def _eol_of(text):
    """Line ending of a file: CRLF only when most of its lines end that way (a mixed file is normalised to the majority)."""
    crlf = text.count("\r\n")
    return "\r\n" if crlf and crlf * 2 > text.count("\n") else "\n"


_PREAMBLE_RE = re.compile(r"^(?:[ \t]*(?:#.*)?\n|%[^\n]*\n)*---(?:[ \t]*|[ \t]+#[^\n]*)\n")


def _sample_indent(text):
    """(mapping, sequence, offset) indents used by `text` (most common wins); (2, 4, 2) when nothing to sample.
    sequence = column of the item content relative to the parent key, offset = column of the dash."""
    from collections import Counter as _C
    maps, seqs = _C(), _C()
    prev = None                                # (indent, ends_with_colon) of the previous content line
    in_block = None                            # indent of a block scalar header line
    for line in text.split("\n"):
        st = line.strip()
        if not st or st.startswith("#"):
            continue
        ind = len(line) - len(line.lstrip(" "))
        if in_block is not None:
            if ind > in_block:
                continue
            in_block = None
        if re.search(r":\s+[|>][-+0-9]*\s*(#.*)?$", st) or re.search(r"^-\s+[|>][-+0-9]*\s*$", st):
            in_block = ind
        if prev is not None and prev[1]:
            if st.startswith("- ") or st == "-":
                body = line[ind + 1:]
                content = ind + 1 + (len(body) - len(body.lstrip(" ")))
                seqs[(content - prev[0], ind - prev[0])] += 1
            elif ind > prev[0] and not st.startswith("-"):
                maps[ind - prev[0]] += 1
        prev = (ind, re.sub(r"\s+#.*$", "", st).endswith(":") and not st.startswith("- "))
    m = maps.most_common(1)[0][0] if maps else 2
    if not seqs:                               # bare list (no sequence under a key): dash column = its own indent
        first = next((l for l in text.lstrip("﻿").split("\n") if l.strip() and not l.lstrip().startswith(("#", "%", "---"))), "")
        if first.lstrip(" ").startswith("- "):
            ind = len(first) - len(first.lstrip(" "))
            body = first[ind + 1:]
            return (m if 2 <= m <= 8 else 2, ind + 1 + (len(body) - len(body.lstrip(" "))), ind)
    if seqs:
        (sq, off), _n = seqs.most_common(1)[0]
    else:
        sq, off = m + 2, m
    if m < 2 or sq < off + 2 or sq < 2 or m > 8 or sq > 12:
        return (2, 4, 2)
    return (m, sq, off)


def _plain(o):
    if isinstance(o, dict):
        out = {}
        for k, v in o.items():
            pk = _plain(k)
            if isinstance(pk, (list, dict)):
                raise ConfigError(["complex (non-scalar) mapping keys are not supported (key %r)" % (pk,)])
            out[pk] = _plain(v)
        return out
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


def _clean(o, keep_none=False):
    """Plain, YAML-friendly copy: None dropped from mappings (unless keep_none), integral floats -> int,
    numeric-string keys kept. Raises ConfigError only (never OverflowError for .inf/.nan/huge keys)."""
    if isinstance(o, Rule):
        o = o.to_dict()
    if isinstance(o, dict):
        out = {}
        for k, v in o.items():
            if v is None and not keep_none:
                continue
            if isinstance(k, float):
                k = _numkey(k)
            out[k] = _clean(v, keep_none)
        return out
    if isinstance(o, (list, tuple)):
        return [_clean(x, keep_none) for x in o]
    if isinstance(o, float) and math.isfinite(o) and o == int(o) and abs(o) < 1e15:
        return int(o)
    return o                                   # .inf/.nan stay floats (validators reject them where it matters)


def _qs(o):
    """A str the writer CREATES that yaml.safe_load (the engine's loader) would read back as another type
    (yes, on, 10:30, 0123, ~, '') becomes a double-quoted scalar. Everything else is returned as is."""
    if type(o) is str and (not _safe_str(o) or o in WHEN_OPS):      # `when` operators are always quoted (<= is legal bare YAML, but easy to misread)
        from ruamel.yaml.scalarstring import DoubleQuotedScalarString
        return DoubleQuotedScalarString(o)
    return o


def _to_rt(o):
    """Plain data -> round-trip nodes; strings (values AND keys) that would not round-trip are quoted here, so
    only nodes the writer creates or changes are ever quoted (loaded nodes keep their exact text)."""
    from ruamel.yaml.comments import CommentedMap, CommentedSeq
    if isinstance(o, dict):
        m = CommentedMap()
        for k, v in o.items():
            m[_qs(k)] = _to_rt(v)
        return m
    if isinstance(o, (list, tuple)):
        s = CommentedSeq()
        for x in o:
            s.append(_to_rt(x))
        return s
    return _qs(o)


def _sync_item(old, i, v):
    """Sync element/value `old[i]` with `v`: same-kind containers are merged in place, scalars replaced when different."""
    from ruamel.yaml.comments import CommentedMap, CommentedSeq
    cur = old[i]
    if isinstance(cur, CommentedMap) and isinstance(v, dict):
        _sync(cur, v)
    elif isinstance(cur, CommentedSeq) and isinstance(v, (list, tuple)) and not v and len(cur):
        # emptying a list: comments of the old items (even the one above the first item) would dump as invalid
        # YAML after `key:`, so the value becomes a fresh flow `[]`
        fresh = CommentedSeq()
        fresh.fa.set_flow_style()
        if isinstance(old, CommentedMap):
            old.ca.items.pop(i, None)            # comment lines attached to the parent key
        old[i] = fresh
    elif isinstance(cur, CommentedSeq) and isinstance(v, (list, tuple)):
        _sync_seq(cur, v)
    elif _plain(cur) != v:
        text = _eol_text(old, i, cur)
        old[i] = _to_rt(v)
        if text:                                 # scalar <-> {endpoint: ...} keeps the item's own `# comment`
            _put_eol(old, i, old[i], text)


def _eol_text(old, i, cur):
    from ruamel.yaml.comments import CommentedMap, CommentedSeq
    try:
        if isinstance(old, CommentedSeq) and not isinstance(cur, (CommentedMap, CommentedSeq)):
            tok = (old.ca.items.get(i) or [None])[0]
            if tok is not None:
                old.ca.items.pop(i, None)
                return str(tok.value).strip().lstrip("#").strip()
        elif isinstance(cur, CommentedMap) and cur:
            k = next(iter(cur))
            tok = (cur.ca.items.get(k) or [None, None, None])[2]
            if tok is not None:
                return str(tok.value).split("\n")[0].strip().lstrip("#").strip()
    except Exception:
        pass
    return ""


def _put_eol(old, i, new, text):
    from ruamel.yaml.comments import CommentedMap
    try:
        if isinstance(new, CommentedMap) and new:
            new.yaml_add_eol_comment(text, key=next(iter(new)))
        elif not isinstance(new, CommentedMap) and hasattr(old, "yaml_add_eol_comment"):
            old.yaml_add_eol_comment(text, i)
    except Exception:
        pass


def _ident(x):
    """Identity of a list element: endpoint address / rule id / override match / scalar text; None = unknown."""
    if isinstance(x, dict):
        for k in ("endpoint", "id"):
            if k in x and isinstance(x[k], (str, int, float)) and not isinstance(x[k], bool):
                return ("v", str(x[k]))
        if isinstance(x.get("match"), dict):
            return ("m", tuple(sorted((str(k), str(v)) for k, v in x["match"].items())))
        return None
    if isinstance(x, (list, tuple)) or x is None:
        return None
    return ("v", str(x))


def _sync_seq(old, new):
    """Make the round-trip list `old` equal `new`. Elements are matched by identity first (endpoint / id /
    override match / scalar value), by index only for what is left, so comments follow the item they describe
    when items are removed or reordered; comments of removed items go away with them."""
    from ruamel.yaml.comments import CommentedMap
    new = list(new)
    olds = list(old)
    used = {}                                   # new index -> old index
    taken = set()
    keys_new = [_ident(v) for v in new]
    for j, kj in enumerate(keys_new):
        if kj is None:
            continue
        for oi, ov in enumerate(olds):
            if oi not in taken and _ident(_plain(ov)) == kj:
                used[j] = oi
                taken.add(oi)
                break
    keys_new_set = set(k for k in keys_new if k is not None)
    for j in range(len(new)):
        if j in used or j >= len(olds) or j in taken:
            continue
        if _ident(_plain(olds[j])) in keys_new_set:     # that old element is wanted elsewhere
            continue
        used[j] = j
        taken.add(j)
    if all(used.get(j) == j for j in range(len(new))) and len(olds) == len(new):
        for j, v in enumerate(new):
            _sync_item(old, j, v)
        return
    slots = dict((i, old.ca.items[i]) for i in list(old.ca.items))
    for i in list(old.ca.items):
        del old.ca.items[i]
    list.clear(old)
    for j, v in enumerate(new):
        if j not in used:
            old.append(_to_rt(v))
            continue
        oi = used[j]
        cur = olds[oi]
        old.append(cur)
        if oi in slots:
            old.ca.items[j] = slots[oi]
        _sync_item(old, j, v)


def _sync(old, new):
    """Make the round-trip mapping `old` equal `new`, touching only what differs (keeps comments)."""
    for k in list(old.keys()):
        if k not in new:
            del old[k]
    for k, v in new.items():
        if k in old:
            _sync_item(old, k, v)
        else:
            old[_qs(k)] = _to_rt(v)


def _patch(old, patch):
    """Deep-merge `patch` into the round-trip mapping `old`; a None value deletes the key."""
    from ruamel.yaml.comments import CommentedMap
    for k, v in patch.items():
        if v is None:
            if k in old:
                del old[k]
        elif isinstance(v, dict) and isinstance(old.get(k), CommentedMap):
            _patch(old[k], v)
        elif k not in old:
            old[_qs(k)] = _to_rt(v)
        elif _plain(old[k]) != v:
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


_PREFIX_LOC_RE = re.compile(r"^\S+:\d+: ")


def _problem_key(msg):
    """Comparable form of a problem: no location (trailing `[loc]` or leading `file:line: `), no parenthesised
    detail (lists of known names change when an unrelated item is added, e.g.
    `channel 'x' does not exist (channels: a, b)`)."""
    return _PREFIX_LOC_RE.sub("", _strip_loc(msg)).split(" (")[0]


def _problems(project_dir, overlay=None):
    """Problems of the project as (comparable key, message) pairs; never raises.

    Load errors plus lint errors; lint also runs on a project that only partly loaded (the rules that parsed)."""
    proj, errors = _load_core(project_dir, overlay)
    out = list(errors)
    if proj is not None:
        try:
            lint_errs, _w = lint(proj)
            out.extend(lint_errs)
        except Exception:                      # partial project with invalid settings: load errors already say so
            pass
    return [(_problem_key(m), m) for m in out]


def _new_problems(before, after):
    """Messages of `after` beyond what `before` already had (multiset difference on location-free text)."""
    have = Counter(k for k, _ in before)
    new = []
    for k, m in after:
        if have.get(k, 0) > 0:
            have[k] -= 1
        else:
            new.append(m)
    return new


def _rt_load(path, overlay):
    from ruamel.yaml.comments import CommentedMap
    from ruamel.yaml.constructor import DuplicateKeyError
    try:
        text = _read_text(path, overlay, raw=True)
    except _Unreadable as e:
        raise ConfigError(["%s: cannot read for editing: %s" % (os.path.basename(path), e)])
    if text is None:
        return CommentedMap(), False
    name = os.path.basename(path)
    bom = text.startswith("\ufeff")
    eol = _eol_of(text)
    text = text.replace("\r\n", "\n")
    if bom:
        text = text[1:]
    pre = _PREAMBLE_RE.match(text)             # comments / %YAML directive / `--- # c` above the document body
    preamble = pre.group(0) if pre else ""
    if preamble:                               # blanked (not cut) so line numbers of the body stay the same
        text = "\n" * preamble.count("\n") + text[len(preamble):]
    try:
        doc = _ry().load(text)
    except DuplicateKeyError as e:
        m = re.search(r"duplicate key (\S+)", str(getattr(e, "problem", "") or e))
        mark = getattr(e, "problem_mark", None)
        raise ConfigError(["%s: duplicate key %s%s; keep a single entry (the file cannot be edited until then)"
                           % (name, m.group(1) if m else "(unknown)",
                              " at line %d" % (mark.line + 1) if mark is not None else "")])
    except Exception as e:
        raise ConfigError(["%s: cannot parse for editing: %s" % (name, e)])
    if doc is None:
        doc = CommentedMap()
        _remember_format(doc, text, eol, bom, preamble)
        return doc, True
    try:
        _plain(doc)                            # rejects complex keys etc. now, with a clear message
    except ConfigError as e:
        raise ConfigError(["%s: %s" % (name, p) for p in e.problems])
    except Exception as e:
        raise ConfigError(["%s: cannot be edited: %s: %s" % (name, type(e).__name__, e)])
    _remember_format(doc, text, eol, bom, preamble)
    return doc, True


def _remember_format(doc, text, eol, bom, preamble=""):
    """Attach what ruamel would otherwise normalise: leading blank lines, EOL style, BOM, indents, final newline."""
    try:
        doc._alm_prefix = re.match(r"(?:[ \t]*\n)*", text).group(0)
        doc._alm_eol = eol
        doc._alm_bom = bom
        doc._alm_fmt = _sample_indent(text)
        doc._alm_end = bool(re.search(r"(?:^|\n)\.\.\.(?:[ \t]+#[^\n]*)?\s*$", text))
        doc._alm_nonl = bool(text) and not text.endswith("\n")
        first = next((l for l in text.split("\n") if l.strip() and not l.lstrip().startswith("#")), "")
        doc._alm_start = first.rstrip() == "---" and not any(l.lstrip().startswith("#") for l in text.split("\n")[:text.split("\n").index(first)])
        if preamble:                           # kept verbatim instead (it already holds the `---` line)
            doc._alm_prefix = preamble
            doc._alm_start = False
        tail = text.rstrip().split("\n")[-1] if text.strip() else ""
        doc._alm_endline = tail.strip() if re.match(r"^\.\.\.(\s+#.*)?\s*$", tail) else ""
    except Exception:
        pass


def _rt_map(path, overlay):
    """Like _rt_load but the top level must be a mapping."""
    doc, existed = _rt_load(path, overlay)
    if not isinstance(doc, dict):
        raise ConfigError(["%s: top level must be a mapping" % os.path.basename(path)])
    return doc, existed


def _yaml11(v):
    """What the engine's loader (PyYAML, YAML 1.1) reads for a plain scalar str that ruamel (1.2) kept as str."""
    if type(v) is str:
        try:
            return yaml.safe_load(v)
        except Exception:
            return v
    return v


def _safe_str(s: str) -> bool:
    """True when `s` written as a plain scalar is read back by yaml.safe_load (YAML 1.1: 10:30, 0123, yes, ~ ...) as the same str."""
    if "\n" in s:
        return True                            # multi-line text: ruamel picks a block/quoted style itself
    try:
        v = yaml.safe_load(s)
    except Exception:
        return False
    return isinstance(v, str) and v == s


def _rt_dump(doc) -> str:
    buf = io.StringIO()
    y = _ry(getattr(doc, "_alm_fmt", None))
    if getattr(doc, "_alm_start", False):
        y.explicit_start = True
    y.dump(doc, buf)
    out = buf.getvalue()
    if getattr(doc, "_alm_end", False) and not out.rstrip().endswith("..."):
        out = out.rstrip("\n") + "\n...\n"
    endline = getattr(doc, "_alm_endline", "")
    if endline and endline != "..." and out.rstrip().endswith("..."):
        out = out.rstrip()[:-3] + endline + "\n"
    prefix = getattr(doc, "_alm_prefix", "")
    if prefix:
        out = prefix + out.lstrip("\n")
    if getattr(doc, "_alm_nonl", False) and out.endswith("\n"):
        out = out[:-1]
    if getattr(doc, "_alm_eol", "\n") == "\r\n":
        out = out.replace("\n", "\r\n")
    if getattr(doc, "_alm_bom", False):
        out = "\ufeff" + out
    return out


class _Docs(object):
    """Round-trip documents loaded once per transaction; `flush()` dumps the touched ones into the overlay."""

    def __init__(self, overlay):
        self.overlay = overlay
        self.docs: Dict[str, Tuple[Any, bool]] = {}
        self.dirty: List[str] = []
        self.created: List[str] = []
        self.main_broken = False

    def get(self, path):
        if path not in self.docs:
            self.docs[path] = _rt_load(path, self.overlay)
        return self.docs[path]

    def touch(self, path, created=False):
        if path not in self.dirty:
            self.dirty.append(path)
        if created and path not in self.created:
            self.created.append(path)

    def flush(self):
        for p in self.dirty:
            self.overlay[p] = _rt_dump(self.docs[p][0])
        self.dirty = []

    def files(self, pd):
        try:
            main, _ = self.get(os.path.join(pd, "main.yml"))
        except ConfigError:                    # main.yml unparsable: repair path scans rules/*.yml directly
            self.main_broken = True
            main = {}
        base = _rule_files(pd, _plain(main) if isinstance(main, dict) else {}, [], self.overlay)
        return base + [p for p in self.created if p not in base]


# -- backups ---------------------------------------------------------------------------

_BACKUP_KEEP = 20


def _backup_name_re(base, h):
    return re.compile(r"^%s\.(\d{8}-\d{6})\.%s(?:\.(\d+))?\Z" % (re.escape(base), h))


def _backup_file(pd, path, keep=_BACKUP_KEEP):
    """Copy `path` into <project>/.backup as <base>.<stamp>.<hash of its project-relative path>; keep the newest
    `keep` per distinct source path (rules/common.yml and ../shared/common.yml never share a quota)."""
    if not os.path.isfile(path):
        return None
    bdir = os.path.join(pd, ".backup")
    os.makedirs(bdir, mode=0o700, exist_ok=True)
    try:
        os.chmod(bdir, 0o700)                  # backups of notify.yml hold bot tokens
    except OSError:
        pass
    base = os.path.basename(path)
    h = hashlib.sha1(_rel(pd, path).encode("utf-8")).hexdigest()[:6]
    rx = _backup_name_re(base, h)
    stamp = backup_stamp([m.group(1) for m in (rx.match(f) for f in os.listdir(bdir)) if m])   # never before an older backup
    bpath = os.path.join(bdir, "%s.%s.%s" % (base, stamp, h))
    n = 1
    while os.path.exists(bpath):
        bpath = os.path.join(bdir, "%s.%s.%s.%03d" % (base, stamp, h, n))
        n += 1
    with open(path, "rb") as src:
        data = src.read()
    smode = os.stat(path).st_mode & 0o777
    secret = base == "notify.yml" or not (smode & 0o077)
    bmode = 0o600 if secret else smode
    fd = os.open(bpath, os.O_WRONLY | os.O_CREAT | os.O_EXCL, bmode)
    with os.fdopen(fd, "wb") as dst:
        dst.write(data)
    try:
        os.chmod(bpath, bmode)                 # not subject to the umask
    except OSError:
        pass
    olds = sorted((backup_sort_key(m.group(1), m.group(2)), f) for f, m in ((f, rx.match(f)) for f in os.listdir(bdir)) if m)
    for _k, f in olds[:-keep]:
        try:
            os.remove(os.path.join(bdir, f))
        except OSError:
            pass
    return bpath


def backup_project(project_dir) -> str:
    """Snapshot main.yml and every rule file once (what a bulk rule import may touch). Returns the .backup dir."""
    pd = os.path.abspath(project_dir)
    with _locked(pd):
        main = _load_yaml(os.path.join(pd, "main.yml"), "main.yml", [], required=False)
        paths = [os.path.join(pd, "main.yml")] + _rule_files(pd, main if isinstance(main, dict) else {}, [])
        for p in paths:
            _backup_file(pd, p)
    return os.path.join(pd, ".backup")


# -- commit ----------------------------------------------------------------------------

_replace = os.replace            # indirection so tests can inject a failure


def _commit(pd, overlay, backup=True):
    """Write every overlay file: backups first, then ALL new contents to temp files, then replace in order.
    When a later replace fails the earlier files are restored; raises ConfigError."""
    if not overlay:
        return
    # a symlinked file is updated THROUGH the link (replacing the link itself would turn it into a regular file)
    overlay = {(os.path.realpath(p) if os.path.islink(p) else p): t for p, t in overlay.items()}
    if backup:
        for path in overlay:
            _backup_file(pd, path)
    staged = []                                  # (path, tmp, old bytes or None)
    done = []
    try:
        for path, text in overlay.items():
            d = os.path.dirname(os.path.abspath(path))
            os.makedirs(d, exist_ok=True)
            old = None
            mode = 0o600 if os.path.basename(path) == "notify.yml" else 0o644
            owner = None                         # (uid, gid) to give the new file; only applied when running as root
            if os.path.isfile(path):
                with open(path, "rb") as f:
                    old = f.read()
                st = os.stat(path)
                mode = st.st_mode & 0o777
                owner = (st.st_uid, st.st_gid)
            else:
                try:
                    dst = os.stat(d)
                    owner = (dst.st_uid, dst.st_gid)
                except OSError:
                    owner = None
            fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
            staged.append((path, tmp, old))
            with os.fdopen(fd, "wb") as f:
                f.write(text.encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, mode)
            if owner is not None and hasattr(os, "geteuid") and os.geteuid() == 0:
                try:
                    os.chown(tmp, owner[0], owner[1])
                except OSError:
                    pass
        for item in staged:
            _replace(item[1], item[0])
            done.append(item)
    except BaseException as e:               # also Ctrl+C: temp files are removed, partial replaces rolled back
        for path, tmp, old in reversed(done):
            try:
                if old is None:
                    os.remove(path)
                else:
                    atomic_write(path, old)
            except Exception:
                pass
        for path, tmp, old in staged:
            if (path, tmp, old) not in done:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        if not isinstance(e, Exception):
            raise
        err = ConfigError(["write failed (%s: %s); files written earlier in this change were restored"
                           % (type(e).__name__, e)])
        err.internal = isinstance(e, OSError)
        raise err


def _transaction(project_dir, mutate, backup=True):
    """Run mutate(overlay) under the project lock; validate the result in memory; then write.

    Refuses (ConfigError) when the change introduces a NEW load or lint problem; pre-existing problems do not
    block (so a broken project can still be repaired step by step)."""
    pd = os.path.abspath(project_dir)
    with _locked(pd):
        if not os.path.isfile(os.path.join(pd, "main.yml")):
            raise ConfigError(["%s: main.yml not found" % pd])
        before = _problems(pd)
        overlay: Dict[str, str] = {}
        result = mutate(overlay)
        new = _new_problems(before, _problems(pd, overlay))
        if new:
            raise ConfigError(["change refused, it would break the project:"] + new)
        _commit(pd, overlay, backup)
        return result


def _list_files_tolerant(pd, overlay):
    main = _load_yaml(os.path.join(pd, "main.yml"), "main.yml", [], overlay, required=False)
    return _rule_files(pd, main if isinstance(main, dict) else {}, [], overlay)


def _find_rule(pd, rule_id, docs, strict=False):
    """(path, doc, seq, item) of the rule with this id across main.yml and the rule files (dict-with-`rules`
    and bare-list files alike), else None."""
    main_path = os.path.join(pd, "main.yml")
    broken = None
    hits = []
    for p in [main_path] + [f for f in docs.files(pd) if f != main_path]:
        try:
            doc, existed = docs.get(p)
        except ConfigError as e:               # an unparsable file cannot hold the rule we can edit
            broken = broken or e
            continue
        if not existed:
            continue
        if p == main_path:
            seq = doc.get("rules") if isinstance(doc, dict) else None
        else:
            seq = doc if isinstance(doc, list) else (doc.get("rules") if isinstance(doc, dict) else None)
        if isinstance(seq, list):
            for item in seq:
                if isinstance(item, dict) and str(item.get("id")) == rule_id:
                    if not docs.main_broken:
                        return p, doc, seq, item
                    hits.append((p, doc, seq, item))
    if len(hits) > 1:                          # main.yml unreadable: the file list is a guess, never edit an ambiguous id
        raise ConfigError(["rule '%s' found in %d files (%s) while main.yml cannot be parsed: fix main.yml first"
                           % (rule_id, len(hits), ", ".join(_rel(pd, h[0]) for h in hits))])
    if hits:
        return hits[0]
    if strict and broken is not None:          # not found AND a file could not be read: say why, not "not found"
        raise broken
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


_REQUIRED_RULE_KEYS = ("id", "query", "levels", "states", "bad", "unit")   # cannot be nulled through a merge override


class _WarnBox(threading.local):
    def __init__(self):
        self.items = []


_WRITE_WARN = _WarnBox()


def last_write_warnings() -> List[str]:
    """Warnings produced by the last write_rule() call of this thread (e.g. a key that stays inherited through `<<`)."""
    return list(_WRITE_WARN.items)


def _pin_end_comment(seq):
    """Comments after the LAST rule of a sequence are kept by ruamel as the end-of-sequence comment, which would be dumped after
    a rule appended later (the comment would move onto the new rule). Re-attach them to the last key of the previous last rule."""
    try:
        from ruamel.yaml.tokens import CommentToken
        end = getattr(seq.ca, "end", None)
        if not end or not len(seq) or not hasattr(seq[-1], "ca") or not hasattr(seq[-1], "keys"):
            return
        last = seq[-1]
        if hasattr(last, "fa") and last.fa.flow_style():
            return                                      # `- {id: x, ...}`: a comment cannot live inside the braces
        own = [k for k in last.keys() if not hasattr(last, "_ok") or k in last._ok]   # not the keys inherited through `<<`
        if not own:
            return
        k = own[-1]
        v = last[k]
        if isinstance(v, (dict, list)) and not (hasattr(v, "fa") and v.fa.flow_style()):
            return                                      # block collection value: leave ruamel's own placement
        if last.ca.items.get(k) and last.ca.items[k][2] is not None:
            return                                      # the slot already holds a comment
        toks = [t for t in end if t is not None]
        if not toks:
            return
        eol = "\r\n" if "\r" in toks[0].value else "\n"
        val = eol + "".join((" " * t.column + t.value) if i else (" " * t.column + t.value) for i, t in enumerate(toks))
        last.ca.items[k] = [None, None, CommentToken(val, toks[0].start_mark, None), None]
        seq.ca.end = None
    except Exception:                                   # best effort: never block a write over comment placement
        log.debug("could not pin end comment", exc_info=True)


def _apply_rule(pd, d, file, docs):
    """Insert or replace rule dict `d` in the cached documents; returns the project-relative file."""
    from ruamel.yaml.comments import CommentedSeq
    found = _find_rule(pd, d["id"], docs)
    if found:
        path, doc, seq, item = found
        inherited = []
        if hasattr(item, "_ok"):                        # keys visible only through `<<: *anchor`
            inherited = [k for k in list(item.keys()) if k not in item._ok and k not in d]
        _sync(item, d)
        for k in inherited:
            if k in _REQUIRED_RULE_KEYS:
                _WRITE_WARN.items.append("key %s is inherited through <<" % k)
            elif k not in item._ok:
                item[_qs(k)] = None                     # explicit null override: the key falls back to rule_defaults
        docs.touch(path)
        return _rel(pd, path)
    files = docs.files(pd)
    main_path = os.path.join(pd, "main.yml")
    main, _ = docs.get(main_path)
    dflt = main.get("default") if isinstance(main, dict) else None
    cf = dflt.get("config_files") if isinstance(dflt, dict) else None
    if file:
        rel = file if "/" in file else "rules/" + file
        try:
            path = safe_config_path(pd, rel)
        except ValueError as e:
            raise ConfigError([str(e)])
        if not FILE_RE.match(os.path.basename(path)):
            raise ConfigError(["file name %r: letters, digits, '-', '_', '.' and a .yml/.yaml extension" % os.path.basename(path)])
        rules_dir = os.path.join(pd, "rules")
        loaded = (path in files or os.path.dirname(path) == rules_dir
                  or (bool(cf) and _real_inside(rules_dir, path)))
        if not loaded:
            raise ConfigError(["file %r is never loaded by this project: use a file under rules/ or one already "
                               "listed in default.config_files" % file])
    elif files:
        path = files[0]
    else:
        path = os.path.join(pd, "rules", "rules.yml")
    doc, existed = docs.get(path)
    if isinstance(doc, list):
        seq = doc
    elif isinstance(doc, dict):
        seq = doc.get("rules")
        if seq is None:
            seq = CommentedSeq()
            doc["rules"] = seq
        elif not isinstance(seq, list):
            raise ConfigError(["%s: `rules` must be a list" % _rel(pd, path)])
    else:
        raise ConfigError(["%s: top level must be a mapping with `rules:` or a list" % _rel(pd, path)])
    _pin_end_comment(seq)
    seq.append(_to_rt(d))
    seq.fa.set_block_style()
    docs.touch(path, created=not existed)
    # an explicit config_files list must learn about a new file
    if cf and path not in files and isinstance(cf, list):
        cf.append(_rel(pd, path))
        docs.touch(main_path)
    return _rel(pd, path)


def _user_exc(e):
    """Mark an exception raised by caller-supplied code so `_config_errors` lets it through unchanged."""
    try:
        e._alm_user = True
    except Exception:
        pass
    return e


def _config_errors(fn):
    """Public writers raise ConfigError only: anything unexpected from malformed input is converted."""
    import functools

    @functools.wraps(fn)
    def wrapper(*a, **kw):
        try:
            return fn(*a, **kw)
        except ConfigError:
            raise
        except Exception as e:
            if getattr(e, "_alm_user", False):
                raise
            log.exception("config writer %s failed unexpectedly", fn.__name__)
            err = ConfigError(["%s failed: %s: %s" % (fn.__name__, type(e).__name__, e)])
            err.internal = isinstance(e, OSError)      # disk/permission problems: the service maps them to its internal error
            raise err
    return wrapper


@_config_errors
def write_rule(project_dir, rule_dict, file=None, backup=True) -> str:
    """Create or replace (by id) a rule. `file` (relative, e.g. 'rules/common.yml') is used for NEW rules only and
    must be under rules/ or already listed in config_files (else ConfigError); default = the first config file.
    `backup=False` skips the .backup copy (bulk callers take one backup_project() snapshot instead).
    Returns the project-relative file that was written."""
    d = _ordered_rule(_check_rule_dict(rule_dict))
    pd = os.path.abspath(project_dir)
    _WRITE_WARN.items = []

    def mutate(overlay):
        _WRITE_WARN.items = []
        docs = _Docs(overlay)
        rel = _apply_rule(pd, d, file, docs)
        docs.flush()
        return rel

    return _transaction(pd, mutate, backup=backup)


def _blamed(rid, problems):
    """Problems that belong to rule `rid`: message starting with `rule '<id>'` (after an optional `file: ` prefix),
    or a `depends_on cycle: a -> b -> a` chain that contains it."""
    rx = re.compile(r"^(?:\S+: )?rule '%s'" % re.escape(rid))
    out = []
    for m in problems:
        if rx.match(m):
            out.append(m)
        elif m.startswith("depends_on cycle: ") and rid in [x.strip() for x in m[len("depends_on cycle: "):].split("->")]:
            out.append(m)
    return out


def _item_id(it):
    try:
        return str(it.get("id")) if isinstance(it, dict) and it.get("id") is not None else None
    except Exception:
        return None


@_config_errors
def import_files(project_dir, files, dry=True) -> Dict[str, Any]:
    """Replace the project's configuration with `files` ({relative path: text}; main.yml is required).

    The new set is first written to a scratch directory NEXT TO the project (so `../shared/` still resolves) and must load and lint
    clean there, else nothing is touched (ConfigError). Applying: under the project lock every file that changes or goes away is
    backed up (<project>/.backup), the new files are committed together (rolled back on a failed write), then rule files under
    rules/ that the archive does not carry are removed. dry=True only reports what would happen."""
    import shutil
    pd = os.path.abspath(project_dir)
    if "main.yml" not in files:
        raise ConfigError(["the archive has no main.yml"])
    for rel in files:
        parts = rel.split("/")
        last = len(parts) - 1
        if (os.path.isabs(rel) or len(parts) > 3 or not all(FILE_RE.fullmatch(p) if i == last else re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,40}", p)
                                                            for i, p in enumerate(parts))):
            raise ConfigError(["refused file name %r" % rel])
    scratch = os.path.join(os.path.dirname(pd), ".imp-%d-%s" % (os.getpid(), hashlib.sha1(os.urandom(8)).hexdigest()[:8]))
    try:
        os.makedirs(scratch, mode=0o700)
        for rel, text in files.items():
            dst = os.path.join(scratch, *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "w", encoding="utf-8", newline="") as f:
                f.write(text)
        bad = [m for _k, m in _problems(scratch)]
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    if bad:
        raise ConfigError(["the archive does not load cleanly (nothing was changed):"] + bad[:20])
    with _locked(pd):
        old_main = _load_yaml(os.path.join(pd, "main.yml"), "main.yml", [], required=False)
        old_rules = [p for p in _rule_files(pd, old_main if isinstance(old_main, dict) else {}, [])
                     if os.path.dirname(p) == os.path.join(pd, "rules")]
        added, changed, same = [], [], []
        for rel, text in sorted(files.items()):
            p = os.path.join(pd, *rel.split("/"))
            if not os.path.isfile(p):
                added.append(rel)
                continue
            with open(p, "r", encoding="utf-8", errors="replace", newline="") as f:
                (same if f.read() == text else changed).append(rel)
        on_disk = set("rules/" + os.path.basename(p) for p in old_rules)
        rd = os.path.join(pd, "rules")
        if os.path.isdir(rd):                    # a stray rules/*.yml the old main.yml did not list would be loaded by the new one
            on_disk.update("rules/" + n for n in os.listdir(rd) if FILE_RE.match(n) and os.path.isfile(os.path.join(rd, n)))
        removed = sorted(r for r in on_disk if r not in files)
        out = {"added": added, "changed": changed, "unchanged": same, "removed": removed, "dry": bool(dry)}
        if dry:
            return out
        overlay = {os.path.join(pd, *rel.split("/")): files[rel] for rel in added + changed}
        _commit(pd, overlay, True)
        nf = os.path.join(pd, "notify.yml")
        if os.path.isfile(nf):                   # _commit keeps the mode of an existing file: bot tokens must not stay world-readable
            try:
                os.chmod(nf, os.stat(nf).st_mode & 0o700)
            except OSError:
                pass
        for rel in removed:
            p = os.path.join(pd, *rel.split("/"))
            _backup_file(pd, p)
            try:
                os.remove(p)
            except OSError as e:
                raise ConfigError(["could not remove %s: %s" % (rel, e)])
        return out


def write_rules(project_dir, items, overwrite=False, backup=True, file=None) -> Dict[str, Any]:
    """Bulk create/replace rules under ONE lock with ONE backup and one write per touched file.

    Returns {"imported": [ids], "skipped": [ids already present, overwrite=False], "errors": [{"id", "error"}]}.
    An item that fails parsing or would add a lint/load problem is reported and does not block the others.
    Nothing is written when no item is accepted. The caller reloads once afterwards."""
    pd = os.path.abspath(project_dir)
    res: Dict[str, Any] = {"imported": [], "skipped": [], "errors": []}
    with _locked(pd):
        if not os.path.isfile(os.path.join(pd, "main.yml")):
            raise ConfigError(["%s: main.yml not found" % pd])
        prepared = []
        seen = set()
        for it in (items or []):
            try:
                d = _ordered_rule(_check_rule_dict(it))
            except ConfigError as e:
                res["errors"].append({"id": _item_id(it), "error": "; ".join(e.problems)})
                continue
            if d["id"] in seen and not overwrite:
                res["skipped"].append(d["id"])
                continue
            seen.add(d["id"])
            prepared.append(d)
        before = _problems(pd)

        def build(batch):
            overlay: Dict[str, str] = {}
            docs = _Docs(overlay)
            ok, skipped, errors = [], [], []
            for d in batch:
                if not overwrite and _find_rule(pd, d["id"], docs):
                    skipped.append(d["id"])
                    continue
                try:
                    _apply_rule(pd, d, file, docs)
                except ConfigError as e:
                    errors.append({"id": d["id"], "error": "; ".join(e.problems)})
                    continue
                ok.append(d)
            docs.flush()
            return overlay, ok, skipped, errors

        batch = list(prepared)
        overlay, ok, skipped, errors = build(batch)
        new = _new_problems(before, _problems(pd, overlay)) if ok else []
        rounds = 0
        while new and rounds < 3:                      # drop the items the new problems point at, retry once per round
            blame = {d["id"]: _blamed(d["id"], new) for d in ok}
            bad = {i for i, ms in blame.items() if ms}
            if not bad:
                break
            for d in ok:
                if d["id"] in bad:
                    res["errors"].append({"id": d["id"], "error": "; ".join(blame[d["id"]])})
            batch = [d for d in batch if d["id"] not in bad]
            overlay, ok, skipped, errors = build(batch)
            new = _new_problems(before, _problems(pd, overlay)) if ok else []
            rounds += 1
        if new:                                        # not attributable: accept item by item
            overlay, cur = {}, before
            ok, skipped, errors = [], [], []
            pending = list(batch)
            while pending:                             # passes: a child listed before its parent succeeds on a later pass
                progress, rejected = False, []
                for d in pending:
                    trial = dict(overlay)
                    docs = _Docs(trial)
                    try:
                        if not overwrite and _find_rule(pd, d["id"], docs):
                            skipped.append(d["id"])
                            continue
                        _apply_rule(pd, d, file, docs)
                        docs.flush()
                    except ConfigError as e:
                        errors.append({"id": d["id"], "error": "; ".join(e.problems)})
                        continue
                    after = _problems(pd, trial)
                    bad = _new_problems(cur, after)
                    if bad:
                        rejected.append((d, bad))
                        continue
                    overlay, cur = trial, after
                    ok.append(d)
                    progress = True
                if not progress:
                    ids = ", ".join(d["id"] for d, _b in rejected)
                    for d, bad in rejected:
                        msg = "; ".join(bad)
                        if any("depends_on" in m for m in bad):
                            msg = "depends_on cycle or unresolved dependency among the rules rejected together (%s): %s" % (ids, msg)
                        errors.append({"id": d["id"], "error": msg})
                    break
                pending = [d for d, _b in rejected]
        res["errors"].extend(errors)
        res["skipped"].extend(skipped)
        if ok and overlay:
            _commit(pd, overlay, backup)
            res["imported"] = [d["id"] for d in ok]
    return res


@_config_errors
def delete_rule(project_dir, rule_id) -> str:
    """Remove a rule by id. Returns the file it was removed from. Raises ConfigError when it does not exist
    or when another rule still depends on it."""
    pd = os.path.abspath(project_dir)

    def mutate(overlay):
        docs = _Docs(overlay)
        found = _find_rule(pd, rule_id, docs, strict=True)
        if not found:
            raise ConfigError(["rule '%s' not found" % rule_id])
        path, doc, seq, item = found
        idx = next(i for i, x in enumerate(seq) if x is item)
        if not _delete_item_text(docs, path, seq, idx, overlay):
            # docs.docs[path] was restored by _delete_item_text, so `seq` is still the live object
            seq.remove(item)                   # flow style / unusual layout: structural removal
            if not len(seq):                   # comments of the removed items would dump as invalid YAML
                seq.ca.items.clear()
                seq.ca.comment = None
                if isinstance(doc, dict):
                    doc.ca.items.pop("rules", None)
            docs.touch(path)
            docs.flush()
        if _find_rule(pd, rule_id, _Docs(overlay)) is not None:      # never report success when the rule remains
            raise ConfigError(["rule '%s' could not be removed from %s; the file was left unchanged"
                               % (rule_id, _rel(pd, path))])
        return _rel(pd, path)

    return _transaction(pd, mutate)


def _is_comment(line, max_indent):
    st = line.lstrip(" ")
    return st.startswith("#") and len(line) - len(st) <= max_indent


def _header_start(lines, dash, dash_col):
    """First line of the header block of the item whose dash is on line `dash`: the comment lines directly above
    it plus the blank lines above those. None when that block reaches the top of the file (a file header)."""
    s = dash
    while s > 0 and _is_comment(lines[s - 1], dash_col):
        s -= 1
    while s > 0 and not lines[s - 1].strip():
        s -= 1
    return None if s == 0 else s


def _delete_item_text(docs, path, seq, idx, overlay):
    """Delete list item `idx` of a block sequence textually (its own header comment goes with it, the next item
    keeps its header). Returns False when the layout is not a plain block list (caller falls back)."""
    try:
        if seq.fa.flow_style() or idx >= len(seq.lc.data):
            return False
        raw = _read_text(path, overlay, raw=True)
        bom = raw.startswith("\ufeff")
        eol = _eol_of(raw)
        text = raw.replace("\r\n", "\n")
        if bom:
            text = text[1:]
        lines = text.split("\n")
        dash = seq.lc.data[idx][0]
        m = re.match(r"^( *)-( +|$)", lines[dash])
        if not m:
            return False
        col = len(m.group(1))
        if idx + 1 < len(seq):
            nd = seq.lc.data[idx + 1][0]
            nm = re.match(r"^( *)-( +|$)", lines[nd])
            if not nm or len(nm.group(1)) != col:
                return False
        start = _header_start(lines, dash, col)
        if start is None:
            start = dash if idx == 0 else None
            if start is None:
                return False
        if idx + 1 < len(seq):
            end = _header_start(lines, nd, col)
            if end is None:
                end = nd
            if idx == 0:
                while end < len(lines) and not lines[end].strip():
                    end += 1
        else:
            last = dash
            for ln in range(dash + 1, len(lines)):
                st = lines[ln]
                if not st.strip() or _is_comment(st, 10 ** 6):
                    continue
                if len(st) - len(st.lstrip(" ")) > col:
                    last = ln
                else:
                    break
            end = last + 1
        if end <= start:
            return False
        new_text = "\n".join(lines[:start] + lines[end:])
        if new_text.strip() and not new_text.endswith("\n"):
            new_text += "\n"                   # never leave the last kept line without EOL (clip chomping of a block scalar)
        out = new_text.replace("\n", "\r\n") if eol == "\r\n" else new_text
        out = ("\ufeff" + out) if bom else out
        prev_doc = docs.docs.get(path)
        had = path in overlay
        prev_ov = overlay.get(path)
        want = _plain(seq)
        del want[idx]

        def _restore():
            if had:
                overlay[path] = prev_ov
            else:
                overlay.pop(path, None)
            if prev_doc is not None:
                docs.docs[path] = prev_doc

        overlay[path] = out
        try:
            nd = _rt_load(path, overlay)
            nroot = nd[0]
            nseq = nroot if not isinstance(prev_doc[0], dict) else (
                nroot.get("rules") if isinstance(nroot, dict) else None)
            if nseq is None and not want:
                nseq = []                      # `rules:` left empty (null) is an empty list
            if not isinstance(nseq, list) or _plain(nseq) != want:
                raise ConfigError(["textual delete did not remove exactly that rule"])
            try:                               # the engine's own loader (PyYAML) must see the same untouched rules
                y_old, y_new = yaml.safe_load(text), yaml.safe_load(new_text)
            except yaml.YAMLError:
                y_old = y_new = None
            if y_old is not None:
                yo = y_old.get("rules") if isinstance(y_old, dict) else y_old
                yn = y_new.get("rules") if isinstance(y_new, dict) else y_new
                if isinstance(yo, list) and idx < len(yo):
                    yo = yo[:idx] + yo[idx + 1:]
                    if (yn or []) != yo:
                        raise ConfigError(["textual delete changed the parsed value of another rule"])
            docs.docs[path] = nd
        except ConfigError:
            _restore()                         # keep the OLD doc: the caller falls back on its live `seq`
            return False
        return True
    except (ValueError, IndexError, AttributeError, TypeError):
        try:
            _restore()
        except Exception:
            pass
        return False


@_config_errors
def set_rule_enabled(project_dir, rule_id, enabled) -> str:
    """Enable/disable a rule: disabling writes `enable: false`, enabling removes the key."""
    pd = os.path.abspath(project_dir)

    def mutate(overlay):
        docs = _Docs(overlay)
        found = _find_rule(pd, rule_id, docs, strict=True)
        if not found:
            raise ConfigError(["rule '%s' not found" % rule_id])
        path, doc, seq, item = found
        if enabled:
            if "enable" in item:
                del item["enable"]
        elif not ("enable" in item and _yaml11(item["enable"]) is False):
            item["enable"] = False             # `enable: no` / `off` already read as false by the engine: keep as is
        docs.touch(path)
        docs.flush()
        return _rel(pd, path)

    return _transaction(pd, mutate)


_NOTIFY_KEYS = ("channels", "receivers", "groups", "contacts")


def _set_notify(pd, overlay, new):
    path = os.path.join(pd, "notify.yml")
    doc, _ = _rt_map(path, overlay)
    _sync(doc, new)
    overlay[path] = _rt_dump(doc)


@_config_errors
def write_notify(project_dir, notify_dict) -> None:
    """Replace the content of notify.yml with `notify_dict` (channels/receivers/groups/contacts), keeping
    comments of untouched parts. An existing file keeps its mode; a new one is created 0600 (bot tokens)."""
    pd = os.path.abspath(project_dir)
    if not isinstance(notify_dict, dict):
        raise ConfigError(["notify must be a mapping"])
    new = _clean(notify_dict)

    def mutate(overlay):
        _set_notify(pd, overlay, new)

    _transaction(pd, mutate)


@_config_errors
def update_notify(project_dir, fn):
    """Read-modify-write of notify.yml inside the project lock (no lost updates).

    fn(section) receives a plain dict {channels, receivers, groups, contacts} freshly read from disk and returns
    (new_section_or_None, result): None means `section` was mutated in place. The change is validated like
    write_notify (refused when it adds a load/lint problem) and written with a backup; returns `result`.
    Exceptions raised by fn propagate and nothing is written."""
    pd = os.path.abspath(project_dir)
    box = {}

    def mutate(overlay):
        doc, _ = _rt_map(os.path.join(pd, "notify.yml"), overlay)
        cur = _plain(doc)
        absent = [k for k in _NOTIFY_KEYS if k not in cur]      # sections the file does not have at all
        for k in _NOTIFY_KEYS:
            if cur.get(k) is None:
                cur[k] = {}
        try:
            ret = fn(cur)
        except Exception as e:
            raise _user_exc(e)
        if not (isinstance(ret, tuple) and len(ret) == 2):
            raise _user_exc(ValueError("update_notify: fn must return (new_section_or_None, result)"))
        section = cur if ret[0] is None else ret[0]
        if not isinstance(section, dict):
            raise ConfigError(["notify must be a mapping"])
        box["result"] = ret[1]
        section = dict(section)
        for k in absent:                       # do not invent `contacts: {}` when only another section changed
            if section.get(k) in ({}, None):
                section.pop(k, None)
        _set_notify(pd, overlay, _clean(section, True))

    _transaction(pd, mutate)
    return box.get("result")


@_config_errors
def write_settings(project_dir, patch) -> None:
    """Deep-merge `patch` into main.yml `default:` (a None value removes a key)."""
    from ruamel.yaml.comments import CommentedMap
    pd = os.path.abspath(project_dir)
    if not isinstance(patch, dict):
        raise ConfigError(["settings patch must be a mapping"])
    patch = _clean_keep_none(patch)
    _WRITE_WARN.items = []
    changed = []

    def mutate(overlay):
        del changed[:]
        path = os.path.join(pd, "main.yml")
        doc, _ = _rt_map(path, overlay)
        if not isinstance(doc.get("default"), CommentedMap):
            doc["default"] = CommentedMap()
        for key, new in _flat_patch(patch):
            if key in RESTART_KEYS or key.startswith(RESTART_PREFIXES):
                cur = doc["default"]
                for part in key.split("."):
                    cur = cur.get(part) if hasattr(cur, "get") else None
                if cur != new:
                    changed.append(key)
        _patch(doc["default"], patch)
        overlay[path] = _rt_dump(doc)

    _transaction(pd, mutate)
    for key in changed:
        _WRITE_WARN.items.append("restart required: default.%s is read only at engine start" % key)


RESTART_KEYS = ("database.path", "msg.telegram_workers")      # settings the engine reads only at start (docs/04-cau-hinh.md)
RESTART_PREFIXES = ("logging.",)


def _flat_patch(d, prefix=""):
    for k, v in d.items():
        if isinstance(v, dict):
            for item in _flat_patch(v, prefix + str(k) + "."):
                yield item
        else:
            yield prefix + str(k), v


def _clean_keep_none(o):
    return _clean(o, True)


def _ds_section(raw):
    """Plain datasources section -> the compact form {'prometheus': {grp: [addr | {endpoint,...}]}, 'canary': ...}."""
    groups, canary = _parse_datasources(raw, [])
    prom = {g: [(sp.addr if (not sp.priority and not sp.note and sp.maintenance_until is None) else sp.to_dict())
                for sp in specs] for g, specs in groups.items()}
    known = ("endpoint", "addr", "url", "priority", "note", "maintenance", "maintenance_until")
    raw_prom = raw.get("prometheus") if isinstance(raw, dict) else None
    for g, entries in prom.items():            # keep unknown keys of endpoint mappings (e.g. `weight: 5`)
        src = raw_prom.get(g) if isinstance(raw_prom, dict) else None
        if not isinstance(src, list) or len(src) != len(entries):
            continue
        for i, ep in enumerate(src):
            extra = {k: v for k, v in ep.items() if k not in known} if isinstance(ep, dict) else {}
            if extra:
                cur = entries[i]
                entries[i] = dict(cur if isinstance(cur, dict) else {"endpoint": cur}, **extra)
    d: Dict[str, Any] = {"prometheus": prom}
    raw_can = raw.get("canary") if isinstance(raw, dict) else None
    can = {g: list(q) for g, q in canary.items() if q or (isinstance(raw_can, dict) and g in raw_can)}
    if can:
        d["canary"] = can
    return d


def _set_datasources(pd, overlay, new):
    path = os.path.join(pd, "main.yml")
    doc, _ = _rt_map(path, overlay)
    if isinstance(doc.get("datasources"), dict):
        _sync(doc["datasources"], new)
    else:
        doc["datasources"] = _to_rt(new)
    overlay[path] = _rt_dump(doc)


@_config_errors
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
        _set_datasources(pd, overlay, new)

    _transaction(pd, mutate)


@_config_errors
def update_datasources(project_dir, fn):
    """Read-modify-write of main.yml `datasources:` inside the project lock (no lost updates).

    fn(section) receives the section freshly read from disk as a plain dict
    {'prometheus': {grp: [addr or {endpoint, priority, note, maintenance|maintenance_until}]}, 'canary'?: {...}}
    and returns (new_section_or_None, result); None means `section` was mutated in place. Validated like
    write_datasources, written with a backup; returns `result`. Exceptions raised by fn propagate, nothing is written."""
    pd = os.path.abspath(project_dir)
    box = {}

    def mutate(overlay):
        doc, _ = _rt_map(os.path.join(pd, "main.yml"), overlay)
        raw = _plain(doc.get("datasources"))
        if raw is None:
            dflt = doc.get("default")
            legacy = dflt.get("datasources") if isinstance(dflt, dict) else None
            raw = _plain(legacy) if isinstance(legacy, dict) else None
        cur = _ds_section(raw)
        try:
            ret = fn(cur)
        except Exception as e:
            raise _user_exc(e)
        if not (isinstance(ret, tuple) and len(ret) == 2):
            raise _user_exc(ValueError("update_datasources: fn must return (new_section_or_None, result)"))
        section = cur if ret[0] is None else ret[0]
        if not isinstance(section, dict):
            raise ConfigError(["datasources must be a mapping"])
        new = _clean(section)
        errs: List[str] = []
        _parse_datasources(new, errs)
        if errs:
            raise ConfigError(errs)
        box["result"] = ret[1]
        _set_datasources(pd, overlay, new)

    _transaction(pd, mutate)
    return box.get("result")
