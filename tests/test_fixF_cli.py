"""CLI fixes (review 2026-12-07): minimal rule writes, scalar parsing, levels keys, edit staleness, group refs, send-test, exit codes."""
from __future__ import annotations

import difflib
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

import yaml  # noqa: E402

from alm import cli_write, service  # noqa: E402
from alm.channels.base import SendResult  # noqa: E402
from test_cli import CliEnv  # noqa: E402
from test_cli_write import NEW_RULE, STUB  # noqa: E402


class Minimal(CliEnv):
    def rfile(self):
        with open(os.path.join(self.pdir, "rules", "r.yml")) as fh:
            return fh.read()

    def disk_keys(self):
        doc = yaml.safe_load(self.rfile())
        return next(r for r in doc["rules"] if r["id"] == "disk")

    def test_set_changes_only_the_requested_key_in_the_file(self):
        before = self.rfile().splitlines()
        rc, out, err = self.run_cli("rule", "set", "disk", "for=3m")
        self.assertEqual(rc, 0, err)
        diff = [ln for ln in difflib.unified_diff(before, self.rfile().splitlines(), lineterm="", n=0) if not ln.startswith(("---", "+++", "@@"))]
        # (the writer may drop the blank first line of the fixture; that is not a key change)
        self.assertEqual([ln for ln in diff if ln.strip() not in ("-", "+")], ["+    for: 3m"])
        self.assertIn("for=3m (str)", out)

    def test_copy_keeps_the_minimal_shape(self):
        src = self.disk_keys()
        self.assertEqual(self.run_cli("rule", "copy", "disk", "disk2")[0], 0)
        doc = yaml.safe_load(self.rfile())
        cp = next(r for r in doc["rules"] if r["id"] == "disk2")
        self.assertEqual(set(cp), set(src) | {"enable"})
        self.assertIs(cp["enable"], False)
        self.assertEqual(self.run_cli("rule", "copy", "disk", "disk3", "--enable")[0], 0)
        cp = next(r for r in yaml.safe_load(self.rfile())["rules"] if r["id"] == "disk3")
        self.assertEqual(set(cp), set(src))                      # enable == default -> not written

    def test_edit_opens_the_stored_text_not_the_resolved_one(self):
        seen = []

        def ed(text, suffix=".yml"):
            seen.append(text)
            return text
        with mock.patch.object(cli_write, "_edit_text", ed):
            self.assertEqual(self.run_cli("rule", "edit", "disk")[0], 0)
        self.assertNotIn("hysteresis", seen[0])
        self.assertNotIn("drop_labels", seen[0])
        self.assertIn("levels", seen[0])


class EditStale(CliEnv):
    def test_changed_while_editing_aborts_unless_forced(self):
        def ed(text, suffix=".yml"):
            service.rule_save(self.ctx(), dict(service.rule(self.ctx(), "disk")["rule"], title="Changed elsewhere"), orig_id="disk")
            return text.replace("title: Disk used", "title: Mine")
        with mock.patch.object(cli_write, "_edit_text", ed):
            rc, out, err = self.run_cli("rule", "edit", "disk")
        self.assertEqual(rc, 2)
        self.assertIn("changed while you were editing", err)
        self.assertEqual(service.rule(self.ctx(), "disk")["rule"]["title"], "Changed elsewhere")
        with mock.patch.object(cli_write, "_edit_text", ed):
            rc, out, err = self.run_cli("rule", "edit", "disk", "--force")
        self.assertEqual(rc, 0, err)


class Scalars(CliEnv):
    def test_parse_pairs_yaml_surprises(self):
        notes = []
        pairs = dict(cli_write._parse_pairs(["a=10:30", "b=0123", "c=1.5", "d=yes", "e:=on", "f=07"], "t", notes=notes))
        self.assertEqual(pairs, {"a": "10:30", "b": "0123", "c": 1.5, "d": True, "e": "on", "f": "07"})
        self.assertEqual(len(notes), 3)
        strs = cli_write._parse_pairs(["a=5", "b=true"], "t", as_str=True)
        self.assertEqual(strs, [("a", "5"), ("b", "true")])

    def test_config_set_prints_the_parsed_result(self):
        rc, out, err = self.run_cli("config", "set", "flapping.max_reopens=5")
        self.assertEqual(rc, 0, err)
        self.assertIn("flapping.max_reopens=5 (int)", out)
        rc, out, err = self.run_cli("rule", "set", "disk", "title:=5")
        self.assertEqual(rc, 0, err)
        self.assertIn("title=5 (str)", out)
        self.assertEqual(service.rule(self.ctx(), "disk")["rule"]["title"], "5")
        rc, out, err = self.run_cli("rule", "set", "disk", "--str", "title=7")
        self.assertIn("title=7 (str)", out)
        rc, out, err = self.run_cli("rule", "set", "disk", "title=10:30")
        self.assertIn("title=10:30 (str)", out)
        self.assertIn("note:", out)

    def test_set_flags_are_hoisted_before_the_positionals(self):
        from alm import cli
        self.assertEqual(cli._hoist_set_flags(["rule", "set", "disk", "--str", "title=7", "x=1"]), ["rule", "set", "--str", "disk", "title=7", "x=1"])
        self.assertEqual(cli._hoist_set_flags(["rule", "set", "disk", "a=1", "--unset", "b"]), ["rule", "set", "--unset", "b", "disk", "a=1"])
        self.assertEqual(cli._hoist_set_flags(["alert", "ls", "--str"]), ["alert", "ls", "--str"])

    def test_config_unset_unknown_key_is_not_found_and_writes_nothing(self):
        path = os.path.join(self.pdir, "main.yml")
        with open(path) as fh:
            before = fh.read()
        rc, out, err = self.run_cli("config", "unset", "nope.deep")
        self.assertEqual(rc, 2)
        self.assertIn("not found", err)
        rc, out, err = self.run_cli("config", "unset", "flapping.max_reopens", "nope.deep")
        self.assertEqual(rc, 2)
        with open(path) as fh:
            self.assertEqual(fh.read(), before)


class LevelsKeys(CliEnv):
    def levels(self):
        return {float(k): v for k, v in service.rule(self.ctx(), "disk")["rule"]["levels"].items()}

    def test_dotted_levels_keys(self):
        rc, out, err = self.run_cli("rule", "set", "disk", "levels.90=warning")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.levels(), {70.0: "warning", 90.0: "warning"})
        rc, out, err = self.run_cli("rule", "set", "disk", "--unset", "levels.70")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.levels(), {90.0: "warning"})
        rc, out, err = self.run_cli("rule", "set", "disk", "levels.95.5=critical")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.levels(), {90.0: "warning", 95.5: "critical"})
        rc, out, err = self.run_cli("rule", "set", "disk", 'levels."97.5"=critical')
        self.assertEqual(rc, 0, err)
        self.assertIn(97.5, self.levels())
        rc, out, err = self.run_cli("rule", "set", "disk", "levels={50: warning, 99: critical}")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.levels(), {50.0: "warning", 99.0: "critical"})

    def test_set_path_refuses_scalar_to_mapping(self):
        d = {}
        cli_write._set_path(d, "a", 1)
        with self.assertRaises(Exception) as cm:
            cli_write._set_path(d, "a.b", 2)
        self.assertIn("not a mapping", str(cm.exception))
        self.assertEqual(d, {"a": 1})
        self.assertEqual(self.run_cli("rule", "set", "disk", "for=2m", "for.x=1")[0], 3)

    def test_split_key(self):
        self.assertEqual(cli_write._split_key("levels.95.5"), ["levels", "95.5"])
        self.assertEqual(cli_write._split_key('levels."95.5"'), ["levels", "95.5"])
        self.assertEqual(cli_write._split_key("a\\.b.c"), ["a.b", "c"])
        self.assertEqual(cli_write._split_key("notify.default"), ["notify", "default"])


class GroupRefs(CliEnv):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.run_cli("rule", "set", "disk", "groups=G2")[0], 0)

    def groups(self):
        return list(self.ctx().project().datasources)

    def test_rm_lists_referencing_rules_and_needs_force(self):
        rc, out, _ = self.run_cli("endpoint", "group", "rm", "G2")
        self.assertEqual(rc, 0)
        self.assertIn("disk", out)
        self.assertIn("--force", out)
        rc, d, _ = self.j("endpoint", "group", "rm", "G2")
        self.assertEqual(d["rules"], ["disk"])
        rc, out, err = self.run_cli("endpoint", "group", "rm", "G2", "--yes")
        self.assertEqual(rc, 2)
        self.assertIn("disk", err)
        self.assertIn("G2", self.groups())
        rc, out, err = self.run_cli("endpoint", "group", "rm", "G2", "--yes", "--force")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("G2", self.groups())

    def test_rename_needs_force(self):
        rc, out, err = self.run_cli("endpoint", "group", "set", "G2", "--rename", "G2b")
        self.assertEqual(rc, 2)
        self.assertIn("disk", err)
        self.assertIn("G2", self.groups())
        rc, out, err = self.run_cli("endpoint", "group", "set", "G2", "--rename", "G2b", "--force")
        self.assertEqual(rc, 0, err)
        self.assertIn("G2b", self.groups())
        self.assertIn("disk", out)


class SendTest(CliEnv):
    def setUp(self):
        super().setUp()
        self.run_cli("rule", "add", "-f", "-", stdin=NEW_RULE)
        self.calls = []

    def test_exit_is_nonzero_when_any_receiver_failed(self):
        def fake(inst, cfg, text, timeout=(5, 10)):
            self.calls.append(cfg.get("chat_id") if isinstance(cfg, dict) else cfg)
            return SendResult(len(self.calls) == 1, "ok" if len(self.calls) == 1 else "boom")
        with mock.patch(STUB, fake):
            rc, out, err = self.run_cli("rule", "send-test", "mem-used", "--to", "escalate")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(rc, 2)
        self.assertIn("sent", out)
        self.assertIn("FAILED", out)

    def test_most_severe_band_is_picked_by_rank_then_extremity(self):
        pick = cli_write._band_rank_pick
        self.assertEqual(pick([["a", "critical", "a"], ["b", "warning", "b"]]), "a")
        self.assertEqual(pick([["80", "critical", ""], ["95", "critical", ""], ["99", "warning", ""]]), "95")
        self.assertIsNone(pick([]))


class ExitCodes(CliEnv):
    def test_state_reset_dry_run_unknown_rule_fails_like_the_real_run(self):
        self.assertEqual(self.run_cli("state", "reset", "--rule", "ghost")[0], 2)
        self.assertEqual(self.run_cli("state", "reset", "--rule", "ghost", "--yes")[0], 2)
        self.assertEqual(self.run_cli("state", "reset", "--rule", "disk")[0], 0)

    def test_add_validation_is_3_conflict_is_2(self):
        bad = "id: bad\ntitle: Bad\nquery: q\nnotify: {default: nope}\nlevels: {1: warning}\n"
        self.assertEqual(self.run_cli("rule", "add", "-f", "-", stdin=bad)[0], 3)
        self.assertEqual(self.run_cli("rule", "add", "-f", "-", stdin=NEW_RULE)[0], 0)
        self.assertEqual(self.run_cli("rule", "add", "-f", "-", stdin=NEW_RULE)[0], 2)
        self.assertEqual(self.run_cli("rule", "import", "-", stdin="rules:\n  - {id: bad1, title: x, query: q, notify: {default: nope}, levels: {1: warning}}\n")[0], 3)
        self.assertEqual(self.run_cli("rule", "set", "disk", "for=banana")[0], 3)


class ConfigDiff(CliEnv):
    def test_diff_uses_the_backup_of_the_same_source_path(self):
        self.assertEqual(self.run_cli("rule", "set", "disk", "for=3m")[0], 0)
        bk = os.path.join(self.pdir, ".backup")
        self.assertTrue(any(n.startswith("r.yml.") for n in os.listdir(bk)))
        with open(os.path.join(bk, "r.yml.29990101-000000.abcdef"), "w") as fh:        # another r.yml (other directory), sorts last
            fh.write("# some other file\n")
        rc, d, err = self.j("config", "diff")
        self.assertEqual(rc, 0, err)
        txt = d["diff"]["rules/r.yml"]
        self.assertNotIn("abcdef", txt)
        self.assertIn("+    for: 3m", txt)


if __name__ == "__main__":
    unittest.main()
