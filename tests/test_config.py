"""Tests for alm.config and alm.projects."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from alm import config as C          # noqa: E402
from alm import projects as P        # noqa: E402

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")

NOTIFY = """
channels: {tg: {type: telegram, bot_token: "1:abcdefghijklmnop"}}
receivers: {ops: {channel: tg, chat_id: -100123}}
groups: {team: [ops]}
contacts: {alice: "@alice"}
"""
MAIN = """
default:
  rule_defaults: {notify: team, for: 1m, every: 30s}
datasources:
  prometheus:
    G1: ["10.0.0.1:9090"]
"""


def write(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)


def rd(root, rel):
    with open(os.path.join(root, rel)) as f:
        return f.read()


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-cfg-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def mk(self, rules, main=MAIN, notify=NOTIFY, extra=None, name="p"):
        d = os.path.join(self.tmp, "config", name)
        write(d, "main.yml", main)
        write(d, "notify.yml", notify)
        write(d, "rules/r.yml", "rules:\n" + rules)
        for k, v in (extra or {}).items():
            write(d, k, v)
        return d

    def lint(self, rules, **kw):
        d = self.mk(rules, **kw)
        return C.lint(C.load_project(d))

    def copy_ok(self):
        base = os.path.join(self.tmp, "config")
        os.makedirs(base, exist_ok=True)
        shutil.copytree(os.path.join(FIX, "proj_ok"), os.path.join(base, "proj_ok"))
        shutil.copytree(os.path.join(FIX, "shared"), os.path.join(base, "shared"))
        return os.path.join(base, "proj_ok")


def rule(extra="", rid="r1", body=None):
    body = body or "    query: up\n    when: '>='\n    levels: {10: warning, 20: critical}\n    unit: '%'\n"
    return "  - id: %s\n%s%s" % (rid, body, extra)


class TestLoad(Tmp):
    def test_good_project(self):
        p = C.load_project(os.path.join(FIX, "proj_ok"))
        self.assertEqual(p.name, "proj_ok")
        self.assertEqual({r.id for r in p.rules},
                         {"inline-up", "pool-used", "http-status", "child-rule", "shared-latency"})
        errs, warns = C.lint(p)
        self.assertEqual(errs, [])
        self.assertTrue(any("slack" in w for w in warns))
        self.assertEqual(p.settings["msg"]["per_chat_rate"], 20)           # default merged
        self.assertEqual(p.settings["database"]["path"], "db/%s.sqlite" % p.ident)             # non-standard dir: basename + path hash (R37e)
        self.assertEqual(len(p.files), 2)
        self.assertEqual(p.datasources["CEPH-HCM01"][1].priority, 10)
        self.assertGreater(p.datasources["CEPH-HCM01"][1].maintenance_until, 4e9)
        self.assertEqual(p.canary["CEPH-HCM01"], ["count(ceph_health_status)"])
        self.assertTrue(p.sig)

    def test_rule_fields_and_defaults(self):
        p = C.load_project(os.path.join(FIX, "proj_ok"))
        r = p.rule("pool-used")
        self.assertEqual((r.for_s, r.every_s, r.repeat_s), (300, 30, 0))
        self.assertEqual(r.levels, [(75.0, "warning"), (90.0, "critical")])
        self.assertEqual(r.route_name("critical"), "escalate")
        self.assertEqual(r.route_name("warning"), "team")
        self.assertEqual(r.hysteresis, 2.0)
        self.assertEqual(r.contacts, ["@alice"])                            # from rule_defaults
        self.assertEqual(r.hide_labels, [])                                 # the built-in default is empty (nothing hidden, nothing dropped)
        self.assertEqual(r.on_absent, "nodata")
        self.assertEqual(r.nodata_expire_s, 86400)
        s = p.rule("shared-latency")
        self.assertEqual((s.on_absent, s.nodata_expire_s, s.repeat_s), ("resolve", 7200, 3600))
        self.assertEqual(r.kind, "levels")
        self.assertEqual([b[0] for b in r.bands], ["75", "90"])

    def test_bad_project_reports_all_problems(self):
        with self.assertRaises(C.ConfigError) as cm:
            C.load_project(os.path.join(FIX, "proj_bad"))
        txt = "\n".join(cm.exception.problems)
        for frag in ("default.interval", "notify_band_change", "invalid endpoint", "missing `query`",
                     "unknown severity", "channel 'missing'", "chat_id 'abc'", "looks like a chat id", "cycle"):
            self.assertIn(frag, txt)
        self.assertGreaterEqual(len(cm.exception.problems), 9)
        self.assertIn("main.yml:8", txt)

    def test_missing_dir_and_main(self):
        with self.assertRaises(C.ConfigError):
            C.load_project(os.path.join(self.tmp, "nope"))
        os.makedirs(os.path.join(self.tmp, "empty"))
        with self.assertRaises(C.ConfigError):
            C.load_project(os.path.join(self.tmp, "empty"))

    def test_yaml_syntax_error_and_duplicate_key(self):
        d = self.mk(rule(), extra={"rules/bad.yml": "rules: [\n"})
        with self.assertRaises(C.ConfigError) as cm:
            C.load_project(d)
        self.assertIn("YAML syntax error", str(cm.exception))
        d = self.mk(rule("    unit: ms\n"))
        with self.assertRaises(C.ConfigError) as cm:
            C.load_project(d)
        self.assertIn("duplicate key 'unit'", str(cm.exception))

    def test_glob_rules_dir_when_no_config_files(self):
        d = self.mk(rule(), extra={"rules/second.yml": "rules:\n" + rule(rid="r2")})
        p = C.load_project(d)
        self.assertEqual(sorted(r.id for r in p.rules), ["r1", "r2"])

    def test_missing_config_file_listed(self):
        d = self.mk(rule(), main=MAIN.replace("default:\n", "default:\n  config_files: [rules/r.yml, rules/zz.yml]\n"))
        with self.assertRaises(C.ConfigError) as cm:
            C.load_project(d)
        self.assertIn("rules/zz.yml: file not found", str(cm.exception))

    def test_unknown_when_ne(self):
        d = self.mk(rule(body="    query: up\n    when: '!='\n    levels: {1: warning}\n    unit: x\n"))
        with self.assertRaises(C.ConfigError) as cm:
            C.load_project(d)
        self.assertIn("no longer exists", str(cm.exception))

    def test_bad_values(self):
        for body, frag in (
            ("    query: up\n    levels: {1: warning}\n    unit: x\n    for: 5parsecs\n", "`for`"),
            ("    query: up\n    levels: {abc: warning}\n    unit: x\n", "not a number"),
            ("    query: up\n    levels: {1: warning}\n    unit: x\n    hysteresis: -1\n", "hysteresis"),
            ("    query: up\n    levels: {1: warning}\n    unit: x\n    every: 0\n", "`every`"),
            ("    query: up\n    levels: {1: warning}\n    unit: x\n    on_absent: maybe\n", "on_absent"),
            ("    query: up\n    levels: {1: warning}\n    unit: x\n    band_change: x\n", "band_change"),
            ("    query: up\n    levels: {1: warning}\n    states: {0: a}\n    unit: x\n", "cannot be used together"),
            ("    query: up\n    levels: {1: warning}\n    unit: x\n    notify: {bogus: a}\n", "unknown key"),
            ("    query: up\n    levels: {1: warning}\n    unit: x\n    overrides: [{levels: {1: info}}]\n", "needs `match"),
        ):
            d = self.mk(rule(body=body))
            with self.assertRaises(C.ConfigError, msg=frag) as cm:
                C.load_project(d)
            self.assertIn(frag, str(cm.exception))


class TestDurationsStatesOverrides(Tmp):
    def test_durations(self):
        d = self.mk(rule("    for: 1h30m\n".replace("1h30m", "90m") + "    repeat: 1d\n    every: 45\n"))
        r = C.load_project(d).rules[0]
        self.assertEqual((r.for_s, r.repeat_s, r.every_s), (5400, 86400, 45))

    def test_on_absent_forms(self):
        for val, mode, exp in (("resolve", "resolve", 86400), ("{mode: nodata, expire: 6h}", "nodata", 21600),
                               ("{mode: resolve}", "resolve", 86400)):
            d = self.mk(rule("    on_absent: %s\n" % val))
            r = C.load_project(d).rules[0]
            self.assertEqual((r.on_absent, r.nodata_expire_s), (mode, exp))

    def test_states_exact_and_ranges(self):
        d = self.mk(rule(body="    query: x\n    states: {0: down, 1: up, 4xx: client, 5xx: server, 200-299: fine}\n"
                              "    bad: {0: critical, 5xx: error, 404: warning}\n"))
        r = C.load_project(d).rules[0]
        by = {s.key: s for s in r.states}
        self.assertEqual(by["0"].sev, "critical")
        self.assertIsNone(by["1"].sev)
        self.assertEqual(by["404"].sev, "warning")
        self.assertEqual(by["404"].name, "client")        # named after the covering range
        self.assertEqual(by["5xx"].sev, "error")
        self.assertTrue(by["5xx"].matches(503))
        self.assertFalse(by["5xx"].matches(404))
        self.assertIsNone(by["4xx"].sev)
        self.assertEqual((by["200-299"].lo, by["200-299"].hi), (200, 299))
        self.assertEqual([b[0] for b in r.bands][0], "404")

    def test_states_http(self):
        d = self.mk(rule(body="    query: x\n    states: http\n    bad: [5xx, 404]\n"))
        r = C.load_project(d).rules[0]
        self.assertTrue(r.states_http)
        by = {s.key: s for s in r.states}
        self.assertEqual(by["200"].name, "OK")
        self.assertIsNone(by["200"].sev)
        self.assertEqual(by["404"].name, "Not Found")
        self.assertEqual(by["404"].sev, "warning")
        self.assertEqual(by["502"].name, "Bad Gateway")
        self.assertEqual(by["502"].sev, "warning")
        self.assertIn("5xx", by)                       # catches unnamed 5xx codes
        # legacy mapping form
        d = self.mk(rule(body="    query: x\n    states: {http: true, 0: refused}\n    bad: [0, 500]\n"))
        r = C.load_project(d).rules[0]
        self.assertTrue(r.states_http)
        self.assertEqual({s.key: s for s in r.states}["0"].name, "refused")

    def test_overrides(self):
        p = C.load_project(os.path.join(FIX, "proj_ok"))
        r = p.rule("pool-used")
        self.assertEqual(len(r.overrides), 1)
        self.assertEqual(r.overrides[0].match, {"cluster": "HCM.*"})
        self.assertEqual(r.overrides[0].levels, [(95.0, "critical")])
        d = self.mk(rule("    overrides:\n      - match: {a: b}\n"))       # inherits levels
        r = C.load_project(d).rules[0]
        self.assertEqual(r.overrides[0].levels, r.levels)

    def test_roundtrip_to_from_dict(self):
        p = C.load_project(os.path.join(FIX, "proj_ok"))
        for r in p.rules:
            r2 = C.Rule.from_dict(r.to_dict())
            self.assertEqual(r, r2, r.id)

    def test_notify_normalisation(self):
        d = self.mk(rule("    notify: {critical: ops}\n"))
        r = C.load_project(d).rules[0]
        self.assertEqual(r.notify, {"critical": "ops", "default": "team"})     # default filled from rule_defaults
        self.assertEqual(r.route_name("info"), "team")
        d = self.mk(rule("    notify: ops\n"))
        self.assertEqual(C.load_project(d).rules[0].notify, {"default": "ops"})


class TestNotify(unittest.TestCase):
    def test_resolve(self):
        nc = C.NotifyConfig.from_dict({
            "channels": {"tg": {"type": "telegram", "bot_token": "t"}},
            "receivers": {"a": {"channel": "tg", "chat_id": 1}, "b": {"channel": "tg", "chat_id": "-2", "topic_id": "5"}},
            "groups": {"g": ["a", "h"], "h": ["b", "a"]}})
        self.assertEqual(nc.errors, [])
        self.assertEqual(nc.resolve("g"), ["a", "b"])
        self.assertEqual(nc.resolve("b"), ["b"])
        self.assertEqual(nc.resolve("zzz"), [])
        self.assertEqual(nc.resolve(""), [])
        self.assertEqual(nc.receiver_info("b")["topic_id"], 5)
        self.assertEqual(nc.receiver_info("b")["chat_id"], "-2")

    def errs(self, d):
        return "\n".join(C.NotifyConfig.from_dict(d).errors)

    def test_validation(self):
        ch = {"tg": {"type": "telegram", "bot_token": "t"}}
        self.assertIn("topic_id -5 looks like a chat id", self.errs(
            {"channels": ch, "receivers": {"a": {"channel": "tg", "chat_id": 1, "topic_id": -5}}}))
        self.assertIn("not a number", self.errs(
            {"channels": ch, "receivers": {"a": {"channel": "tg", "chat_id": 1, "topic_id": "x"}}}))
        self.assertEqual(self.errs({"channels": ch, "receivers": {"a": {"channel": "tg", "chat_id": 1, "topic_id": ""}}}), "")
        self.assertIn("chat_id", self.errs({"channels": ch, "receivers": {"a": {"channel": "tg", "chat_id": "x1"}}}))
        self.assertIn("does not exist", self.errs({"channels": ch, "receivers": {"a": {"channel": "no", "chat_id": 1}}}))
        self.assertIn("twice", self.errs({"channels": ch, "receivers": {"a": {"channel": "tg", "chat_id": 1}},
                                          "groups": {"g": ["a", "a"]}}))
        self.assertIn("neither", self.errs({"groups": {"g": ["x"]}}))
        self.assertIn("cycle", self.errs({"channels": ch, "receivers": {"a": {"channel": "tg", "chat_id": 1}},
                                          "groups": {"g": ["h"], "h": ["g", "a"]}}))
        self.assertIn("clashes", self.errs({"channels": ch, "receivers": {"a": {"channel": "tg", "chat_id": 1}},
                                            "groups": {"a": ["a"]}}))
        self.assertIn("unknown type", self.errs({"channels": {"x": {"type": "carrier-pigeon"}}}))
        self.assertIn("proxy", self.errs({"channels": {"x": {"type": "telegram", "bot_token": "t", "proxy": "foo"}}}))
        self.assertIn("non-empty", self.errs({"groups": {"g": []}}))

    def test_not_implemented_is_warning(self):
        nc = C.NotifyConfig.from_dict({"channels": {"s": {"type": "slack"}}})
        self.assertEqual(nc.errors, [])
        self.assertTrue(any("not implemented" in w for w in nc.warnings))


class TestLint(Tmp):
    def has(self, items, frag):
        self.assertTrue(any(frag in i for i in items), "%r not in %r" % (frag, items))

    def test_duplicate_ids_and_id_format(self):
        errs, _ = self.lint(rule() + rule())
        self.has(errs, "duplicate rule id")
        errs, _ = self.lint(rule(rid="Bad_ID"))
        self.has(errs, "invalid id")

    def test_notify_names(self):
        errs, _ = self.lint(rule("    notify: ghost\n"))
        self.has(errs, "'ghost' is not a receiver")
        errs, _ = self.lint(rule("    notify: {critical: ghost2}\n"))
        self.has(errs, "ghost2")
        errs, _ = self.lint(rule(), main=MAIN + "")                    # defaults notify team: fine
        self.assertEqual(errs, [])
        errs, _ = self.lint(rule(), main=MAIN.replace("notify: team", "notify: ''"))
        self.has(errs, "no notify target")
        errs, _ = self.lint(rule("    enable: false\n"), main=MAIN.replace("notify: team", "notify: ''"))
        self.assertEqual(errs, [])
        errs, _ = self.lint(rule(), main=MAIN.replace("default:\n", "default:\n  datasource_notify: nobody\n"))
        self.has(errs, "datasource_notify")
        errs, _ = self.lint(rule(), main=MAIN.replace("default:\n", "default:\n  healthcheck: {enable: true, notify: nobody}\n"))
        self.has(errs, "healthcheck.notify")

    def test_depends_on(self):
        errs, _ = self.lint(rule("    depends_on: [ghost]\n"))
        self.has(errs, "unknown rule 'ghost'")
        errs, _ = self.lint(rule("    depends_on: [r1]\n"))
        self.has(errs, "depends_on itself")
        errs, _ = self.lint(rule("    depends_on: [r2]\n") + rule("    depends_on: [r1]\n", rid="r2"))
        self.has(errs, "cycle")
        errs, warns = self.lint(rule() + rule("    depends_on: [r1]\n", rid="r2"))
        self.assertEqual(errs, [])
        self.has(warns, "without match_on")
        _, warns = self.lint(rule() + rule("    depends_on: [r1]\n    match_on: [cluster]\n", rid="r2"))
        self.assertFalse(any("match_on" in w for w in warns))

    def test_hysteresis(self):
        _, w = self.lint(rule("    hysteresis: 10\n"))
        self.has(w, "hysteresis")
        _, w = self.lint(rule("    hysteresis: 3\n"))
        self.assertFalse(any("hysteresis" in x for x in w))

    def test_trailing_filter(self):
        _, w = self.lint(rule(body="    query: 'cpu > 90'\n    levels: {1: info}\n    unit: x\n"))
        self.has(w, "threshold filter")
        _, w = self.lint(rule(body="    query: 'cpu > 90 and up'\n    levels: {1: info}\n    unit: x\n"))
        self.assertFalse(any("threshold filter" in x for x in w))

    def test_on_absent_resolve(self):
        _, w = self.lint(rule("    on_absent: resolve\n"))
        self.has(w, "on_absent=resolve")

    def test_regexes(self):
        errs, _ = self.lint(rule("    groups: '('\n"))
        self.has(errs, "invalid regex")
        errs, _ = self.lint(rule("    overrides:\n      - match: {a: '['}\n"))
        self.has(errs, "overrides[0].match.a")

    def test_levels_problems(self):
        errs, _ = self.lint(rule(body="    query: up\n    unit: x\n"))
        self.has(errs, "`levels` is empty")
        errs, _ = self.lint(rule(body="    query: up\n    levels: {10: warning, '10': critical}\n    unit: x\n"))
        self.has(errs, "duplicate threshold")
        errs, _ = self.lint(rule(body="    query: up\n    levels: {10: warning}\n"))
        self.has(errs, "needs `unit`")
        errs, _ = self.lint(rule(body="    query: up\n    levels: {10: warning}\n    unit: ''\n"))
        self.assertEqual(errs, [])

    def test_states_without_bad(self):
        errs, _ = self.lint(rule(body="    query: up\n    states: {0: a, 1: b}\n"))
        self.has(errs, "no bad state")

    def test_for_vs_every(self):
        _, w = self.lint(rule("    for: 10s\n    every: 30s\n"))
        self.has(w, "shorter than `every`")
        _, w = self.lint(rule("    for: 100s\n    every: 30s\n"))
        self.has(w, "not a multiple")
        _, w = self.lint(rule("    for: 2m\n    every: 20s\n"))
        self.has(w, "below the engine interval")

    def test_groups_no_match_and_canary(self):
        _, w = self.lint(rule("    groups: 'ZZZ.*'\n"))
        self.has(w, "matches no datasource group")
        _, w = self.lint(rule(), main=MAIN + "  canary:\n    NOPE: ['up']\n")
        self.has(w, "unknown datasource group")

    def test_unknown_keys(self):
        _, w = self.lint(rule("    notifiy: team\n"))
        self.has(w, "unknown key 'notifiy'")

    def test_placeholders_contacts_dup_endpoints(self):
        _, w = self.lint(rule("    message: 'x {{ valeu }}'\n"))
        self.has(w, "unknown placeholder")
        _, w = self.lint(rule("    message: 'x {{ labels.pool }} {{ value }}'\n"))
        self.assertFalse(any("placeholder" in x for x in w))
        _, w = self.lint(rule("    contacts: [bob, '@carol', alice]\n"))
        self.has(w, "contact 'bob'")
        self.assertFalse(any("'alice'" in x for x in w))
        errs, _ = self.lint(rule(), main=MAIN.replace('["10.0.0.1:9090"]', '["a:1", "a:1"]'))
        self.has(errs, "listed twice")


class TestSignature(Tmp):
    def test_signature_changes(self):
        d = self.mk(rule())
        s1 = C.signature(d)
        self.assertEqual(len(s1), 3)
        with open(os.path.join(d, "rules/r.yml"), "a") as f:
            f.write("# x\n")
        self.assertNotEqual(s1, C.signature(d))
        write(d, "rules/new.yml", "rules: []\n")
        self.assertEqual(len(C.signature(d)), 4)


class TestWriters(Tmp):
    RULE = {"id": "new-rule", "query": "up", "when": ">=", "levels": {5: "warning"}, "unit": "x", "notify": "team"}

    def test_write_rule_create_replace_comments(self):
        d = self.copy_ok()
        before = rd(d, "rules/common.yml")
        f = C.write_rule(d, self.RULE)
        self.assertEqual(f, "rules/common.yml")
        txt = rd(d, "rules/common.yml")
        self.assertIn("# common rules", txt)
        self.assertIn("# pool usage", txt)
        self.assertIn("new-rule", txt)
        self.assertEqual(len(C.load_project(d).rules), 6)
        # replace existing, keep comments, drop removed keys
        r = dict(self.RULE, levels={7: "critical"})
        C.write_rule(d, r)
        txt = rd(d, "rules/common.yml")
        self.assertIn("# pool usage", txt)
        self.assertEqual(txt.count("id: new-rule"), 1)
        self.assertEqual(C.load_project(d).rule("new-rule").levels, [(7.0, "critical")])
        self.assertNotEqual(before, txt)
        # replace of an inline (main.yml) and a shared rule happens in place
        self.assertEqual(C.write_rule(d, {"id": "inline-up", "query": "up", "states": {0: "d", 1: "u"}, "bad": [0],
                                          "notify": "team"}), "main.yml")
        self.assertEqual(C.write_rule(d, {"id": "shared-latency", "query": "l", "levels": {1: "info"}, "unit": "ms",
                                          "notify": "team"}), "../shared/extra.yml")
        self.assertIn("# fixture: a good project", rd(d, "main.yml"))

    def test_write_rule_new_file_updates_config_files(self):
        d = self.copy_ok()
        f = C.write_rule(d, self.RULE, file="rules/more.yml")
        self.assertEqual(f, "rules/more.yml")
        self.assertIn("rules/more.yml", rd(d, "main.yml"))
        self.assertIn("# fixture: a good project", rd(d, "main.yml"))
        self.assertIsNotNone(C.load_project(d).rule("new-rule"))

    def test_write_rule_first_rule_in_empty_file_block_style(self):
        d = self.mk("  []\n".replace("  []", " []"))
        C.write_rule(d, self.RULE)
        txt = rd(d, "rules/r.yml")
        self.assertNotIn("[{", txt)
        self.assertIn("- id: new-rule", txt)

    def test_refusals(self):
        d = self.copy_ok()
        snapshot = {f: rd(d, f) for f in ("main.yml", "notify.yml", "rules/common.yml")}
        bad = [
            dict(self.RULE, notify="ghost"),                       # unknown notify
            dict(self.RULE, levels={}),                             # empty levels
            dict(self.RULE, depends_on=["nope"]),
            dict(self.RULE, id="pool-used"),                        # replace is fine -> make it invalid instead
        ]
        for b in bad[:3]:
            with self.assertRaises(C.ConfigError):
                C.write_rule(d, b)
        with self.assertRaises(C.ConfigError):
            C.write_rule(d, {"id": "x", "query": "q", "when": "!=", "levels": {1: "info"}, "unit": "x"})
        with self.assertRaises(C.ConfigError):
            C.write_rule(d, {"query": "q"})
        with self.assertRaises(C.ConfigError):
            C.write_rule(d, dict(self.RULE, id="BAD ID"))
        for f, t in snapshot.items():
            self.assertEqual(rd(d, f), t, f)
        self.assertFalse([n for n in os.listdir(os.path.join(d, "rules")) if n.startswith(".tmp")])

    def test_preexisting_problem_does_not_block(self):
        d = self.mk(rule(rid="bad_id") )              # lint error already present
        C.write_rule(d, self.RULE)
        self.assertEqual(len(C.load_project(d).rules), 2)

    def test_delete_rule(self):
        d = self.copy_ok()
        with self.assertRaises(C.ConfigError):
            C.delete_rule(d, "pool-used")             # child-rule depends on it
        self.assertEqual(C.delete_rule(d, "child-rule"), "rules/common.yml")
        C.delete_rule(d, "pool-used")
        self.assertIsNone(C.load_project(d).rule("pool-used"))
        with self.assertRaises(C.ConfigError):
            C.delete_rule(d, "pool-used")

    def test_set_enabled(self):
        d = self.copy_ok()
        C.set_rule_enabled(d, "http-status", False)
        self.assertFalse(C.load_project(d).rule("http-status").enable)
        self.assertIn("enable: false", rd(d, "rules/common.yml"))
        C.set_rule_enabled(d, "http-status", True)
        self.assertTrue(C.load_project(d).rule("http-status").enable)
        self.assertNotIn("enable:", rd(d, "rules/common.yml"))
        with self.assertRaises(C.ConfigError):
            C.set_rule_enabled(d, "ghost", True)

    def test_write_notify(self):
        d = self.copy_ok()
        nd = C.load_project(d).notify.to_dict()
        nd["receivers"]["third"] = {"channel": "tg-main", "chat_id": -5, "topic_id": 3}
        nd["groups"]["team"] = ["ops", "third"]
        C.write_notify(d, nd)
        p = C.load_project(d)
        self.assertEqual(p.notify.resolve("team"), ["ops", "third"])
        self.assertIn("# fixture notify", rd(d, "notify.yml"))
        # refuse: negative topic, and removing a receiver that rules need
        bad = C.load_project(d).notify.to_dict()
        bad["receivers"]["third"]["topic_id"] = -100
        with self.assertRaises(C.ConfigError) as cm:
            C.write_notify(d, bad)
        self.assertIn("chat id", str(cm.exception))
        gone = C.load_project(d).notify.to_dict()
        del gone["groups"]["team"]
        gone["groups"]["escalate"] = ["boss"]
        with self.assertRaises(C.ConfigError):
            C.write_notify(d, gone)
        self.assertEqual(C.load_project(d).notify.resolve("team"), ["ops", "third"])

    def test_write_settings(self):
        d = self.copy_ok()
        C.write_settings(d, {"flapping": {"max_reopens": 7}, "msg": {"per_chat_rate": 5}})
        s = C.load_project(d).settings
        self.assertEqual(s["flapping"]["max_reopens"], 7)
        self.assertEqual(s["flapping"]["window_seconds"], 600)
        self.assertEqual(s["msg"]["per_chat_rate"], 5)
        self.assertIn("# fixture: a good project", rd(d, "main.yml"))
        C.write_settings(d, {"flapping": {"max_reopens": None}})
        self.assertEqual(C.load_project(d).settings["flapping"]["max_reopens"], 3)
        before = rd(d, "main.yml")
        with self.assertRaises(C.ConfigError):
            C.write_settings(d, {"interval": -1})
        with self.assertRaises(C.ConfigError):
            C.write_settings(d, {"datasource_notify": "ghost"})
        self.assertEqual(rd(d, "main.yml"), before)

    def test_write_datasources(self):
        d = self.copy_ok()
        C.write_datasources(d, {"prometheus": {"CEPH-HCM01": ["1.1.1.1:9095", {"endpoint": "2.2.2.2:9095", "priority": 5}],
                                               "NEW": ["3.3.3.3:9090"]},
                                "canary": {"NEW": ["up"]}})
        p = C.load_project(d)
        self.assertEqual(sorted(p.datasources), ["CEPH-HCM01", "NEW"])
        self.assertEqual(p.datasources["CEPH-HCM01"][1].priority, 5)
        self.assertIn("# fixture: a good project", rd(d, "main.yml"))
        with self.assertRaises(C.ConfigError):
            C.write_datasources(d, {"prometheus": {"X": ["bad addr"]}})
        with self.assertRaises(C.ConfigError):
            C.write_datasources(d, {"prometheus": {"X": [{"endpoint": "a:1", "priority": "high"}]}})

    def test_backups(self):
        d = self.copy_ok()
        for i in range(3):
            C.write_rule(d, dict(self.RULE, levels={i + 1: "warning"}))
        bk = os.listdir(os.path.join(d, ".backup"))
        self.assertEqual(len([b for b in bk if b.startswith("common.yml")]), 3)

    def test_concurrent_writers(self):
        d = self.copy_ok()
        errors = []

        def work(i):
            try:
                C.write_rule(d, dict(self.RULE, id="thr-%02d" % i))
            except Exception as e:      # noqa
                errors.append(e)

        ts = [threading.Thread(target=work, args=(i,)) for i in range(12)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errors, [])
        ids = {r.id for r in C.load_project(d).rules}
        self.assertEqual(len([i for i in ids if i.startswith("thr-")]), 12)

    def test_dump_rule_yaml(self):
        txt = C.dump_rule_yaml({"query": "up", "id": "a-b", "levels": {1.0: "info"}, "unit": None, "extra": 1})
        self.assertTrue(txt.lstrip().startswith("- id: a-b\n"))
        self.assertLess(txt.index("query"), txt.index("levels"))
        self.assertNotIn("unit", txt)
        self.assertIn("1: info", txt)
        r = C.Rule.from_dict({"id": "zz", "query": "q", "levels": {1: "info"}, "unit": "u"})
        self.assertIn("- id: zz", C.dump_rule_yaml(r))


class TestPaths(Tmp):
    def test_config_files_traversal(self):
        for bad in ("../../etc/passwd.yml", "/etc/hosts.yml", "../other/x.yml", "rules/../../x.yml", "rules/r.txt"):
            d = self.mk(rule(), main=MAIN.replace("default:\n", "default:\n  config_files: ['%s']\n" % bad),
                        name="p" + str(abs(hash(bad)) % 1000))
            with self.assertRaises(C.ConfigError, msg=bad):
                C.load_project(d)

    def test_symlink_escape(self):
        d = self.mk(rule(), main=MAIN.replace("default:\n", "default:\n  config_files: [rules/r.yml, rules/link.yml]\n"))
        outside = os.path.join(self.tmp, "outside.yml")
        write(self.tmp, "outside.yml", "rules: []\n")
        os.symlink(outside, os.path.join(d, "rules", "link.yml"))
        with self.assertRaises(C.ConfigError) as cm:
            C.load_project(d)
        self.assertIn("escapes", str(cm.exception))

    def test_shared_allowed(self):
        self.assertEqual(len(C.load_project(os.path.join(FIX, "proj_ok")).files), 2)

    def test_write_rule_file_traversal(self):
        d = self.copy_ok()
        for bad in ("../../evil.yml", "/tmp/evil.yml", "../proj_x/evil.yml", "rules/a b.yml", "rules/x.txt"):
            with self.assertRaises(C.ConfigError, msg=bad):
                C.write_rule(d, TestWriters.RULE, file=bad)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evil.yml")))


class TestDefaults(unittest.TestCase):
    def test_default_settings_complete_and_fresh(self):
        s = C.default_settings()
        for k in ("interval", "startup", "notify_band_change", "flapping", "digest", "msg", "telegram_proxies",
                  "telegram_api_base", "datasource_policy", "datasource_notify", "healthcheck", "logging",
                  "database", "config_files", "rule_defaults"):
            self.assertIn(k, s)
        s["flapping"]["max_reopens"] = 99
        self.assertEqual(C.default_settings()["flapping"]["max_reopens"], 3)
        errs = []
        C._validate_settings(C.default_settings(), errs)
        self.assertEqual(errs, [])


class TestProjects(Tmp):
    def setUp(self):
        Tmp.setUp(self)
        self.cdir = os.path.join(self.tmp, "config")
        os.makedirs(self.cdir)
        self.reg = os.path.join(self.cdir, "projects.yml")

    def test_lifecycle(self):
        P.create("alpha", path=self.reg)
        d = P.create("beta", copy_from="alpha", path=self.reg)
        self.assertEqual(sorted(d["projects"]), ["alpha", "beta"])
        self.assertTrue(C.load_project(os.path.join(self.cdir, "alpha")))          # skeleton loads
        P.set_enabled("alpha", True, path=self.reg)
        self.assertEqual(P.enabled(path=self.reg), ["alpha"])
        P.set_default("beta", path=self.reg)
        self.assertEqual(P.load(self.reg)["default"], "beta")
        with self.assertRaises(ValueError):
            P.delete("alpha", path=self.reg)
        P.set_enabled("alpha", False, path=self.reg)
        P.delete("alpha", path=self.reg)
        self.assertFalse(os.path.exists(os.path.join(self.cdir, "alpha")))
        self.assertEqual(len(os.listdir(os.path.join(self.cdir, ".trash"))), 1)
        with self.assertRaises(KeyError):
            P.set_enabled("alpha", True, path=self.reg)
        with self.assertRaises(FileExistsError):
            P.create("beta", path=self.reg)

    def test_discover_and_init(self):
        write(self.cdir, "x/main.yml", "default: {}\n")
        write(self.cdir, "shared/main.yml", "default: {}\n")
        write(self.cdir, ".hidden/main.yml", "default: {}\n")
        d = P.load(self.reg)
        self.assertEqual(list(d["projects"]), ["x"])
        self.assertEqual(d["default"], "x")
        self.assertTrue(os.path.exists(self.reg))
        write(self.cdir, "y/main.yml", "default: {}\n")
        self.assertIn("y", P.load(self.reg)["projects"])                       # hand-added dir shows up

    def test_name_validation(self):
        for bad in ("../evil", "a/b", "", ".trash", "-x", "a" * 60, "shared", "..", "a\0b"):
            with self.assertRaises(ValueError, msg=bad):
                P.create(bad, path=self.reg)
        P.create("ok", path=self.reg)
        for bad in ("../ok", "/etc", "ok/../ok"):
            with self.assertRaises(ValueError, msg=bad):
                P.create("n2", copy_from=bad, path=self.reg)
            with self.assertRaises(ValueError, msg=bad):
                P.project_dir(bad, self.reg)
        with self.assertRaises(KeyError):
            P.create("n3", copy_from="missing", path=self.reg)
        with self.assertRaises(KeyError):
            P.project_dir("missing", self.reg)

    def test_project_dir_symlink_escape(self):
        outside = os.path.join(self.tmp, "outside")
        write(outside, "main.yml", "default: {}\n")
        os.symlink(outside, os.path.join(self.cdir, "evil"))
        with self.assertRaises(ValueError):
            P.project_dir("evil", self.reg)

    def test_copy_skips_backup_and_lock(self):
        P.create("a1", path=self.reg)
        write(self.cdir, "a1/.backup/main.yml.1", "x")
        write(self.cdir, "a1/.lock", "")
        P.create("a2", copy_from="a1", path=self.reg)
        self.assertFalse(os.path.exists(os.path.join(self.cdir, "a2", ".backup")))
        self.assertFalse(os.path.exists(os.path.join(self.cdir, "a2", ".lock")))

    def test_web_options(self):
        P.create("a1", path=self.reg)
        self.assertEqual(P.web_options(self.reg), {"title": "Alertmanager", "language": "en", "theme": "auto"})
        P.set_web(title="My AM", language="vi", theme="dark", path=self.reg)
        self.assertEqual(P.web_options(self.reg), {"title": "My AM", "language": "vi", "theme": "dark"})
        with self.assertRaises(ValueError):
            P.set_web(language="xx", path=self.reg)
        with self.assertRaises(ValueError):
            P.set_web(theme="neon", path=self.reg)

    def test_concurrent_registry_updates(self):
        for n in ("a1", "a2", "a3", "a4"):
            P.create(n, path=self.reg)
        ts = [threading.Thread(target=P.set_enabled, args=(n, True, self.reg)) for n in ("a1", "a2", "a3", "a4")]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(sorted(P.enabled(self.reg)), ["a1", "a2", "a3", "a4"])


if __name__ == "__main__":
    unittest.main()
