"""Round-3 review fixes in alm.config (K11 .. K18)."""
from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from alm import config as C          # noqa: E402

NOTIFY = """channels: {tg: {type: telegram, bot_token: "1:abcdefghijklmnop"}}
receivers: {ops: {channel: tg, chat_id: -100123}, ops2: {channel: tg, chat_id: -100124}}
groups: {team: [ops], escalate: [ops2]}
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
    with open(p, "wb") as f:
        f.write(text.encode("utf-8"))


def R(root, rel):
    with open(os.path.join(root, rel), "rb") as f:
        return f.read().decode("utf-8")


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        W(self.d, "main.yml", MAIN)
        W(self.d, "notify.yml", NOTIFY)


class K11NotifyRoundTrip(Base):
    DFL = {"notify": {"default": "team", "critical": "escalate"}, "for": "2m"}

    def test_plain_notify_round_trips_without_merging_defaults(self):
        r, e = C.parse_rule({"id": "aa", "query": "up", "levels": {5: "warning", 9: "critical"}, "unit": "x",
                             "notify": "ops"}, self.DFL)
        self.assertEqual(e, [])
        d = r.to_dict()
        self.assertEqual(d["notify"], "ops")
        r2, e2 = C.parse_rule(d, self.DFL)
        self.assertEqual(r2.notify, {"default": "ops"})
        self.assertEqual(r2.route_name("critical"), "ops")
        self.assertEqual(r2.to_dict(), d)

    def test_from_dict_to_dict_equal_for_plain_notify(self):
        r = C.Rule.from_dict({"id": "aa", "query": "up", "levels": {5: "warning"}, "unit": "x", "notify": "ops"})
        self.assertEqual(C.Rule.from_dict(r.to_dict()), r)

    def test_web_editor_save_and_export_import_keep_routing(self):
        W(self.d, "main.yml", "default:\n  rule_defaults:\n    notify: {default: team, critical: escalate}\n"
                              "datasources:\n  prometheus:\n    G1: ['10.0.0.1:9090']\n")
        W(self.d, "rules/a.yml", "rules:\n- id: aa\n  query: up\n  levels: {5: warning, 9: critical}\n  unit: x\n"
                                 "  notify: ops\n")
        p = C.load_project(self.d)
        before = p.rules[0].route_name("critical")
        self.assertEqual(before, "ops")
        d = p.rules[0].to_dict()
        d["title"] = "edited"
        C.write_rule(self.d, d)                                  # web editor save
        self.assertEqual(C.load_project(self.d).rules[0].route_name("critical"), "ops")
        res = C.write_rules(self.d, [p.rules[0].to_dict() | {"id": "bb"}])   # export -> import
        self.assertEqual(res["errors"], [])
        got = {r.id: r for r in C.load_project(self.d).rules}
        self.assertEqual(got["bb"].route_name("critical"), "ops")
        self.assertIn("notify: ops", R(self.d, "rules/a.yml"))


class K12MergeKeys(Base):
    RULES = """x-base: &base
  unit: '%'
  for: 5m
rules:
  - id: aa
    <<: *base
    query: up
    levels: {5: warning}
    for: 1m
  - id: bb
    <<: *base
    query: up2
    levels: {5: warning}
"""

    def test_merge_key_override_is_not_a_duplicate(self):
        W(self.d, "rules/a.yml", self.RULES)
        p = C.load_project(self.d)
        self.assertEqual({r.id: r.for_s for r in p.rules}, {"aa": 60, "bb": 300})

    def test_real_duplicate_still_reported(self):
        W(self.d, "rules/a.yml", "rules:\n- id: aa\n  query: up\n  query: up2\n  levels: {5: warning}\n  unit: x\n")
        with self.assertRaises(C.ConfigError) as cm:
            C.load_project(self.d)
        self.assertIn("duplicate key", "\n".join(cm.exception.problems))

    def test_writer_sets_explicit_key_next_to_merge(self):
        W(self.d, "rules/a.yml", self.RULES)
        d = [r for r in C.load_project(self.d).rules if r.id == "bb"][0].to_dict()
        d["for"] = "2m"
        C.write_rule(self.d, d)
        self.assertEqual({r.id: r.for_s for r in C.load_project(self.d).rules}, {"aa": 60, "bb": 120})
        self.assertIn("<<: *base", R(self.d, "rules/a.yml"))

    def test_problem_key_strips_leading_location(self):
        self.assertEqual(C._problem_key("rules/a.yml:12: rule 'x': bad thing"),
                         C._problem_key("rules/a.yml:19: rule 'x': bad thing"))
        self.assertEqual(C._problem_key("rule 'x': bad [a.yml:3]"), "rule 'x': bad")

    def test_rule_rm_survives_old_problem_with_shifting_lines(self):
        W(self.d, "rules/a.yml", "rules:\n- id: aa\n  query: up\n  levels: {5: warning}\n  unit: x\n"
                                 "- id: bb\n  query: up\n  levels: {5: warning}\n  unit: x\n  notify: nobody\n")
        self.assertTrue(C._problems(self.d))
        C.delete_rule(self.d, "aa")                  # the old `bb` problem moves up 5 lines but is not new
        self.assertNotIn("id: aa", R(self.d, "rules/a.yml"))


class K13NonFiniteKeys(Base):
    def test_inf_level_is_config_error(self):
        for lv in ({float("inf"): "critical"}, {float("-inf"): "critical"}, {float("nan"): "critical"}):
            with self.assertRaises(C.ConfigError):
                C.write_rule(self.d, {"id": "aa", "query": "up", "levels": lv, "unit": "x"})

    def test_clean_never_leaks_other_exceptions(self):
        for k in (float("inf"), 2 ** 5000, float("nan"), -float("inf")):
            try:
                C._clean({"levels": {k: "x"}})
            except C.ConfigError:
                pass
        self.assertEqual(C._clean({"a": {1.0: "x"}}), {"a": {1: "x"}})
        with self.assertRaises(C.ConfigError):
            C._numkey(2 ** 5000)


class K14Preservation(Base):
    RULES = "rules:\n- id: aa\n  query: up\n  levels: {5: warning}\n  unit: x\n- id: bb\n  query: up2\n  levels: {5: warning}\n  unit: x\n"

    def _changed(self, old, new):
        ol, nl = old.splitlines(True), new.splitlines(True)
        return [l for l in nl if l not in ol], [l for l in ol if l not in nl]

    def test_crlf_file_stays_crlf(self):
        text = self.RULES.replace("\n", "\r\n")
        W(self.d, "rules/a.yml", text)
        C.set_rule_enabled(self.d, "bb", False)
        new = R(self.d, "rules/a.yml")
        self.assertNotIn("\n", new.replace("\r\n", ""))
        add, rem = self._changed(text, new)
        self.assertEqual(add, ["  enable: false\r\n"])
        self.assertEqual(rem, [])

    def test_crlf_main_yml_setting(self):
        text = MAIN.replace("\n", "\r\n")
        W(self.d, "main.yml", text)
        C.write_settings(self.d, {"for": "3m"})
        new = R(self.d, "main.yml")
        self.assertEqual(new.count("\n"), new.count("\r\n"))
        self.assertEqual(self._changed(text, new)[0], ["  for: 3m\r\n"])

    def test_four_space_mappings_kept(self):
        text = "default:\n    rule_defaults:\n        notify: team\ndatasources:\n    prometheus:\n        G1:\n            - 10.0.0.1:9090\n"
        W(self.d, "main.yml", text)
        C.write_settings(self.d, {"for": "3m"})
        add, rem = self._changed(text, R(self.d, "main.yml"))
        self.assertEqual((add, rem), (["    for: 3m\n"], []))

    def test_offset_zero_sequence_kept(self):
        W(self.d, "rules/a.yml", self.RULES)
        C.set_rule_enabled(self.d, "aa", False)
        add, rem = self._changed(self.RULES, R(self.d, "rules/a.yml"))
        self.assertEqual((add, rem), (["  enable: false\n"], []))

    def test_bom_and_no_trailing_newline_and_doc_end(self):
        text = "﻿" + MAIN.rstrip("\n")
        W(self.d, "main.yml", text)
        C.write_settings(self.d, {"for": "3m"})
        new = R(self.d, "main.yml")
        self.assertTrue(new.startswith("﻿"))
        self.assertFalse(new.endswith("\n"))
        W(self.d, "main.yml", MAIN + "...\n")
        C.write_settings(self.d, {"for": "3m"})
        self.assertTrue(R(self.d, "main.yml").endswith("...\n"))
        self.assertEqual(C.load_project(self.d).settings["for"], "3m")


class K15Comments(Base):
    def test_delete_middle_rule_moves_headers_correctly(self):
        W(self.d, "rules/a.yml", """rules:
  # ===== DISK =====
  - id: aa
    query: up
    levels: {5: warning}
    unit: x

  # ===== CPU =====
  - id: bb
    query: up
    levels: {5: warning}
    unit: x

  # ===== MEM =====
  - id: cc
    query: up
    levels: {5: warning}
    unit: x
""")
        C.delete_rule(self.d, "bb")
        out = R(self.d, "rules/a.yml")
        self.assertIn("# ===== DISK =====\n  - id: aa", out)
        self.assertIn("# ===== MEM =====\n  - id: cc", out)
        self.assertNotIn("CPU", out)
        C.delete_rule(self.d, "aa")
        self.assertEqual(R(self.d, "rules/a.yml").split("\n")[:3], ["rules:", "  # ===== MEM =====", "  - id: cc"])
        C.delete_rule(self.d, "cc")
        self.assertNotIn("MEM", R(self.d, "rules/a.yml"))

    def test_delete_keeps_file_header_of_bare_list(self):
        W(self.d, "rules/a.yml", "# file header\n- id: aa\n  query: up\n  levels: {5: warning}\n  unit: x\n"
                                 "# bb notes\n- id: bb\n  query: up\n  levels: {5: warning}\n  unit: x\n")
        C.delete_rule(self.d, "aa")
        self.assertEqual(R(self.d, "rules/a.yml").split("\n")[:3], ["# file header", "# bb notes", "- id: bb"])

    def test_block_endpoint_list_remove_first(self):
        W(self.d, "main.yml", """datasources:
  prometheus:
    G1:
      - 10.0.0.1:9090   # primary DC1
      - 10.0.0.2:9090   # secondary DC2
      - endpoint: 10.0.0.3:9090   # DR site
        priority: 5
        note: dr
""")
        C.update_datasources(self.d, lambda s: (s["prometheus"]["G1"].pop(0) and None, None))
        out = R(self.d, "main.yml")
        self.assertIn("- 10.0.0.2:9090   # secondary DC2\n", out)
        self.assertIn("- endpoint: 10.0.0.3:9090   # DR site\n", out)
        self.assertNotIn("primary", out)

    def test_flow_endpoint_list_remove_first_and_reorder(self):
        W(self.d, "main.yml", "datasources:\n  prometheus:\n    G1: [10.0.0.1:9090, 10.0.0.2:9090]\n")
        with open(os.path.join(self.d, "main.yml"), "a") as f:
            pass
        doc, _ = C._rt_load(os.path.join(self.d, "main.yml"), None)
        seq = doc["datasources"]["prometheus"]["G1"]
        C._sync_seq(seq, ["10.0.0.2:9090", "10.0.0.1:9090", "10.0.0.9:9090"])
        self.assertEqual([str(x) for x in seq], ["10.0.0.2:9090", "10.0.0.1:9090", "10.0.0.9:9090"])

    def test_block_list_reorder_keeps_comments_with_items(self):
        text = "G1:\n  - a   # pa\n  - b   # pb\n  - c   # pc\n"
        from ruamel.yaml import YAML
        doc = C._ry().load(text)
        C._sync_seq(doc["G1"], ["c", "a"])
        out = C._rt_dump(doc)
        self.assertEqual(out, "G1:\n  - c   # pc\n  - a   # pa\n")

    def test_overrides_matched_by_match_key(self):
        doc = C._ry().load("overrides:\n  - match: {a: x}\n    levels: {1: warning}   # first\n"
                           "  - match: {a: y}\n    levels: {2: warning}   # second\n")
        C._sync_seq(doc["overrides"], [{"match": {"a": "y"}, "levels": {2: "warning"}}])
        out = C._rt_dump(doc)
        self.assertIn("# second", out)
        self.assertNotIn("# first", out)


class K16Errors(Base):
    def test_oserror_is_internal_and_logged(self):
        with mock.patch.object(C, "_transaction", side_effect=PermissionError("denied")):
            with self.assertLogs("alm.config", level="ERROR"):
                with self.assertRaises(C.ConfigError) as cm:
                    C.write_settings(self.d, {"for": "3m"})
        self.assertTrue(cm.exception.internal)

    def test_keyerror_not_internal_but_logged(self):
        with mock.patch.object(C, "_transaction", side_effect=KeyError("x")):
            with self.assertLogs("alm.config", level="ERROR"):
                with self.assertRaises(C.ConfigError) as cm:
                    C.write_settings(self.d, {"for": "3m"})
        self.assertFalse(cm.exception.internal)

    def test_ctrl_c_in_commit_cleans_tmp_and_rolls_back(self):
        W(self.d, "a.yml", "old\n")
        W(self.d, "b.yml", "old\n")
        calls = []

        def fake(src, dst):
            calls.append(dst)
            if len(calls) == 2:
                raise KeyboardInterrupt()
            os.replace(src, dst)

        overlay = {os.path.join(self.d, "a.yml"): "new\n", os.path.join(self.d, "b.yml"): "new\n"}
        with mock.patch.object(C, "_replace", fake):
            with self.assertRaises(KeyboardInterrupt):
                C._commit(self.d, overlay, backup=False)
        self.assertEqual(R(self.d, "a.yml"), "old\n")
        self.assertEqual(R(self.d, "b.yml"), "old\n")
        self.assertEqual([f for f in os.listdir(self.d) if f.startswith(".tmp-")], [])

    def test_update_notify_does_not_add_missing_sections(self):
        W(self.d, "notify.yml", NOTIFY)
        C.update_notify(self.d, lambda s: (None, s["receivers"].update({"ops3": {"channel": "tg", "chat_id": 5}})))
        self.assertNotIn("contacts", R(self.d, "notify.yml"))

    def test_update_notify_keeps_null_valued_keys(self):
        W(self.d, "notify.yml", NOTIFY + "contacts:\n")
        C.update_notify(self.d, lambda s: (None, s["receivers"].update({"ops3": {"channel": "tg", "chat_id": 5}})))
        self.assertIn("contacts:", R(self.d, "notify.yml"))
        self.assertIn("ops3", R(self.d, "notify.yml"))

    def test_backup_modes(self):
        W(self.d, "rules/a.yml", "rules: []\n")
        os.chmod(os.path.join(self.d, "rules/a.yml"), 0o644)
        os.chmod(os.path.join(self.d, "notify.yml"), 0o644)
        b1 = C._backup_file(self.d, os.path.join(self.d, "rules/a.yml"))
        b2 = C._backup_file(self.d, os.path.join(self.d, "notify.yml"))
        self.assertEqual(stat.S_IMODE(os.stat(b1).st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(os.stat(b2).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.d, ".backup")).st_mode), 0o700)
        os.chmod(os.path.join(self.d, "rules/a.yml"), 0o600)
        b3 = C._backup_file(self.d, os.path.join(self.d, "rules/a.yml"))
        self.assertEqual(stat.S_IMODE(os.stat(b3).st_mode), 0o600)


class K17GroupPolicy(Base):
    def _try(self, groups):
        with open(os.path.join(self.d, "main.yml"), "w") as f:
            f.write(MAIN.replace("rule_defaults", "datasource_policy: {groups: %s}\n  rule_defaults" % yaml.safe_dump(groups, default_flow_style=True).strip()))
        return C.load_project(self.d)

    def test_bad_group_override_rejected(self):
        for groups in ({"G1": {"promote_after": "x"}}, {"G1": {"timeout_seconds": float("inf")}},
                       {"G1": {"max_series": 0}}, {"G1": 5}, {"G1": {"latency_for": "zzz"}}):
            with self.assertRaises(C.ConfigError, msg=str(groups)) as cm:
                self._try(groups)
            self.assertIn("groups.G1", "\n".join(cm.exception.problems))

    def test_good_group_override_accepted(self):
        p = self._try({"G1": {"promote_after": 5, "latency_for": "10m", "timeout_seconds": 2.5}})
        self.assertEqual(p.settings["datasource_policy"]["groups"]["G1"]["promote_after"], 5)


if __name__ == "__main__":
    unittest.main()
