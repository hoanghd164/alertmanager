"""
Rule format v2 -> internal rule structure used by run.py.

The engine still evaluates the original structure (compare / values / alerts / msg). This module
turns the shorter v2 format into that structure at load time, so both formats can be mixed and
old files keep working. Old-format rules (they have `compare:` + `values:`) pass through untouched.

v2, numeric rule (`when` is one of > >= < <=):

    - title: Ceph Pool Percent Used
      query: (ceph_pool_percent_used * ...) * 100
      when: '>='
      levels: {75: warning, 85: warning, 90: critical}   # threshold -> severity
      unit: '%'
      verify: 5
      message: Pool used is {{ value }}{{ unit }}
      # resolved_message: ...        (default: same as message)
      # overrides:                   (different thresholds for some series, same query)
      #   - match: {cluster: "MBF9-HCM04|VSTOR-HAN02"}   # label -> regex (full match)
      #     levels: {4000: warning}

v2, state rule (keys may be ranges: "4xx", "5xx"; `states: http` = standard HTTP names):

    - title: Ceph OSD
      query: sum by (...) (ceph_osd_up)
      states: {0: down, 1: up}          # value -> name, used by {{ state }}
      bad: [0]                          # or {0: critical, 2: warning}
      message: Status is {{ state }}

Per-rule keys with a global default in main.yml `default.rule_defaults`:
    notify: {bot_id, chat_id, topic_id}   contacts   verify   resend   repeat (6h, 1d... reminder)
    drop_labels   rename_labels   silence_existing   notify_band_change

Lint:  python3 rulefmt.py config/vng      (prints problems, exit 1 if any error)
"""
import re
import sys
import copy

SEVERITY = {
    "info": "Info ℹ️",
    "warning": "Warning ⚠️",
    "error": "Error ❌",
    "critical": "Critical 🔥",
}
RESOLVED = "Resolved ✅"
NUMERIC_OPS = (">", ">=", "<", "<=")
BAND_MODES = ("up_only", "both", "improving")

# Query ending in a comparison hides the OK state from the engine (series disappears instead of
# showing the recovered value). Allowed inside the query (e.g. `and ... > 0`), not at the end.
_TRAILING_COMPARE = re.compile(r"\)\s*(>=|<=|==|!=|>|<)\s*-?[\d.]+\s*$")


class RuleError(Exception):
    pass


def is_v2(rule):
    return isinstance(rule, dict) and ("when" in rule or "states" in rule or "levels" in rule)


def _num(x):
    """YAML keys like 75 / 0.5 / "75" -> number."""
    if isinstance(x, bool):
        raise RuleError(f"threshold {x!r} must be a number")
    if isinstance(x, (int, float)):
        return x
    try:
        f = float(str(x))
        return int(f) if f.is_integer() else f
    except ValueError:
        raise RuleError(f"threshold {x!r} is not a number")


def _severity(name):
    key = str(name).strip().lower()
    if key not in SEVERITY:
        raise RuleError(f"unknown severity {name!r} (use {', '.join(SEVERITY)})")
    return key


def _get(rule, defaults, key, fallback=None):
    if key in rule:
        return rule[key]
    return (defaults or {}).get(key, fallback)


def _telegram(notify, where):
    notify = notify or {}
    if not isinstance(notify, dict):
        raise RuleError(f"{where}: notify must be a mapping with bot_id/chat_id[/topic_id]")
    out = {"bot_id": notify.get("bot_id"), "chat_id": notify.get("chat_id")}
    if notify.get("topic_id") not in (None, ""):
        out["topic_id"] = check_topic_id(notify["topic_id"], where)
    return out


def check_topic_id(topic_id, where=""):
    """Telegram forum topic ids (message_thread_id) are small positive integers, e.g. 3 from
    https://t.me/c/4400832976/3. A negative id like -100... is a CHAT id, not a topic."""
    try:
        t = int(str(topic_id).strip())
    except ValueError:
        raise RuleError(f"{where}: topic_id {topic_id!r} is not a number")
    if t <= 0:
        raise RuleError(f"{where}: topic_id {topic_id} looks like a chat id (negative). Put the forum "
                        f"group's id in chat_id and the topic number (from the topic link "
                        f"t.me/c/<group>/<topic>) in topic_id")
    return t


def _messages(rule):
    msg = rule.get("message")
    if not msg:
        raise RuleError("missing `message`")
    if isinstance(msg, str):
        msg = [msg]
    resolved = rule.get("resolved_message", msg)
    if isinstance(resolved, str):
        resolved = [resolved]
    conv = lambda lst: [str(m).replace("{{ state }}", "{{ unit }}") for m in lst]
    return conv(msg), conv(resolved)


def _alerts(level_names, telegram, msg, resolved_msg):
    """One firing alert per distinct severity (selected by band at runtime) + one resolved."""
    alerts = []
    for sev in sorted(set(level_names), key=list(SEVERITY).index):
        alerts.append({
            "compare": True,
            "level": sev,
            "severity": SEVERITY[sev],
            "send_msg": True,
            "telegram": dict(telegram),
            "message": list(msg),
        })
    alerts.append({
        "compare": False,
        "severity": RESOLVED,
        "send_msg": True,
        "telegram": dict(telegram),
        "message": list(resolved_msg),
    })
    return alerts


def parse_duration(v):
    """'30m', '6h', '1d', '90s', 3600, 0/''/'off'/None -> seconds (0 = off)."""
    if v in (None, "", False) or str(v).strip().lower() in ("0", "off", "none", "no", "never"):
        return 0
    if isinstance(v, (int, float)):
        return int(v)
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhdw]?)\s*", str(v).lower())
    if not m:
        raise RuleError(f"duration {v!r}: use e.g. 30m, 6h, 1d (or seconds)")
    n, u = float(m.group(1)), m.group(2) or "s"
    return int(n * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[u])


def _msg_block(rule, defaults):
    contacts = _get(rule, defaults, "contacts", [])
    if isinstance(contacts, str):
        contacts = [contacts]
    drop = _get(rule, defaults, "drop_labels", [])
    rename = _get(rule, defaults, "rename_labels", {}) or {}
    block = {
        "contacts": list(contacts),
        "verify": int(_get(rule, defaults, "verify", 1)),
        "resend": int(_get(rule, defaults, "resend", 0)),
        "remove_label": list(drop),
        "rename_label": dict(rename),
    }
    rep_v = _get(rule, defaults, "repeat")
    if rep_v is not None:
        block["repeat"] = parse_duration(rep_v)
    for key in ("silence_existing", "notify_band_change"):
        val = _get(rule, defaults, key)
        if val is not None:
            if key == "notify_band_change" and str(val).lower() not in BAND_MODES:
                raise RuleError(f"notify_band_change {val!r} must be one of {', '.join(BAND_MODES)}")
            block[key] = val
    return block


def _numeric(rule, defaults, levels, unit):
    if not levels:
        raise RuleError("`levels` must map at least one threshold to a severity")
    if unit is None:
        raise RuleError("numeric rule needs `unit` (e.g. '%', 'ms'); it is shown in every message")
    unit = str(unit)
    thresholds = sorted(((_num(t), _severity(s)) for t, s in levels.items()), key=lambda x: x[0])
    return {
        "compare": rule["when"],
        "values": {
            "threshold_warn": [{t: unit} for t, _ in thresholds],
            "threshold_unit": [{"unit": unit}],
        },
        "levels_map": {t: s for t, s in thresholds},
    }


_RANGE = re.compile(r"^\s*(\d)xx\s*$", re.I)


def _http_names():
    import http
    return {int(st.value): st.phrase for st in http.HTTPStatus}


def _state_key(k):
    """75 / "75" -> 75 ; "4xx" -> ("range", 4)"""
    m = _RANGE.match(str(k))
    if m:
        return ("range", int(m.group(1)))
    return _num(k)


def _state(rule, defaults):
    """State rule. `states` maps values to names; keys may be ranges like "4xx" (400-499) and
    `states: http` (or a key `http: true`) adds the standard HTTP reason phrases (200 OK,
    404 Not Found, 502 Bad Gateway...). `bad` lists the alerting values or ranges. A value that
    has no name is shown as the number itself."""
    raw = rule.get("states")
    if isinstance(raw, str) and raw.strip().lower() == "http":
        raw = {"http": True}
    if not isinstance(raw, dict) or not raw:
        raise RuleError("state rule needs `states: {value: name, ...}` (or `states: http`)")
    names, range_names = {}, {}
    if raw.get("http") or raw.get("HTTP"):
        names.update(_http_names())
    for k, v in raw.items():
        if str(k).lower() == "http":
            continue
        key = _state_key(k)
        if isinstance(key, tuple):
            range_names[key[1]] = str(v)
        else:
            names[key] = str(v)

    bad = rule.get("bad")
    if bad is None:
        raise RuleError("state rule needs `bad: [values]` or `bad: {value: severity}` (ranges like 5xx allowed)")
    if isinstance(bad, (list, tuple)):
        bad_items = [(b, "warning") for b in bad]
    elif isinstance(bad, dict):
        bad_items = [(b, _severity(sv)) for b, sv in bad.items()]
    else:
        bad_items = [(bad, "warning")]

    def name_of(code):
        return names.get(code) or range_names.get(int(code) // 100 if float(code).is_integer() else -1) or str(code)

    bad_map = {}
    for b, sev in bad_items:          # ranges first, explicit values override them
        key = _state_key(b)
        if isinstance(key, tuple):
            for code in range(key[1] * 100, key[1] * 100 + 100):
                bad_map.setdefault(code, sev)
    for b, sev in bad_items:
        key = _state_key(b)
        if not isinstance(key, tuple):
            if key not in names and int(key) // 100 not in range_names and not (raw.get("http") or raw.get("HTTP")):
                raise RuleError(f"`bad` value {b} has no name in `states`")
            bad_map[key] = sev
    if not bad_map:
        raise RuleError("`bad` is empty")
    good = [c for c in names if c not in bad_map]
    for d, nm in range_names.items():          # named ranges that are not bad are good too
        for code in range(d * 100, d * 100 + 100):
            if code not in bad_map and code not in names:
                good.append(code)
    if not good and not range_names and not (raw.get("http") or raw.get("HTTP")):
        raise RuleError("every state is `bad`; at least one state must be OK")
    return {
        "compare": "==",
        "values": {
            "threshold_warn": [{c: name_of(c)} for c in sorted(bad_map)],
            "threshold_info": [{c: name_of(c)} for c in sorted(set(good))],
            "state_fallback": True,
        },
        "levels_map": dict(bad_map),
    }


def normalize_rule(rule, defaults=None):
    """v2 rule -> list of internal rules (1, or 1 + len(overrides))."""
    if not is_v2(rule):
        out = copy.deepcopy(rule)
        out.setdefault("_key", out.get("query"))
        return [out]

    title = rule.get("title")
    query = rule.get("query")
    if not title or not query:
        raise RuleError("missing `title` or `query`")
    telegram = _telegram(_get(rule, defaults, "notify"), title)
    msg, resolved_msg = _messages(rule)
    base_msg = _msg_block(rule, defaults)

    if "states" in rule:
        if rule.get("overrides"):
            raise RuleError("`overrides` is only for numeric rules")
        core = _state(rule, defaults)
        variants = [(core, None)]
    else:
        when = rule.get("when")
        if when not in NUMERIC_OPS:
            raise RuleError(f"`when` must be one of {NUMERIC_OPS} (got {when!r})")
        core = _numeric(rule, defaults, rule.get("levels"), rule.get("unit"))
        variants = [(core, None)]
        for ov in rule.get("overrides") or []:
            match = ov.get("match")
            if not isinstance(match, dict) or not match:
                raise RuleError("override needs `match: {label: regex}`")
            ov_core = _numeric(rule, defaults, ov.get("levels", rule.get("levels")), ov.get("unit", rule.get("unit")))
            variants.append((ov_core, {k: str(v) for k, v in match.items()}))

    all_matches = [m for _, m in variants if m]
    out = []
    for idx, (core, match) in enumerate(variants):
        internal = {
            "_key": f"{title}#{idx}",
            "title": title,
            "query": query,
            "enable": bool(rule.get("enable", True)),
            "compare": core["compare"],
            "values": core["values"],
            "levels_map": core["levels_map"],
            "alerts": _alerts(core["levels_map"].values(), telegram, msg, resolved_msg),
            "msg": copy.deepcopy(base_msg),
        }
        if match:
            internal["series_match"] = match
        elif all_matches:
            internal["series_exclude"] = all_matches  # base rule: everything not claimed by an override
        out.append(internal)
    return out


def normalize_rules(rules, defaults=None, source=""):
    """Normalize a list of rules; raises RuleError with the rule title/index in the message."""
    out = []
    for i, rule in enumerate(rules or []):
        try:
            out.extend(normalize_rule(rule, defaults))
        except RuleError as e:
            name = (rule.get("title") if isinstance(rule, dict) else None) or f"#{i + 1}"
            raise RuleError(f"{source}rule '{name}': {e}") from None
    return out


def lint(rules, defaults=None, source=""):
    """Return (errors, warnings) for a rules list without raising."""
    errors, warnings = [], []
    for i, rule in enumerate(rules or []):
        name = (rule.get("title") if isinstance(rule, dict) else None) or f"#{i + 1}"
        try:
            normalize_rule(rule, defaults)
        except RuleError as e:
            errors.append(f"{source}rule '{name}': {e}")
            continue
        q = str(rule.get("query", "")).strip()
        if _TRAILING_COMPARE.search(q):
            warnings.append(f"{source}rule '{name}': query ends with a comparison; the series disappears "
                            f"when OK, so RESOLVED cannot show the value. Prefer `levels`.")
        if not is_v2(rule):
            warnings.append(f"{source}rule '{name}': old format (still supported)")
    return errors, warnings


def endpoint_specs(endpoints, now=None):
    """Datasource endpoints of one group -> list of dicts, in config order.

    An endpoint is either "host:port" or a mapping:
        {endpoint: host:port, priority: 10, maintenance: true | maintenance_until: ISO/epoch, note: ...}
    priority: higher is preferred (default 0). maintenance: the endpoint is skipped entirely
    (not queried, no availability alert) while true / until the given time.
    """
    import datetime as _dt
    import time as _time
    now = now or _time.time()
    out = []
    for i, ep in enumerate(endpoints or []):
        if isinstance(ep, dict):
            name = str(ep.get("endpoint") or ep.get("url") or "").strip()
            prio = ep.get("priority", 0)
            until = ep.get("maintenance_until")
            maint = bool(ep.get("maintenance", False))
            note = ep.get("note") or ""
        else:
            name, prio, until, maint, note = str(ep).strip(), 0, None, False, ""
        if not name:
            continue
        if until not in (None, ""):
            try:
                ts = float(until) if isinstance(until, (int, float)) else _dt.datetime.fromisoformat(str(until)).timestamp()
                maint = ts > now
                until = ts
            except ValueError:
                until = None
        else:
            until = None
        try:
            prio = float(prio)
        except (TypeError, ValueError):
            prio = 0.0
        out.append({"endpoint": name, "priority": prio, "maintenance": maint, "maintenance_until": until,
                    "note": note, "order": i})
    return out


def _main(argv):
    import os
    import yaml
    if len(argv) != 2:
        print(__doc__)
        return 2
    cfg_dir = argv[1]
    main_cfg = yaml.safe_load(open(os.path.join(cfg_dir, "main.yml"))) or {}
    defaults = (main_cfg.get("default") or {}).get("rule_defaults") or {}
    files = [("main.yml", main_cfg.get("rules") or [])]
    for f in (main_cfg.get("default") or {}).get("config_files") or []:
        files.append((f, (yaml.safe_load(open(os.path.join(cfg_dir, f))) or {}).get("rules") or []))

    n_err = 0
    for fname, rules in files:
        errors, warnings = lint(rules, defaults, f"{fname}: ")
        n_err += len(errors)
        for e in errors:
            print(f"ERROR   {e}")
        for w in warnings:
            print(f"warning {w}")
        if not errors:
            internal = normalize_rules(rules, defaults)
            print(f"ok      {fname}: {len(rules)} rules -> {len(internal)} internal rules")
    return 1 if n_err else 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
