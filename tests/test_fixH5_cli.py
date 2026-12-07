"""Second-review fixes H5-1..H5-8: YAML 1.2 raw reads, repairable broken projects, send-test bands, secrets in diff/show,
numeric config keys, parent rules, odd KEY=VALUE, group references."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from alm import cli, cli_write, service  # noqa: E402
from alm.service import ServiceError  # noqa: E402
from test_cli import CliEnv  # noqa: E402


def code_of(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except ServiceError as e:
        return e.code
    return None


def read(path):
    with open(path) as fh:
        return fh.read()


class Yaml12Raw(CliEnv):
    RULE = """
rules:
  - id: x1
    query: q
    levels: {70: warning}
    rename_labels: {on: foo, no: bar}
    overrides:
      - match: {country: NO}
        levels: {50: warning}
"""

    def test_rule_set_keeps_unrelated_on_no_keys(self):
        self.write("rules/r.yml", self.RULE)
        rc, out, err = self.run_cli("rule", "set", "x1", "for=3m")
        self.assertEqual(rc, 0, err)
        txt = read(os.path.join(self.pdir, "rules", "r.yml"))
        self.assertNotIn("true:", txt)
        self.assertNotIn("false:", txt)
        self.assertRegex(txt, r"\bon: foo")
        self.assertRegex(txt, r"\bno: bar")
        self.assertRegex(txt, r"country: ['\"]?NO")

    def test_load_yaml12(self):
        self.assertEqual(service.load_yaml12("a: {on: 1, no: 2}\nb: NO"), {"a": {"on": 1, "no": 2}, "b": "NO"})
        self.assertRaises(service.YamlError, service.load_yaml12, "a: %x")

    def test_rule_import_keeps_on_no(self):
        res = service.rule_import(self.ctx(), "rules:\n - {id: imp1, query: q, levels: {5: warning}, unit: x, rename_labels: {on: foo, no: bar}}\n")
        self.assertEqual(res["imported"], ["imp1"])
        raw = cli_write._raw_rule_from_files(self.ctx(), "imp1")[1]
        self.assertEqual(raw["rename_labels"], {"on": "foo", "no": "bar"})


class BrokenProject(CliEnv):
    def break_it(self):
        self.write("notify.yml", read(os.path.join(self.pdir, "notify.yml")).replace("boss: {channel: tg", "boss: {channel: gone"))
        self.assertEqual(code_of(self.ctx().project), "invalid")

    def test_notify_set_repairs(self):
        self.break_it()
        rc, out, err = self.run_cli("notify", "set", "receiver", "boss", "--bot", "tg")
        self.assertEqual(rc, 0, err)
        self.assertIsNotNone(self.ctx().project_or_none())

    def test_rule_enable_and_set_and_config_set_work_on_broken_project(self):
        self.break_it()
        rc, out, err = self.run_cli("rule", "disable", "disk")
        self.assertEqual(rc, 0, err)
        rc, out, err = self.run_cli("rule", "enable", "disk")
        self.assertEqual(rc, 0, err)
        rc, out, err = self.run_cli("rule", "set", "disk", "for=5m")
        self.assertEqual(rc, 0, err)
        self.assertIn("for: 5m", read(os.path.join(self.pdir, "rules", "r.yml")))
        rc, out, err = self.run_cli("config", "set", "flapping.max_reopens=7")
        self.assertEqual(rc, 0, err)
        rc, out, err = self.run_cli("config", "unset", "flapping.max_reopens")
        self.assertEqual(rc, 0, err)
        self.assertIsNone(self.ctx().project_or_none())            # still broken: only the receiver fix repairs it
        rc, out, err = self.run_cli("notify", "set", "receiver", "boss", "--bot", "tg")
        self.assertEqual(rc, 0, err)
        self.assertIsNotNone(self.ctx().project_or_none())


class SendTestBands(CliEnv):
    def setUp(self):
        super().setUp()
        self.write("rules/r.yml", """
rules:
  - id: gt
    query: q
    when: ">"
    levels: {0: info, 70: warning, 90: critical}
    notify: {default: team, critical: escalate}
  - id: lt
    query: q2
    when: "<"
    levels: {20: warning, 10: critical}
  - id: st
    query: q3
    states: {0: down}
    bad: {0: critical}
""")

    def test_strict_gt_band_matches_request(self):
        c = self.ctx()
        for b, sev in (("90", "critical"), ("70", "warning"), ("0", "info")):
            r = service.rule_send_test(c, "gt", "", band=b, preview=True)
            self.assertEqual((r["band"], r["severity"]), (b, sev))
        r = service.rule_send_test(c, "gt", "", preview=True)           # default = most severe
        self.assertEqual((r["band"], r["severity"], r["default_target"]), ("90", "critical", "escalate"))
        self.assertGreater(r["value"], 90)

    def test_strict_lt_and_resolved(self):
        c = self.ctx()
        r = service.rule_send_test(c, "lt", "", band="10", preview=True)
        self.assertEqual((r["band"], r["severity"]), ("10", "critical"))
        self.assertLess(r["value"], 10)
        self.assertEqual(service.rule_send_test(c, "gt", "", preview=True, kind="resolved")["kind"], "resolved")

    def test_states_without_ok_state_can_resolve(self):
        r = service.rule_send_test(self.ctx(), "st", "", preview=True, kind="resolved")
        self.assertEqual(r["kind"], "resolved")
        self.assertEqual(service.rule_send_test(self.ctx(), "st", "", preview=True)["severity"], "critical")


class Secrets(CliEnv):
    def test_notify_show_masks_proxy_password(self):
        txt = read(os.path.join(self.pdir, "notify.yml"))
        self.write("notify.yml", txt.replace("chat_id: -1001}", "chat_id: -1001, proxy: 'http://u:fakepw99@h.example:3128'}"))
        info = service.receiver_info(self.ctx(), "ops")
        self.assertNotIn("fakepw99", repr(info))
        rc, out, err = self.run_cli("notify", "show", "ops")
        self.assertNotIn("fakepw99", out + err)
        rc, out, err = self.run_cli("--json", "notify", "show", "ops")
        self.assertNotIn("fakepw99", out + err)

    def test_config_diff_masks_secrets_in_notify_and_main(self):
        self.write("notify.yml", read(os.path.join(self.pdir, "notify.yml")).replace("contacts: {}", "contacts: {}\n# marker"))
        # two edits through the writer give a backup to diff against
        service.notify_save(self.ctx(), "bot", {"id": "tg2", "type": "telegram", "bot_token": "999999:FAKEFAKEFAKEFAKEFAKEFAKE", "proxy": "http://u:fakepw99@h.example:3128"})
        rc, out, err = self.run_cli("config", "diff")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("fakepw99", out)
        self.assertNotIn("FAKEFAKEFAKE", out)
        service.settings_save(self.ctx(), {"web": {"admin_password": "fakesecretvalue1"}})
        rc, out, err = self.run_cli("config", "diff")
        self.assertNotIn("fakesecretvalue1", out)
        self.assertEqual(cli._mask_diff_line("  api_key: abc123\n"), "  api_key: <hidden>\n")
        self.assertEqual(cli._mask_diff_line("p: http://u:pw@h:3128\n"), "p: http://u:***@h:3128\n")


class ConfigNumericKeys(CliEnv):
    def test_get_unset_set_agree_on_numeric_keys(self):
        service.settings_save(self.ctx(), {"rule_defaults": {"levels": {80: "warning"}}})
        rc, out, err = self.run_cli("config", "get", "rule_defaults.levels.80")
        self.assertEqual((rc, out.strip()), (0, "warning"), err)
        rc, out, err = self.run_cli("config", "unset", "rule_defaults.levels.80")
        self.assertEqual(rc, 0, err)
        rc, out, err = self.run_cli("config", "get", "rule_defaults.levels.80")
        self.assertEqual(rc, 2)


class ParentRulesScope(unittest.TestCase):
    def proj(self, *rs):
        from types import SimpleNamespace as NS
        return NS(rules=[NS(id=i, query=q, enable=en, groups=g) for i, q, en, g in rs])

    def test_disabled_and_other_group_rules_do_not_watch(self):
        p = self.proj(("on", 'up{job="a"} == 0', True, "G1"), ("off", 'up{job="b"} == 0', False, ".*"),
                      ("g2", 'up{job="c"} == 0', True, "G2"))
        self.assertEqual(service._parent_rules(p, "a", "G1"), ["on"])
        self.assertEqual(service._parent_rules(p, "a", "G2"), [])
        self.assertEqual(service._parent_rules(p, "b", "G1"), [])
        self.assertEqual(service._parent_rules(p, "c", "G1"), [])
        self.assertEqual(service._parent_rules(p, "c", "G2"), ["g2"])
        self.assertEqual(service._watched([], service._unscoped_rules(p, "G1")), False)


class OddValues(CliEnv):
    def test_unparsable_values_fall_back_to_string(self):
        notes = []
        d = dict(cli_write._parse_pairs(["unit=%", "message={{ rule }}", "contacts=@alice"], "t", notes=notes))
        self.assertEqual(d, {"unit": "%", "message": "{{ rule }}", "contacts": "@alice"})
        self.assertEqual(len(notes), 3)
        rc, out, err = self.run_cli("rule", "set", "disk", "unit=%")
        self.assertEqual(rc, 0, err)
        self.assertIn("note:", out)

    def test_number_lookalikes_become_strings_with_note(self):
        notes = []
        d = dict(cli_write._parse_pairs(["a=0x1f", "b=1_000", "c=2026-12-07", "d=+84901", "e=1.10", "f=1.5", "g=7"], "t", notes=notes))
        self.assertEqual((d["a"], d["b"], d["c"], d["d"], d["e"]), ("0x1f", "1_000", "2026-12-07", "+84901", "1.10"))
        self.assertEqual((d["f"], d["g"]), (1.5, 7))
        self.assertEqual(len(notes), 5)


class Misc(CliEnv):
    def test_state_reset_dry_run_uses_real_total(self):
        self.make_alerts()
        rc, out, err = self.j("state", "reset")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["entries"], service.alerts(self.ctx(), state="all", limit=1)["total"])

    def test_prune_history_dry_run_does_not_create_db(self):
        from alm.service import Context
        c = Context(project="p", base=self.tmp + "/zz", config_dir=self.cdir, clock=self.clock)
        self.assertFalse(os.path.exists(c.db_file))
        r = service.db_prune_history(c, older="30d")
        self.assertEqual((r["matched"], r["dry"]), (0, True))
        self.assertFalse(os.path.exists(c.db_file))

    def test_notify_rm_dry_run_reports_rule_contacts(self):
        service.notify_save(self.ctx(), "contact", {"id": "alice", "value": "@alice"})
        self.run_cli("rule", "set", "disk", "contacts=[alice]")
        rc, out, err = self.j("notify", "rm", "contact", "alice")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["used_by"], ["disk"])
        rc, out, err = self.run_cli("notify", "rm", "contact", "alice", "--yes")
        self.assertEqual(rc, 2)

    def test_notify_rm_dry_run_receiver_namespace(self):
        rc, out, err = self.j("notify", "rm", "receiver", "ops")
        self.assertIn("group:team", out["used_by"])
        self.assertEqual(self.j("notify", "rm", "bot", "tg")[1]["used_by"], ["receiver:ops", "receiver:boss"])


class GroupRefs(CliEnv):
    def setUp(self):
        super().setUp()
        txt = read(os.path.join(self.pdir, "rules", "r.yml")).replace("id: disk\n", "id: disk\n    groups: 'G1|G2'\n", 1)
        self.write("rules/r.yml", txt)

    def test_rename_refused_only_when_new_name_unmatched(self):
        c = self.ctx()
        eps = ["10.0.0.1:9090"]
        self.assertEqual(code_of(service.group_save, c, "G1x", eps, orig_name="G1"), "conflict")
        self.assertEqual(service.group_rule_refs(c, "G1", new_name="G2"), [])
        self.assertEqual(service.group_rule_refs(c, "G1", new_name="G1x"), ["disk"])

    def test_delete_not_a_reference_while_another_group_matches(self):
        c = self.ctx()
        self.assertEqual(service.group_rule_refs(c, "G1", deleting=True), [])
        service.group_delete(c, "G1")
        self.assertEqual(code_of(service.group_delete, self.ctx(), "G2"), "conflict")     # G2 is now the only match


class LogFileIdent(CliEnv):
    def test_engine_log_uses_project_ident(self):
        c = self.ctx()
        self.assertTrue(service.log_file(c, "engine").endswith("%s.log" % c.project().ident))


if __name__ == "__main__":
    unittest.main()
