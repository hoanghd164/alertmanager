"""CLI write commands (rule / notify / endpoint / config / silence): thin wrappers over alm.service.

The web console calls the same service functions, so a change made here is validated, backed up and hot reloaded exactly
like one made in the console. Destructive commands (rm) are a dry run unless --yes is given.
"""
from __future__ import annotations

import copy
import getpass
import json
import os
import shlex
import subprocess
import sys
import tempfile
from typing import Any, Dict, List

import yaml

from . import service

RULE_SUBS = ("add", "edit", "set", "rm", "enable", "disable", "copy", "import", "export", "send-test")
NOTIFY_SUBS = ("add", "set", "rm", "check")
ENDPOINT_SUBS = ("group", "add", "set", "rm")
CONFIG_SUBS = ("get", "set", "unset", "console")
SILENCE_SUBS = ("set", "expire", "preview")
KINDS = ("bot", "receiver", "group", "contact")


def _c():
    from . import cli          # lazy: cli imports this module
    return cli


# ======================================================================================
# parsers
# ======================================================================================

def add_parsers(P, r, n, e, sl, c):
    """Attach the write commands to the existing sub-parsers (P is cli.build_parser's helper)."""
    # ---- rule
    x = P(r, "add", "create a rule from a YAML file (one rule, or a list / `rules:` key)")
    x.add_argument("-f", "--file", required=True, help="YAML file, or - for stdin")
    x = P(r, "edit", "edit a rule in $EDITOR (YAML), validated before it is saved")
    x.add_argument("id")
    x = P(r, "set", "change fields of a rule: KEY=VALUE (VALUE is YAML; dotted keys for nested ones)")
    x.add_argument("id")
    x.add_argument("pairs", nargs="*", metavar="KEY=VALUE", help="e.g. for=2m every=30s notify.default=team 'levels={75: warning, 95: critical}'")
    x.add_argument("--unset", action="append", default=[], metavar="KEY", help="remove a key (repeatable)")
    x = P(r, "send-test", "render a sample alert of the rule and send it to a receiver/group now (sent even when send_msg is false)")
    x.add_argument("id")
    x.add_argument("--to", metavar="NAME", help="receiver or group (default: the rule's own route)")
    x.add_argument("--band", metavar="KEY", help="level threshold or state key to use (default: the most severe)")
    x.add_argument("--kind", choices=("alert", "resolved"), default="alert", help="message type; resolved shows a sample Duration (default: alert)")
    x.add_argument("--preview", action="store_true", help="only print the message, send nothing")
    x = P(r, "rm", "delete a rule (dry run unless --yes)")
    x.add_argument("id")
    x.add_argument("--yes", action="store_true")
    P(r, "enable", "enable a rule").add_argument("id")
    P(r, "disable", "disable a rule").add_argument("id")
    x = P(r, "copy", "duplicate a rule under a new id (the copy is disabled unless --enable)")
    x.add_argument("id")
    x.add_argument("new_id")
    x.add_argument("--enable", action="store_true")
    x = P(r, "import", "import rules from a YAML file (existing ids are skipped unless --overwrite)")
    x.add_argument("file", help="YAML file, or - for stdin")
    x.add_argument("--overwrite", action="store_true")
    x = P(r, "export", "print rules as YAML (all, or the given ids)")
    x.add_argument("ids", nargs="*")
    x.add_argument("-o", "--output", help="write to a file instead of stdout")
    x.add_argument("--force", action="store_true", help="overwrite the output file")

    # ---- notify
    def notify_opts(x, setting):
        x.add_argument("kind", choices=KINDS)
        x.add_argument("name")
        x.add_argument("--token-stdin", action="store_true", help="bot: read the bot token from one line of stdin (never a command-line argument)")
        x.add_argument("--proxy", help="bot: default | none | http(s)://... | socks5://...")
        x.add_argument("--bot", help="receiver: the bot (channel) that sends to it")
        x.add_argument("--chat-id", help="receiver: chat id, e.g. -1001234567890")
        x.add_argument("--topic-id", help="receiver: forum topic id (use '' to remove)")
        x.add_argument("--members", nargs="+", metavar="NAME", help="group: receivers / groups it contains")
        x.add_argument("--value", help="contact: handle, e.g. @alice")
        if setting:
            x.add_argument("--rename", metavar="NEW", help="new name")
    notify_opts(P(n, "add", "add a bot, receiver, group or contact"), False)
    notify_opts(P(n, "set", "change a bot, receiver, group or contact (only the given options change)"), True)
    x = P(n, "rm", "delete a bot, receiver, group or contact (dry run unless --yes; refused while in use)")
    x.add_argument("kind", choices=KINDS)
    x.add_argument("name")
    x.add_argument("--yes", action="store_true")
    P(n, "check", "call getMe for a bot (does the token work?)").add_argument("name")

    # ---- endpoint / datasource groups
    g = P(e, "group", "datasource groups").add_subparsers(dest="gsub", parser_class=_c()._Parser, metavar="SUB")
    x = P(g, "add", "create a group of Prometheus replicas")
    x.add_argument("name")
    x.add_argument("endpoints", nargs="+", metavar="HOST:PORT")
    x.add_argument("--canary", action="append", default=[], metavar="QUERY", help="canary PromQL (repeatable)")
    x = P(g, "set", "rename a group or change its canary queries")
    x.add_argument("name")
    x.add_argument("--rename", metavar="NEW")
    x.add_argument("--canary", action="append", default=None, metavar="QUERY", help="replace the canary queries (repeatable)")
    x.add_argument("--no-canary", action="store_true")
    x = P(g, "rm", "delete a group (its alerts close silently; dry run unless --yes)")
    x.add_argument("name")
    x.add_argument("--yes", action="store_true")
    x = P(e, "add", "add an endpoint to a group")
    x.add_argument("group")
    x.add_argument("addr", metavar="HOST:PORT")
    x.add_argument("--priority", type=float)
    x.add_argument("--note")
    x = P(e, "set", "change an endpoint")
    x.add_argument("group")
    x.add_argument("addr", metavar="HOST:PORT")
    x.add_argument("--priority", type=float)
    x.add_argument("--note")
    x.add_argument("--rename", metavar="NEW_HOST:PORT")
    x = P(e, "rm", "remove an endpoint from a group (dry run unless --yes)")
    x.add_argument("group")
    x.add_argument("addr", metavar="HOST:PORT")
    x.add_argument("--yes", action="store_true")

    # ---- silence
    x = P(sl, "set", "change a silence (only the given options change)")
    x.add_argument("id")
    x.add_argument("--rule")
    x.add_argument("--match", action="append", default=None, metavar="LABEL=REGEX", help="replaces the label matchers (repeatable)")
    x.add_argument("--for", dest="for_", help="duration from now, e.g. 2h")
    x.add_argument("--until", help="ISO time or epoch")
    x.add_argument("--reason")
    x.add_argument("--by")
    P(sl, "expire", "end a silence now (kept in the list as expired)").add_argument("id")
    x = P(sl, "preview", "how many current series a rule/label filter matches")
    x.add_argument("--rule", default=".*")
    x.add_argument("--match", action="append", default=[], metavar="LABEL=REGEX")

    # ---- config (settings of the default: block of main.yml)
    x = P(c, "get", "print one setting (dotted key under default:), or all of them")
    x.add_argument("key", nargs="?")
    x = P(c, "set", "change settings: KEY=VALUE (VALUE is YAML), keys are under default:, e.g. msg.send_msg=true")
    x.add_argument("pairs", nargs="+", metavar="KEY=VALUE")
    x = P(c, "unset", "remove settings (back to the built-in default)")
    x.add_argument("keys", nargs="+", metavar="KEY")
    x = P(c, "console", "web console options (title, language, theme)")
    x.add_argument("--title")
    x.add_argument("--language", choices=["en", "vi"])
    x.add_argument("--theme", choices=["auto", "light", "dark"])


# ======================================================================================
# helpers
# ======================================================================================

def _usage(msg):
    return _c().UsageError(msg)


def _parse_pairs(items, what) -> List[Any]:
    out = []
    for it in items:
        if "=" not in it:
            raise _usage("%s: use KEY=VALUE, got %r" % (what, it))
        k, v = it.split("=", 1)
        k = k.strip()
        if not k:
            raise _usage("%s: empty key in %r" % (what, it))
        try:
            val = yaml.safe_load(v)
        except yaml.YAMLError as ex:
            raise _usage("%s %s: the value is not valid YAML (%s)" % (what, k, str(ex).splitlines()[0]))
        out.append((k, val))
    return out


def _set_path(d: Dict[str, Any], key: str, val: Any) -> None:
    parts = key.split(".")
    cur = d
    for p in parts[:-1]:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[p] = nxt
        cur = nxt
    cur[parts[-1]] = val


def _unset_path(d: Dict[str, Any], key: str) -> bool:
    parts = key.split(".")
    cur = d
    for p in parts[:-1]:
        cur = cur.get(p)
        if not isinstance(cur, dict):
            return False
    return cur.pop(parts[-1], _MISSING) is not _MISSING


_MISSING = object()


def _get_path(d: Dict[str, Any], key: str):
    cur: Any = d
    for p in key.split("."):
        if not isinstance(cur, dict) or p not in cur:
            raise service.ServiceError("not_found", "setting '%s' not found" % key)
        cur = cur[p]
    return cur


def _read_text(path: str, what: str) -> str:
    if path == "-":
        return sys.stdin.read()
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError as ex:
        raise _usage("%s: cannot read %s (%s)" % (what, path, ex.strerror or ex))


def _edit_text(text: str, suffix: str = ".yml") -> str:
    ed = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    if not ed:
        raise _usage("set $EDITOR (or $VISUAL) to use `edit`, or change the rule with `rule set` / `rule add -f`")
    fd, path = tempfile.mkstemp(suffix=suffix, prefix="alm-edit-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        rc = subprocess.call(shlex.split(ed) + [path])
        if rc != 0:
            raise _usage("the editor exited with status %d: nothing was saved" % rc)
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _warn_lines(o, warnings):
    for w in warnings or []:
        o.p("  %s %s" % (o.c("yellow", "[WARN]"), w))


def _dump_yaml(obj) -> str:
    return yaml.safe_dump(obj, sort_keys=False, allow_unicode=True, default_flow_style=False).rstrip()


# ======================================================================================
# rule
# ======================================================================================

def rule(args, ctx, o):
    K = _c()
    sub = args.sub
    if sub == "add":
        doc = _load_yaml_text(_read_text(args.file, "rule add"), "rule add")
        items = doc.get("rules") if isinstance(doc, dict) and "rules" in doc else (doc if isinstance(doc, list) else [doc])
        if not items or not all(isinstance(x, dict) for x in items):
            raise _usage("rule add: the file must hold one rule (a mapping), a list of rules, or a `rules:` key")
        results, bad = [], 0
        for it in items:
            try:
                res = service.rule_save(ctx, it, orig_id=None)
                results.append({"id": res["id"], "file": res["file"], "warnings": res["warnings"]})
            except service.ServiceError as ex:
                bad += 1
                results.append({"id": str(it.get("id") or ""), "error": ex.message, "details": ex.details})
        if o.json:
            o.dump(results)
        else:
            for r in results:
                if "error" in r:
                    o.p("rule %s: %s" % (r["id"] or "?", r["error"]))
                    if args.verbose:
                        for d in (r["details"] if isinstance(r["details"], list) else []):
                            o.p("  - %s" % d)
                else:
                    o.p("rule %s created in %s" % (r["id"], r["file"]))
                    _warn_lines(o, r["warnings"])
        return K.EXIT_ERR if bad else K.EXIT_OK
    if sub == "edit":
        cur = service.rule(ctx, args.id)
        before = cur["yaml"]
        after = _edit_text(before)
        if after.strip() == before.strip():
            o.dump({"id": args.id, "changed": False}) if o.json else o.p("rule %s: no changes" % args.id)
            return K.EXIT_OK
        d = _one_rule(_load_yaml_text(after, "rule edit"))
        res = service.rule_save(ctx, d, orig_id=args.id)
        if o.json:
            o.dump(res)
        else:
            o.p("rule %s saved in %s" % (res["id"], res["file"]))
            _warn_lines(o, res["warnings"])
        return K.EXIT_OK
    if sub == "set":
        pairs = _parse_pairs(args.pairs, "rule set")
        if not pairs and not args.unset:
            raise _usage("rule set: give at least one KEY=VALUE or --unset KEY")
        d = copy.deepcopy(service.rule(ctx, args.id)["rule"])
        for k, v in pairs:
            _set_path(d, k, v)
        for k in args.unset:
            if not _unset_path(d, k):
                raise service.ServiceError("not_found", "rule '%s' has no key '%s'" % (args.id, k))
        res = service.rule_save(ctx, d, orig_id=args.id)
        if o.json:
            o.dump(res)
        else:
            o.p("rule %s updated (%s)" % (res["id"], ", ".join([k for k, _v in pairs] + ["-" + k for k in args.unset])))
            _warn_lines(o, res["warnings"])
        return K.EXIT_OK
    if sub in ("enable", "disable"):
        res = service.rule_set_enabled(ctx, args.id, sub == "enable")
        o.dump(res) if o.json else o.p("rule %s %sd" % (args.id, sub))
        return K.EXIT_OK
    if sub == "rm":
        row = next((r for r in service.rules(ctx) if r["id"] == args.id), None)
        if row is None:
            raise service.ServiceError("not_found", "rule '%s' not found" % args.id)
        open_alerts = row["firing"] + row["pending"] + row["nodata"]
        deps = [r["id"] for r in service.rules(ctx) if args.id in (r.get("depends_on") or [])]
        if not args.yes:
            msg = "DRY RUN - rule %s would be deleted (%s); %d open alert(s) would close silently%s. Re-run with --yes." % (
                args.id, row["file"] or "?", open_alerts, ("; rules depending on it: " + ", ".join(deps)) if deps else "")
            o.dump({"dry_run": True, "id": args.id, "open_alerts": open_alerts, "dependents": deps}) if o.json else o.p(msg)
            return K.EXIT_OK
        res = service.rule_delete(ctx, args.id)
        o.dump(res) if o.json else o.p("rule %s deleted; %d open alert(s) closed silently" % (args.id, res["closed_alerts"]))
        return K.EXIT_OK
    if sub == "copy":
        d = copy.deepcopy(service.rule(ctx, args.id)["rule"])
        d["id"] = args.new_id
        d["enable"] = bool(args.enable)
        res = service.rule_save(ctx, d, orig_id=None)
        if o.json:
            o.dump(dict(res, enable=bool(args.enable)))
        else:
            o.p("rule %s copied to %s (%s)" % (args.id, res["id"], "enabled" if args.enable else "disabled: use `alm rule enable %s` when ready" % res["id"]))
            _warn_lines(o, res["warnings"])
        return K.EXIT_OK
    if sub == "import":
        res = service.rule_import(ctx, _read_text(args.file, "rule import"), overwrite=args.overwrite)
        if o.json:
            o.dump(res)
        else:
            o.p("imported %d, skipped %d (already exist: use --overwrite), errors %d" % (len(res["imported"]), len(res["skipped"]), len(res["errors"])))
            for e in res["errors"]:
                o.p("  %s: %s" % (e["id"] or "?", e["error"]))
        return K.EXIT_ERR if res["errors"] else K.EXIT_OK
    if sub == "send-test":
        pv = service.rule_send_test(ctx, args.id, "", band=args.band, preview=True, kind=args.kind)
        target = args.to or pv["default_target"]
        res = pv if args.preview else service.rule_send_test(ctx, args.id, target, band=args.band, kind=args.kind)
        if o.json:
            o.dump(res)
        else:
            o.p(res["text"])
            if args.preview:
                o.p("(preview only, nothing sent)")
            else:
                for x in res["results"]:
                    o.p("%s: %s %s" % (x["receiver"], "sent" if x["ok"] else "FAILED", x["detail"]))
        return K.EXIT_OK if args.preview or res["sent"] else K.EXIT_ERR
    if sub == "export":
        project = ctx.project()
        rules = project.rules
        if args.ids:
            by_id = {r.id: r for r in rules}
            missing = [i for i in args.ids if i not in by_id]
            if missing:
                raise service.ServiceError("not_found", "rule(s) not found: %s" % ", ".join(missing))
            rules = [by_id[i] for i in args.ids]
        text = _dump_yaml({"rules": [r.to_dict() for r in rules]}) + "\n"
        if args.output:
            if os.path.exists(args.output) and not args.force:
                raise _usage("rule export: %s exists (use --force to overwrite)" % args.output)
            with open(args.output, "w", encoding="utf-8") as fh:
                fh.write(text)
            o.p("%d rule(s) written to %s" % (len(rules), args.output))
        else:
            sys.stdout.write(text)
        return K.EXIT_OK
    raise _usage("rule: choose a subcommand")


def _one_rule(doc):
    """The editor text may be a bare mapping, a one-item list (the YAML the web editor shows) or `rules: [one]`."""
    if isinstance(doc, dict) and isinstance(doc.get("rules"), list):
        doc = doc["rules"]
    if isinstance(doc, list) and len(doc) == 1:
        doc = doc[0]
    if not isinstance(doc, dict):
        raise _usage("rule edit: the text must hold exactly one rule")
    return doc


def _load_yaml_text(text, what):
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as ex:
        raise _usage("%s: YAML error: %s" % (what, str(ex).splitlines()[0]))


# ======================================================================================
# notify
# ======================================================================================

_SECTION = {"bot": "channels", "receiver": "receivers", "group": "groups", "contact": "contacts"}


def _read_token():
    line = sys.stdin.readline().rstrip("\r\n")
    if not line:
        raise _usage("--token-stdin: no token on stdin")
    return line


def notify(args, ctx, o):
    K = _c()
    sub = args.sub
    if sub == "check":
        res = service.bot_check(ctx, args.name)
        if o.json:
            o.dump(res)
            return K.EXIT_OK if res.get("ok") else K.EXIT_ERR
        ok = bool(res.get("ok"))
        o.p("bot %s: %s %s" % (args.name, o.c("green", "ok") if ok else o.c("red", "FAIL"), res.get("detail") or res.get("bot_username") or ""))
        return K.EXIT_OK if ok else K.EXIT_ERR
    if sub == "rm":
        users = service.notify_get(ctx)["used_by"].get(args.name, []) if args.kind != "contact" else []
        if not args.yes:
            msg = "DRY RUN - %s %s would be deleted%s. Re-run with --yes." % (args.kind, args.name, ("; in use by " + ", ".join(users) + " (the delete will be refused)") if users else "")
            o.dump({"dry_run": True, "kind": args.kind, "name": args.name, "used_by": users}) if o.json else o.p(msg)
            return K.EXIT_OK
        res = service.notify_delete(ctx, args.kind, args.name)
        o.dump(res) if o.json else o.p("%s %s deleted" % (args.kind, args.name))
        return K.EXIT_OK
    # add / set
    setting = sub == "set"
    section = _SECTION[args.kind]
    cur: Dict[str, Any] = {}
    if setting:
        raw = ctx.project().notify.to_dict()[section]
        if args.name not in raw:
            raise service.ServiceError("not_found", "%s '%s' not found" % (args.kind, args.name))
        v = raw[args.name]
        cur = {"members": list(v)} if args.kind == "group" else ({"value": v} if args.kind == "contact" else dict(v))
    item = dict(cur)
    if args.kind == "bot":
        if args.token_stdin:
            item["bot_token"] = _read_token()
        elif not setting:
            item["bot_token"] = getpass.getpass("bot token for %s: " % args.name)
        item.setdefault("type", "telegram")
        if args.proxy is not None:
            item["proxy"] = args.proxy
    elif args.kind == "receiver":
        if args.bot is not None:
            item["channel"] = args.bot
        if args.chat_id is not None:
            item["chat_id"] = args.chat_id
        if args.topic_id is not None:
            item["topic_id"] = args.topic_id
        if not setting and (not item.get("channel") or item.get("chat_id") in (None, "")):
            raise _usage("notify add receiver: --bot and --chat-id are required")
    elif args.kind == "group":
        if args.members is not None:
            item["members"] = [m for x in args.members for m in x.split(",") if m]
        if not item.get("members"):
            raise _usage("notify add group: --members is required")
    else:
        if args.value is not None:
            item["value"] = args.value
        if not item.get("value"):
            raise _usage("notify add contact: --value is required (e.g. @alice)")
    new_name = getattr(args, "rename", None) or args.name
    item["id"] = new_name
    res = service.notify_save(ctx, args.kind, item, orig_id=args.name if setting else None)
    if o.json:
        o.dump(res)
    else:
        o.p("%s %s %s" % (args.kind, res["id"], "updated" if setting else "created"))
        _warn_lines(o, res["warnings"])
    return K.EXIT_OK


# ======================================================================================
# endpoint / datasource groups
# ======================================================================================

def _specs(ctx, group):
    specs = ctx.project().datasources.get(group)
    if specs is None:
        raise service.ServiceError("not_found", "group '%s' not found" % group)
    return specs


def endpoint(args, ctx, o):
    K = _c()
    sub = args.sub
    if sub == "group":
        return _group(args, ctx, o)
    if sub == "add":
        _specs(ctx, args.group)
        res = service.endpoint_save(ctx, args.group, {"addr": args.addr, "priority": args.priority, "note": args.note})
        o.dump(res) if o.json else o.p("endpoint %s added to group %s" % (res["addr"], args.group))
        return K.EXIT_OK
    if sub == "set":
        sp = next((s for s in _specs(ctx, args.group) if s.addr == args.addr), None)
        if sp is None:
            raise service.ServiceError("not_found", "endpoint %s not found in %s" % (args.addr, args.group))
        d = sp.to_dict()
        d["addr"] = args.rename or args.addr
        if args.priority is not None:
            d["priority"] = args.priority
        if args.note is not None:
            d["note"] = args.note
        res = service.endpoint_save(ctx, args.group, d, orig_addr=args.addr)
        o.dump(res) if o.json else o.p("endpoint %s updated in group %s" % (res["addr"], args.group))
        return K.EXIT_OK
    if sub == "rm":
        sp = next((s for s in _specs(ctx, args.group) if s.addr == args.addr), None)
        if sp is None:
            raise service.ServiceError("not_found", "endpoint %s not found in %s" % (args.addr, args.group))
        if not args.yes:
            msg = "DRY RUN - endpoint %s would be removed from group %s (the group has %d endpoint(s)). Re-run with --yes." % (args.addr, args.group, len(_specs(ctx, args.group)))
            o.dump({"dry_run": True, "group": args.group, "addr": args.addr}) if o.json else o.p(msg)
            return K.EXIT_OK
        res = service.endpoint_delete(ctx, args.group, args.addr)
        o.dump(res) if o.json else o.p("endpoint %s removed from group %s" % (args.addr, args.group))
        return K.EXIT_OK
    raise _usage("endpoint: choose a subcommand")


def _group(args, ctx, o):
    K = _c()
    g = getattr(args, "gsub", None)
    if g == "add":
        res = service.group_save(ctx, args.name, list(args.endpoints), canary=list(args.canary) if args.canary else None)
        o.dump(res) if o.json else o.p("group %s created with %d endpoint(s)" % (res["name"], len(args.endpoints)))
        return K.EXIT_OK
    if g == "set":
        specs = _specs(ctx, args.name)
        canary = None
        if args.no_canary:
            canary = []
        elif args.canary is not None:
            canary = list(args.canary)
        if args.rename is None and canary is None:
            raise _usage("endpoint group set: give --rename, --canary or --no-canary")
        eps = [s.to_dict() for s in specs]
        if canary is None and args.rename:         # group_save drops the canary of a renamed group unless it is passed again
            canary = list((ctx.project().canary or {}).get(args.name) or [])
        res = service.group_save(ctx, args.rename or args.name, eps, canary=canary, orig_name=args.name)
        o.dump(res) if o.json else o.p("group %s updated" % res["name"])
        return K.EXIT_OK
    if g == "rm":
        _specs(ctx, args.name)
        if not args.yes:
            msg = "DRY RUN - group %s would be deleted; its alerts close silently and rules matching only this group stop evaluating. Re-run with --yes." % args.name
            o.dump({"dry_run": True, "name": args.name}) if o.json else o.p(msg)
            return K.EXIT_OK
        res = service.group_delete(ctx, args.name)
        o.dump(res) if o.json else o.p("group %s deleted" % args.name)
        return K.EXIT_OK
    raise _usage("endpoint group: choose add, set or rm")


# ======================================================================================
# config (settings)
# ======================================================================================

def config(args, ctx, o):
    K = _c()
    sub = args.sub
    if sub == "get":
        cur = service.settings_get(ctx)["default"]
        val = _get_path(cur, args.key) if args.key else cur
        if o.json:
            o.dump(val)
        elif isinstance(val, (dict, list)):
            o.p(_dump_yaml(val))
        else:
            o.p(str(val))
        return K.EXIT_OK
    if sub == "set":
        patch: Dict[str, Any] = {}
        for k, v in _parse_pairs(args.pairs, "config set"):
            _set_path(patch, k, v)
        res = service.settings_save(ctx, patch)
        if o.json:
            o.dump(res)
        else:
            o.p("settings updated: %s" % ", ".join(k for k, _v in _parse_pairs(args.pairs, "config set")))
            _warn_lines(o, res["warnings"])
        return K.EXIT_OK
    if sub == "unset":
        patch = {}
        for k in args.keys:
            _set_path(patch, k, None)
        res = service.settings_save(ctx, patch)
        if o.json:
            o.dump(res)
        else:
            o.p("settings removed (built-in default applies): %s" % ", ".join(args.keys))
            _warn_lines(o, res["warnings"])
        return K.EXIT_OK
    if sub == "console":
        from . import projects as projmod
        if args.title is None and args.language is None and args.theme is None:
            cur = service.projects(ctx)["web"]
            o.dump(cur) if o.json else o.p(_dump_yaml(cur))
            return K.EXIT_OK
        try:
            projmod.set_web(title=args.title, language=args.language, theme=args.theme, path=ctx.projects_file)
        except ValueError as ex:
            raise service.ServiceError("invalid", str(ex))
        cur = service.projects(ctx)["web"]
        o.dump(cur) if o.json else o.p("console options: " + ", ".join("%s=%s" % kv for kv in cur.items()))
        return K.EXIT_OK
    raise _usage("config: choose a subcommand")


# ======================================================================================
# silence
# ======================================================================================

def _match_dict(items):
    match = {}
    for m in items:
        if "=" not in m:
            raise _usage("--match %r: use LABEL=REGEX" % m)
        k, v = m.split("=", 1)
        match[k.strip()] = v
    return match


def silence(args, ctx, o):
    K = _c()
    sub = args.sub
    if sub == "expire":
        res = service.silence_expire(ctx, args.id)
        o.dump(res) if o.json else o.p("silence %s expired" % args.id)
        return K.EXIT_OK
    if sub == "preview":
        res = service.silence_preview(ctx, args.rule, _match_dict(args.match))
        if o.json:
            o.dump(res)
        else:
            o.p("matches %d current series" % res["matches"])
            for s in res["sample"]:
                o.p("  %s  %s  %s" % (s["rule"], s["group"], K.labels_str(s["labels"])))
        return K.EXIT_OK
    if sub == "set":
        cur = next((s for s in service.silences(ctx) if s["id"] == args.id), None)
        if cur is None:
            raise service.ServiceError("not_found", "silence '%s' not found" % args.id)
        if args.for_ and args.until:
            raise _usage("give at most one of --for and --until")
        if args.for_:
            until = "+" + args.for_
        elif args.until:
            until = args.until
        else:
            until = cur["until"]
        match = _match_dict(args.match) if args.match is not None else dict(cur["match"] or {})
        res = service.silence_save(ctx, id=args.id, rule=args.rule if args.rule is not None else cur["rule"], match=match, until=until,
                                   reason=args.reason if args.reason is not None else cur["reason"],
                                   by=args.by or cur.get("created_by") or os.environ.get("USER") or "cli")
        o.dump(res) if o.json else o.p("silence %s updated, until %s" % (res["id"], K.fmt_ts(res["until"])))
        return K.EXIT_OK
    raise _usage("silence: choose a subcommand")
