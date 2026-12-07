"""Regression tests for the 2026-12-07 review fixes in alm.config (R3 R4 R5 R24 R26 R27 R28 + backups/atomicity/new APIs)."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from alm import config as C          # noqa: E402

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
NOTIFY = """
channels: {tg: {type: telegram, bot_token: "1:abcdefghijklmnop"}}
receivers: {ops: {channel: tg, chat_id: -100123}, ops2: {channel: tg, chat_id: -100124}}
groups: {team: [ops]}
"""
MAIN = """
default:
  rule_defaults: {notify: team, for: 1m, every: 30s}
datasources:
  prometheus:
    G1: ["10.0.0.1:9090"]
    G2: ["10.0.0.2:9090"]
"""
RULE = {"id": "new-rule", "query": "up", "when": ">=", "levels": {5: "warning"}, "unit": "x", "notify": "team"}


def write(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)


def rd(root, rel):
    with open(os.path.join(root, rel)) as f:
        return f.read()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-fixD-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def mk(self, main=MAIN, notify=NOTIFY, rules=None, name="p"):
        d = os.path.join(self.tmp, "config", name)
        write(d, "main.yml", main)
        write(d, "notify.yml", notify)
        if rules is not None:
            write(d, "rules/r.yml", rules)
        return d

    def lint(self, d):
        p = C.load_project(d)
        return C.lint(p)


class TestListFiles(Base):                               # R3
    LIST = "- id: a-one\n  query: up\n  levels: {1: info}\n  unit: x\n- id: a-two\n  query: up\n  levels: {1: info}\n  unit: x\n"

    def test_bare_list_file(self):
        d = self.mk(rules=self.LIST)
        C.set_rule_enabled(d, "a-one", False)
        txt = rd(d, "rules/r.yml")
        self.assertTrue(txt.lstrip().startswith("- id"))          # shape kept
        self.assertFalse(C.load_project(d).rule("a-one").enable)
        C.write_rule(d, dict(RULE, id="a-two", levels={9: "critical"}))
        self.assertEqual(C.load_project(d).rule("a-two").levels, [(9.0, "critical")])
        C.write_rule(d, RULE)
        self.assertTrue(rd(d, "rules/r.yml").lstrip().startswith("- id"))
        self.assertEqual(len(C.load_project(d).rules), 3)
        C.delete_rule(d, "a-one")
        self.assertIsNone(C.load_project(d).rule("a-one"))
        self.assertTrue(rd(d, "rules/r.yml").lstrip().startswith("- id"))


class TestEmptySections(Base):                           # R4 / R28
    def test_null_sections_raise_config_error(self):
        for sect in ("database", "msg", "flapping", "datasource_policy", "startup", "digest", "logging",
                     "healthcheck", "telegram_proxies", "rule_defaults"):
            d = self.mk(main="default:\n  %s:\n" % sect)
            with self.assertRaises(C.ConfigError) as cm:
                C.load_project(d)
            self.assertIn("default.%s must be a mapping" % sect, str(cm.exception))

    def test_null_scalar_keeps_default(self):
        d = self.mk(main="default:\n  interval:\n  database: {path: }\n  datasource_notify:\n" + MAIN.split("\n", 2)[2])
        p = C.load_project(d)
        self.assertEqual(p.settings["interval"], 30)
        self.assertEqual(p.settings["database"]["path"], "db/p.sqlite")

    def test_nested_proxies_null(self):
        d = self.mk(main="default:\n  datasource_policy:\n    proxies:\n")
        with self.assertRaises(C.ConfigError):
            C.load_project(d)

    def test_non_finite_numbers(self):
        bad = ["default: {interval: .inf}", "default: {interval: .nan}", "default: {flapping: {max_reopens: .inf}}",
               "default: {datasource_policy: {probe_interval: .inf}}",
               "default: {datasource_policy: {latency_for: .nan}}", "default: {msg: {per_chat_rate: .inf}}"]
        for m in bad:
            d = self.mk(main=m + "\n")
            with self.assertRaises(C.ConfigError, msg=m):
                C.load_project(d)

    def test_non_finite_in_rules(self):
        for body in ("hysteresis: .nan", "levels: {.nan: warning}", "every: .inf", "for: .inf", "max_series: .inf",
                     "levels: {1e999: warning}"):
            txt = "- id: bad-rule\n  query: up\n  unit: x\n  levels: {1: info}\n  notify: team\n  %s\n" % body
            d = self.mk(rules=txt)
            with self.assertRaises(C.ConfigError, msg=body):
                C.load_project(d)

    def test_every_zero_is_an_error_in_every_spelling(self):
        msgs = set()
        for v in ('"0"', "off", "0", '"off"', "0s"):
            txt = "- id: bad-rule\n  query: up\n  unit: x\n  levels: {1: info}\n  notify: team\n  every: %s\n" % v
            d = self.mk(rules=txt)
            with self.assertRaises(C.ConfigError, msg=v) as cm:
                C.load_project(d)
            self.assertEqual(len(cm.exception.problems), 1, v)
            msgs.add(C._strip_loc(cm.exception.problems[0]))
        self.assertEqual(len(msgs), 1)

    def test_repeat_off_still_disables(self):
        txt = "- id: ok-rule\n  query: up\n  unit: x\n  levels: {1: info}\n  notify: team\n  repeat: off\n"
        self.assertEqual(C.load_project(self.mk(rules=txt)).rule("ok-rule").repeat_s, 0)

    def test_channel_unhashable(self):
        d = self.mk(notify="channels: {tg: {type: telegram}}\nreceivers: {ops: {channel: [x], chat_id: -1}}\n")
        with self.assertRaises(C.ConfigError):
            C.load_project(d)

    def test_fuzz_only_config_errors(self):
        mains = [
            "", "[]", "42", "default: 5", "default: [a]", "default: {config_files: x}", "default: {config_files: [1, [2]]}",
            "default: {healthcheck: {schedules: 5, notify: [x]}}", "default: {logging: {dir: [x]}}",
            "default: {database: {path: [x]}}", "default: {rule_defaults: [a]}", "default: {rule_defaults: {for: [a]}}",
            "default: {rule_defaults: {notify: [x]}}", "default: {rule_defaults: {on_absent: 5}}",
            "default: {rule_defaults: {drop_labels: 5}}", "default: {datasource_notify: [x]}",
            "datasources: 5", "datasources: {prometheus: [a]}", "datasources: {prometheus: {G: 5}}",
            "datasources: {prometheus: {G: [{endpoint: x, priority: .nan}]}}",
            "datasources: {prometheus: {G: [{endpoint: x, maintenance_until: .inf}]}}",
            "datasources: {prometheus: {G: [{endpoint: x, maintenance_until: 1e300}]}}",
            "datasources: {prometheus: {G: [[x]]}, canary: {G: 5}}", "datasources: {canary: [a]}",
            "rules: 5", "rules: [5]", "rules: [{id: [a]}]", "rules: [{id: a1, query: [x]}]",
            "rules: [null]", "default: {startup: [a]}", "default: {msg: {send_msg: [x]}}",
            "default: {interval: [1]}", "default: {telegram_api_base: 5}",
        ]
        rules = ["", "[]", "5", "- 5", "- [a]", "rules: 5", "rules: {a: b}", "- id: a1\n  query: up\n  levels: [1]",
                 "- id: a1\n  query: up\n  levels: {1: [x]}\n  unit: x", "- id: a1\n  query: up\n  states: [1]\n  bad: [[1]]",
                 "- id: a1\n  query: up\n  states: {1: [x]}", "- id: a1\n  query: up\n  states: {x: y}\n  bad: {1: [x]}",
                 "- id: a1\n  query: up\n  levels: {1: info}\n  unit: x\n  overrides: [5]",
                 "- id: a1\n  query: up\n  levels: {1: info}\n  unit: x\n  overrides: [{match: {a: [b]}, levels: 5}]",
                 "- id: a1\n  query: up\n  levels: {1: info}\n  unit: x\n  notify: [x]",
                 "- id: a1\n  query: up\n  levels: {1: info}\n  unit: x\n  notify: {[a]: b}",
                 "- id: a1\n  query: up\n  levels: {1: info}\n  unit: x\n  on_absent: [x]",
                 "- id: a1\n  query: up\n  levels: {1: info}\n  unit: x\n  groups: [x]",
                 "- id: a1\n  query: up\n  levels: {1: info}\n  unit: x\n  depends_on: {a: b}\n  match_on: 5",
                 "- id: a1\n  query: up\n  levels: {1: info}\n  unit: x\n  hysteresis: [1]",
                 "- id: a1\n  query: up\n  levels: {1: info}\n  unit: x\n  max_series: [1]\n  band_change: [x]",
                 "- id: a1\n  query: up\n  levels: {1: info}\n  unit: x\n  rename_labels: [a]\n  drop_labels: {a: b}"]
        notifies = ["", "[]", "5", "channels: 5", "channels: {a: 5}", "channels: {a: {type: [x]}}",
                    "receivers: {a: {channel: {x: y}, chat_id: [1]}}", "groups: {a: 5}", "groups: {a: [[x]]}",
                    "contacts: {a: [x]}", "channels: {tg: {type: telegram, proxy: [x]}}", "groups: {a: [a]}"]
        cases = [(m, rules[0], notifies[0]) for m in mains] + [(MAIN, r, notifies[0]) for r in rules] + \
                [(MAIN, rules[0], n) for n in notifies]
        for i, (m, r, n) in enumerate(cases):
            d = self.mk(main=m, notify=n or NOTIFY, rules=r, name="f%d" % i)
            try:
                p = C.load_project(d)
                C.lint(p)
            except C.ConfigError:
                pass
            except Exception as e:                       # noqa
                self.fail("case %d raised %s: %s\nmain=%r\nrules=%r\nnotify=%r" % (i, type(e).__name__, e, m, r, n))


class TestTransaction(Base):                             # R5
    def test_broken_load_still_lints_new_rule(self):
        d = self.mk(rules="- id: ok-rule\n  query: up\n  levels: {1: info}\n  unit: x\n  notify: team\n")
        write(d, "rules/broken.yml", "rules: [ {id: x\n")           # file that cannot load
        with self.assertRaises(C.ConfigError):
            C.write_rule(d, dict(RULE, notify="ghost"), file="rules/r.yml")

    def test_broken_project_allows_non_worsening_change(self):
        d = self.mk(rules="- id: ok-rule\n  query: up\n  levels: {1: info}\n  unit: x\n  notify: team\n")
        write(d, "rules/broken.yml", "rules: [ {id: x\n")
        C.write_rule(d, RULE, file="rules/r.yml")
        self.assertIn("new-rule", rd(d, "rules/r.yml"))
        C.set_rule_enabled(d, "new-rule", False)


class TestFileTarget(Base):                              # R24
    def test_file_must_be_loaded(self):
        d = self.mk(rules="[]\n")
        for f in ("../elsewhere.yml", "./main.yml", "./notify.yml", "other/x.yml", "sub/rules/x.yml"):
            with self.assertRaises(C.ConfigError, msg=f):
                C.write_rule(d, RULE, file=f)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "config", "elsewhere.yml")))
        self.assertEqual(C.write_rule(d, RULE, file="rules/more.yml"), "rules/more.yml")

    def test_explicit_config_files(self):
        main = MAIN.replace("default:\n", "default:\n  config_files: [rules/r.yml]\n")
        d = self.mk(main=main, rules="[]\n")
        with self.assertRaises(C.ConfigError):
            C.write_rule(d, RULE, file="other/x.yml")
        self.assertEqual(C.write_rule(d, RULE, file="rules/new.yml"), "rules/new.yml")
        self.assertIn("rules/new.yml", rd(d, "main.yml"))


class TestFarFuture(unittest.TestCase):                  # R26
    def test_maintenance_true_roundtrip_any_tz(self):
        for tz in ("Asia/Ho_Chi_Minh", "Pacific/Kiritimati", "UTC", "America/Los_Angeles"):
            os.environ["TZ"] = tz
            import time
            time.tzset()
            errs = []
            eps = C.parse_endpoints("G", [{"endpoint": "a:1", "maintenance": True}], errs)
            self.assertEqual(eps[0].maintenance_until, C.FAR_FUTURE)
            d = eps[0].to_dict()
            self.assertEqual(d, {"endpoint": "a:1", "maintenance": True})
        os.environ.pop("TZ", None)
        time.tzset()

    def test_out_of_range_never_crashes(self):
        errs = []
        self.assertEqual(C.parse_endpoints("G", [{"endpoint": "a:1", "maintenance_until": 1e300}], errs)[0].maintenance_until,
                         C.FAR_FUTURE)
        d = C.EndpointSpec("a:1", 0, "", 1e300).to_dict()
        self.assertTrue(d.get("maintenance"))
        C.EndpointSpec("a:1", 0, "", -1e300).to_dict()
        C.EndpointSpec("a:1", 0, "", float("nan")).to_dict()


class TestLintGaps(Base):                                # R27
    def rules(self, text, main=MAIN):
        d = self.mk(main=main, rules=text)
        return self.lint(d)

    def test_notify_without_default(self):
        txt = ("- id: sev-rule\n  query: up\n  unit: x\n  levels: {1: warning, 5: critical}\n"
               "  notify: {critical: ops}\n")
        nomain = "datasources:\n  prometheus:\n    G1: [\"10.0.0.1:9090\"]\n"
        errs, _ = self.rules(txt, nomain)
        self.assertTrue(any("warning" in e and "default" in e for e in errs), errs)
        ok = txt.replace("{critical: ops}", "{critical: ops, warning: ops2}")
        errs, _ = self.rules(ok, nomain)
        self.assertFalse([e for e in errs if "default" in e], errs)

    def test_rule_defaults_notify_map_merged(self):
        main = MAIN.replace("{notify: team,", "{notify: {default: team, critical: ops2},")
        d = self.mk(main=main, rules="- id: r-one\n  query: up\n  unit: x\n  levels: {1: warning}\n  notify: {warning: ops}\n")
        r = C.load_project(d).rule("r-one")
        self.assertEqual(r.notify, {"warning": "ops", "default": "team", "critical": "ops2"})

    def test_match_on_label_may_be_hidden(self):
        """`drop_labels` is gone (now an alias of hide_labels, message only): a hidden label still matches parent and child."""
        txt = ("- id: par-rule\n  query: up\n  unit: x\n  levels: {1: info}\n"
               "- id: kid-rule\n  query: up\n  unit: x\n  levels: {1: info}\n  depends_on: [par-rule]\n"
               "  match_on: [instance]\n")
        main = MAIN.replace("every: 30s}", "every: 30s, drop_labels: [instance]}")
        errs, _ = self.rules(txt, main)
        self.assertFalse(any("match_on" in e for e in errs), errs)

    def test_parent_disabled_and_groups_disjoint(self):
        txt = ("- id: par-rule\n  query: up\n  unit: x\n  levels: {1: info}\n  enable: false\n  groups: G1\n"
               "- id: kid-rule\n  query: up\n  unit: x\n  levels: {1: info}\n  depends_on: [par-rule]\n"
               "  match_on: [a]\n  groups: G2\n")
        _, warns = self.rules(txt)
        self.assertTrue(any("disabled" in w for w in warns), warns)
        self.assertTrue(any("no common datasource group" in w for w in warns), warns)

    def test_severity_order(self):
        txt = "- id: ord-rule\n  query: up\n  unit: x\n  when: '<'\n  levels: {20: critical, 10: warning}\n"
        _, warns = self.rules(txt)
        self.assertTrue(any("severity order" in w for w in warns), warns)
        good = txt.replace("{20: critical, 10: warning}", "{20: warning, 10: critical}")
        _, warns = self.rules(good)
        self.assertFalse(any("severity order" in w for w in warns), warns)
        up = txt.replace("when: '<'", "when: '>'")
        _, warns = self.rules(up)
        self.assertFalse(any("severity order" in w for w in warns), warns)


class TestBackups(Base):                                 # (g)
    def test_hash_in_name_and_cap_per_source(self):
        d = self.mk(rules="[]\n")
        shared = os.path.join(self.tmp, "config", "shared")
        write(shared, "r.yml", "[]\n")
        a, b = os.path.join(d, "rules", "r.yml"), os.path.join(shared, "r.yml")
        pa = C._backup_file(d, a, keep=2)
        for _ in range(4):
            C._backup_file(d, b, keep=2)
        C._backup_file(d, a, keep=2)
        names = os.listdir(os.path.join(d, ".backup"))
        self.assertEqual(len(names), 4)                          # 2 per distinct source path
        self.assertNotEqual(os.path.basename(pa).split(".")[-1], "")
        self.assertEqual(len({n.split(".")[-1] for n in names if not n[-3:].isdigit()} | {n.split(".")[-2] for n in names if n[-3:].isdigit()}), 2)


class TestAtomicMultiFile(Base):                         # (h)
    def test_second_replace_fails_restores_first(self):
        main = MAIN.replace("default:\n", "default:\n  config_files: [rules/r.yml]\n")
        d = self.mk(main=main, rules="[]\n")
        snap = {f: rd(d, f) for f in ("main.yml", "rules/r.yml")}
        real = os.replace
        calls = []

        def flaky(src, dst):
            calls.append(dst)
            if len(calls) == 2:
                raise OSError("disk full")
            return real(src, dst)

        with mock.patch.object(C, "_replace", flaky):
            with self.assertRaises(C.ConfigError) as cm:
                C.write_rule(d, RULE, file="rules/new.yml")
        self.assertIn("restored", str(cm.exception))
        self.assertEqual(len(calls), 2)
        self.assertFalse(os.path.exists(os.path.join(d, "rules", "new.yml")))    # newly created file removed
        self.assertEqual(rd(d, "main.yml"), snap["main.yml"])
        self.assertEqual(rd(d, "rules/r.yml"), snap["rules/r.yml"])
        self.assertFalse([n for n in os.listdir(os.path.join(d, "rules")) if n.startswith(".tmp")])
        self.assertFalse([n for n in os.listdir(d) if n.startswith(".tmp")])


class TestUpdateHelpers(Base):                           # I1
    def test_update_notify_rereads_and_returns_result(self):
        d = self.mk(rules="[]\n")
        write(d, "notify.yml", NOTIFY + "# keep me\n")

        def fn(sec):
            sec["receivers"]["third"] = {"channel": "tg", "chat_id": -5}
            return None, sorted(sec["receivers"])

        self.assertEqual(C.update_notify(d, fn), ["ops", "ops2", "third"])
        # a concurrent writer changes the file; the next update sees it (no lost update)
        C.write_notify(d, dict(C.load_project(d).notify.to_dict(), contacts={"zed": "@zed"}))
        seen = {}

        def fn2(sec):
            seen.update(sec["contacts"])
            sec["groups"]["team"] = ["ops", "third"]
            return sec, "done"

        self.assertEqual(C.update_notify(d, fn2), "done")
        self.assertEqual(seen, {"zed": "@zed"})
        p = C.load_project(d)
        self.assertEqual(p.notify.resolve("team"), ["ops", "third"])
        self.assertIn("# keep me", rd(d, "notify.yml"))
        self.assertEqual(oct(os.stat(os.path.join(d, "notify.yml")).st_mode & 0o777), oct(0o644))   # mode kept

    def test_update_notify_refuses_breaking_change_and_fn_errors(self):
        d = self.mk(rules="[]\n")
        before = rd(d, "notify.yml")
        with self.assertRaises(C.ConfigError):
            C.update_notify(d, lambda s: (s["groups"].update({"team": ["ghost"]}), None)[1:] and (None, 1))
        with self.assertRaises(KeyError):
            C.update_notify(d, lambda s: s["nope"])
        self.assertEqual(rd(d, "notify.yml"), before)

    def test_update_datasources(self):
        d = self.mk(rules="[]\n")

        def fn(sec):
            sec["prometheus"]["G3"] = ["10.0.0.3:9090"]
            return None, list(sec["prometheus"])

        self.assertEqual(C.update_datasources(d, fn), ["G1", "G2", "G3"])
        self.assertIn("G3", C.load_project(d).datasources)
        with self.assertRaises(C.ConfigError):
            C.update_datasources(d, lambda s: ({"prometheus": {"G1": [{"endpoint": "a b"}]}}, 1))
        self.assertIn("G3", C.load_project(d).datasources)


class TestBulk(Base):                                    # I2
    def test_write_rules_partial_errors_one_backup(self):
        d = self.mk(rules="- id: old-one\n  query: up\n  levels: {1: info}\n  unit: x\n  notify: team\n")
        items = [dict(RULE, id="imp-one"), dict(RULE, id="imp-two"), dict(RULE, id="old-one"),
                 dict(RULE, id="bad-notify", notify="ghost"), {"query": "x"}, dict(RULE, id="bad_id")]
        res = C.write_rules(d, items)
        self.assertEqual(res["imported"], ["imp-one", "imp-two"])
        self.assertEqual(res["skipped"], ["old-one"])
        self.assertEqual({e["id"] for e in res["errors"]}, {"bad-notify", None, "bad_id"})
        p = C.load_project(d)
        self.assertEqual([r.id for r in p.rules], ["old-one", "imp-one", "imp-two"])
        bk = [n for n in os.listdir(os.path.join(d, ".backup")) if n.startswith("r.yml.")]
        self.assertEqual(len(bk), 1)
        res = C.write_rules(d, [dict(RULE, id="old-one", levels={9: "critical"})], overwrite=True)
        self.assertEqual(res["imported"], ["old-one"])
        self.assertEqual(C.load_project(d).rule("old-one").levels, [(9.0, "critical")])

    def test_write_rules_nothing_accepted_writes_nothing(self):
        d = self.mk(rules="[]\n")
        before = rd(d, "rules/r.yml")
        res = C.write_rules(d, [dict(RULE, notify="ghost")])
        self.assertEqual(res["imported"], [])
        self.assertEqual(rd(d, "rules/r.yml"), before)
        self.assertFalse(os.path.exists(os.path.join(d, ".backup")))

    def test_no_backup_flag_and_backup_project(self):
        d = self.mk(rules="[]\n")
        C.write_rule(d, RULE, backup=False)
        self.assertFalse(os.path.exists(os.path.join(d, ".backup")))
        path = C.backup_project(d)
        names = os.listdir(path)
        self.assertTrue(any(n.startswith("main.yml.") for n in names))
        self.assertTrue(any(n.startswith("r.yml.") for n in names))
        self.assertFalse(any(n.startswith("notify.yml.") for n in names))


if __name__ == "__main__":
    unittest.main()
