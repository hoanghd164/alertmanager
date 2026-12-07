"""Round-3 review fixes in alm.config (H3-1 .. H3-9)."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from alm import config as C          # noqa: E402

NOTIFY = """channels: {tg: {type: telegram, bot_token: "1:abcdefghijklmnop"}}
receivers: {ops: {channel: tg, chat_id: -100123}, ops2: {channel: tg, chat_id: -100124}}
groups: {team: [ops]}
"""
MAIN = """default:
  rule_defaults: {notify: team}
datasources:
  prometheus:
    G1: ["10.0.0.1:9090"]
"""


def W(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)


def R(root, rel):
    with open(os.path.join(root, rel)) as f:
        return f.read()


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        W(self.d, "main.yml", MAIN)
        W(self.d, "notify.yml", NOTIFY)


class UntouchedNodes(Base):
    def test_yaml12_plain_scalars_survive_every_write(self):
        W(self.d, "main.yml", "default:\n  console: off\n  silence_existing: no\n  rule_defaults: {notify: team}\n"
                              "datasources:\n  prometheus:\n    G1: ['10.0.0.1:9090']\n")
        W(self.d, "rules/a.yml", "rules:\n- id: aa\n  query: up\n  levels: {5: warning}\n  unit: x\n  enable: no\n"
                                 "  rename_labels: {on: x, no: y}\n")
        lines = ["console: off", "silence_existing: no"]
        C.write_settings(self.d, {"for": "2m"})
        C.write_rule(self.d, {"id": "bb", "query": "up", "levels": {5: "warning"}, "unit": "x"})
        C.set_rule_enabled(self.d, "bb", False)
        C.update_notify(self.d, lambda s: (None, s["receivers"].update({"ops3": {"channel": "tg", "chat_id": 1}})))
        main, rule = R(self.d, "main.yml"), R(self.d, "rules/a.yml")
        for ln in lines:
            self.assertIn(ln + "\n", main)
        for ln in ("  enable: no\n", "rename_labels: {on: x, no: y}\n"):
            self.assertIn(ln, rule)
        # disabling an already-"no" rule keeps the node as is
        C.set_rule_enabled(self.d, "aa", False)
        self.assertIn("  enable: no\n", R(self.d, "rules/a.yml"))

    def test_new_str_keys_and_values_are_quoted(self):
        C.write_rule(self.d, {"id": "kk", "query": "up", "levels": {5: "warning"}, "unit": "x",
                              "rename_labels": {"no": "yes", "on": "10:30", "10:30": "v"}})
        got = yaml.safe_load(R(self.d, "rules/rules.yml"))["rules"][0]["rename_labels"]
        self.assertEqual(got, {"no": "yes", "on": "10:30", "10:30": "v"})
        C.update_notify(self.d, lambda s: (None, s["receivers"].update({"no": {"channel": "tg", "chat_id": 1}})))
        self.assertIn("no", yaml.safe_load(R(self.d, "notify.yml"))["receivers"])


class RuleStringNotify(Base):
    def test_string_notify_not_merged_with_defaults_map(self):
        d = {"notify": {"default": "team", "critical": "ops2"}}
        r, errs = C.parse_rule({"id": "ab", "query": "up", "levels": {1: "critical"}, "unit": "", "notify": "ops"}, d)
        self.assertEqual(errs, [])
        self.assertEqual(r.notify, {"default": "ops"})
        self.assertEqual(r.route_name("critical"), "ops")
        r2, _ = C.parse_rule({"id": "ab", "query": "up", "levels": {1: "critical"}, "unit": "",
                              "notify": {"default": "ops"}}, d)
        self.assertEqual(r2.notify, {"default": "ops", "critical": "ops2"})


class NewProblems(Base):
    def test_list_in_message_does_not_block_unrelated_change(self):
        W(self.d, "rules/a.yml", "rules:\n- id: aa\n  query: up\n  levels: {5: warning}\n  unit: x\n  notify: nope\n")
        before = C._problems(self.d)
        self.assertTrue(any("nope" in m for _k, m in before))
        C.update_notify(self.d, lambda s: (None, s["channels"].update({"tg2": {"type": "telegram", "bot_token": "1:abcdefghijklmnop"}})))
        self.assertIn("tg2", yaml.safe_load(R(self.d, "notify.yml"))["channels"])


class Datasources(Base):
    def test_untouched_endpoints_keep_comments_and_unknown_keys(self):
        W(self.d, "main.yml", "default:\n  rule_defaults: {notify: team}\ndatasources:\n  prometheus:\n    G1:\n"
                              "      - 10.0.0.1:9090   # primary\n      - 10.0.0.2:9090   # standby\n")

        def fn(ds):
            ds["prometheus"]["G1"][0] = {"endpoint": "10.0.0.1:9090", "note": "x"}
            return None, 1
        C.update_datasources(self.d, fn)
        t = R(self.d, "main.yml")
        self.assertIn("# standby", t)
        self.assertIn("note", t)


class Malformed(Base):
    def test_only_config_error(self):
        W(self.d, "rules/a.yml", "rules:\n- id: aa\n  query: up\n  ? [a]\n  : 1\n")
        with self.assertRaises(C.ConfigError):
            C.set_rule_enabled(self.d, "aa", False)
        W(self.d, "rules/a.yml", "rules: []\n")
        W(self.d, "notify.yml", NOTIFY + "x: .inf\n")
        C.write_settings(self.d, {"for": "2m"})        # .inf untouched in notify.yml: no crash
        with self.assertRaises(C.ConfigError):
            C.write_rule(self.d, {"id": "zz", "query": "up", "levels": {float("inf"): "info"}})

    def test_duplicate_key_message(self):
        W(self.d, "rules/a.yml", "rules:\n- id: aa\n  query: up\n  query: down\n")
        with self.assertRaises(C.ConfigError) as cm:
            C.set_rule_enabled(self.d, "aa", False)
        msg = " ".join(cm.exception.problems)
        self.assertIn("a.yml", msg)
        self.assertIn("duplicate key", msg)
        self.assertIn("query", msg)


class LintGating(Base):
    def test_disabled_rule_skips_new_errors_and_legacy_drop_labels_only_warns(self):
        W(self.d, "rules/a.yml", "rules:\n"
                                 "- id: par\n  query: up\n  levels: {5: warning}\n  unit: x\n  drop_labels: [inst]\n"
                                 "- id: kid\n  query: up\n  levels: {5: warning}\n  unit: x\n  depends_on: [par]\n  match_on: [inst]\n"
                                 "- id: off\n  enable: false\n  query: up\n  levels: {5: warning}\n  unit: x\n"
                                 "  notify: {warning: ops}\n")
        errs, warns = C.lint(C.load_project(self.d))
        self.assertFalse(any("drop_labels" in e for e in errs), errs)                   # no longer an error: it only hides the label now
        self.assertTrue(any("rule 'par'" in w and "`drop_labels` was removed" in w for w in warns), warns)
        self.assertFalse(any("rule 'off'" in e for e in errs), errs)
        self.assertFalse(any("no `default`" in e and "'off'" in e for e in errs))


class BatchBlame(Base):
    def test_cycle_rejects_only_involved_items(self):
        items = [{"id": "ok-1", "query": "up", "levels": {1: "info"}, "unit": ""}]
        items += [{"id": "cy-%d" % i, "query": "up", "levels": {1: "info"}, "unit": "",
                   "depends_on": ["cy-%d" % ((i + 1) % 2)], "match_on": ["a"]} for i in range(2)]
        res = C.write_rules(self.d, items)
        self.assertEqual(res["imported"], ["ok-1"])
        self.assertEqual(sorted(e["id"] for e in res["errors"]), ["cy-0", "cy-1"])
        self.assertTrue(all("cycle" in e["error"] for e in res["errors"]), res["errors"])

    def test_order_independent_dependency(self):
        items = [{"id": "child", "query": "up", "levels": {1: "info"}, "unit": "", "depends_on": ["parent"], "match_on": ["a"]},
                 {"id": "parent", "query": "up", "levels": {1: "info"}, "unit": ""}]
        res = C.write_rules(self.d, items)
        self.assertEqual(sorted(res["imported"]), ["child", "parent"])

    def test_blame_is_exact_token(self):
        self.assertEqual(C._blamed("a", ["rule 'ab': x", "rule 'b': depends_on unknown rule 'a'"]), [])
        self.assertEqual(C._blamed("ab", ["rule 'ab': x"]), ["rule 'ab': x"])


if __name__ == "__main__":
    unittest.main()
