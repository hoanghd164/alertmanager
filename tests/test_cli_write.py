"""CLI write commands (alm/cli_write.py): rule / notify / endpoint / config / silence. Every command goes through cli.main(argv)."""
from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

import yaml  # noqa: E402

from alm import cli_write, service  # noqa: E402
from alm.channels.base import SendResult  # noqa: E402
from test_cli import CliEnv  # noqa: E402

NEW_RULE = """
id: mem-used
title: Memory used
query: mem_used_pct
levels: {80: warning, 95: critical}
unit: '%'
for: 2m
notify: {default: team}
"""


def rule_ids(env):
    return [r["id"] for r in service.rules(env.ctx())]


class RuleWrite(CliEnv):
    def test_add_from_stdin_then_conflict(self):
        rc, out, err = self.run_cli("rule", "add", "-f", "-", stdin=NEW_RULE)
        self.assertEqual(rc, 0, err)
        self.assertIn("rule mem-used created in", out)
        self.assertIn("mem-used", rule_ids(self))
        rc, out, err = self.run_cli("rule", "add", "-f", "-", stdin=NEW_RULE)
        self.assertEqual(rc, 2)
        self.assertIn("already exists", out + err)

    def test_add_list_and_rules_key(self):
        text = "rules:\n  - {id: a1, title: A1, query: q1, levels: {5: warning}, unit: x, notify: {default: team}}\n" \
               "  - {id: a2, title: A2, query: q2, levels: {5: warning}, unit: x, notify: {default: team}}\n"
        rc, out, err = self.run_cli("rule", "add", "-f", "-", stdin=text)
        self.assertEqual(rc, 0, err)
        self.assertTrue({"a1", "a2"} <= set(rule_ids(self)))

    def test_add_invalid_rule_is_refused_and_nothing_written(self):
        before = rule_ids(self)
        rc, out, err = self.run_cli("rule", "add", "-f", "-", stdin="id: bad\ntitle: Bad\nquery: q\nnotify: {default: nope}\nlevels: {1: warning}\n")
        self.assertEqual(rc, 3)
        self.assertEqual(rule_ids(self), before)
        rc, _, err = self.run_cli("rule", "add", "-f", "-", stdin="a: [1")
        self.assertEqual(rc, 3)
        self.assertIn("YAML", err)
        rc, _, err = self.run_cli("rule", "add", "-f", os.path.join(self.tmp, "missing.yml"))
        self.assertEqual(rc, 3)

    def test_set_changes_fields_nested_and_unset(self):
        rc, out, err = self.run_cli("rule", "set", "disk", "for=3m", "levels={60: warning, 95: critical}", "notify.default=escalate")
        self.assertEqual(rc, 0, err)
        self.assertIn("rule disk updated", out)
        d = service.rule(self.ctx(), "disk")["rule"]
        self.assertEqual(d["for"], "3m")
        self.assertEqual({str(k): v for k, v in d["levels"].items()}, {"60": "warning", "95": "critical"})
        self.assertEqual(d["notify"]["default"], "escalate")
        rc, out, err = self.run_cli("rule", "set", "disk", "--unset", "message")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("Disk {{ value }}", json.dumps(service.rule(self.ctx(), "disk")["rule"]))

    def test_set_can_rename_and_a_depended_on_rule_cannot(self):
        rc, out, err = self.run_cli("rule", "set", "disk", "id=disk-renamed")
        self.assertEqual(rc, 0, err)
        self.assertIn("disk-renamed", rule_ids(self))
        self.assertNotIn("disk", rule_ids(self))
        rc, out, err = self.run_cli("rule", "set", "node-down", "id=nd2")                 # `child` depends on it
        self.assertEqual(rc, 2)
        self.assertIn("child", err)
        self.assertIn("node-down", rule_ids(self))

    def test_set_refuses_bad_values_and_leaves_the_file(self):
        before = service.rule(self.ctx(), "disk")["rule"]
        rc, out, err = self.run_cli("rule", "set", "disk", "for=banana")
        self.assertIn(rc, (2, 3))
        self.assertEqual(service.rule(self.ctx(), "disk")["rule"], before)
        self.assertEqual(self.run_cli("rule", "set", "disk", "novalue")[0], 3)
        self.assertEqual(self.run_cli("rule", "set", "disk")[0], 3)
        self.assertEqual(self.run_cli("rule", "set", "ghost", "for=1m")[0], 2)
        self.assertEqual(self.run_cli("rule", "set", "disk", "--unset", "nope")[0], 2)

    def test_enable_disable(self):
        rc, out, _ = self.run_cli("rule", "disable", "disk")
        self.assertEqual((rc, out.strip()), (0, "rule disk disabled"))
        self.assertFalse(next(r for r in service.rules(self.ctx()) if r["id"] == "disk")["enable"])
        rc, out, _ = self.run_cli("rule", "enable", "disk")
        self.assertEqual((rc, out.strip()), (0, "rule disk enabled"))
        self.assertTrue(next(r for r in service.rules(self.ctx()) if r["id"] == "disk")["enable"])
        self.assertEqual(self.run_cli("rule", "enable", "ghost")[0], 2)

    def test_rm_is_a_dry_run_until_yes_and_respects_dependents(self):
        rc, out, _ = self.run_cli("rule", "rm", "disk")
        self.assertEqual(rc, 0)
        self.assertIn("DRY RUN", out)
        self.assertIn("disk", rule_ids(self))
        rc, out, _ = self.run_cli("rule", "rm", "disk", "--yes")
        self.assertEqual(rc, 0)
        self.assertIn("rule disk deleted", out)
        self.assertNotIn("disk", rule_ids(self))
        rc, out, err = self.run_cli("rule", "rm", "node-down", "--yes")          # `child` depends on it
        self.assertEqual(rc, 2)
        self.assertIn("child", err)
        self.assertIn("node-down", rule_ids(self))
        rc, out, _ = self.run_cli("rule", "rm", "node-down")
        self.assertIn("child", out)
        self.assertEqual(self.run_cli("rule", "rm", "ghost", "--yes")[0], 2)

    def test_copy_is_disabled_by_default(self):
        rc, out, err = self.run_cli("rule", "copy", "disk", "disk2")
        self.assertEqual(rc, 0, err)
        self.assertIn("disabled", out)
        self.assertFalse(next(r for r in service.rules(self.ctx()) if r["id"] == "disk2")["enable"])
        rc, out, err = self.run_cli("rule", "copy", "disk", "disk3", "--enable")
        self.assertEqual(rc, 0, err)
        self.assertTrue(next(r for r in service.rules(self.ctx()) if r["id"] == "disk3")["enable"])
        self.assertEqual(self.run_cli("rule", "copy", "disk", "disk2")[0], 2)            # id taken
        self.assertEqual(self.run_cli("rule", "copy", "ghost", "x")[0], 2)

    def test_import_skips_existing_unless_overwrite(self):
        text = "rules:\n  - {id: disk, title: Disk used NEW, query: disk_used, levels: {70: warning}, unit: '%', notify: {default: team}}\n" \
               "  - {id: brand-new, title: Brand new, query: bq, levels: {1: warning}, unit: x, notify: {default: team}}\n"
        rc, out, err = self.run_cli("rule", "import", "-", stdin=text)
        self.assertEqual(rc, 0, err)
        self.assertIn("imported 1, skipped 1", out)
        self.assertEqual(service.rule(self.ctx(), "disk")["rule"]["title"], "Disk used")
        rc, out, err = self.run_cli("rule", "import", "-", "--overwrite", stdin=text)
        self.assertEqual(rc, 0, err)
        self.assertEqual(service.rule(self.ctx(), "disk")["rule"]["title"], "Disk used NEW")
        rc, out, err = self.run_cli("rule", "import", "-", stdin="rules:\n  - {id: bad1, title: x, query: q, notify: {default: nope}, levels: {1: warning}}\n")
        self.assertEqual(rc, 3)
        self.assertIn("bad1", out)
        self.assertEqual(self.run_cli("rule", "import", "-", stdin="just text")[0], 3)

    def test_export_all_some_file_and_roundtrip(self):
        rc, out, _ = self.run_cli("rule", "export")
        self.assertEqual(rc, 0)
        doc = yaml.safe_load(out)
        self.assertEqual([r["id"] for r in doc["rules"]], ["disk", "node-down", "child"])
        rc, out, _ = self.run_cli("rule", "export", "disk")
        self.assertEqual([r["id"] for r in yaml.safe_load(out)["rules"]], ["disk"])
        self.assertEqual(self.run_cli("rule", "export", "ghost")[0], 2)
        path = os.path.join(self.tmp, "rules-export.yml")
        rc, out, _ = self.run_cli("rule", "export", "disk", "-o", path)
        self.assertEqual(rc, 0)
        self.assertIn("1 rule(s) written", out)
        self.assertEqual(self.run_cli("rule", "export", "disk", "-o", path)[0], 3)       # exists
        self.assertEqual(self.run_cli("rule", "export", "disk", "-o", path, "--force")[0], 0)
        # the exported file imports back (into a project where the id was removed)
        self.assertEqual(self.run_cli("rule", "rm", "disk", "--yes")[0], 0)
        rc, out, _ = self.run_cli("rule", "import", path)
        self.assertEqual(rc, 0)
        self.assertIn("disk", rule_ids(self))

    def test_edit_uses_the_editor_and_validates(self):
        def edited(text, suffix=".yml"):
            return text.replace("title: Disk used", "title: Disk used EDITED")
        with mock.patch.object(cli_write, "_edit_text", edited):
            rc, out, err = self.run_cli("rule", "edit", "disk")
        self.assertEqual(rc, 0, err)
        self.assertEqual(service.rule(self.ctx(), "disk")["rule"]["title"], "Disk used EDITED")
        with mock.patch.object(cli_write, "_edit_text", lambda text, suffix=".yml": text):
            rc, out, _ = self.run_cli("rule", "edit", "disk")
        self.assertIn("no changes", out)
        with mock.patch.object(cli_write, "_edit_text", lambda text, suffix=".yml": "id: disk\ntitle: x\nquery: q\nlevels: [oops\n"):
            rc, out, err = self.run_cli("rule", "edit", "disk")
        self.assertEqual(rc, 3)
        self.assertEqual(service.rule(self.ctx(), "disk")["rule"]["title"], "Disk used EDITED")
        with mock.patch.dict(os.environ, {"EDITOR": "", "VISUAL": ""}):
            rc, out, err = self.run_cli("rule", "edit", "disk")
        self.assertEqual(rc, 3)
        self.assertIn("EDITOR", err)

    def test_json_output(self):
        rc, d, _ = self.j("rule", "set", "disk", "for=4m")
        self.assertEqual((rc, d["id"]), (0, "disk"))
        rc, d, _ = self.j("rule", "rm", "disk")
        self.assertTrue(d["dry_run"])


STUB = "alm.channels.telegram.TelegramChannel.send"


class RuleSendTest(CliEnv):
    """`rule send-test`: a sample alert of the rule is delivered on request, even with send_msg false."""

    def setUp(self):
        super().setUp()
        self.run_cli("rule", "add", "-f", "-", stdin=NEW_RULE)
        self.sent = []

        def fake(inst, cfg, text, timeout=(5, 10)):
            self.sent.append(text)
            return SendResult(True, "ok")
        p = mock.patch(STUB, fake)
        p.start()
        self.addCleanup(p.stop)

    def test_preview_sends_nothing(self):
        rc, out, err = self.run_cli("rule", "send-test", "mem-used", "--preview")
        self.assertEqual(rc, 0, err)
        self.assertIn("Memory used", out)
        self.assertIn("preview only", out)
        self.assertEqual(self.sent, [])

    def test_send_is_delivered_with_test_prefix_even_if_send_msg_false(self):
        rc, out, err = self.run_cli("rule", "send-test", "mem-used", "--to", "team")
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0].startswith("[TEST] "))
        self.assertIn("Memory used", self.sent[0])
        self.assertIn("Critical", self.sent[0])            # default band = most severe

    def test_resolved_kind_shows_duration(self):
        rc, out, err = self.run_cli("rule", "send-test", "mem-used", "--to", "team", "--kind", "resolved")
        self.assertEqual(rc, 0, err)
        self.assertIn("Resolved", self.sent[0])
        self.assertIn("Duration: ", self.sent[0])
        self.assertTrue(self.sent[0].startswith("[TEST] "))
        rc, out, err = self.run_cli("rule", "send-test", "mem-used", "--preview")
        self.assertNotIn("Duration", out)

    def test_band_and_errors(self):
        rc, out, err = self.run_cli("rule", "send-test", "mem-used", "--to", "team", "--band", "80")
        self.assertEqual(rc, 0, err)
        self.assertIn("Warning", self.sent[0])
        rc, out, err = self.run_cli("rule", "send-test", "mem-used", "--to", "team", "--band", "50")
        self.assertEqual(rc, 3)
        rc, out, err = self.run_cli("rule", "send-test", "mem-used", "--to", "nobody")
        self.assertNotEqual(rc, 0)
        rc, out, err = self.run_cli("rule", "send-test", "does-not-exist", "--preview")
        self.assertNotEqual(rc, 0)
        self.assertEqual(len(self.sent), 1)


class NotifyWrite(CliEnv):
    def notify(self):
        return service.notify_get(self.ctx())

    def test_add_bot_token_from_stdin_is_never_printed(self):
        tok = "222222:ZYXWVUTSRQPONMLKJIHGFEDC"
        rc, out, err = self.run_cli("notify", "add", "bot", "tg2", "--token-stdin", stdin=tok + "\n")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("ZYXWVUTSRQPONMLKJIHGFEDC", out + err)
        self.assertIn("tg2", self.notify()["channels"])
        rc, out, _ = self.run_cli("notify", "list")
        self.assertNotIn("ZYXWVUTSRQPONMLKJIHGFEDC", out)
        self.assertEqual(self.run_cli("notify", "add", "bot", "tg2", "--token-stdin", stdin=tok + "\n")[0], 2)      # exists
        self.assertEqual(self.run_cli("notify", "add", "bot", "tg3", "--token-stdin", stdin="\n")[0], 3)            # empty token

    def test_bot_set_keeps_the_token_when_not_given(self):
        rc, out, err = self.run_cli("notify", "set", "bot", "tg", "--proxy", "none")
        self.assertEqual(rc, 0, err)
        raw = self.ctx().project().notify.to_dict()["channels"]["tg"]
        self.assertEqual(raw["proxy"], "none")
        self.assertEqual(raw["bot_token"], "123456:ABCDEFGHIJKLMNOPQRSTUVWX")

    def test_receiver_add_set_rename_rm(self):
        rc, out, err = self.run_cli("notify", "add", "receiver", "dev", "--bot", "tg", "--chat-id", "-1003", "--topic-id", "7")
        self.assertEqual(rc, 0, err)
        r = self.notify()["receivers"]["dev"]
        self.assertEqual((r["channel"], r["chat_id"], r["topic_id"]), ("tg", -1003, 7))
        rc, out, err = self.run_cli("notify", "set", "receiver", "dev", "--chat-id", "-1004", "--topic-id", "")
        self.assertEqual(rc, 0, err)
        r = self.notify()["receivers"]["dev"]
        self.assertEqual(r["chat_id"], -1004)
        self.assertNotIn("topic_id", r)
        rc, out, err = self.run_cli("notify", "set", "receiver", "dev", "--rename", "dev2")
        self.assertEqual(rc, 0, err)
        self.assertIn("dev2", self.notify()["receivers"])
        self.assertNotIn("dev", self.notify()["receivers"])
        rc, out, _ = self.run_cli("notify", "rm", "receiver", "dev2")
        self.assertIn("DRY RUN", out)
        self.assertIn("dev2", self.notify()["receivers"])
        rc, out, _ = self.run_cli("notify", "rm", "receiver", "dev2", "--yes")
        self.assertEqual(rc, 0)
        self.assertNotIn("dev2", self.notify()["receivers"])

    def test_receiver_needs_bot_and_chat(self):
        self.assertEqual(self.run_cli("notify", "add", "receiver", "x", "--chat-id", "-1")[0], 3)
        self.assertEqual(self.run_cli("notify", "add", "receiver", "x", "--bot", "tg")[0], 3)
        rc, _, err = self.run_cli("notify", "add", "receiver", "x", "--bot", "tg", "--chat-id", "abc")
        self.assertEqual(rc, 3)
        self.assertEqual(self.run_cli("notify", "add", "receiver", "x", "--bot", "ghost", "--chat-id", "-1")[0], 3)      # lint: unknown bot

    def test_group_and_contact(self):
        rc, out, err = self.run_cli("notify", "add", "group", "everyone", "--members", "ops", "boss")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.notify()["groups"]["everyone"], ["ops", "boss"])
        rc, out, err = self.run_cli("notify", "set", "group", "everyone", "--members", "ops,team")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.notify()["groups"]["everyone"], ["ops", "team"])
        self.assertEqual(self.run_cli("notify", "add", "group", "empty")[0], 3)
        rc, out, err = self.run_cli("notify", "add", "contact", "alice", "--value", "@alice")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.notify()["contacts"]["alice"], "@alice")
        self.assertEqual(self.run_cli("notify", "add", "contact", "bob")[0], 3)
        rc, out, _ = self.run_cli("notify", "rm", "contact", "alice", "--yes")
        self.assertEqual(rc, 0)
        self.assertNotIn("alice", self.notify()["contacts"])

    def test_rm_in_use_is_refused(self):
        rc, out, err = self.run_cli("notify", "rm", "group", "team", "--yes")          # rule `disk` routes to it
        self.assertEqual(rc, 2)
        self.assertIn("in use", err)
        self.assertIn("team", self.notify()["groups"])
        rc, out, _ = self.run_cli("notify", "rm", "group", "team")
        self.assertIn("in use by", out)
        self.assertEqual(self.run_cli("notify", "rm", "receiver", "ghost", "--yes")[0], 2)

    def test_check_bot(self):
        with mock.patch("alm.channels.telegram.getMe", lambda cfg, settings=None, *a, **k: SendResult(True, "ok @alm_test_bot")):
            rc, out, _ = self.run_cli("notify", "check", "tg")
        self.assertEqual(rc, 0)
        self.assertIn("ok", out)
        with mock.patch("alm.channels.telegram.getMe", lambda cfg, settings=None, *a, **k: SendResult(False, "401 Unauthorized")):
            rc, out, _ = self.run_cli("notify", "check", "tg")
        self.assertEqual(rc, 2)
        self.assertIn("401", out)
        self.assertEqual(self.run_cli("notify", "check", "ghost")[0], 2)


class EndpointWrite(CliEnv):
    def groups(self):
        return {g: [sp.addr for sp in specs] for g, specs in self.ctx().project().datasources.items()}

    def test_group_add_set_rm(self):
        rc, out, err = self.run_cli("endpoint", "group", "add", "G3", "10.0.3.1:9090", "10.0.3.2:9090", "--canary", "count(up)")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.groups()["G3"], ["10.0.3.1:9090", "10.0.3.2:9090"])
        self.assertEqual(self.ctx().project().canary["G3"], ["count(up)"])
        self.assertEqual(self.run_cli("endpoint", "group", "add", "G3", "10.0.3.9:9090")[0], 2)           # exists
        rc, out, err = self.run_cli("endpoint", "group", "set", "G3", "--rename", "G3b")
        self.assertEqual(rc, 0, err)
        self.assertIn("G3b", self.groups())
        self.assertNotIn("G3", self.groups())
        self.assertEqual(self.ctx().project().canary.get("G3b"), ["count(up)"])          # canary carried over the rename
        rc, out, err = self.run_cli("endpoint", "group", "set", "G3b", "--canary", "count(up) > 0", "--canary", "vector(1)")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.ctx().project().canary["G3b"], ["count(up) > 0", "vector(1)"])
        rc, out, err = self.run_cli("endpoint", "group", "set", "G3b", "--no-canary")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("G3b", self.ctx().project().canary)
        self.assertEqual(self.run_cli("endpoint", "group", "set", "G3b")[0], 3)
        rc, out, _ = self.run_cli("endpoint", "group", "rm", "G3b")
        self.assertIn("DRY RUN", out)
        self.assertIn("G3b", self.groups())
        rc, out, _ = self.run_cli("endpoint", "group", "rm", "G3b", "--yes")
        self.assertEqual(rc, 0)
        self.assertNotIn("G3b", self.groups())
        self.assertEqual(self.run_cli("endpoint", "group", "rm", "ghost", "--yes")[0], 2)

    def test_endpoint_add_set_rm(self):
        rc, out, err = self.run_cli("endpoint", "add", "G2", "10.0.1.2:9090", "--priority", "5", "--note", "spare")
        self.assertEqual(rc, 0, err)
        sp = next(s for s in self.ctx().project().datasources["G2"] if s.addr == "10.0.1.2:9090")
        self.assertEqual((sp.priority, sp.note), (5, "spare"))
        self.assertEqual(self.run_cli("endpoint", "add", "G2", "10.0.1.2:9090")[0], 2)
        rc, out, err = self.run_cli("endpoint", "set", "G2", "10.0.1.2:9090", "--priority", "9", "--rename", "10.0.1.3:9090")
        self.assertEqual(rc, 0, err)
        sp = next(s for s in self.ctx().project().datasources["G2"] if s.addr == "10.0.1.3:9090")
        self.assertEqual((sp.priority, sp.note), (9, "spare"))                              # note kept
        rc, out, _ = self.run_cli("endpoint", "rm", "G2", "10.0.1.3:9090")
        self.assertIn("DRY RUN", out)
        self.assertIn("10.0.1.3:9090", self.groups()["G2"])
        rc, out, _ = self.run_cli("endpoint", "rm", "G2", "10.0.1.3:9090", "--yes")
        self.assertEqual(rc, 0)
        self.assertNotIn("10.0.1.3:9090", self.groups()["G2"])
        rc, out, err = self.run_cli("endpoint", "rm", "G2", "10.0.1.1:9090", "--yes")      # the last one
        self.assertEqual(rc, 2)
        self.assertIn("last endpoint", err)
        self.assertEqual(self.run_cli("endpoint", "add", "ghost", "h:1")[0], 2)
        self.assertEqual(self.run_cli("endpoint", "set", "G2", "h:1")[0], 2)


class ConfigWrite(CliEnv):
    def test_get_set_unset(self):
        rc, out, _ = self.run_cli("config", "get", "msg.send_msg")
        self.assertEqual((rc, out.strip()), (0, "False"))
        rc, out, err = self.run_cli("config", "set", "msg.send_msg=true", "flapping.max_reopens=5")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.run_cli("config", "get", "msg.send_msg")[1].strip(), "True")
        self.assertEqual(self.run_cli("config", "get", "flapping.max_reopens")[1].strip(), "5")
        rc, out, err = self.run_cli("config", "unset", "flapping.max_reopens")
        self.assertEqual(rc, 0, err)
        self.assertNotEqual(self.run_cli("config", "get", "flapping.max_reopens")[1].strip(), "5")      # built-in default is back
        rc, out, _ = self.run_cli("config", "get", "flapping")
        self.assertIn("window_seconds", out)
        rc, d, _ = self.j("config", "get", "msg")
        self.assertIn("send_msg", d)

    def test_bad_values_and_keys(self):
        rc, out, err = self.run_cli("config", "set", "interval=banana")
        self.assertIn(rc, (2, 3))
        self.assertEqual(self.run_cli("config", "set", "novalue")[0], 3)
        self.assertEqual(self.run_cli("config", "get", "no.such.key")[0], 2)
        self.assertEqual(self.run_cli("config", "set", "datasources=x")[0], 3)            # not a setting

    def test_console_options(self):
        rc, out, err = self.run_cli("config", "console", "--title", "Ops Alerts", "--language", "vi", "--theme", "dark")
        self.assertEqual(rc, 0, err)
        self.assertIn("Ops Alerts", out)
        rc, d, _ = self.j("config", "console")
        self.assertEqual((d["title"], d["language"], d["theme"]), ("Ops Alerts", "vi", "dark"))
        rc, _, err = self.run_cli("config", "console", "--theme", "pink")
        self.assertEqual(rc, 3)


class SilenceWrite(CliEnv):
    def make(self):
        rc, d, _ = self.j("silence", "add", "--rule", "disk", "--match", "host=a.*", "--for", "2h", "--reason", "work", "--by", "tester")
        self.assertEqual(rc, 0)
        return d["id"]

    def test_set_expire_preview(self):
        self.make_alerts()
        sid = self.make()
        rc, out, err = self.run_cli("silence", "set", sid, "--reason", "maintenance", "--for", "4h")
        self.assertEqual(rc, 0, err)
        s = next(x for x in service.silences(self.ctx()) if x["id"] == sid)
        self.assertEqual((s["reason"], s["rule"], s["match"]), ("maintenance", "disk", {"host": "a.*"}))
        self.assertGreater(s["remaining_s"], 3 * 3600)
        rc, out, err = self.run_cli("silence", "set", sid, "--match", "host=b.*")
        self.assertEqual(rc, 0, err)
        self.assertEqual(next(x for x in service.silences(self.ctx()) if x["id"] == sid)["match"], {"host": "b.*"})
        self.assertEqual(self.run_cli("silence", "set", sid, "--for", "1h", "--until", "2099-01-01")[0], 3)
        self.assertEqual(self.run_cli("silence", "set", "ghost", "--reason", "x")[0], 2)
        rc, out, _ = self.run_cli("silence", "preview", "--rule", "disk", "--match", "host=a")
        self.assertEqual(rc, 0)
        self.assertIn("matches 1 current series", out)
        self.assertEqual(self.run_cli("silence", "preview", "--rule", "(")[0], 3)
        rc, out, _ = self.run_cli("silence", "expire", sid)
        self.assertEqual((rc, out.strip()), (0, "silence %s expired" % sid))
        self.assertFalse(next(x for x in service.silences(self.ctx()) if x["id"] == sid)["active"])
        self.assertEqual(self.run_cli("silence", "expire", "ghost")[0], 2)


class Plumbing(unittest.TestCase):
    def test_parse_pairs_and_paths(self):
        pairs = cli_write._parse_pairs(["a.b=1", "c={x: 2}", "d=text", "e=[1, 2]"], "t")
        self.assertEqual(pairs, [("a.b", 1), ("c", {"x": 2}), ("d", "text"), ("e", [1, 2])])
        d = {}
        cli_write._set_path(d, "a.b.c", 1)
        cli_write._set_path(d, "a.b.d", 2)
        self.assertEqual(d, {"a": {"b": {"c": 1, "d": 2}}})
        self.assertTrue(cli_write._unset_path(d, "a.b.c"))
        self.assertFalse(cli_write._unset_path(d, "a.x.y"))
        self.assertEqual(d, {"a": {"b": {"d": 2}}})

    def test_migrate_command_is_gone(self):
        from alm import cli
        self.assertEqual(cli.main(["config", "migrate", "--from", "/x", "--to", "/y"]), 3)


if __name__ == "__main__":
    unittest.main()
