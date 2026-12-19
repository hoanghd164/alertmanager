"""`alm` command line (memory/CLI_DESIGN.md). Presentation only: every piece of state/config logic lives in alm.service.

Exit codes: 0 OK, 1 WARN, 2 ERR/CRIT (or a failed request), 3 usage error.
Reads open SQLite read-only; destructive commands are dry-run unless --yes; --json on every read command.
"""
from __future__ import annotations

import argparse
import difflib
import getpass
import glob
import hashlib
import json
import os
import re
import signal
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

import yaml

from . import __version__, cli_write, paths, service
from . import config as cfgmod
from .service import Context, ServiceError
from .statemachine import json_safe
from .util import backup_sort_key, fmt_duration, fmt_ts, parse_age, parse_duration

EXIT_OK, EXIT_WARN, EXIT_ERR, EXIT_USAGE = 0, 1, 2, 3
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
CODES = {"red": "31", "green": "32", "yellow": "33", "blue": "34", "dim": "2", "bold": "1"}


class UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("%s: error: %s\n" % (self.prog, message))
        raise SystemExit(EXIT_USAGE)


# ======================================================================================
# output helpers
# ======================================================================================

class Out(object):
    def __init__(self, args):
        self.json = bool(getattr(args, "json", False))
        tty = False
        try:
            tty = sys.stdout.isatty()
        except Exception:
            tty = False
        self.tty = tty
        self.color = tty and not getattr(args, "no_color", False) and not os.environ.get("NO_COLOR") and not self.json
        self.emoji = (tty or os.environ.get("ALM_EMOJI") == "1") and not self.json

    def c(self, color, text):
        text = str(text)
        return "\x1b[%sm%s\x1b[0m" % (CODES[color], text) if self.color else text

    def p(self, text=""):
        sys.stdout.write(str(text) + "\n")

    def dump(self, data):
        sys.stdout.write(json.dumps(json_safe(data), indent=2, default=str, ensure_ascii=False) + "\n")      # NaN/Inf samples -> null (valid JSON)

    def table(self, headers: Sequence[str], rows: List[Sequence[Any]], gap=2):
        rows = [[("" if c is None else str(c)) for c in r] for r in rows]
        w = [len(h) for h in headers]
        for r in rows:
            for i, c in enumerate(r):
                w[i] = max(w[i], len(_ANSI.sub("", c)))
        def line(cells):
            out = []
            for i, c in enumerate(cells):
                pad = w[i] - len(_ANSI.sub("", c))
                out.append(c + (" " * pad if i < len(cells) - 1 else ""))
            return (" " * gap).join(out).rstrip()
        self.p(self.c("bold", line(list(headers))) if self.color else line(list(headers)))
        for r in rows:
            self.p(line(r))

    def icon(self, s):
        return (s + " ") if self.emoji else ""


def sev_color(o: Out, sev, text):
    return o.c({"critical": "red", "error": "red", "warning": "yellow", "info": "blue"}.get(sev, "dim"), text)


def hhmm(ts):
    return time.strftime("%H:%M:%S", time.localtime(ts)) if ts else "-"


def short_ts(ts):
    if not ts:
        return "-"
    if abs(time.time() - ts) < 86400:
        return time.strftime("%H:%M", time.localtime(ts))
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def ago(ts, now=None):
    if not ts:
        return "-"
    d = (now or time.time()) - ts
    return ("%s ago" % fmt_duration(d)) if d >= 0 else "in %s" % fmt_duration(-d)


def labels_str(lab, limit=60):
    s = " ".join("%s" % v for k, v in sorted((lab or {}).items()))
    return s if len(s) <= limit else s[:limit - 1] + "~"


def kv_labels(lab):
    return " ".join("%s=%s" % (k, v) for k, v in sorted((lab or {}).items()))


def fmt_val(v):
    if v is None:
        return "-"
    f = float(v)
    if f != f or f in (float("inf"), float("-inf")):
        return "NaN" if f != f else ("Inf" if f > 0 else "-Inf")
    return str(int(f)) if f.is_integer() else ("%.4g" % f)


def mask(s):
    from .util import mask_secret
    return mask_secret(s)


# ======================================================================================
# parser
# ======================================================================================

def _common():
    common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument("-p", "--project", help="project name (env ALM_PROJECT, else the registry default)")
    common.add_argument("-c", "--config-dir", help="config directory (env ALM_CONFIG, default <base>/config)")
    common.add_argument("--json", action="store_true", help="machine-readable output")
    common.add_argument("--no-color", action="store_true", help="never colour the output")
    common.add_argument("-v", "--verbose", action="store_true", help="more detail")
    return common


def build_parser():
    common = _common()           # shared by the sub-parsers (defaults suppressed so a value before the command is kept)
    ap = _Parser(prog="alm", parents=[_common()], description="alm - Prometheus alert engine (status, rules, endpoints, silences, ...)")
    ap.set_defaults(project=None, config_dir=None, json=False, no_color=False, verbose=False)
    sub = ap.add_subparsers(dest="cmd", parser_class=_Parser, metavar="COMMAND")

    def P(parent, name, help=None, aliases=(), **kw):
        sp = parent.add_parser(name, help=help, aliases=list(aliases), parents=[common], **kw)
        return sp

    s = P(sub, "status", "overview of the engine (alias: alm -s)")
    s.add_argument("--watch", type=float, metavar="SEC", help="refresh every SEC seconds")
    h = P(sub, "health", "list of problems with codes")
    h.add_argument("detail", nargs="?", choices=["detail"], help="show every check with its details")
    w = P(sub, "watch", "follow events live (alias: alm -w)")
    w.add_argument("--group")
    w.add_argument("--rule")
    w.add_argument("--kind")
    w.add_argument("--severity")
    w.add_argument("--loops", action="store_true", help="also print one summary line per loop")
    w.add_argument("--tail", type=int, default=10, help="print the last N events first (default 10)")
    w.add_argument("--timeout", type=float, help=argparse.SUPPRESS)
    t = P(sub, "top", "live loop/queue table")
    t.add_argument("--once", action="store_true")
    t.add_argument("--interval", type=float, default=2.0)

    c = P(sub, "config", "check / show / diff / get / set / unset / console").add_subparsers(dest="sub", parser_class=_Parser, metavar="SUB")
    cc = P(c, "check", "validate config and probe bots/datasources")
    cc.add_argument("--no-network", action="store_true")
    P(c, "show", "effective settings (secrets masked)")
    P(c, "diff", "config on disk vs last backup and vs the running engine")

    r = P(sub, "rule", "rules").add_subparsers(dest="sub", parser_class=_Parser, metavar="SUB")
    P(r, "list", "all rules")
    x = P(r, "show", "one rule")
    x.add_argument("id")
    x = P(r, "find", "search id/title/query/labels")
    x.add_argument("text")
    x = P(r, "lint", "semantic lint of the project or of a rules FILE")
    x.add_argument("file", nargs="?")
    x = P(r, "test", "run the query once on the live Prometheus (no state change, nothing sent)")
    x.add_argument("id")
    x.add_argument("--group")
    x.add_argument("--all", action="store_true", help="also list OK series")
    x.add_argument("--limit", type=int, default=30)
    x = P(r, "simulate", "fake metric values through the real state machine")
    x.add_argument("id")
    x.add_argument("--values", required=True, help='e.g. "60, 76x4, -x4, DOWN, 60x4" (- = series absent)')
    x.add_argument("--interval", type=int, default=30)
    x.add_argument("--hold", help="inhibited | parent_pending | 3-5:parent_pending")
    x.add_argument("--send", action="store_true", help=argparse.SUPPRESS)

    x = P(sub, "sim", "scenario file with several rules/series (depends_on)")
    x.add_argument("file")

    a = P(sub, "alert", "alerts").add_subparsers(dest="sub", parser_class=_Parser, metavar="SUB")
    x = P(a, "list", "current alerts")
    for f in ("firing", "pending", "nodata", "silenced", "inhibited", "closed"):
        x.add_argument("--" + f, action="store_true")
    x.add_argument("--group")
    x.add_argument("--rule")
    x.add_argument("--severity")
    x.add_argument("--limit", type=int, default=500)
    x = P(a, "show", "one alert with its timeline")
    x.add_argument("id")
    x = P(a, "ack", "mark one alert as known: it leaves the working lists until it recovers or --for passes (sending is not changed)")
    x.add_argument("id")
    x.add_argument("--reason", required=True)
    x.add_argument("--for", dest="for_", help="duration, e.g. 24h (default: until it recovers)")
    x.add_argument("--by")
    x = P(a, "unack", "remove the acknowledgement of one alert")
    x.add_argument("id")
    x = P(a, "reset", "forget one alert (keeps the rule); if still bad it alerts again after `for` - a way to test alerting (dry run unless --yes)")
    x.add_argument("id")
    x.add_argument("--yes", action="store_true")

    e = P(sub, "endpoint", "Prometheus endpoints", aliases=["ds"]).add_subparsers(dest="sub", parser_class=_Parser, metavar="SUB")
    P(e, "list", "all endpoints with role/latency")
    x = P(e, "show", "one group in detail")
    x.add_argument("group")
    x = P(e, "check", "probe now (no state change)")
    x.add_argument("group", nargs="?")
    x = P(e, "history", "leader changes")
    x.add_argument("--since", default="7d")
    x.add_argument("--group")
    x.add_argument("--limit", type=int, default=100)
    x = P(e, "stats", "availability / leader share per endpoint")
    x.add_argument("--since", default="30d")
    x = P(e, "maintenance", "mark an endpoint as in maintenance")
    x.add_argument("group")
    x.add_argument("endpoint")
    x.add_argument("--until", required=True, help="2h | 2026-12-06T06:00:00 | forever")
    x = P(e, "clear", "end maintenance")
    x.add_argument("group")
    x.add_argument("endpoint")

    tg = P(sub, "target", "Prometheus scrape targets").add_subparsers(dest="sub", parser_class=_Parser, metavar="SUB")
    for nm, hp in (("summary", "up/down per group and job"), ("list", "targets"), ("coverage", "jobs without a parent rule")):
        x = P(tg, nm, hp)
        x.add_argument("--group")
        x.add_argument("--cached", action="store_true", help="use the engine's cache instead of a live call")
        if nm == "list":
            x.add_argument("--job")
            x.add_argument("--down", action="store_true")
            x.add_argument("--host")
    x = P(tg, "show", "one host")
    x.add_argument("host")
    x.add_argument("--group")
    x.add_argument("--cached", action="store_true")

    n = P(sub, "notify", "receivers and groups").add_subparsers(dest="sub", parser_class=_Parser, metavar="SUB")
    P(n, "list", "bots, receivers, groups")
    x = P(n, "show", "one receiver/group")
    x.add_argument("name")
    x = P(n, "test", "send a [TEST] message")
    x.add_argument("name")
    x.add_argument("--message")

    sl = P(sub, "silence", "silences").add_subparsers(dest="sub", parser_class=_Parser, metavar="SUB")
    x = P(sl, "list", "silences")
    x.add_argument("--all", action="store_true", help="include expired")
    x = P(sl, "add", "mute alerts")
    x.add_argument("--rule", default=".*", help="regex on rule id (full match)")
    x.add_argument("--match", action="append", default=[], metavar="LABEL=REGEX")
    x.add_argument("--for", dest="for_", help="duration, e.g. 2h")
    x.add_argument("--until", help="ISO time or epoch")
    x.add_argument("--reason", default="")
    x.add_argument("--by", help="who (default: $USER)")
    x = P(sl, "rm", "delete a silence")
    x.add_argument("id")

    cli_write.add_parsers(P, r, n, e, sl, c)

    st = P(sub, "state", "alert state maintenance (dry-run unless --yes)").add_subparsers(dest="sub", parser_class=_Parser, metavar="SUB")
    P(st, "orphans", "entries nobody evaluates").add_argument("--older", default="0")
    x = P(st, "prune", "close old No-data entries silently")
    x.add_argument("--older", default="24h")
    x.add_argument("--yes", action="store_true")
    x.add_argument("--wait", action="store_true")
    x = P(st, "reset", "forget state (first run again)")
    x.add_argument("--rule")
    x.add_argument("--yes", action="store_true")
    x.add_argument("--wait", action="store_true")

    en = P(sub, "engine", "engine control").add_subparsers(dest="sub", parser_class=_Parser, metavar="SUB")
    P(en, "run", "run the engine in the foreground")
    for nm in ("reload", "pause", "resume"):
        P(en, nm, nm + " the running engine").add_argument("--wait", action="store_true")

    pr = P(sub, "project", "project registry").add_subparsers(dest="sub", parser_class=_Parser, metavar="SUB")
    P(pr, "list", "projects")
    for nm in ("enable", "disable", "default"):
        P(pr, nm, nm + " a project").add_argument("name")
    x = P(pr, "create", "new project directory (disabled)")
    x.add_argument("name")
    x.add_argument("--copy-from")
    x = P(pr, "delete", "move a disabled project to config/.trash (never erased)")
    x.add_argument("name")
    x.add_argument("--yes", action="store_true")

    us = P(sub, "user", "console users").add_subparsers(dest="sub", parser_class=_Parser, metavar="SUB")
    P(us, "list", "users")
    x = P(us, "add", "create a user")
    x.add_argument("name")
    x.add_argument("--role", default="viewer", choices=["admin", "viewer"])
    x.add_argument("--password-stdin", action="store_true")
    x.add_argument("--must-change", action="store_true")
    x = P(us, "passwd", "set a password")
    x.add_argument("name")
    x.add_argument("--password-stdin", action="store_true")
    x.add_argument("--must-change", action="store_true")
    x = P(us, "del", "delete a user", aliases=["delete"])
    x.add_argument("name")
    x.add_argument("--yes", action="store_true")
    for nm in ("lock", "unlock"):
        P(us, nm, nm + " a user").add_argument("name")

    db = P(sub, "db", "state database").add_subparsers(dest="sub", parser_class=_Parser, metavar="SUB")
    P(db, "backup", "online backup").add_argument("--dest")
    P(db, "info", "size, integrity, row counts")
    x = P(db, "vacuum", "compact the database (briefly blocks the engine)")
    x.add_argument("--yes", action="store_true")
    x = P(db, "prune-history", "delete endpoint switch history older than a date/age (kept forever otherwise)")
    x.add_argument("--before", help="date/time, e.g. 2026-01-01")
    x.add_argument("--older", help="age, e.g. 90d")
    x.add_argument("--yes", action="store_true")

    lg = P(sub, "logs", "tail the log")
    lg.add_argument("source", nargs="?", default="engine", choices=["engine", "web", "supervisor"])
    lg.add_argument("-f", "--follow", action="store_true")
    lg.add_argument("-n", "--lines", type=int, default=50)
    lg.add_argument("--level")
    lg.add_argument("--grep")
    lg.add_argument("--timeout", type=float, help=argparse.SUPPRESS)

    P(sub, "version", "print the version")
    P(sub, "supervisor", "run one engine per enabled project")
    x = P(sub, "web", "run the web console")
    x.add_argument("--host", default="127.0.0.1")
    x.add_argument("--port", type=int, default=8080)
    return ap


def _rewrite_aliases(argv: List[str]) -> List[str]:
    """alm -s -> alm status ; alm -w ... -> alm watch ... (only before any command word)."""
    out, i, takes = list(argv), 0, ("-p", "--project", "-c", "--config-dir")
    while i < len(out):
        t = out[i]
        if t in takes:
            i += 2
            continue
        if t == "-s":
            out[i] = "status"
            return out
        if t == "-w":
            out[i] = "watch"
            return out
        if t.startswith("-"):
            i += 1
            continue
        return out
    return out


# ======================================================================================
# helpers shared by commands
# ======================================================================================

def _health_exit(status):
    return {"HEALTH_OK": EXIT_OK, "HEALTH_WARN": EXIT_WARN}.get(status, EXIT_ERR)


def _control_report(o: Out, res, what):
    if o.json:
        o.dump(res)
        return EXIT_OK
    if res["status"] == "new":
        why = "engine is not running; it will be applied when the engine starts" if not res.get("engine_alive") else "not applied yet (use --wait to wait)"
        o.p("request #%d queued (%s): %s" % (res["request_id"], what, why))
    else:
        ts = fmt_ts(res.get("done_ts"))
        o.p("request #%d %s - applied by engine at %s: %s" % (res["request_id"], what, ts, json.dumps(res.get("result"), default=str)))
    return EXIT_OK


def _read_password(args, name):
    if getattr(args, "password_stdin", False):
        line = sys.stdin.readline()
        pw = line.rstrip("\r\n")
        if not pw:
            raise UsageError("--password-stdin: no password on stdin")
        return pw
    p1 = getpass.getpass("password for %s: " % name)
    p2 = getpass.getpass("            (again): ")
    if p1 != p2:
        raise UsageError("passwords do not match")
    return p1


def _dur_arg(v, what):
    try:
        return parse_age(v)
    except ValueError as e:
        raise UsageError("%s: %s" % (what, e))


# ======================================================================================
# status / health / watch / top
# ======================================================================================

def _render_status(o: Out, st):
    e, lp, snd, d, rl, al, h = st["engine"], st["loop"], st["sender"], st["data"], st["rules"], st["alerts"], st["health"]
    if e["alive"]:
        eng = "engine pid %s, up %s   v%s%s" % (e["pid"], fmt_duration(e["up_s"] or 0), e["version"], "   PAUSED" if e["paused"] else "")
    else:
        eng = o.c("red", "engine NOT RUNNING") + ("  (last heartbeat %s)" % ago(time.time() - e["heartbeat_age_s"]) if e["heartbeat_age_s"] is not None else "")
    o.p("  project : %s   %s" % (st["project"], eng))
    color = {"HEALTH_OK": "green", "HEALTH_WARN": "yellow"}.get(h["status"], "red")
    o.p("  health  : %s" % o.c(color, h["status"]))
    for c in h["checks"]:
        if c["severity"] != "INF":
            o.p("            %s" % c["summary"])
    o.p("")
    if lp.get("dur") is not None:
        p95 = ", p95 %.2fs, max %.2fs" % (lp["p95_s"], lp["max_s"]) if lp.get("p95_s") is not None else ""
        o.p("  engine  : loop %ss · last %s · took %.2fs%s" % (e.get("interval"), ago(time.time() - e["heartbeat_age_s"]) if e["heartbeat_age_s"] is not None else "-",
                                                                lp["dur"], p95))
    else:
        o.p("  engine  : no loop recorded yet")
    if snd:
        o.p("  sender  : queue %s · sent %s · failed %s · dropped %s · 429 %s" % (snd.get("queued", 0), snd.get("sent", 0), snd.get("failed", 0),
                                                                              snd.get("dropped", 0), snd.get("rate_limited", 0)))
    o.p("  data    : %d groups · %d endpoints (%d active, %d standby, %d cooldown, %d maint)" % (
        d["groups"], d["endpoints"], d["active"], d["standby"], d["cooldown"], d["maintenance"]))
    tg = st.get("targets") or {}
    if tg.get("total"):
        o.p("  targets : %d/%d up · %d down" % (tg["up"], tg["total"], tg["total"] - tg["up"]))
    o.p("  rules   : %d enabled, %d disabled%s" % (rl["enabled"], rl["disabled"],
                                                     (" · %s queries/loop · %s series" % (lp.get("queries", 0), "{:,}".format(lp.get("series", 0)))) if lp.get("queries") is not None else ""))
    o.p("  alerts  : %d firing (%d crit, %d warn) · %d pending · %d nodata · %d inhibited · %d silenced" % (
        al["firing"], al["critical"], al["warning"], al["pending"], al["nodata"], al["inhibited"], al["silenced"]))


def cmd_status(args, ctx, o):
    while True:
        st = service.status(ctx)
        if o.json:
            o.dump(st)
        else:
            _render_status(o, st)
        w = getattr(args, "watch", None)
        if not w:
            return _health_exit(st["health"]["status"])
        try:
            time.sleep(max(0.5, w))
        except KeyboardInterrupt:
            return _health_exit(st["health"]["status"])
        if not o.json:
            o.p("\n" + "-" * 40)


def cmd_health(args, ctx, o):
    h = service.health(ctx)
    if o.json:
        o.dump(h)
        return _health_exit(h["status"])
    detail = getattr(args, "detail", None) == "detail"
    shown = [c for c in h["checks"]] if detail else [c for c in h["checks"] if c["severity"] != "INF"]
    color = {"HEALTH_OK": "green", "HEALTH_WARN": "yellow"}.get(h["status"], "red")
    n = len([c for c in h["checks"] if c["severity"] != "INF"])
    o.p("%s%s" % (o.c(color, h["status"]), (" %d problem%s" % (n, "" if n == 1 else "s")) if n else ""))
    for c in shown:
        tag = {"ERR": o.c("red", "[ERR]"), "WRN": o.c("yellow", "[WRN]"), "INF": o.c("blue", "[INF]")}[c["severity"]]
        o.p("%s %s: %s" % (tag, c["code"], c["summary"]))
        if detail:
            for d in c["detail"]:
                o.p("      %s" % d)
    return _health_exit(h["status"])


KIND_ICON = {"alert": "!", "band_up": "^", "band_down": "v", "improving": "v", "nodata": "?", "resolved": "ok", "reminder": "~",
             "flapping": "~", "flap_muted": "~", "silenced": "x", "inhibited": "x", "rule_error": "!", "config_error": "!", "config": "*"}
KIND_EMOJI = {"alert": "🔥", "band_up": "🔺", "band_down": "🔻", "improving": "📉", "nodata": "❔", "resolved": "✅", "reminder": "🔔",
              "flapping": "🔁", "flap_muted": "⏸", "silenced": "🔕", "inhibited": "⛔", "rule_error": "⚠️", "config_error": "⚠️", "config": "⚙️"}


def event_line(o: Out, e):
    sev = e.get("severity") or ""
    kind = (e["kind"] or "").upper()
    rcv = (" -> " + ", ".join(e["receivers"])) if e.get("receivers") and e["kind"] not in ("silenced",) else ""
    kc = sev_color(o, sev, "%-9s" % kind) if e["kind"] in ("alert", "band_up", "nodata", "reminder") else o.c("green" if e["kind"] == "resolved" else "dim", "%-9s" % kind)
    emo = (KIND_EMOJI.get(e["kind"], "") + " ") if o.emoji else ""
    msg = (e.get("message") or "").replace("\n", " ")
    return "%s %-12s %s%s %-14s %-28s %s%s" % (hhmm(e["ts"]), e.get("grp") or "-", emo, kc, e.get("rule_id") or "-", labels_str(e.get("labels"), 40), msg[:90], rcv)


def cmd_watch(args, ctx, o):
    flt = dict(kind=args.kind if hasattr(args, "kind") else None, rule=getattr(args, "rule", None), group=getattr(args, "group", None))
    sev = getattr(args, "severity", None)
    tail = max(0, getattr(args, "tail", 10))
    last = service.last_event_id(ctx)
    last_loop = service.last_loop_id(ctx)
    if not o.json:
        o.p("-- watching %s (Ctrl+C to stop) --" % ctx.name)
    if tail:
        recent = service.events(ctx, limit=tail, kind=flt["kind"], rule=flt["rule"], group=flt["group"])
        for e in reversed(recent):
            if sev and e.get("severity") != sev:
                continue
            o.dump(e) if o.json else o.p(event_line(o, e))
        sys.stdout.flush()
    end = time.time() + args.timeout if getattr(args, "timeout", None) else None
    try:
        while end is None or time.time() < end:
            for e in service.events_after(ctx, last, kind=flt["kind"], rule=flt["rule"], group=flt["group"]):
                last = max(last, e["id"])
                if sev and e.get("severity") != sev:
                    continue
                o.dump(e) if o.json else o.p(event_line(o, e))
            # advance the cursor over filtered-out events too
            last = max(last, service.last_event_id(ctx)) if not any((flt["kind"], flt["rule"], flt["group"])) else last
            if getattr(args, "loops", False):
                for lp in service.loops_after(ctx, last_loop):
                    last_loop = lp["id"]
                    o.p("%s loop %d %.2fs · %dq · %s series · %d sent" % (hhmm(lp["ts"]), lp["id"], lp["dur"] or 0, lp["queries"] or 0,
                                                                         "{:,}".format(lp["series"] or 0), lp["sent"] or 0))
            sys.stdout.flush()
            time.sleep(0.5 if end is not None else 1.0)
    except KeyboardInterrupt:
        o.p("")
    return EXIT_OK


def cmd_top(args, ctx, o):
    def render():
        st = service.status(ctx)
        loops = service.loops_after(ctx, max(0, service.last_loop_id(ctx) - 10))
        if o.json:
            o.dump({"status": st, "loops": loops})
            return
        _render_status(o, st)
        o.p("")
        o.table(["LOOP", "TIME", "DUR", "RULES", "QUERIES", "SERIES", "FIRING", "SENT", "FAILED_Q", "LAG"],
                [[l["id"], hhmm(l["ts"]), "%.2fs" % (l["dur"] or 0), l["rules"], l["queries"], l["series"], l["firing"], l["sent"], l["failed_q"],
                  "%.1fs" % (l["lag"] or 0)] for l in loops])
    if args.once:
        render()
        return EXIT_OK
    try:
        while True:
            if o.tty:
                sys.stdout.write("\x1b[2J\x1b[H")
            render()
            sys.stdout.flush()
            time.sleep(max(0.5, args.interval))
    except KeyboardInterrupt:
        return EXIT_OK


# ======================================================================================
# config
# ======================================================================================

def cmd_config(args, ctx, o):
    sub = args.sub
    if sub == "check":
        res = service.config_check(ctx, network=not args.no_network)
        fails = sum(1 for r in res if r["status"] == "FAIL")
        warns = sum(1 for r in res if r["status"] == "WARN")
        if o.json:
            o.dump({"checks": res, "fail": fails, "warn": warns})
        else:
            for r in res:
                col = {"PASS": "green", "WARN": "yellow", "FAIL": "red"}[r["status"]]
                o.p("[%s] %-22s %s" % (o.c(col, r["status"]), r["name"], r["detail"]))
            o.p("result: %d FAIL, %d WARN  (exit %d)" % (fails, warns, EXIT_ERR if fails else (EXIT_WARN if warns else EXIT_OK)))
        return EXIT_ERR if fails else (EXIT_WARN if warns else EXIT_OK)
    if sub == "show":
        s = service.settings_get(ctx)
        nt = service.notify_get(ctx)
        proj = ctx.project()
        doc = {"project": ctx.name, "dir": ctx.dir, "default": s["default"], "datasources": {g: [e.addr for e in v] for g, v in proj.datasources.items()},
               "notify": {"channels": nt["channels"], "receivers": nt["receivers"], "groups": nt["groups"], "contacts": nt["contacts"]},
               "rules": [r.id for r in proj.rules]}
        doc = json.loads(json.dumps(doc, default=str))      # plain dicts/lists (config objects carry line numbers)
        if o.json:
            o.dump(doc)
        else:
            o.p(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=120).rstrip())
        return EXIT_OK
    if sub == "diff":
        return _config_diff(args, ctx, o)
    if sub in cli_write.CONFIG_SUBS:
        return cli_write.config(args, ctx, o)
    raise UsageError("config: choose check, show, diff, get, set, unset or console")


def _backups_of(pd, bk, rel):
    """Backups of THIS source path, oldest first (<base>.<stamp>.<sha1(relpath)[:6]>[.NNN]); same-named files elsewhere are ignored."""
    if not os.path.isdir(bk):
        return []
    base = os.path.basename(rel)
    rx = cfgmod._backup_name_re(base, hashlib.sha1(cfgmod._rel(pd, os.path.join(pd, rel)).encode("utf-8")).hexdigest()[:6])
    found = sorted((backup_sort_key(m.group(1), m.group(2)), f) for f, m in ((f, rx.match(f)) for f in os.listdir(bk)) if m)   # (stamp, n), same key as config._backup_file
    return [os.path.join(bk, f) for _k, f in found]


_SECRET_KEY = re.compile(r"(?<![A-Za-z0-9])(?:tokens?|passwords?|passwd|secrets?|api[_-]?keys?|passphrase)(?![A-Za-z0-9])", re.I)
_KV = re.compile(r"""(?<![\w.-])([\w.-]+)(["']?[ \t]*[:=][ \t]*)""")
_URL_CREDS = re.compile(r"(://[^/:@\s]+:)(?!\d+[/?#])(\S*)@")
_COMMENT = re.compile(r"\s+#")


def _value_end(rest: str, flow: bool) -> int:
    """Index in `rest` where the value ends: closing quote (escapes honoured), else end of line minus a trailing ` # comment`
    (in a flow mapping a plain value also stops at `,` `}` `]`)."""
    if rest[:1] in ('"', "'"):
        q, i = rest[0], 1
        while i < len(rest):
            if q == '"' and rest[i] == "\\":
                i += 2
                continue
            if rest[i] == q:
                if q == "'" and rest[i + 1:i + 2] == "'":
                    i += 2
                    continue
                return i + 1
            i += 1
        return len(rest)
    end = len(rest)
    m = _COMMENT.search(rest)
    if m:
        end = m.start()
    if flow:
        m2 = re.search(r"[,}\]]", rest[:end])
        if m2:
            end = m2.start()
    return len(rest[:end].rstrip())


def _mask_diff_lines(lines, other=None):
    """Hide secrets (token/password/secret/api_key settings, `key=value` forms, block-scalar continuation lines, user:pass@ in
    URLs) in config lines. Returns (masked lines, {(key, n): value}); with `other` (the same dict of the OTHER side) a secret
    whose value differs shows `<hidden (changed)>` so a rotation is visible."""
    out, vals, counts = [], {}, {}
    skip = None                                    # (indent, value key) while inside the continuation of a secret value

    def record(key, value):
        n = counts[key] = counts.get(key, 0) + 1
        vals[(key, n)] = value
        return "\x00%s:%d\x00" % (key, n)             # resolved after the whole file is read (continuation lines extend the value)

    for raw in lines:
        nl = "\n" if raw.endswith("\n") else ""
        ln = raw[:-1] if nl else raw
        ind = len(ln) - len(ln.lstrip(" "))
        if skip is not None:
            if not ln.strip():
                out.append(raw)
                continue
            if ind > skip[0]:
                vals[skip[1]] += "\n" + ln.strip()
                out.append(" " * ind + "<hidden>" + nl)
                continue
            skip = None
        pos, res = 0, ""
        for m in _KV.finditer(ln):
            if m.start() < pos or not _SECRET_KEY.search(m.group(1)):
                continue
            rest = ln[m.end():]
            flow = bool(re.search(r"[{\[]", ln[:m.start()]))
            end = _value_end(rest, flow)
            key = m.group(1).lower()
            res += ln[pos:m.end()] + record(key, rest[:end])
            pos = m.end() + end
            if not flow:
                skip = (ind, (key, counts[key]))   # more-indented lines below belong to this secret
                break
        res += ln[pos:]

        def url_sub(m):
            return m.group(1) + record("url-credentials", m.group(2)) + "@"
        out.append(_URL_CREDS.sub(url_sub, res) + nl)

    def resolve(m):
        k, n = m.group(1), int(m.group(2))
        changed = other is not None and other.get((k, n)) != vals[(k, n)]
        if k == "url-credentials":
            return "***(changed)" if changed else "***"
        return "<hidden (changed)>" if changed else "<hidden>"
    return [re.sub("\x00([^\x00:]+):(\\d+)\x00", resolve, ln) for ln in out], vals


def _mask_diff_line(ln: str) -> str:
    """Single-line convenience wrapper (kept for callers/tests)."""
    return _mask_diff_lines([ln])[0][0]


def _config_diff(args, ctx, o):
    pd = ctx.dir
    bk = os.path.join(pd, ".backup")
    files = ["main.yml", "notify.yml"] + [os.path.relpath(f, pd) for f in sorted(glob.glob(os.path.join(pd, "rules", "*.yml")))]
    changed = []
    for rel in files:
        cur = os.path.join(pd, rel)
        base = os.path.basename(rel)
        cands = _backups_of(pd, bk, rel)
        if not cands or not os.path.exists(cur):
            continue
        with open(cands[-1], "r", encoding="utf-8", errors="replace") as f:
            old = f.read().splitlines(True)
        with open(cur, "r", encoding="utf-8", errors="replace") as f:
            new = f.read().splitlines(True)
        old, old_vals = _mask_diff_lines(old)          # never print tokens, passwords or proxy credentials
        new, _ = _mask_diff_lines(new, other=old_vals)   # a rotated secret shows "<hidden (changed)>" on the new side
        d = list(difflib.unified_diff(old, new, "backup/" + os.path.basename(cands[-1]), rel))
        if d:
            changed.append((rel, d))
    st = ctx.engine_status() or {}
    proj = ctx.project_or_none()
    running = {"alive": ctx.engine_alive(), "rules_total": st.get("rules_total"), "cfg_error": st.get("cfg_error")}
    disk = {"rules_total": len(proj.rules) if proj else None, "loadable": proj is not None}
    if o.json:
        o.dump({"disk": disk, "running": running, "diff": {r: "".join(d) for r, d in changed}})
    else:
        o.p("disk   : %s rules, %s" % (disk["rules_total"], "loads fine" if disk["loadable"] else "DOES NOT LOAD (see: alm config check)"))
        o.p("running: %s" % (("%s rules" % running["rules_total"]) if running["alive"] else "engine not running"))
        if running["cfg_error"]:
            o.p("engine refused the last reload: %s" % running["cfg_error"])
        elif running["alive"] and disk["loadable"] and running["rules_total"] != disk["rules_total"]:
            o.p("difference: the engine has not picked up the files yet (reload: alm engine reload)")
        if not changed:
            o.p("no differences against the last backup")
        for rel, d in changed:
            o.p("--- %s" % rel)
            for ln in d[2:]:
                o.p(ln.rstrip("\n"))
    return EXIT_OK


# ======================================================================================
# rules
# ======================================================================================

def _levels_text(r):
    d = r["rule"]
    if r["kind"] == "states":
        bad = d.get("bad") or {}
        return "states: " + ", ".join("%s=%s%s" % (k, v, (" (%s)" % bad[k]) if k in bad else "") for k, v in (d.get("states") or {}).items()) if d.get("states") != "http" else "states: http"
    op = {">=": "≥", ">": ">", "<": "<", "<=": "≤"}.get(d.get("when"), d.get("when"))
    return "  ·  ".join("%s%s %s" % (op, k, v) for k, v in (d.get("levels") or {}).items()) + ("   unit %s" % d["unit"] if d.get("unit") else "")


def cmd_rule(args, ctx, o):
    sub = args.sub
    if sub in cli_write.RULE_SUBS:
        return cli_write.rule(args, ctx, o)
    if sub == "list":
        rl = service.rules(ctx)
        if o.json:
            o.dump(rl)
            return EXIT_OK
        rows = []
        for r in rl:
            tag = ""
            if r["failing"]:
                tag = o.c("red", "  ! query failing (%d loops)" % r["failing"])
            elif r["lint"]:
                tag = o.c("yellow", "  ! %d lint finding(s)" % len(r["lint"]))
            if not r["enable"]:
                tag += o.c("dim", "  (disabled)")
            f = "%s:%s" % (r["file"], r["line"]) if r["file"] else "-"
            rows.append([r["id"], r["title"][:28], r["kind"], r["groups"], r["every"], r["firing"], r["pending"], r["nodata"], f + tag])
        o.table(["ID", "TITLE", "TYPE", "GROUPS", "EVERY", "FIRING", "PEND", "NODATA", "FILE"], rows)
        o.p("%d rules (%d enabled) · %d firing · %d pending · %d nodata" % (len(rl), sum(1 for r in rl if r["enable"]), sum(r["firing"] for r in rl),
                                                                       sum(r["pending"] for r in rl), sum(r["nodata"] for r in rl)))
        return EXIT_OK
    if sub == "show":
        r = service.rule(ctx, args.id)
        if o.json:
            o.dump(r)
            return EXIT_OK
        d = r["rule"]
        o.p("rule %s  (%s:%s)%s" % (d["id"], r["file"], r["line"], "" if d["enable"] else o.c("dim", "  DISABLED")))
        o.p("  title      : %s" % d["title"])
        o.p("  query      : %s" % " ".join(str(d["query"]).split()))
        o.p("  %-10s : %s" % ("levels" if r["kind"] == "levels" else "states", _levels_text(r)))
        if r["kind"] == "levels" and d.get("hysteresis"):
            o.p("  hysteresis : %s" % d["hysteresis"])
        o.p("  for        : %s  (= verify %d at every %s)" % (d["for"], r["verify_loops"], d["every"]))
        o.p("  repeat     : %s     band change: %s     on_absent: %s (expire %s)" % (d["repeat"], d.get("band_change") or "default", d["on_absent"]["mode"], d["on_absent"]["expire"]))
        if d["depends_on"]:
            o.p("  depends_on : %s  match_on: %s" % (", ".join(d["depends_on"]), d["match_on"]))
        nt = d["notify"]
        o.p("  notify     : %s" % (" · ".join("%s -> %s" % (k, v) for k, v in nt.items()) if isinstance(nt, dict) else "default -> %s" % nt))
        o.p("  groups     : %s  (%d groups)   labels hidden: %s" % (d["groups"], len(r["groups_matched"]), ", ".join(d.get("hide_labels") or []) or "-"))
        if d["contacts"]:
            o.p("  contacts   : %s" % ", ".join(d["contacts"]))
        c = r["counts"]
        o.p("")
        o.p("  state now  : %d series · %d firing · %d pending · %d nodata · %d inhibited" % (r["series_total"], c["firing"], c["pending"], c["nodata"], r["inhibited"]))
        for s in r["series_sample"]:
            what = s["state"] if not s["held_by"] else "inhibited by %s" % s["held_by"]
            o.p("    %-8s %-12s %-30s %6s  band %-6s since %s" % (what, s["group"], labels_str(s["labels"], 30), fmt_val(s["value"]), s["band"] or "-", short_ts(s["since"])))
        if r["last_events"]:
            o.p("  last events: " + " · ".join("%s %s" % (short_ts(e["ts"]), e["kind"].upper()) for e in r["last_events"]))
        return EXIT_OK
    if sub == "find":
        res = service.rule_find(ctx, args.text)
        if o.json:
            o.dump(res)
            return EXIT_OK
        o.table(["ID", "MATCHED IN", "TEXT"], [[x["id"], ", ".join(x["matched_in"]) or "-", x["text"][:80]] for x in res])
        o.p('%d rules match "%s"' % (sum(1 for x in res if x["matched"]), args.text))
        return EXIT_OK
    if sub == "lint":
        return _rule_lint(args, ctx, o)
    if sub == "test":
        t = service.rule_test(ctx, args.id, group=args.group, limit=10 ** 6)
        rows = t["rows"] if args.all else [x for x in t["rows"] if not x["ok"]]
        rows = rows[:max(1, args.limit)]
        if o.json:
            t = dict(t, rows=rows)
            o.dump(t)
            return EXIT_OK
        o.p("rule   : %s" % args.id)
        o.p("group  : %s via %s" % (t["group"], t["endpoint"]))
        o.p("query  : took %d ms · %d series · %d labels dropped%s" % (t["took_ms"], t["series_count"], len(t["labels_dropped"]), " · TRUNCATED" if t["truncated"] else ""))
        o.p("result : " + " · ".join("%s %s" % (v, k) for k, v in sorted(t["counts_by_band"].items(), key=lambda kv: (kv[0] == "ok", kv[0]))))
        o.p("")
        if rows:
            o.table(["SERIES", "VALUE", "BAND", "NOW", "WOULD DO"], [[kv_labels(x["labels"])[:60], fmt_val(x["value"]), x["band"] or "-", x["now_state"], x["would_do"]] for x in rows])
        hidden = t["series_count"] - len(rows)
        if hidden > 0:
            o.p("... %d series hidden (%s)" % (hidden, "--all shows OK ones, --limit more" if not args.all else "--limit shows more"))
        o.p("no state changed, nothing sent")
        return EXIT_OK
    if sub == "simulate":
        if args.send:
            raise UsageError("--send is not implemented; use `alm notify test NAME` to check delivery")
        r = service.rule_simulate(ctx, args.id, args.values, interval=args.interval, hold=args.hold)
        if o.json:
            o.dump(r)
            return EXIT_OK
        rule = ctx.project().rule(args.id)
        o.p("rule   : %s  for %s  every %s  on_absent %s" % (args.id, fmt_duration(rule.for_s), fmt_duration(rule.every_s), rule.on_absent))
        o.p("series : sim (fake values, no Prometheus, nothing sent)")
        o.p("")
        rows = []
        for x in r["rows"]:
            rows.append([x["loop"], "%d:%02d" % divmod(x["t"], 60), "-" if x["value"] is None else fmt_val(x["value"]), x["band"], x["state"],
                         " | ".join(x["messages"]) or "-"])
        o.table(["LOOP", "T+", "VALUE", "BAND", "STATE", "MESSAGE"], rows)
        o.p("summary: %d message(s) in %d loops" % (r["n_messages"], r["n_loops"]))
        return EXIT_OK
    raise UsageError("rule: choose list, show, find, lint, test or simulate")


def _rule_lint(args, ctx, o):
    if not args.file:
        proj = ctx.project()
        from . import config as cfgmod
        errs, warns = cfgmod.lint(proj)
    else:
        try:
            with open(args.file, "r", encoding="utf-8") as f:
                doc = service.load_yaml12(f.read()) or {}
        except (OSError, service.YamlError) as e:
            raise ServiceError("invalid", "cannot read %s: %s" % (args.file, e))
        if isinstance(doc, dict) and "rules" not in doc and "id" in doc:
            doc = [doc]                                 # a single bare rule mapping, as `rule add -f` accepts
        lst = doc if isinstance(doc, list) else (doc.get("rules") if isinstance(doc, dict) else None)
        if not isinstance(lst, list):
            raise ServiceError("invalid", "%s: expected a `rules:` list" % args.file)
        errs, warns = [], []
        proj = ctx.project()
        for i, rd in enumerate(lst):
            exists = isinstance(rd, dict) and proj.rule(str(rd.get("id", ""))) is not None
            res = service.rule_lint(ctx, rd, orig_id=str(rd.get("id")) if exists else None)
            errs += ["%s #%d: %s" % (os.path.basename(args.file), i + 1, m) for m in res["errors"]]
            warns += res["warnings"]
    if o.json:
        o.dump({"errors": errs, "warnings": warns})
    else:
        for m in errs:
            o.p("%s %s" % (o.c("red", "[ERR]"), m))
        for m in warns:
            o.p("%s %s" % (o.c("yellow", "[WRN]"), m))
        o.p("%d error(s), %d warning(s)" % (len(errs), len(warns)))
    return EXIT_ERR if errs else (EXIT_WARN if warns else EXIT_OK)


# ======================================================================================
# sim (scenario)
# ======================================================================================

def cmd_sim(args, ctx, o):
    from . import config as cfgmod
    from .statemachine import Ctx as SmCtx, step, _sim_text, _n_loops
    try:
        with open(args.file, "r", encoding="utf-8") as f:
            sc = service.load_yaml12(f.read()) or {}
    except (OSError, service.YamlError) as e:
        raise ServiceError("invalid", "cannot read %s: %s" % (args.file, e))
    if not isinstance(sc, dict) or not isinstance(sc.get("series"), list) or not sc["series"]:
        raise ServiceError("invalid", "%s: expected `series:` list of {rule, labels, values}" % args.file)
    proj = ctx.project()
    interval = int(parse_duration(sc.get("interval", 30), 30)) or 30
    overrides = sc.get("override") or {}
    if not isinstance(overrides, dict) or not all(isinstance(v, dict) for v in overrides.values()):
        raise UsageError("%s: `override:` must be a mapping of rule id -> {field: value}" % args.file)
    rules:Dict[str, Any] = {}
    series = []
    for i, s in enumerate(sc["series"]):
        if not isinstance(s, dict) or "values" not in s or not (s.get("rule") or s.get("rule_def")):
            raise ServiceError("invalid", "series #%d: needs `rule` (id) or `rule_def`, and `values`" % (i + 1))
        if s.get("rule_def"):
            _d, rule = service._rule_from_dict(proj, s["rule_def"])
        else:
            base = proj.rule(str(s["rule"]))
            if base is None:
                raise ServiceError("not_found", "series #%d: rule '%s' not found in project %s" % (i + 1, s["rule"], ctx.name))
            rule = base
        if rule.id in overrides:
            d = rule.to_dict()
            d.update(overrides[rule.id])
            _d, rule = service._rule_from_dict(proj, d)
        rules[rule.id] = rule
        vals = service.parse_values(s["values"]) if isinstance(s["values"], str) else [
            "DOWN" if isinstance(v, str) and v.strip().lower() == "down" else (None if v in ("-", None) else float(v)) for v in s["values"]]
        series.append({"rule": rule, "labels": dict(s.get("labels") or {}), "values": vals, "entry": None, "name": "%s %s" % (rule.id, labels_str(s.get("labels"), 20))})
    n = max(len(s["values"]) for s in series)
    smset = service._sm_settings(proj)
    # parents first so a child sees the updated parent state in the same loop (as the engine does)
    order = sorted(range(len(series)), key=lambda k: (len(series[k]["rule"].depends_on) > 0, k))
    rows, total_msgs, suppressed = [], 0, 0
    for i in range(n):
        now = 1_800_000_000.0 + i * interval
        cells, msgs = {}, []
        for k in order:
            s = series[k]
            rule = s["rule"]
            v = s["values"][i] if i < len(s["values"]) else s["values"][-1]
            if v == "DOWN":
                cells[k] = "ds down"
                continue
            hold = None
            if rule.depends_on:
                best = 0
                for p in series:
                    if p["rule"].id in rule.depends_on and p["entry"] is not None and all(
                            str(p["labels"].get(m, "")) == str(s["labels"].get(m, "")) for m in rule.match_on):
                        r_ = 2 if p["entry"].state == "firing" else (1 if p["entry"].state == "pending" else 0)
                        best = max(best, r_)
                hold = "inhibited" if best == 2 else ("parent_pending" if best == 1 else None)
            entry, ev = step(rule, s["entry"], None if v is None else float(v), SmCtx(now, interval, smset, False, hold), s["labels"], "SIM", "sim-%d" % k)
            if entry is not None and entry.state == "gone":
                entry = None
            s["entry"] = entry
            st = "ok" if entry is None else entry.state
            nl = _n_loops(rule, interval)
            if entry is not None:
                if st == "pending":
                    st = "pending %d/%d" % (entry.pend_n, nl)
                elif st == "firing" and entry.rec_n:
                    st = "recover %d/%d" % (entry.rec_n, nl)
                elif st == "firing" and entry.abs_n:
                    st = "absent %d/%d" % (entry.abs_n, nl)
                elif st == "closed":
                    st = "resolved"
            if hold == "inhibited":
                st += " [inhibited by parent]"
            elif hold == "parent_pending":
                st += " [held: parent pending]"
            if hold and v is None:
                suppressed += 1
            cells[k] = st
            for e in ev:
                if not e.quiet:
                    msgs.append("%s %s" % (_sim_text(rule, e, fmt_duration), labels_str(s["labels"], 20)))
        total_msgs += len(msgs)
        rows.append({"loop": i + 1, "t": i * interval, "cells": [cells.get(k, "") for k in range(len(series))], "messages": msgs})
    if o.json:
        o.dump({"series": [s["name"] for s in series], "rows": rows, "messages": total_msgs})
        return EXIT_OK
    o.table(["LOOP", "T+"] + [s["name"] for s in series] + ["MESSAGES"],
            [[r["loop"], "%d:%02d" % divmod(r["t"], 60)] + r["cells"] + [" | ".join(r["messages"]) or "-"] for r in rows])
    o.p("summary: %d message(s) · held/suppressed absent samples: %d" % (total_msgs, suppressed))
    return EXIT_OK


# ======================================================================================
# alerts
# ======================================================================================

def cmd_alert(args, ctx, o):
    if args.sub == "list":
        state = None
        for f in ("firing", "pending", "nodata", "silenced", "inhibited", "closed"):
            if getattr(args, f, False):
                state = f
        res = service.alerts(ctx, state=state, severity=getattr(args, "severity", None), rule=getattr(args, "rule", None),
                             group=getattr(args, "group", None), limit=args.limit)
        if o.json:
            o.dump(res)
            return EXIT_OK
        rows = []
        for a in res["items"]:
            st = a["state"] if not a["held_by"] else "inhibited"
            rows.append([sev_color(o, a["severity"], (a["severity"] or "-")[:4]), a["rule"], a["group"], labels_str(a["labels"], 34), fmt_val(a["value"]) + ("" if a["value"] is None else ""),
                         st, short_ts(a["since"]), short_ts(a["notified_at"]) if a["notified_at"] else "-", ",".join(a["receivers"]) or "-"])
        o.table(["SEV", "RULE", "GROUP", "SERIES", "VALUE", "STATE", "SINCE", "NOTIFIED", "RECEIVERS"], rows)
        o.p("%d alert(s)" % res["total"] + (" (showing %d)" % len(res["items"]) if res["total"] > len(res["items"]) else ""))
        return EXIT_OK
    if args.sub == "show":
        a = service.alert(ctx, args.id)
        if o.json:
            o.dump(a)
            return EXIT_OK
        o.p("alert %s" % a["id"])
        o.p("  rule     : %s (%s)" % (a["rule"], a["title"]))
        o.p("  group    : %s   labels: %s" % (a["group"], kv_labels(a["labels"])))
        o.p("  state    : %s%s   severity %s   band %s   value %s" % (a["state"], " (held by %s)" % a["held_by"] if a["held_by"] else "", a["severity"] or "-", a["band"] or "-", fmt_val(a["value"])))
        o.p("  since    : %s   notified %s   receivers %s%s" % (fmt_ts(a["since"]), fmt_ts(a["notified_at"]), ", ".join(a["receivers"]) or "-", "   QUIET" if a["quiet"] else ""))
        o.p("  timeline :")
        for e in a["timeline"]:
            o.p("    " + event_line(o, e))
        return EXIT_OK
    if args.sub == "ack":
        by = args.by or os.environ.get("USER") or os.environ.get("USERNAME") or "cli"
        res = service.alert_ack(ctx, args.id, args.reason, by, until=("+" + args.for_) if args.for_ else None)
        o.dump(res) if o.json else o.p("alert %s acknowledged%s" % (res["id"], (" until %s" % fmt_ts(res["until"])) if res["until"] else " until it recovers"))
        return EXIT_OK
    if args.sub == "unack":
        res = service.alert_unack(ctx, args.id)
        o.dump(res) if o.json else o.p("acknowledgement of %s removed" % res["id"])
        return EXIT_OK
    if args.sub == "reset":
        res = service.alert_reset(ctx, args.id, dry=not args.yes)
        if o.json:
            o.dump(res)
            return EXIT_OK
        again = ("; if the metric is still bad it alerts again after %s" % res["will_realert_after"]) if res.get("will_realert_after") else \
            "; its rule is %s, so it will not come back" % ("missing" if not res["rule_exists"] else "disabled")
        if not args.yes:
            o.p("DRY RUN - alert %s (state %s) would be forgotten without any message%s. Re-run with --yes." % (res["id"], res["state"], again))
        else:
            o.p("alert %s queued for reset: the engine forgets it on its next loop%s" % (res["id"], again)
                + ("" if res.get("engine_alive") else "  (engine not running: it runs when the engine starts)"))
        return EXIT_OK
    raise UsageError("alert: choose list, show, ack, unack or reset")


# ======================================================================================
# endpoints
# ======================================================================================

def _since_arg(v):
    if v in (None, ""):
        return None
    return v


def cmd_endpoint(args, ctx, o):
    sub = args.sub
    if sub in cli_write.ENDPOINT_SUBS:
        return cli_write.endpoint(args, ctx, o)
    if sub == "list":
        r = service.endpoints(ctx)
        if o.json:
            o.dump(r)
            return EXIT_OK
        rows, n_ep, cnt = [], 0, {"active": 0, "cooldown": 0, "maint": 0}
        for g in r["groups"]:
            for e in g["endpoints"]:
                n_ep += 1
                cnt[e["role"]] = cnt.get(e["role"], 0) + 1
                note = e["note"] or ""
                if e["role"] == "maint":
                    note = "until %s %s" % (fmt_ts(e["maintenance_until"]), note)
                elif e["role"] == "cooldown":
                    note = (e["last_err"] or "down") + " " + note
                col = {"active": "green", "cooldown": "red", "maint": "yellow"}.get(e["role"], "dim")
                rows.append([g["name"], e["addr"], o.c(col, e["role"]), fmt_val(e["priority"]), ago(e["last_ok"]) if e["last_ok"] else "-",
                             ("%d ms" % e["latency_ms"]) if e["latency_ms"] else "-", e["fails"] if e["fails"] is not None else "-", note.strip()])
        o.table(["GROUP", "ENDPOINT", "ROLE", "PRIO", "LAST OK", "LATENCY", "FAILS", "NOTE"], rows)
        o.p("%d groups · %d endpoints · %d active · %d cooldown · %d maintenance" % (len(r["groups"]), n_ep, cnt["active"], cnt["cooldown"], cnt["maint"]))
        if not r["engine_alive"]:
            o.p(o.c("yellow", "engine is not running: roles/latency are from the last stored state"))
        return EXIT_OK
    if sub == "show":
        r = service.endpoints(ctx)
        g = next((x for x in r["groups"] if x["name"] == args.group), None)
        if g is None:
            raise ServiceError("not_found", "group '%s' not found" % args.group)
        hist = service.endpoint_history(ctx, since="7d", group=args.group, limit=10)
        if o.json:
            o.dump({"group": g, "history": hist})
            return EXIT_OK
        o.p("group %s  leader: %s%s" % (g["name"], g["leader"] or "none", (" (since %s, %s)" % (fmt_ts(g["leader_since"]), fmt_duration(time.time() - g["leader_since"]))) if g["leader_since"] else ""))
        o.table(["ENDPOINT", "ROLE", "STATE", "CANARY", "LATENCY ewma", "OK STREAK", "FAILS", "LAST ERROR"],
                [[e["addr"], e["role"], e["state"], ("%s/%s" % (e["canary_ok"], e["canary_total"])) if e["canary_total"] else "-",
                  ("%d ms" % e["ewma_ms"]) if e["ewma_ms"] else "-", e["ok_streak"] if e["ok_streak"] is not None else "-", e["fails"] if e["fails"] is not None else "-", e["last_err"] or "-"] for e in g["endpoints"]])
        if g["canary"]:
            o.p("canaries: " + " · ".join(g["canary"]))
        if hist:
            o.p("recent switches:")
            for h in hist:
                o.p("  %s  %s -> %s  %s" % (fmt_ts(h["ts"]), h["from_ep"] or "-", h["to_ep"] or "-", h["reason"]))
        return EXIT_OK
    if sub == "check":
        r = service.endpoint_probe(ctx, args.group)
        bad = 0
        if o.json:
            o.dump(r)
            bad = sum(1 for g in r["groups"] for e in g["endpoints"] if not e["ok"])
            return EXIT_ERR if bad else EXIT_OK
        rows = []
        for g in r["groups"]:
            for e in g["endpoints"]:
                if not e["ok"]:
                    bad += 1
                rows.append([g["name"], e["addr"], o.c("green", "ok") if e["ok"] else o.c("red", "FAIL"), ("%d ms" % e["latency_ms"]) if e["latency_ms"] else "-",
                             ("%s/%s" % (e["canary_ok"], e["canary_total"])) if e["canary_total"] else "-", "leader" if g["leader"] == e["addr"] else "", e["err"] or ""])
        o.table(["GROUP", "ENDPOINT", "RESULT", "LATENCY", "CANARY", "ELECTED", "ERROR"], rows)
        o.p("%d endpoint(s) checked, %d failing (live probe; engine state unchanged)" % (len(rows), bad))
        return EXIT_ERR if bad else EXIT_OK
    if sub == "history":
        h = service.endpoint_history(ctx, since=_since_arg(args.since), group=args.group, limit=args.limit)
        if o.json:
            o.dump(h)
            return EXIT_OK
        o.table(["TIME", "GROUP", "FROM", "TO", "REASON", "ALERTED"], [[fmt_ts(x["ts"])[:16], x["grp"], x["from_ep"] or "-", x["to_ep"] or "-",
                                                                         (x["reason"] or "") + ((" (%s)" % x["detail"]) if x["detail"] else ""), "yes" if x["notified"] else "no"] for x in h])
        o.p("%d event(s) - stored in the database, never pruned automatically" % len(h))
        return EXIT_OK
    if sub == "stats":
        secs = _dur_arg(args.since, "--since")
        if secs < 86400 or secs % 86400:
            raise UsageError("--since: endpoint stats is kept per UTC day, so use whole days (7d, 30d, 48h); got %s" % args.since)
        days = int(secs // 86400)
        r = service.endpoint_stats(ctx, days=days)
        if o.json:
            o.dump(r)
            return EXIT_OK
        o.table(["GROUP", "ENDPOINT", "LEADER %", "AVAIL %", "SWITCHES", "NO-DATA", "LAT p50/p95", "VERDICT"],
                [[x["group"], x["endpoint"], x["leader_pct"], "-" if x["avail_pct"] is None else x["avail_pct"], x["switches"], x["nodata"],
                  ("%d/%d ms" % (x["lat_p50"], x["lat_p95"])) if x["lat_p50"] is not None else "-", x["verdict"]] for x in r])
        return EXIT_OK
    if sub in ("maintenance", "clear"):
        res = service.endpoint_maintenance(ctx, args.group, args.endpoint, None if sub == "clear" else args.until)
        if o.json:
            o.dump(res)
        elif sub == "clear":
            o.p("maintenance of %s/%s cleared (engine reloads within one loop)" % (args.group, args.endpoint))
        else:
            o.p("%s/%s in maintenance until %s (engine reloads within one loop)" % (args.group, args.endpoint, fmt_ts(res["until"])))
        return EXIT_OK
    raise UsageError("endpoint: choose list, show, check, history, stats, maintenance or clear")


# ======================================================================================
# targets / notify / silence
# ======================================================================================

def cmd_target(args, ctx, o):
    sub = args.sub
    refresh = not getattr(args, "cached", False)
    if sub == "show":
        r = service.target_show(ctx, args.host, group=args.group, refresh=refresh)
        if o.json:
            o.dump(r)
            return EXIT_OK
        o.p("host %s" % args.host)
        o.p("  targets:")
        for i in r["items"]:
            o.p("    %-10s %-22s %s  %s" % (i["job"], i["instance"], (o.c("green", "UP") if i["health"] == "up" else o.c("red", "DOWN")), i["last_error"]))
        if r["parent_rules"]:
            o.p("  parent rules: %s" % ", ".join(r["parent_rules"]))
        elif r.get("watched") is None:
            o.p(o.c("yellow", "  parent rules: unknown: rule(s) without a job matcher may apply: %s" % ", ".join(r["unscoped_rules"])))
        else:
            o.p("  parent rules: none")
        for a in r["parent_alerts"]:
            o.p("    %s %s %s since %s" % (a["rule"], a["state"], a["group"], short_ts(a["since"])))
        if r["held_children"]:
            o.p("  child alerts held: " + ", ".join("%s(%s)" % (c["rule"], labels_str(c["labels"], 20)) for c in r["held_children"]))
        return EXIT_OK
    t = service.targets(ctx, group=args.group, down_only=getattr(args, "down", False), host=getattr(args, "host", None), refresh=refresh,
                        job=getattr(args, "job", None))
    unwatched = [c for c in t["coverage"] if c["watched"] is False]
    unknown = [c for c in t["coverage"] if c["watched"] is None]
    unk_txt = "unknown: rule(s) without a job matcher may apply: %s" % ", ".join(t.get("unscoped_rules") or [])
    if o.json:
        o.dump(t)
    elif sub == "summary":
        o.table(["GROUP", "JOB", "UP / TOTAL", "DOWN", "WATCHED BY"], [[s["group"], s["job"], "%d / %d" % (s["up"], s["total"]), s["down"],
                                                                   (", ".join(s["watched_by"]) + ("  (%d firing)" % s["parent_firing"] if s["parent_firing"] else "")) if s["watched_by"] else (o.c("yellow", "- " + unk_txt) if s.get("watched") is None else o.c("yellow", "- no parent rule"))] for s in t["summary"]])
        o.p("total %d / %d up · %d down · source: %s" % (t["up"], t["total"], t["total"] - t["up"], t["source"]))
    elif sub == "list":
        o.table(["GROUP", "JOB", "INSTANCE", "HOSTNAME", "HEALTH", "LAST ERROR"], [[i["group"], i["job"], i["instance"], i["hostname"] or "-",
                                                                                    o.c("green", "up") if i["health"] == "up" else o.c("red", i["health"]), i["last_error"][:60]] for i in t["items"]])
        o.p("%d target(s)" % len(t["items"]))
    else:
        o.table(["JOB", "GROUPS", "TARGETS", "PARENT RULE", "NOTE"], [[c["job"], c["groups"], c["targets"], ", ".join(c["parent_rules"]) or "-",
                                                                       "ok" if c["watched"] else (o.c("yellow", unk_txt) if c["watched"] is None else o.c("yellow", "targets can die silently: add a rule on up{job=\"%s\"}" % c["job"]))] for c in t["coverage"]])
        if unknown and not o.json:
            o.p("note: %d job(s) have unknown coverage (not counted as unwatched; exit code ignores them)" % len(unknown))
    if t["source"] == "none" and not o.json:
        o.p(o.c("yellow", "no data: the engine has not cached targets yet; omit --cached for a live query"))
    return EXIT_WARN if (sub == "coverage" and unwatched) else EXIT_OK


def cmd_notify(args, ctx, o):
    if args.sub in cli_write.NOTIFY_SUBS:
        return cli_write.notify(args, ctx, o)
    if args.sub == "list":
        n = service.notify_get(ctx)
        if o.json:
            o.dump(n)
            return EXIT_OK
        o.p("bots:")
        for k, v in n["channels"].items():
            o.p("  %-14s %-9s token %s  proxy %s" % (k, v.get("type"), v.get("bot_token") or "(none)", v.get("proxy", "default")))
        o.p("receivers:")
        for k, v in n["receivers"].items():
            o.p("  %-14s channel %-10s chat %s%s" % (k, v.get("channel"), v.get("chat_id"), (" topic %s" % v["topic_id"]) if v.get("topic_id") else ""))
        o.p("groups:")
        for k, v in n["groups"].items():
            o.p("  %-14s %s" % (k, ", ".join(v)))
        o.p("contacts: " + (", ".join("%s=%s" % kv for kv in n["contacts"].items()) or "-"))
        return EXIT_OK
    if args.sub == "show":
        n = service.notify_get(ctx)
        name = args.name
        if name in n["receivers"]:
            info = service.receiver_info(ctx, name)
            res = {"kind": "receiver", "name": name, "info": info, "used_by": n["used_by"].get(name, [])}
        elif name in n["groups"]:
            res = {"kind": "group", "name": name, "members": n["groups"][name], "receivers": n["groups_expanded"][name], "used_by": n["used_by"].get(name, [])}
        else:
            raise ServiceError("not_found", "'%s' is not a receiver or group" % name)
        res = json.loads(json.dumps(res, default=str))
        if o.json:
            o.dump(res)
        else:
            o.p(yaml.safe_dump(res, sort_keys=False, allow_unicode=True).rstrip())
        return EXIT_OK
    if args.sub == "test":
        res = service.notify_test(ctx, args.name, args.message)
        if o.json:
            o.dump([{"receiver": a, "ok": b, "detail": c} for a, b, c in res])
        else:
            o.p("sending test message to %s" % args.name)
            for a, b, c in res:
                o.p("  %s %s: %s" % (o.c("green", "ok  ") if b else o.c("red", "FAIL"), a, c))
        return EXIT_OK if all(b for _a, b, _c in res) else EXIT_ERR
    raise UsageError("notify: choose list, show or test")


def cmd_silence(args, ctx, o):
    if args.sub in cli_write.SILENCE_SUBS:
        return cli_write.silence(args, ctx, o)
    if args.sub == "list":
        s = service.silences(ctx, active_only=not args.all)
        if o.json:
            o.dump(s)
            return EXIT_OK
        o.table(["ID", "RULE", "MATCH", "UNTIL", "LEFT", "HITS", "BY", "REASON"], [[x["id"], x["rule"], ",".join("%s=%s" % kv for kv in (x["match"] or {}).items()) or "-",
                                                                                 fmt_ts(x["until"])[:16], fmt_duration(x["remaining_s"]) if x["active"] else "expired", x["hits"], x["created_by"], x["reason"]] for x in s])
        o.p("%d silence(s)" % len(s))
        return EXIT_OK
    if args.sub == "add":
        match = {}
        for m in args.match:
            if "=" not in m:
                raise UsageError("--match %r: use LABEL=REGEX" % m)
            k, v = m.split("=", 1)
            match[k.strip()] = v
        if bool(args.for_) == bool(args.until):
            raise UsageError("give exactly one of --for and --until")
        until = ("+" + args.for_) if args.for_ else args.until
        by = args.by or os.environ.get("USER") or os.environ.get("USERNAME") or "cli"
        prev = service.silence_preview(ctx, args.rule, match)
        res = service.silence_save(ctx, rule=args.rule, match=match, until=until, reason=args.reason, by=by)
        if o.json:
            o.dump(dict(res, matches_now=prev["matches"]))
        else:
            o.p("silence %s created until %s; matches %d current series" % (res["id"], fmt_ts(res["until"]), prev["matches"]))
        return EXIT_OK
    if args.sub == "rm":
        res = service.silence_delete(ctx, args.id)
        o.dump(res) if o.json else o.p("silence %s deleted" % args.id)
        return EXIT_OK
    raise UsageError("silence: choose list, add or rm")


# ======================================================================================
# state / engine / project / user / db / logs
# ======================================================================================

def cmd_state(args, ctx, o):
    if args.sub == "orphans":
        older = _dur_arg(args.older, "--older")
        r = service.state_orphans(ctx, older_s=older)
        if o.json:
            o.dump(r)
            return EXIT_OK
        _orphan_table(o, r)
        return EXIT_OK
    if args.sub == "prune":
        older = _dur_arg(args.older, "--older")
        res = service.state_prune(ctx, older, dry=not args.yes, wait=args.wait)
        if o.json:
            o.dump(res)
            return EXIT_OK
        if not args.yes:
            o.p("DRY RUN - nothing changed. %d nodata entries older than %s:" % (res["count"], fmt_duration(older)))
            _orphan_table(o, res["entries"])
            o.p("closing is silent. Re-run with --yes to apply (add --wait to wait for the engine).")
            return EXIT_OK
        o.p("%d entries selected" % res["count"])
        return _control_report(o, res, "state prune")
    if args.sub == "reset":
        if not args.yes:
            if args.rule and ctx.project().rule(args.rule) is None:      # the dry run fails exactly like the real run
                raise ServiceError("not_found", "rule '%s' not found" % args.rule)
            n_entries = service.alerts(ctx, state="all", rule=args.rule, limit=1)["total"]       # the real total, not a page
            if o.json:
                o.dump({"dry": True, "entries": n_entries})
            else:
                o.p("DRY RUN - nothing changed. state reset would forget %d entries%s; existing alerts are then recorded silently again "
                    "(baseline), so no re-alert storm. Re-run with --yes to apply." % (n_entries, (" of rule %s" % args.rule) if args.rule else ""))
            return EXIT_OK
        return _control_report(o, service.state_reset(ctx, rule=args.rule, wait=args.wait), "state reset")
    raise UsageError("state: choose orphans, prune or reset")


def _orphan_table(o, rows):
    o.table(["RULE", "GROUP", "SERIES", "STATE", "AGE", "WHY"], [[x["rule"], x["group"], labels_str(x["labels"], 40), x["state"], fmt_duration(x["age_s"]), x["reason"]] for x in rows])


def cmd_engine(args, ctx, o):
    if args.sub == "run":
        from . import runtime
        runtime.run_engine(ctx.dir, ctx.base)
        return EXIT_OK
    res = service.engine_control(ctx, args.sub, wait=args.wait)
    return _control_report(o, res, "engine " + args.sub)


def cmd_project(args, ctx, o):
    sub = args.sub
    if sub == "list":
        r = service.projects(ctx)
        if o.json:
            o.dump(r)
            return EXIT_OK
        o.table(["PROJECT", "ENABLED", "DEFAULT"], [[p["name"], "yes" if p["enabled"] else "no", "*" if p["default"] else ""] for p in r["projects"]])
        return EXIT_OK
    fn = {"enable": service.project_enable, "disable": service.project_disable, "default": service.project_set_default}.get(sub)
    if fn:
        res = fn(ctx, args.name)
    elif sub == "create":
        res = service.project_create(ctx, args.name, args.copy_from)
    elif sub == "delete":
        if not args.yes:
            plist = service.projects(ctx)["projects"]               # the same checks as the real run, before promising anything
            found = [p for p in plist if p["name"] == args.name]
            if not found:
                raise ServiceError("not_found", "project '%s' not found" % args.name)
            if found[0]["enabled"]:
                raise ServiceError("invalid", "disable the project first")
            if len(plist) <= 1:
                raise ServiceError("invalid", "cannot delete the last project (create another one first)")
            if o.json:
                o.dump({"dry": True, "project": args.name, "action": "delete", "target": "config/.trash/"})
            else:
                o.p("DRY RUN - project %s would be moved to config/.trash/ (it must be disabled first). Re-run with --yes." % args.name)
            return EXIT_OK
        res = service.project_delete(ctx, args.name)
    else:
        raise UsageError("project: choose list, enable, disable, default, create or delete")
    if sub == "create" and not o.json:
        for n in res.get("notes") or []:
            o.p("note: %s" % n)
    o.dump(res) if o.json else o.p("project %s: %s" % (args.name, {"create": "created (disabled; edit its main.yml and notify.yml, then enable)", "delete": "moved to config/.trash"}.get(sub, sub)))
    return EXIT_OK


def cmd_user(args, ctx, o):
    sub = args.sub
    if sub == "list":
        u = service.users(ctx)
        if o.json:
            o.dump(u)
            return EXIT_OK
        o.table(["USER", "ROLE", "MUST CHANGE", "LOCKED", "LAST LOGIN"], [[x["name"], x["role"], "yes" if x["must_change"] else "no", "yes" if x["locked"] else "no", fmt_ts(x["last_login"]) if x["last_login"] else "never"] for x in u])
        return EXIT_OK
    if sub == "add":
        pw = _read_password(args, args.name)
        u = service.user_add(ctx, args.name, pw, args.role, must_change=args.must_change)
        o.dump(u) if o.json else o.p("user %s created (%s). Must change password at first login: %s" % (u["name"], u["role"], "yes" if u["must_change"] else "no"))
        return EXIT_OK
    if sub == "passwd":
        pw = _read_password(args, args.name)
        service.user_passwd(ctx, args.name, pw, must_change=args.must_change)
        o.dump({"ok": True}) if o.json else o.p("password of %s changed (existing web sessions are revoked)" % args.name)
        return EXIT_OK
    if sub in ("del", "delete"):
        if not args.yes:
            us = service.users(ctx)
            me = next((x for x in us if x["name"] == args.name), None)
            if me is None:
                raise service.ServiceError("not_found", "user '%s' not found" % args.name)
            if me["role"] == "admin" and sum(1 for x in us if x["role"] == "admin") <= 1:
                raise service.ServiceError("conflict", "'%s' is the last administrator and cannot be deleted" % args.name)
            o.p("DRY RUN - user %s would be deleted. Re-run with --yes." % args.name)
            return EXIT_OK
        service.user_delete(ctx, args.name)
        o.dump({"deleted": args.name}) if o.json else o.p("user %s deleted" % args.name)
        return EXIT_OK
    if sub in ("lock", "unlock"):
        (service.user_lock if sub == "lock" else service.user_unlock)(ctx, args.name)
        o.dump({"ok": True}) if o.json else o.p("user %s %sed" % (args.name, sub))
        return EXIT_OK
    raise UsageError("user: choose list, add, passwd, del, lock or unlock")


def cmd_db(args, ctx, o):
    if args.sub == "info":
        i = service.db_info(ctx)
        if o.json:
            o.dump(i)
        else:
            o.p("%s  %s  %.1f MB (wal %.1f MB)  schema %s  integrity %s" % (i["path"], i["journal_mode"], i["size_mb"], i["wal_size"] / 1048576.0, i["schema_version"], i["integrity"]))
            o.p("  " + " · ".join("%s %d" % kv for kv in i["tables"].items()))
        return EXIT_OK if i["integrity"] == "ok" else EXIT_ERR
    if args.sub == "backup":
        r = service.db_backup(ctx, args.dest)
        o.dump(r) if o.json else o.p("backup written: %s (%.1f MB)" % (r["path"], r["size"] / 1048576.0))
        return EXIT_OK
    if args.sub == "vacuum":
        if not args.yes:
            o.p("DRY RUN - VACUUM rewrites the whole database and blocks the engine's writes for a moment. Re-run with --yes.")
            return EXIT_OK
        r = service.db_vacuum(ctx)
        o.dump(r) if o.json else o.p("vacuum done: %.1f MB -> %.1f MB" % (r["before"] / 1048576.0, r["after"] / 1048576.0))
        return EXIT_OK
    if args.sub == "prune-history":
        if not args.before and not args.older:
            raise UsageError("db prune-history: give --before DATE or --older AGE")
        r = service.db_prune_history(ctx, before=args.before, older=args.older, dry=not args.yes)
        if o.json:
            o.dump(r)
        elif r["dry"]:
            o.p("DRY RUN - %d endpoint history row(s) older than %s would be deleted. Re-run with --yes." % (r["matched"], fmt_ts(r["cutoff"])))
        else:
            o.p("deleted %d endpoint history row(s) older than %s" % (r["deleted"], fmt_ts(r["cutoff"])))
        return EXIT_OK
    raise UsageError("db: choose backup, info, vacuum or prune-history")


def _log_line(l):
    return "%s %-7s %s %s" % (l["time"], l["level"], l["logger"], l["msg"])


def cmd_logs(args, ctx, o):
    items = service.logs(ctx, source=args.source, level=args.level, q=args.grep, limit=args.lines, all_projects=True)      # the CLI runs on the host as the operator
    if o.json and not args.follow:
        o.dump(items)
        return EXIT_OK
    for l in items:
        o.p(_log_line(l))
    if not args.follow:
        return EXIT_OK
    path = service.log_file(ctx, args.source)
    end = time.time() + args.timeout if args.timeout else None
    pos = os.path.getsize(path) if os.path.exists(path) else 0
    partial = b""                                   # trailing bytes without a newline: carried to the next read (no torn lines)
    pending: List[str] = []                         # complete lines of the last record: held until the next record header (or idle)

    def emit(lines):
        for l in service._parse_log(lines):
            if args.level and service.LOG_LEVELS.get(l["level"], 20) < service.LOG_LEVELS.get(args.level.upper(), 0):
                continue
            if args.grep and args.grep.lower() not in l["msg"].lower():
                continue
            o.p(_log_line(l))
        sys.stdout.flush()
    try:
        while end is None or time.time() < end:
            time.sleep(0.3 if end else 1.0)
            if not os.path.exists(path):
                continue
            size = os.path.getsize(path)
            if size < pos:
                pos, partial = 0, b""
            if size <= pos:
                if pending:                         # idle: the record is complete
                    emit(pending)
                    pending = []
                continue
            with open(path, "rb") as f:
                f.seek(pos)
                chunk = partial + f.read()
            pos = size
            *whole, partial = chunk.split(b"\n")
            lines = [x.decode("utf-8", "replace").rstrip("\r") for x in whole]
            if not lines:
                continue
            first = max([i for i, l in enumerate(lines) if service._LOG_RE.match(l)], default=None)
            if first is None:
                pending.extend(lines)               # only continuation lines: they extend the pending record
                continue
            emit(pending + lines[:first])           # everything before the newest header is a finished record
            pending = lines[first:]
    except KeyboardInterrupt:
        pass
    # the last record (and a final line without newline) is only flushed on idle: emit it after timeout / Ctrl+C too
    try:
        tail = list(pending)
        if partial:
            tail.append(partial.decode("utf-8", "replace").rstrip("\r"))
        if tail:
            emit(tail)
    except KeyboardInterrupt:
        pass
    return EXIT_OK


def cmd_version(args, ctx, o):
    o.dump({"version": __version__}) if o.json else o.p("alm %s" % __version__)
    return EXIT_OK


def cmd_supervisor(args, ctx, o):
    from . import runtime, supervisor
    import logging
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    d = paths.log_dir(ctx.base)
    try:
        os.makedirs(d, exist_ok=True)
        import logging.handlers
        fh = logging.handlers.RotatingFileHandler(os.path.join(d, "supervisor.log"), maxBytes=10 * 1048576, backupCount=7, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        logging.getLogger().addHandler(fh)
    except OSError:
        pass
    supervisor.Supervisor(base=ctx.base, config_dir=args.config_dir).run_forever()
    return EXIT_OK


def cmd_web(args, ctx, o):
    try:
        from .web import app as webapp
    except ImportError:
        raise ServiceError("unavailable", "the web console is not installed in this build (alm.web is missing)")
    return webapp.main(["--host", args.host, "--port", str(args.port)] + (["--config-dir", args.config_dir] if args.config_dir else [])
                           + (["--project", args.project] if getattr(args, "project", None) else [])) or 0


COMMANDS: Dict[str, Callable] = {
    "status": cmd_status, "health": cmd_health, "watch": cmd_watch, "top": cmd_top, "config": cmd_config, "rule": cmd_rule, "sim": cmd_sim,
    "alert": cmd_alert, "endpoint": cmd_endpoint, "ds": cmd_endpoint, "target": cmd_target, "notify": cmd_notify, "silence": cmd_silence,
    "state": cmd_state, "engine": cmd_engine, "project": cmd_project, "user": cmd_user, "db": cmd_db, "logs": cmd_logs, "version": cmd_version,
    "supervisor": cmd_supervisor, "web": cmd_web,
}


def _hoist_set_flags(argv):
    """Python < 3.12 argparse ends a `nargs="*"` positional at the first option, so `rule set ID --str title=7` lost `title=7`
    (the Ubuntu 22.04 python is 3.10). Move --str / --unset KEY right behind `set` so they never split the positionals."""
    for i in range(1, len(argv)):
        if argv[i] == "set" and argv[i - 1] in ("rule", "config"):
            head, rest, hoisted, j = argv[:i + 1], argv[i + 1:], [], 0
            keep = []
            while j < len(rest):
                if rest[j] == "--str":
                    hoisted.append("--str")
                elif rest[j] == "--unset" and j + 1 < len(rest):
                    hoisted += ["--unset", rest[j + 1]]
                    j += 1
                else:
                    keep.append(rest[j])
                j += 1
            return head + hoisted + keep
    return argv


def main(argv: Optional[Sequence[str]] = None, ctx_factory: Optional[Callable[[Any], Context]] = None) -> int:
    argv = _hoist_set_flags(_rewrite_aliases(list(sys.argv[1:] if argv is None else argv)))
    ap = build_parser()
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0) if isinstance(e.code, int) or e.code is None else EXIT_USAGE
    if not args.cmd:
        ap.print_help(sys.stderr)
        return EXIT_USAGE
    o = Out(args)
    fn = COMMANDS[args.cmd]
    if args.cmd == "version":
        ctx = None
    else:
        ctx = ctx_factory(args) if ctx_factory else Context(project=args.project, config_dir=args.config_dir)
    try:
        return int(fn(args, ctx, o) or 0)
    except UsageError as e:
        sys.stderr.write("alm: %s\n" % e)
        return EXIT_USAGE
    except ServiceError as e:
        if o.json:
            sys.stdout.write(json.dumps({"error": e.to_dict()}, default=str) + "\n")
        else:
            sys.stderr.write("alm: %s\n" % e.message)
            if args.verbose and e.details:
                for d in (e.details if isinstance(e.details, list) else [e.details]):
                    sys.stderr.write("  - %s\n" % (d,))
        return EXIT_USAGE if e.code == "invalid" else EXIT_ERR
    except BrokenPipeError:
        return EXIT_OK
    except KeyboardInterrupt:
        return 130
    except Exception as e:                      # unexpected crash: one line (traceback only with --verbose), exit 2
        sys.stderr.write("alm: unexpected error: %s: %s\n" % (type(e).__name__, e))
        if getattr(args, "verbose", False):
            import traceback
            traceback.print_exc()
        return EXIT_ERR
    finally:
        if ctx is not None:
            ctx.close()


def entry() -> None:
    sys.exit(main())
