"""`alm config migrate`: legacy layout (v2 rules without id, bot_id/chat_id notify) -> new project layout.

Result: <to>/main.yml, <to>/rules/*.yml (generated ids), <to>/notify.yml (0600, holds bot tokens).
Nothing is printed here (tokens!); the caller shows `Report.messages` which never contain a token.
What cannot be converted is listed in `Report.problems` / `Report.notes`; the run never fails silently.
"""
from __future__ import annotations

import copy
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import yaml

from . import config as cfgmod
from .util import atomic_write, parse_duration

OLD_FORMAT_KEYS = ("compare", "values", "alerts")
RULE_COPY = ("title", "query", "enable", "when", "levels", "unit", "hysteresis", "states", "bad", "message", "resolved_message", "groups",
             "depends_on", "match_on", "contacts", "runbook", "drop_labels", "rename_labels", "overrides", "max_series", "every",
             "on_absent", "band_change", "repeat")
LOGGING_KEYS = ("dir", "level", "rotate", "max_mb", "backups", "console")


class MigrateError(Exception):
    pass


class Report(object):
    def __init__(self):
        self.problems: List[str] = []      # rules/settings that were NOT converted
        self.notes: List[str] = []         # converted with a remark
        self.rules_converted = 0
        self.rules_skipped = 0
        self.files: List[str] = []

    @property
    def messages(self) -> List[str]:
        return ["NOT CONVERTED: " + p for p in self.problems] + ["note: " + n for n in self.notes]


def slug(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(title).lower()).strip("-")
    s = s[:41].strip("-")
    if len(s) < 2:
        s = "rule" + ("-" + s if s else "")
    return s


def _load_yaml(path):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _dur_s(v, default=0) -> int:
    try:
        return int(parse_duration(v, default))
    except ValueError:
        return default


def _fmt(sec: int) -> str:
    sec = int(sec)
    if sec and sec % 3600 == 0:
        return "%dh" % (sec // 3600)
    if sec and sec % 60 == 0:
        return "%dm" % (sec // 60)
    return "%ds" % sec


class _Notify(object):
    """Collects channels/receivers/groups while rules are converted."""

    def __init__(self):
        self.channels: Dict[str, dict] = {}
        self.tokens: Dict[str, str] = {}           # bot token -> channel name
        self.receivers: Dict[str, dict] = {}
        self.rcv_by_key: Dict[Tuple[str, str, str], str] = {}
        self.groups: Dict[str, list] = {}
        self.contacts: Dict[str, str] = {}
        self.bad: List[str] = []                   # unusable bot/chat pairs (never contains the token)

    def channel_for(self, token: str) -> str:
        if token not in self.tokens:
            name = "tg-%d" % (len(self.tokens) + 1) if self.tokens else "tg-main"
            self.tokens[token] = name
            self.channels[name] = {"type": "telegram", "bot_token": token}
        return self.tokens[token]

    def receiver_for(self, tg: Dict[str, Any], hint: str = "") -> Optional[str]:
        token = str((tg or {}).get("bot_id") or (tg or {}).get("bot_token") or "").strip()
        chat = str((tg or {}).get("chat_id") or "").strip()
        if not token or not chat:
            return None
        if not re.match(r"^-?\d+$", chat):
            self.bad.append("chat_id %r is not a number" % chat)
            return None
        topic = (tg or {}).get("topic_id")
        topic = "" if topic in (None, "") else str(topic)
        ch = self.channel_for(token)
        key = (ch, chat, topic)
        if key not in self.rcv_by_key:
            name = hint if hint and hint not in self.receivers else "rcv-%d" % (len(self.receivers) + 1)
            r: Dict[str, Any] = {"channel": ch, "chat_id": int(chat)}
            if topic:
                r["topic_id"] = int(topic) if re.match(r"^\d+$", topic) else topic
            self.receivers[name] = r
            self.rcv_by_key[key] = name
        return self.rcv_by_key[key]


def convert(src: str, dst: str, overwrite: bool = False) -> Report:
    rep = Report()
    src = os.path.abspath(src)
    dst = os.path.abspath(dst)
    mp = os.path.join(src, "main.yml")
    if not os.path.isfile(mp):
        raise MigrateError("%s: main.yml not found (is this a legacy project directory?)" % src)
    if os.path.exists(os.path.join(dst, "main.yml")) and not overwrite:
        raise MigrateError("%s already contains main.yml (refusing to overwrite; remove it or pick another --to)" % dst)
    if src == dst:
        raise MigrateError("--from and --to must be different directories")
    legacy = _load_yaml(mp)
    if not isinstance(legacy, dict):
        raise MigrateError("main.yml: top level must be a mapping")
    d = legacy.get("default") or {}
    if not isinstance(d, dict):
        raise MigrateError("main.yml: `default` must be a mapping")
    interval = _dur_s(d.get("interval"), 30) or 30
    rdef = dict(d.get("rule_defaults") or {})
    nt = _Notify()
    # ---- notify defaults
    default_rcv = nt.receiver_for(rdef.get("notify") or {}, "default-chat") if isinstance(rdef.get("notify"), dict) else None
    new_def: Dict[str, Any] = {}
    default_notify_name = ""
    if default_rcv:
        nt.groups["default"] = [default_rcv]
        default_notify_name = "default"
    elif isinstance(rdef.get("notify"), str):
        default_notify_name = rdef["notify"]
        rep.notes.append("rule_defaults.notify is the name %r; define it in notify.yml" % default_notify_name)
    else:
        rep.notes.append("no default notify (bot_id/chat_id) found in rule_defaults; rules without notify will not send")
    for c in rdef.get("contacts") or []:
        nt.contacts[str(c).lstrip("@")] = "@" + str(c).lstrip("@")

    # ---- settings
    new_def["interval"] = interval
    for k in ("startup", "notify_band_change", "flapping", "digest"):
        if d.get(k) is not None:
            new_def[k] = copy.deepcopy(d[k])
    msg_old = d.get("msg") or {}
    msg = {}
    for k in ("send_msg", "form_msg", "queue_max_size", "queue_max_age_seconds"):
        if msg_old.get(k) is not None:
            msg[k] = msg_old[k]
    pol_old = d.get("datasource_policy") or {}
    if pol_old.get("telegram_workers") is not None:
        msg["telegram_workers"] = pol_old["telegram_workers"]
    if msg:
        new_def["msg"] = msg
    tp = msg_old.get("telegram_proxies")
    if isinstance(tp, dict):
        new_def["telegram_proxies"] = {k: tp[k] for k in ("enable", "ipaddr", "port") if k in tp}
    if (msg_old.get("default_bot") or {}).get("enable"):
        rep.problems.append("msg.default_bot.enable is true (it overrode every rule's notify); the new engine has no such override - "
                            "route per rule or set rule_defaults.notify")
    for k in ("rabbitmq",):
        if (msg_old.get(k) or {}).get("enable"):
            rep.problems.append("msg.%s is enabled but is not supported any more" % k)
    pol: Dict[str, Any] = {}
    for k in ("timeout_seconds", "max_workers"):
        if pol_old.get(k) is not None:
            pol[k] = pol_old[k]
    if isinstance(pol_old.get("proxies"), dict):
        pol["proxies"] = {k: pol_old["proxies"][k] for k in ("enable", "ipaddr", "port") if k in pol_old["proxies"]}
    if pol_old.get("fail_threshold") not in (None, 1):
        pol["unhealthy_after"] = pol_old["fail_threshold"]
    if pol_old.get("cooldown_seconds") is not None:
        rep.notes.append("datasource_policy.cooldown_seconds=%s is replaced by the health/latency election (promote_after, unhealthy_after); "
                         "review datasource_policy in main.yml" % pol_old["cooldown_seconds"])
    if pol_old.get("active_per_group") not in (None, 1):
        rep.problems.append("datasource_policy.active_per_group=%s: the new engine always queries exactly one leader per group" % pol_old["active_per_group"])
    if pol:
        new_def["datasource_policy"] = pol
    if isinstance(d.get("logging"), dict):
        new_def["logging"] = {k: v for k, v in d["logging"].items() if k in LOGGING_KEYS}
    hc_old = d.get("healthcheck")
    if isinstance(hc_old, dict):
        hc: Dict[str, Any] = {"enable": bool(hc_old.get("enable")) and hc_old.get("send_msg", True) is not False}
        sched = []
        for s in hc_old.get("schedules") or []:
            if isinstance(s, str):
                sched.append(s)
            else:
                rep.problems.append("healthcheck schedule %r (weekly/monthly) is not supported; only daily HH:MM strings" % (s,))
        hc["schedules"] = sched
        tg = hc_old.get("telegram")
        if isinstance(tg, dict):
            r = nt.receiver_for(tg, "healthcheck")
            if r:
                if r == default_rcv:
                    hc["notify"] = default_notify_name
                else:
                    hc["notify"] = r
        elif default_notify_name:
            hc["notify"] = default_notify_name
        new_def["healthcheck"] = hc
        if hc.get("notify") and not new_def.get("datasource_notify"):
            new_def["datasource_notify"] = hc["notify"]
    sil = d.get("silences") or legacy.get("silences")
    if sil:
        rep.problems.append("%d silence(s) in main.yml are not converted (silences now live in the database; "
                            "recreate them with `alm silence add`)" % len(sil))
    for k in ("database",):
        if isinstance(d.get(k), dict) and d[k].get("type") not in (None, "sqlite"):
            rep.notes.append("database %s is replaced by SQLite (db/<project>.sqlite); state starts empty (baseline silences existing alerts)" % d[k].get("type"))
    for k in ("debug", "duration", "banner", "web"):
        if k in d:
            rep.notes.append("setting default.%s is not used by the new engine" % k)

    # ---- rule defaults
    new_rd: Dict[str, Any] = {}
    default_every = _dur_s(rdef.get("every"), interval) or interval
    new_rd["every"] = _fmt(default_every)      # the legacy engine evaluated every rule on every loop
    if rdef.get("verify") is not None:
        new_rd["for"] = _fmt(int(rdef["verify"]) * default_every)
    else:
        new_rd["for"] = _fmt(default_every)
    if rdef.get("repeat") not in (None, 0, "0"):
        new_rd["repeat"] = rdef["repeat"]
    elif int(rdef.get("resend") or 0) > 0:
        new_rd["repeat"] = _fmt(int(rdef["resend"]) * default_every)
    if default_notify_name:
        new_rd["notify"] = default_notify_name
    if rdef.get("contacts"):
        new_rd["contacts"] = [str(c).lstrip("@") for c in rdef["contacts"]]
    for k in ("drop_labels", "rename_labels", "groups", "band_change", "max_series", "on_absent"):
        if rdef.get(k) is not None:
            new_rd[k] = copy.deepcopy(rdef[k])
    if rdef.get("notify_band_change") and "notify_band_change" not in new_def:
        new_def["notify_band_change"] = rdef["notify_band_change"]
    if rdef.get("silence_existing") is not None:
        new_def.setdefault("startup", {})["silence_existing"] = bool(rdef["silence_existing"])
    new_def["rule_defaults"] = new_rd

    # ---- rules
    raw: List[Tuple[Any, str]] = []                          # (rule, source name)
    for r in legacy.get("rules") or []:
        raw.append((r, "main.yml"))
    files = d.get("config_files") or []
    file_rules: Dict[str, List[Any]] = {}
    for rel in files:
        p = os.path.normpath(os.path.join(src, str(rel)))
        if not os.path.isfile(p):
            rep.problems.append("config file %s not found, skipped" % rel)
            continue
        doc = _load_yaml(p)
        lst = doc if isinstance(doc, list) else (doc.get("rules") if isinstance(doc, dict) else None)
        if not isinstance(lst, list):
            rep.problems.append("config file %s has no `rules:` list, skipped" % rel)
            continue
        file_rules[str(rel)] = lst
    used_ids = set()
    out_files: Dict[str, List[Dict[str, Any]]] = {}

    def convert_rule(r, where):
        if not isinstance(r, dict):
            rep.problems.append("%s: rule is not a mapping, skipped" % where)
            rep.rules_skipped += 1
            return None
        title = str(r.get("title") or r.get("query") or "rule")
        if any(k in r for k in OLD_FORMAT_KEYS):
            rep.problems.append("rule %r (%s) uses the old compare/values/alerts format: rewrite it as `levels` (numbers) or `states`+`bad` (names) - skipped" % (title, where))
            rep.rules_skipped += 1
            return None
        if not r.get("query"):
            rep.problems.append("rule %r (%s) has no query, skipped" % (title, where))
            rep.rules_skipped += 1
            return None
        n: Dict[str, Any] = {}
        rid = r.get("id") and str(r["id"]) or slug(title)
        base, i = rid, 2
        while rid in used_ids:
            rid = "%s-%d" % (base[:38], i)
            i += 1
        used_ids.add(rid)
        n["id"] = rid
        for k in RULE_COPY:
            if k in r and r[k] is not None:
                n[k] = copy.deepcopy(r[k])
        every_s = _dur_s(r.get("every"), default_every) or default_every
        if r.get("verify") is not None:
            n["for"] = _fmt(int(r["verify"]) * every_s)
        elif r.get("for") is not None:
            n["for"] = r["for"]
        elif every_s != default_every and rdef.get("verify") is not None:
            n["for"] = _fmt(int(rdef["verify"]) * every_s)
        if r.get("resend") is not None and "repeat" not in n:
            if int(r["resend"]) > 0:
                n["repeat"] = _fmt(int(r["resend"]) * every_s)
        if r.get("silence_existing") is False:
            rep.notes.append("rule %r: silence_existing=false has no per-rule equivalent; existing alerts of this rule are recorded silently at "
                             "the first evaluation (startup.silence_existing applies globally)" % rid)
        if r.get("notify_band_change") is not None:
            n["band_change"] = r["notify_band_change"]
        if "levels" in n and "unit" not in n:
            n["unit"] = ""                              # the new format insists on an explicit unit
        if "bad" in n and isinstance(n["bad"], list):
            n["bad"] = {str(b): "warning" for b in n["bad"]}
        nv = r.get("notify")
        if isinstance(nv, dict) and ("bot_id" in nv or "chat_id" in nv):
            rc = nt.receiver_for(nv)
            if rc is None:
                rep.problems.append("rule %r: notify has no usable bot_id/chat_id%s; the default notify is used instead" % (rid, " (%s)" % nt.bad[-1] if nt.bad else ""))
            elif rc == default_rcv:
                pass
            else:
                n["notify"] = rc
        elif isinstance(nv, (str, dict)) and nv:
            n["notify"] = nv
        if n.get("contacts"):
            n["contacts"] = [str(c).lstrip("@") for c in n["contacts"]]
            for c in n["contacts"]:
                nt.contacts.setdefault(c, "@" + c)
        for k in r:
            if k not in RULE_COPY and k not in ("id", "verify", "resend", "silence_existing", "notify_band_change", "notify", "for", "msg"):
                rep.notes.append("rule %r: key %r is not used by the new engine, dropped" % (rid, k))
        if isinstance(r.get("msg"), dict):
            rep.notes.append("rule %r: legacy `msg:` block dropped" % rid)
        rep.rules_converted += 1
        return n

    if raw:
        for r, w in raw:
            n = convert_rule(r, w)
            if n:
                out_files.setdefault("main-rules.yml", []).append(n)
    for rel, lst in file_rules.items():
        out_name = os.path.basename(rel)
        if out_name in out_files or out_name == "main-rules.yml":
            out_name = "%s-%s" % (os.path.basename(os.path.dirname(os.path.normpath(os.path.join(src, rel)))), out_name)
        for r in lst:
            n = convert_rule(r, rel)
            if n:
                out_files.setdefault(out_name, []).append(n)
    new_def["config_files"] = ["rules/%s" % f for f in out_files]
    # ---- datasources
    ds = legacy.get("datasources") or d.get("datasources") or {}
    ds_out: Dict[str, Any] = {}
    prom = (ds or {}).get("prometheus")
    if isinstance(prom, dict):
        ds_out["prometheus"] = copy.deepcopy(prom)
    else:
        rep.problems.append("no datasources.prometheus found; add datasources to the new main.yml")
    if isinstance(ds, dict) and ds.get("canary"):
        ds_out["canary"] = copy.deepcopy(ds["canary"])
    main_doc = {"default": new_def}
    if ds_out:
        main_doc["datasources"] = ds_out
    nt_doc: Dict[str, Any] = {"channels": nt.channels, "receivers": nt.receivers, "groups": nt.groups, "contacts": nt.contacts}
    # ---- write
    os.makedirs(os.path.join(dst, "rules"), exist_ok=True)
    header = "# Generated by `alm config migrate` from %s. Review, then run `alm config check`.\n" % os.path.basename(src)
    atomic_write(os.path.join(dst, "main.yml"), header + yaml.safe_dump(main_doc, sort_keys=False, allow_unicode=True, width=4096))
    rep.files.append("main.yml")
    for fn, lst in out_files.items():
        atomic_write(os.path.join(dst, "rules", fn), header + yaml.safe_dump({"rules": lst}, sort_keys=False, allow_unicode=True, width=4096))
        rep.files.append("rules/" + fn)
    npath = os.path.join(dst, "notify.yml")
    atomic_write(npath, "# Generated by `alm config migrate`. Holds bot tokens: keep mode 0600.\n" + yaml.safe_dump(nt_doc, sort_keys=False, allow_unicode=True))
    os.chmod(npath, 0o600)
    rep.files.append("notify.yml")
    return rep
