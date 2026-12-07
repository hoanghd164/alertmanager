"""Round-4 review fixes in alm.config (M8 .. M15)."""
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
groups: {team: [ops], escalate: [ops2]}
"""
MAIN = """default:
  rule_defaults: {notify: team}
datasources:
  prometheus:
    G1: ["10.0.0.1:9090"]
"""
RULE = "- id: %s\n  query: up\n  levels: {1: warning}\n"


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

    def ids(self):
        return [r.id for r in C.load_project(self.d).rules]


class M8Delete(Base):
    def test_bare_single_item_with_doc_end_marker(self):
        W(self.d, "rules/r.yml", RULE % "aa" + "...\n")
        C.delete_rule(self.d, "aa")
        self.assertEqual(self.ids(), [])

    def test_bare_single_item_with_header_and_doc_end(self):
        W(self.d, "rules/r.yml", "# hdr\n" + RULE % "aa" + "...\n")
        C.delete_rule(self.d, "aa")
        self.assertEqual(self.ids(), [])

    def test_previous_multiline_quoted_scalar_with_comment_like_line(self):
        W(self.d, "rules/r.yml", "rules:\n  - id: aa\n    query: up\n    levels: {1: warning}\n"
                                 "    runbook: \"first\n  # end\"\n"
                                 "  - id: bb\n    query: up\n    levels: {1: warning}\n")
        self.assertEqual(self.ids(), ["aa", "bb"])
        C.delete_rule(self.d, "bb")
        self.assertEqual(self.ids(), ["aa"])
        self.assertEqual(yaml.safe_load(R(self.d, "rules/r.yml"))["rules"][0]["runbook"], "first # end")

    def test_delete_never_reports_success_when_rule_remains(self):
        W(self.d, "rules/r.yml", RULE % "aa" + RULE % "bb")
        orig = C._delete_item_text
        C._delete_item_text = lambda *a, **k: False
        try:
            C.delete_rule(self.d, "aa")             # structural fallback must really delete
        finally:
            C._delete_item_text = orig
        self.assertEqual(self.ids(), ["bb"])

    def test_delete_asserts_rule_is_gone(self):
        W(self.d, "rules/r.yml", RULE % "aa" + RULE % "bb")
        real = C._find_rule
        calls = {"n": 0}

        def fake(pd, rid, docs, strict=False):
            calls["n"] += 1
            if calls["n"] >= 2:                    # the post-delete check pretends the rule is still there
                return ("x", None, None, None)
            return real(pd, rid, docs, strict)
        C._find_rule = fake
        try:
            with self.assertRaises(C.ConfigError):
                C.delete_rule(self.d, "aa")
        finally:
            C._find_rule = real
        self.assertEqual(self.ids(), ["aa", "bb"])      # nothing written


class M9EmptyList(Base):
    def test_datasource_group_with_leading_comment_emptied(self):
        W(self.d, "main.yml", MAIN.replace('G1: ["10.0.0.1:9090"]',
                                           'G1:\n      # primary\n      - "10.0.0.1:9090"\n      - "10.0.0.2:9090"'))

        def fn(sec):
            sec["prometheus"]["G1"] = []
            return None, 1
        C.update_datasources(self.d, fn)
        self.assertEqual(yaml.safe_load(R(self.d, "main.yml"))["datasources"]["prometheus"]["G1"], [])

    def test_depends_on_emptied(self):
        W(self.d, "rules/r.yml", "rules:\n- id: aa\n  query: up\n  levels: {1: warning}\n  depends_on:\n"
                                 "    # first\n    - bb\n" + "- id: bb\n  query: up\n  levels: {1: warning}\n")
        d = C.load_project(self.d).rules[0].to_dict()
        d["depends_on"] = []
        C.write_rule(self.d, d)
        self.assertEqual(C.load_project(self.d).rules[0].depends_on, [])

    def test_notify_group_emptied_is_a_clean_validation_error(self):
        W(self.d, "notify.yml", NOTIFY.replace("groups: {team: [ops], escalate: [ops2]}",
                                               "groups:\n  team:\n    # c0\n    - ops\n  escalate: [ops2]\n"))

        def fn(sec):
            sec["groups"]["team"] = []
            return None, 1
        with self.assertRaises(C.ConfigError) as cm:
            C.update_notify(self.d, fn)
        self.assertNotIn("YAML syntax", "\n".join(cm.exception.problems))
        self.assertIn("non-empty", "\n".join(cm.exception.problems))


class M10Symlink(Base):
    def test_symlinked_rule_file_kept_and_target_updated(self):
        W(self.d, "rules/r.yml", "rules:\n  - id: aa\n    query: up\n    levels: {1: warning}\n")
        sh = os.path.join(self.d, "shared_x")
        os.makedirs(sh)
        target = os.path.join(sh, "r.yml")
        os.replace(os.path.join(self.d, "rules/r.yml"), target)
        os.symlink(target, os.path.join(self.d, "rules/r.yml"))
        C.set_rule_enabled(self.d, "aa", False)
        self.assertTrue(os.path.islink(os.path.join(self.d, "rules/r.yml")))
        self.assertIn("enable: false", open(target).read())

    def test_symlink_rollback_is_consistent(self):
        W(self.d, "rules/r.yml", "rules:\n  - id: aa\n    query: up\n    levels: {1: warning}\n")
        target = os.path.join(self.d, "r_real.yml")
        os.replace(os.path.join(self.d, "rules/r.yml"), target)
        os.symlink(target, os.path.join(self.d, "rules/r.yml"))
        before = open(target).read()
        old = C._replace
        n = {"i": 0}

        def boom(a, b):
            n["i"] += 1
            if n["i"] == 2:
                raise OSError("injected")
            return old(a, b)
        C._replace = boom
        try:
            with self.assertRaises(C.ConfigError):
                C._commit(self.d, {os.path.join(self.d, "rules/r.yml"): "x: 1\n",
                                   os.path.join(self.d, "main.yml"): "y: 2\n"})
        finally:
            C._replace = old
        self.assertTrue(os.path.islink(os.path.join(self.d, "rules/r.yml")))
        self.assertEqual(open(target).read(), before)
        self.assertEqual(R(self.d, "main.yml"), MAIN)


class M11ServerNotify(Base):
    JS = os.path.join(os.path.dirname(__file__), "..", "alm", "web", "static", "assets", "p-rules.js")

    def test_js_keeps_original_map_and_never_sends_empty_string(self):
        js = open(self.JS, encoding="utf-8").read()
        self.assertIn("base.notify", js)
        self.assertIn("nm[String(k).toLowerCase()] = on0[k]", js)      # copy of EVERY original key (lower-cased)
        self.assertIn("delete d.notify", js)
        self.assertNotIn("http://", js)

    def test_all_severity_routes_survive_a_save(self):
        W(self.d, "rules/r.yml", "rules:\n- id: aa\n  query: up\n  levels: {1: warning, 9: critical}\n"
                                 "  notify: {default: ops, error: ops2, critical: ops2}\n")
        d = C.load_project(self.d).rules[0].to_dict()
        d["title"] = "edited"                            # what the editor sends: original map + its own fields
        C.write_rule(self.d, d)
        n = yaml.safe_load(R(self.d, "rules/r.yml"))["rules"][0]["notify"]
        self.assertEqual(n, {"default": "ops", "error": "ops2", "critical": "ops2"})

    def test_warning_error_map_round_trip(self):
        W(self.d, "rules/r.yml", "rules:\n- id: aa\n  query: up\n  levels: {1: warning}\n"
                                 "  notify: {warning: ops, error: ops2}\n")
        p = C.load_project(self.d).rules[0]
        self.assertEqual(p.route_name("error"), "ops2")
        C.write_rule(self.d, p.to_dict())
        self.assertEqual(C.load_project(self.d).rules[0].route_name("error"), "ops2")

    def test_omitted_notify_inherits_rule_defaults(self):
        d = {"id": "aa", "query": "up", "levels": {"1": "warning"}, "unit": ""}
        C.write_rule(self.d, d)
        self.assertEqual(C.load_project(self.d).rules[0].route_name("warning"), "team")


class M12GroupPolicy(Base):
    def _main(self, groups_yaml):
        W(self.d, "main.yml", MAIN.replace("rule_defaults", "datasource_policy:\n    %s\n  rule_defaults" % groups_yaml))

    def test_group_with_all_keys_commented_out(self):
        self._main("groups:\n      G1:\n      # promote_after: 5")
        C.load_project(self.d)

    def test_groups_empty_list(self):
        self._main("groups: []")
        C.load_project(self.d)

    def test_bad_values_still_rejected(self):
        self._main("groups:\n      G1: {promote_after: 0}")
        with self.assertRaises(C.ConfigError):
            C.load_project(self.d)


class M13MergeKeys(Base):
    BASE = """base: &base
  query: up
  levels: {1: warning}
  for: 5m
  unit: x
rules:
  - <<: *base
    id: aa
"""

    def test_equal_to_inherited_is_not_copied_and_data_not_corrupted(self):
        W(self.d, "rules/r.yml", self.BASE)
        d = C.load_project(self.d).rules[0].to_dict()
        d["for"] = "2m"
        C.write_rule(self.d, d)
        txt = R(self.d, "rules/r.yml")
        self.assertIn("<<: *base", txt)
        self.assertEqual(txt.count("unit: x"), 1)
        r = C.load_project(self.d).rules[0]
        self.assertEqual(r.to_dict()["for"], "2m")
        self.assertEqual(r.unit, "x")

    def test_omitted_inherited_key_is_kept_not_corrupted(self):
        W(self.d, "rules/r.yml", self.BASE)
        d = C.load_project(self.d).rules[0].to_dict()
        del d["unit"]
        C.write_rule(self.d, d)
        self.assertEqual(C.load_project(self.d).rules[0].id, "aa")


class M14Bytes(Base):
    def _enable_bb(self, text):
        W(self.d, "rules/r.yml", text)
        C.set_rule_enabled(self.d, "bb", False)
        return R(self.d, "rules/r.yml")

    BODY = RULE % "aa" + RULE % "bb"

    def test_comment_before_document_start_kept(self):
        out = self._enable_bb("# top\n---\n" + self.BODY)
        self.assertTrue(out.startswith("# top\n---\n- id: aa"))

    def test_yaml_directive_kept(self):
        out = self._enable_bb("%YAML 1.1\n---\n" + self.BODY)
        self.assertTrue(out.startswith("%YAML 1.1\n---\n- id: aa"))

    def test_start_marker_comment_kept(self):
        out = self._enable_bb("--- # c\n" + self.BODY)
        self.assertTrue(out.startswith("--- # c\n- id: aa"))

    def test_end_marker_comment_kept(self):
        out = self._enable_bb(self.BODY + "... # c\n")
        self.assertTrue(out.rstrip().endswith("... # c"))

    def test_bare_list_dash_at_column_zero(self):
        out = self._enable_bb(self.BODY)
        self.assertEqual(out, self.BODY + "  enable: false\n")

    def test_mixed_eol_majority(self):
        out = self._enable_bb("rules:\r\n- id: aa\r\n  query: up\r\n  levels: {1: warning}\r\n"
                              "- id: bb\n  query: up\n  levels: {1: warning}\n")
        self.assertEqual(out.count("\r\n"), out.count("\n"))
        self.assertIn("enable: false", out)


class M15Datasources(Base):
    def test_unknown_endpoint_keys_and_empty_canary_kept(self):
        W(self.d, "main.yml", """default:
  rule_defaults: {notify: team}
datasources:
  prometheus:
    G1:
      - endpoint: "10.0.0.1:9090"
        priority: 1
        weight: 5
    G2: ["10.9.9.9:9090"]
  canary:
    G1: []
""")

        def fn(sec):
            sec["prometheus"]["G2"].append("10.9.9.8:9090")
            return None, 1
        C.update_datasources(self.d, fn)
        ds = yaml.safe_load(R(self.d, "main.yml"))["datasources"]
        self.assertEqual(ds["prometheus"]["G1"][0]["weight"], 5)
        self.assertEqual(ds["canary"], {"G1": []})
        self.assertEqual(ds["prometheus"]["G2"], ["10.9.9.9:9090", "10.9.9.8:9090"])


if __name__ == "__main__":
    unittest.main()
