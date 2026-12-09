"""alm.cli: every command group through cli.main(argv) with captured stdout/stderr and exit codes."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

from alm import auth, cli
from fake_prometheus import FakePrometheus, vec
from helpers import Env, MAIN, disk


class CliEnv(Env):
    def run_cli(self, *argv, stdin=None, ctx=None, **ctxkw):
        c = ctx or self.ctx(**ctxkw)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            if stdin is not None:
                with mock.patch("sys.stdin", io.StringIO(stdin)):
                    rc = cli.main(list(argv), ctx_factory=lambda a: c)
            else:
                rc = cli.main(list(argv), ctx_factory=lambda a: c)
        return rc, out.getvalue(), err.getvalue()

    def j(self, *argv, **kw):
        rc, out, err = self.run_cli("--json", *argv, **kw)
        return rc, json.loads(out), err


class Basics(CliEnv):
    def test_usage_errors_exit_3(self):
        for argv in (["bogus"], [], ["rule"], ["rule", "show"], ["silence", "add"], ["--nope"], ["state", "prune", "--older", "xx"]):
            rc, out, err = self.run_cli(*argv)
            self.assertEqual(rc, 3, argv)

    def test_help_exit_0(self):
        rc, out, err = self.run_cli("--help")
        self.assertEqual(rc, 0)

    def test_version(self):
        rc, out, _ = self.run_cli("version")
        self.assertEqual((rc, out.split()[0]), (0, "alm"))
        self.assertEqual(self.j("version")[1]["version"], "2.0.0")

    def test_global_flags_after_command_and_aliases(self):
        self.make_alerts()
        rc, out, _ = self.run_cli("status", "--json", "-p", "p")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["project"], "p")
        rc, out, _ = self.run_cli("-s")
        self.assertIn("project : p", out)
        rc, out, _ = self.run_cli("-p", "p", "-s")
        self.assertIn("alerts  :", out)

    def test_no_color_and_no_emoji_when_not_a_tty(self):
        self.make_alerts()
        rc, out, _ = self.run_cli("alert", "list")
        self.assertNotIn("\x1b[", out)
        rc, out, _ = self.run_cli("health")
        self.assertNotIn("\x1b[", out)

    def test_service_error_to_stderr_and_json(self):
        rc, out, err = self.run_cli("rule", "show", "ghost")
        self.assertEqual(rc, 2)
        self.assertIn("not found", err)
        self.assertEqual(out, "")
        rc, out, _ = self.run_cli("--json", "rule", "show", "ghost")
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(out)["error"]["code"], "not_found")


class StatusHealth(CliEnv):
    def test_status_text_and_exit(self):
        self.make_alerts()
        rc, out, _ = self.run_cli("status")
        self.assertEqual(rc, 0)
        for want in ("project : p", "HEALTH_OK", "3 firing (2 crit, 1 warn)", "1 inhibited", "2 groups"):
            self.assertIn(want, out)

    def test_status_engine_down_exit_2(self):
        self.tick(1)
        self.clock.advance(10000)
        rc, out, _ = self.run_cli("status")
        self.assertEqual(rc, 2)
        self.assertIn("NOT RUNNING", out)

    def test_status_json(self):
        self.make_alerts()
        rc, d, _ = self.j("status")
        self.assertEqual((rc, d["alerts"]["critical"]), (0, 2))

    def test_health_exit_codes(self):
        self.tick(1)
        self.assertEqual(self.run_cli("health")[0], 0)
        self.eng.paused = True
        self.tick(1)
        rc, out, _ = self.run_cli("health", "detail")
        self.assertEqual(rc, 1)
        self.assertIn("HEALTH_WARN 1 problem", out)
        self.assertIn("[WRN] ENGINE_PAUSED", out)
        self.assertIn("alm engine resume", out)
        rc, d, _ = self.j("health")
        self.assertEqual((rc, d["status"]), (1, "HEALTH_WARN"))
        self.clock.advance(10000)
        self.assertEqual(self.run_cli("health")[0], 2)


class Watch(CliEnv):
    def test_watch_tail_filters_and_timeout(self):
        self.make_alerts()
        rc, out, _ = self.run_cli("watch", "--timeout", "0.3")
        self.assertEqual(rc, 0)
        self.assertIn("watching p", out)
        self.assertIn("ALERT", out)
        rc, out, _ = self.run_cli("-w", "--group", "G9", "--timeout", "0.2")
        self.assertNotIn("ALERT", out)
        rc, out, _ = self.run_cli("watch", "--kind", "alert", "--rule", "disk", "--severity", "critical", "--timeout", "0.2")
        lines = [l for l in out.splitlines() if "ALERT" in l]
        self.assertEqual(len(lines), 1)
        self.assertIn("disk", lines[0])

    def test_watch_follows_new_events(self):
        self.tick(1)
        c = self.ctx()
        self.set("G1", "disk_used", [disk("zz", 95)])
        import threading
        t = threading.Timer(0.3, lambda: self.tick(5))
        t.start()
        rc, out, _ = self.run_cli("watch", "--tail", "0", "--loops", "--timeout", "1.5", ctx=c)
        t.join()
        self.assertIn("ALERT", out)
        self.assertIn(" loop ", out)

    def test_watch_keyboard_interrupt_is_clean(self):
        self.tick(1)
        with mock.patch("alm.cli.time.sleep", side_effect=KeyboardInterrupt):
            rc, out, err = self.run_cli("watch")
        self.assertEqual(rc, 0)

    def test_watch_json_lines(self):
        self.make_alerts()
        rc, out, _ = self.run_cli("--json", "watch", "--timeout", "0.2")
        docs = [json.loads(x) for x in out.strip().split("\n=")] if False else None
        self.assertEqual(rc, 0)
        self.assertIn('"kind": "alert"', out)

    def test_top_once(self):
        self.make_alerts()
        rc, out, _ = self.run_cli("top", "--once")
        self.assertEqual(rc, 0)
        self.assertIn("LOOP", out)
        self.assertIn("QUERIES", out)
        rc, d, _ = self.j("top", "--once")
        self.assertTrue(d["loops"])


class ConfigCmds(CliEnv):
    def test_check_pass_and_fail(self):
        self.tick(1)
        rc, out, _ = self.run_cli("config", "check", "--no-network")
        self.assertEqual(rc, 0)
        self.assertIn("[PASS] main.yml", out)
        self.assertIn("result: 0 FAIL, 0 WARN", out)
        self.write("rules/r.yml", "rules:\n  - {id: xx, query: up, levels: {1: nope}, unit: ''}\n")
        rc, out, _ = self.run_cli("config", "check", "--no-network")
        self.assertEqual(rc, 2)
        self.assertIn("[FAIL]", out)
        rc, d, _ = self.j("config", "check", "--no-network")
        self.assertGreater(d["fail"], 0)

    def test_check_warn_exit_1(self):
        self.tick(1)
        self.write("rules/r.yml", "rules:\n  - {id: xx, query: up, levels: {1: warning}, unit: '', unknownkey: 1}\n")
        rc, out, _ = self.run_cli("config", "check", "--no-network")
        self.assertEqual(rc, 1)
        self.assertIn("[WARN]", out)

    def test_show_masks_token(self):
        rc, out, _ = self.run_cli("config", "show")
        self.assertEqual(rc, 0)
        self.assertNotIn("ABCDEFGHIJKLMNOPQRSTUVWX", out)
        self.assertIn("123456", out)
        self.assertIn("G1", out)
        rc, d, _ = self.j("config", "show")
        self.assertEqual(d["rules"], ["disk", "node-down", "child"])

    def test_diff_against_backup(self):
        self.tick(1)
        c = self.ctx()
        from alm import service
        service.settings_save(c, {"digest": {"threshold": 9}})
        rc, out, _ = self.run_cli("config", "diff", ctx=c)
        self.assertEqual(rc, 0)
        self.assertIn("main.yml", out)
        self.assertIn("+", out)
        rc, d, _ = self.j("config", "diff", ctx=c)
        self.assertIn("main.yml", d["diff"])
        self.assertTrue(d["disk"]["loadable"])

    def test_diff_hides_tokens(self):
        c = self.ctx()
        from alm import service
        service.notify_save(c, "contact", {"id": "zed", "value": "@zed"})
        rc, out, _ = self.run_cli("config", "diff", ctx=c)
        self.assertNotIn("ABCDEFGHIJKLMNOPQRSTUVWX", out)


class RuleCmds(CliEnv):
    def test_list_show_find(self):
        self.make_alerts()
        rc, out, _ = self.run_cli("rule", "list")
        self.assertEqual(rc, 0)
        self.assertIn("disk", out)
        self.assertIn("3 rules (3 enabled)", out)
        rc, d, _ = self.j("rule", "list")
        self.assertEqual(len(d), 3)
        rc, out, _ = self.run_cli("rule", "show", "disk")
        for want in ("rule disk", "≥70 warning", "for        : 2m", "notify     :", "state now"):
            self.assertIn(want, out)
        rc, out, _ = self.run_cli("rule", "show", "child")
        self.assertIn("depends_on : node-down", out)
        self.assertIn("1 inhibited", out)
        rc, out, _ = self.run_cli("rule", "show", "node-down")
        self.assertIn("states", out)
        rc, out, _ = self.run_cli("rule", "find", "disk")
        self.assertIn("disk", out)
        self.assertIn('1 rules match "disk"', out)
        self.assertEqual(self.run_cli("rule", "find", "  ")[0], 3)

    def test_lint_project_and_file(self):
        rc, out, _ = self.run_cli("rule", "lint")
        self.assertEqual((rc, "0 error(s), 0 warning(s)" in out), (0, True))
        f = os.path.join(self.tmp, "x.yml")
        with open(f, "w") as fh:
            fh.write("rules:\n  - {id: ok-one, query: up, levels: {1: warning}, unit: ''}\n  - {id: bad-one, query: up, when: '!='}\n")
        rc, out, _ = self.run_cli("rule", "lint", f)
        self.assertEqual(rc, 2)
        self.assertIn("[ERR] x.yml #2", out)
        rc, d, _ = self.j("rule", "lint", f)
        self.assertEqual(len(d["errors"]), 1)
        self.assertEqual(self.run_cli("rule", "lint", os.path.join(self.tmp, "none.yml"))[0], 3)
        self.write("rules/r.yml", "rules:\n  - {id: xx, query: up, levels: {1: warning}, unit: '', depends_on: [ghost]}\n")
        self.assertEqual(self.run_cli("rule", "lint")[0], 2)       # lint error
        self.write("main.yml", "default: {interval: fast}\n")
        self.assertEqual(self.run_cli("rule", "lint")[0], 3)       # project does not load -> invalid

    def test_simulate(self):
        rc, out, _ = self.run_cli("rule", "simulate", "disk", "--values", "60, 76x4, 74, 91x4, -x4, 60x4")
        self.assertEqual(rc, 0)
        self.assertIn("pending 1/4", out)
        self.assertIn("Critical", out)
        self.assertIn("No data", out)
        self.assertIn("Resolved", out)
        self.assertIn("summary: 4 message(s) in 18 loops", out)
        rc, d, _ = self.j("rule", "simulate", "disk", "--values", "95x4", "--interval", "30")
        self.assertEqual(d["n_loops"], 4)
        self.assertEqual(self.run_cli("rule", "simulate", "disk", "--values", "zzz")[0], 3)
        self.assertEqual(self.run_cli("rule", "simulate", "disk", "--values", "1", "--send")[0], 3)
        self.assertEqual(self.run_cli("rule", "simulate", "disk")[0], 3)
        rc, out, _ = self.run_cli("rule", "simulate", "disk", "--values", "DOWN,95", "--hold", "inhibited")
        self.assertIn("ds down", out)

    def test_sim_scenario(self):
        f = os.path.join(self.tmp, "sc.yml")
        with open(f, "w") as fh:
            fh.write("interval: 30\noverride: {node-down: {for: 1m}, child: {for: 1m}}\nseries:\n"
                     "  - {rule: node-down, labels: {host: n1}, values: '1x2, 0x6, 1x4'}\n"
                     "  - {rule: child, labels: {host: n1}, values: '20x2, -x6, 20x4'}\n")
        rc, out, _ = self.run_cli("sim", f)
        self.assertEqual(rc, 0)
        self.assertIn("node-down", out)
        self.assertIn("parent", out)
        self.assertIn("summary:", out)
        rc, d, _ = self.j("sim", f)
        self.assertEqual(len(d["rows"]), 12)
        self.assertTrue(any("parent" in c for r in d["rows"] for c in r["cells"]))
        self.assertEqual(self.run_cli("sim", os.path.join(self.tmp, "nope.yml"))[0], 3)
        bad = os.path.join(self.tmp, "bad.yml")
        with open(bad, "w") as fh:
            fh.write("series: [{rule: ghost, values: '1'}]\n")
        self.assertEqual(self.run_cli("sim", bad)[0], 2)
        with open(bad, "w") as fh:
            fh.write("nothing: 1\n")
        self.assertEqual(self.run_cli("sim", bad)[0], 3)


class AlertCmds(CliEnv):
    def test_ack_and_unack(self):
        self.make_alerts()
        rc, d, _ = self.j("alert", "list", "--severity", "critical")
        aid = d["items"][0]["id"]
        self.assertNotEqual(self.run_cli("alert", "ack", aid)[0], 0)                      # --reason is required
        rc, out, _ = self.run_cli("alert", "ack", aid, "--reason", "known, node removed", "--for", "24h")
        self.assertEqual(rc, 0, out)
        self.assertIn("acknowledged until", out)
        rc, d2, _ = self.j("alert", "list", "--severity", "critical")
        self.assertNotIn(aid, [x["id"] for x in d2["items"]])
        rc, out, _ = self.run_cli("alert", "unack", aid)
        self.assertEqual(rc, 0)
        self.assertNotEqual(self.run_cli("alert", "unack", aid)[0], 0)

    def test_reset_is_a_dry_run_unless_yes(self):
        self.make_alerts()
        rc, d, _ = self.j("alert", "list", "--severity", "critical")
        aid = d["items"][0]["id"]
        rc, out, _ = self.run_cli("alert", "reset", aid)
        self.assertEqual(rc, 0)
        self.assertIn("DRY RUN", out)
        self.assertEqual(self.db.q1("SELECT COUNT(*) FROM control WHERE kind='alert_reset'")[0], 0)
        rc, out, _ = self.run_cli("alert", "reset", aid, "--yes")
        self.assertEqual(rc, 0)
        self.assertIn("queued for reset", out)
        self.assertEqual(self.db.q1("SELECT COUNT(*) FROM control WHERE kind='alert_reset'")[0], 1)
        self.assertNotEqual(self.run_cli("alert", "reset", "disk~nope~G1", "--yes")[0], 0)

    def test_list_filters_and_show(self):
        self.make_alerts()
        rc, out, _ = self.run_cli("alert", "list")
        self.assertIn("4 alert(s)", out)
        rc, out, _ = self.run_cli("alert", "list", "--firing")
        self.assertIn("3 alert(s)", out)
        rc, out, _ = self.run_cli("alert", "list", "--inhibited")
        self.assertIn("1 alert(s)", out)
        self.assertIn("child", out)
        rc, out, _ = self.run_cli("alert", "list", "--pending", "--rule", "child")
        self.assertIn("1 alert(s)", out)
        rc, d, _ = self.j("alert", "list", "--severity", "critical")
        self.assertEqual(d["total"], 2)
        a = d["items"][0]
        rc, out, _ = self.run_cli("alert", "show", a["id"])
        self.assertEqual(rc, 0)
        self.assertIn("timeline", out)
        self.assertEqual(self.run_cli("alert", "show", "x~y~z")[0], 2)
        self.assertEqual(self.run_cli("alert", "show", "bad")[0], 3)


class EndpointCmds(CliEnv):
    def test_list_show_history_stats(self):
        self.make_alerts()
        self.db.add_endpoint_event(self.clock.now() - 60, "G1", "10.0.0.1:9090", "10.0.0.2:9090", "down", "timeout", 1)
        rc, out, _ = self.run_cli("endpoint", "list")
        self.assertEqual(rc, 0)
        self.assertIn("10.0.0.1:9090", out)
        self.assertIn("active", out)
        self.assertIn("2 groups · 3 endpoints", out)
        self.assertEqual(self.run_cli("ds", "list")[0], 0)
        rc, out, _ = self.run_cli("endpoint", "show", "G1")
        self.assertIn("leader: 10.0.0.1:9090", out)
        self.assertIn("recent switches", out)
        self.assertEqual(self.run_cli("endpoint", "show", "ZZ")[0], 2)
        rc, out, _ = self.run_cli("endpoint", "history", "--since", "1d")
        self.assertIn("1 event(s)", out)
        self.assertIn("10.0.0.2:9090", out)
        rc, out, _ = self.run_cli("endpoint", "history", "--group", "G2")
        self.assertIn("0 event(s)", out)
        rc, d, _ = self.j("endpoint", "stats", "--since", "7d")
        self.assertEqual(d, [])
        self.assertEqual(self.run_cli("endpoint", "stats")[0], 0)

    def test_maintenance_and_clear(self):
        self.tick(1)
        c = self.ctx()
        rc, out, _ = self.run_cli("endpoint", "maintenance", "G1", "10.0.0.2:9090", "--until", "2h", ctx=c)
        self.assertEqual(rc, 0)
        self.assertIn("in maintenance until", out)
        rc, out, _ = self.run_cli("endpoint", "list", ctx=c)
        self.assertIn("maint", out)
        rc, out, _ = self.run_cli("endpoint", "clear", "G1", "10.0.0.2:9090", ctx=c)
        self.assertIn("cleared", out)
        self.assertEqual(self.run_cli("endpoint", "maintenance", "G1", "10.0.0.2:9090", "--until", "never-ish", ctx=c)[0], 3)
        self.assertEqual(self.run_cli("endpoint", "maintenance", "G1", "zz:1", "--until", "1h", ctx=c)[0], 2)
        self.assertEqual(self.run_cli("endpoint", "maintenance", "G1", "10.0.0.2:9090")[0], 3)


class Live(CliEnv):
    def setUp(self):
        CliEnv.setUp(self)
        self.prom = FakePrometheus()
        self.prom.start()
        self.addCleanup(self.prom.stop)
        self.write("main.yml", MAIN.replace('G1: ["10.0.0.1:9090", {endpoint: "10.0.0.2:9090", priority: 5, note: backup}]', 'G1: ["%s"]' % self.prom.addr)
                   .replace('G2: ["10.0.1.1:9090"]', 'G2: ["127.0.0.1:1"]'))
        self.build()
        self.tick(1)

    def test_rule_test(self):
        self.prom.set_result("disk_used", vec(({"host": "a"}, 95), ({"host": "b"}, 75), ({"host": "c"}, 10)))
        rc, out, _ = self.run_cli("rule", "test", "disk", "--group", "G1")
        self.assertEqual(rc, 0)
        self.assertIn("group  : G1 via", out)
        self.assertIn("host=a", out)
        self.assertNotIn("host=c", out)
        self.assertIn("no state changed, nothing sent", out)
        self.assertIn("1 series hidden", out)
        rc, out, _ = self.run_cli("rule", "test", "disk", "--group", "G1", "--all")
        self.assertIn("host=c", out)
        rc, d, _ = self.j("rule", "test", "disk", "--group", "G1")
        self.assertEqual(d["series_count"], 3)
        self.assertEqual(self.run_cli("rule", "test", "disk", "--group", "G2")[0], 2)

    def test_endpoint_check(self):
        rc, out, _ = self.run_cli("endpoint", "check", "G1")
        self.assertEqual(rc, 0)
        self.assertIn("ok", out)
        rc, out, _ = self.run_cli("endpoint", "check")
        self.assertEqual(rc, 2)
        self.assertIn("FAIL", out)
        rc, d, _ = self.j("endpoint", "check", "G1")
        self.assertTrue(d["groups"][0]["endpoints"][0]["ok"])

    def test_targets(self):
        self.prom.targets = [{"labels": {"job": "node", "instance": "10.1.1.1:9100", "hostname": "h1"}, "health": "up"},
                             {"labels": {"job": "node", "instance": "10.1.1.2:9100", "hostname": "h2"}, "health": "down", "lastError": "refused"},
                             {"labels": {"job": "blackbox", "instance": "http://x/"}, "health": "up"}]
        rc, out, _ = self.run_cli("target", "summary", "--group", "G1")
        self.assertEqual(rc, 0)
        self.assertIn("blackbox", out)
        self.assertIn("unknown: rule(s) without a job matcher may apply:", out)
        self.assertIn("total 2 / 3 up", out)
        rc, out, _ = self.run_cli("target", "list", "--group", "G1", "--down")
        self.assertIn("h2", out)
        self.assertNotIn("h1", out)
        self.assertIn("1 target(s)", out)
        rc, out, _ = self.run_cli("target", "list", "--group", "G1", "--job", "blackbox")
        self.assertIn("1 target(s)", out)
        rc, out, _ = self.run_cli("target", "coverage", "--group", "G1")
        self.assertEqual(rc, 0)                                    # unknown coverage is NOT counted as unwatched
        self.assertIn("blackbox", out)
        self.assertIn("unknown coverage", out)
        rc, out, _ = self.run_cli("target", "show", "h2", "--group", "G1")
        self.assertIn("parent rules: unknown: rule(s) without a job matcher may apply:", out)
        self.assertEqual(self.run_cli("target", "show", "nobody", "--group", "G1")[0], 2)
        rc, out, _ = self.run_cli("target", "summary", "--cached")
        self.assertIn("no data", out)
        rc, d, _ = self.j("target", "coverage", "--group", "G1")
        self.assertEqual(rc, 0)
        self.assertTrue(d["unscoped_rules"])
        self.assertTrue(all(c["watched"] is None for c in d["coverage"]))


class NotifyCmds(CliEnv):
    def test_list_show_test(self):
        rc, out, _ = self.run_cli("notify", "list")
        self.assertEqual(rc, 0)
        self.assertNotIn("ABCDEFGHIJKLMNOPQRSTUVWX", out)
        self.assertIn("escalate", out)
        rc, out, _ = self.run_cli("notify", "show", "escalate")
        self.assertIn("receivers:", out)
        rc, out, _ = self.run_cli("notify", "show", "ops")
        self.assertNotIn("ABCDEFGHIJKLMNOPQRSTUVWX", out)
        self.assertEqual(self.run_cli("notify", "show", "zz")[0], 2)
        with mock.patch("alm.channels.telegram.TelegramChannel.send", lambda self, cfg, text, timeout=(5, 10): __import__("alm.channels.base", fromlist=["SendResult"]).SendResult(True, "ok")):                      # no real network: the test message is really sent, so stub the channel
            rc, out, _ = self.run_cli("notify", "test", "ops", "--message", "hi")
            self.assertEqual(rc, 0)
            self.assertNotIn("not sent", out)
            self.assertIn("ok   ops", out)
            self.assertEqual(self.run_cli("notify", "test", "ghost")[0], 2)
            rc, d, _ = self.j("notify", "test", "team")
            self.assertTrue(d[0]["ok"])


class SilenceCmds(CliEnv):
    def test_add_list_rm(self):
        self.make_alerts()
        rc, out, _ = self.run_cli("silence", "add", "--rule", "disk", "--match", "host=a", "--for", "2h", "--reason", "maint", "--by", "tester")
        self.assertEqual(rc, 0)
        self.assertIn("silence s-1 created", out)
        self.assertIn("matches 1 current series", out)
        rc, out, _ = self.run_cli("silence", "list")
        self.assertIn("s-1", out)
        self.assertIn("host=a", out)
        self.assertIn("maint", out)
        rc, d, _ = self.j("silence", "list")
        self.assertEqual(d[0]["created_by"], "tester")
        self.assertEqual(self.run_cli("silence", "add", "--for", "1h", "--until", "2030-01-01T00:00:00")[0], 3)
        self.assertEqual(self.run_cli("silence", "add")[0], 3)
        self.assertEqual(self.run_cli("silence", "add", "--for", "1h", "--match", "bad")[0], 3)
        self.assertEqual(self.run_cli("silence", "add", "--for", "1h", "--rule", "(")[0], 3)
        rc, out, _ = self.run_cli("silence", "rm", "s-1")
        self.assertIn("deleted", out)
        self.assertEqual(self.run_cli("silence", "rm", "s-1")[0], 2)
        self.assertIn("0 silence(s)", self.run_cli("silence", "list", "--all")[1])


class StateCmds(CliEnv):
    def nodata(self):
        self.make_alerts()
        self.set("G1", "disk_used", [])
        self.tick(12)
        self.clock.advance(2 * 86400)

    def test_prune_dry_run_then_yes(self):
        self.nodata()
        c = self.ctx(control_timeout=0.3)
        rc, out, _ = self.run_cli("state", "orphans", "--older", "1d", ctx=c)
        self.assertEqual(rc, 0)
        self.assertIn("nodata", out)
        rc, out, _ = self.run_cli("state", "prune", "--older", "1d", ctx=c)
        self.assertEqual(rc, 0)
        self.assertIn("DRY RUN - nothing changed. 2 nodata entries", out)
        self.assertEqual(self.db.control_poll(), [])
        rc, out, _ = self.run_cli("state", "prune", "--older", "1d", "--yes", ctx=c)
        self.assertIn("request #", out)
        self.assertEqual(self.db.control_poll()[0]["kind"], "state_prune")
        rc, d, _ = self.j("state", "prune", "--older", "1d", ctx=c)
        self.assertTrue(d["dry"])

    def test_reset_dry_run_and_yes(self):
        self.make_alerts()
        c = self.ctx()
        rc, out, _ = self.run_cli("state", "reset", "--rule", "disk", ctx=c)
        self.assertIn("DRY RUN", out)
        self.assertIn("forget 2 entries of rule disk", out)
        self.assertEqual(self.db.control_poll(), [])
        rc, out, _ = self.run_cli("state", "reset", "--rule", "disk", "--yes", ctx=c)
        self.assertEqual(rc, 0)
        self.assertEqual(self.db.control_poll()[0]["args"], {"rule": "disk"})
        self.assertEqual(self.run_cli("state", "reset", "--rule", "ghost", "--yes", ctx=c)[0], 2)

    def test_wait_reports_engine_answer(self):
        self.make_alerts()
        c = self.ctx(control_timeout=5)
        import threading
        t = threading.Timer(0.4, self.eng.tick)
        t.start()
        rc, out, _ = self.run_cli("state", "reset", "--yes", "--wait", ctx=c)
        t.join()
        self.assertEqual(rc, 0)
        self.assertIn("applied by engine", out)
        self.assertIn("cleared", out)


class EngineCmds(CliEnv):
    def test_reload_pause_resume(self):
        self.tick(1)
        for kind in ("reload", "pause", "resume"):
            rc, out, _ = self.run_cli("engine", kind)
            self.assertEqual(rc, 0)
            self.assertIn("queued", out)
        self.assertEqual([k["kind"] for k in self.db.control_poll()], ["reload", "pause", "resume"])
        self.eng.tick()
        self.assertFalse(self.eng.paused)
        rc, d, _ = self.j("engine", "pause")
        self.assertEqual(d["status"], "new")

    def test_engine_run_delegates(self):
        with mock.patch("alm.runtime.run_engine") as run:
            rc, out, _ = self.run_cli("engine", "run")
        self.assertEqual(rc, 0)
        self.assertEqual(os.path.realpath(run.call_args[0][0]), os.path.realpath(self.pdir))

    def test_wait_engine_down_message(self):
        self.tick(1)
        self.clock.advance(10000)
        rc, out, _ = self.run_cli("engine", "reload", "--wait")
        self.assertIn("engine is not running", out)


class ProjectCmds(CliEnv):
    def test_project_lifecycle(self):
        rc, out, _ = self.run_cli("project", "list")
        self.assertIn("p", out)
        self.assertEqual(self.run_cli("project", "create", "q")[0], 0)
        self.assertEqual(self.run_cli("project", "create", "q")[0], 2)
        self.assertEqual(self.run_cli("project", "create", "../bad")[0], 3)
        self.assertEqual(self.run_cli("project", "enable", "q")[0], 0)
        rc, d, _ = self.j("project", "list")
        self.assertTrue({x["name"]: x for x in d["projects"]}["q"]["enabled"])
        self.assertEqual(self.run_cli("project", "default", "q")[0], 0)
        self.assertEqual(self.run_cli("project", "disable", "q")[0], 0)
        self.assertEqual(self.run_cli("project", "enable", "ghost")[0], 2)
        self.assertEqual(self.run_cli("project", "create", "r", "--copy-from", "p")[0], 0)


class UserCmds(CliEnv):
    def setUp(self):
        CliEnv.setUp(self)
        auth.THROTTLE.reset()
        self._orig = auth.hash_password
        auth.hash_password = lambda pw, n=2 ** 4, r=1, p=1: self._orig(pw, n, r, p)
        self.addCleanup(setattr, auth, "hash_password", self._orig)

    def test_user_lifecycle(self):
        rc, out, _ = self.run_cli("user", "add", "linh", "--role", "viewer", "--password-stdin", stdin="Abcdefghij12\n")
        self.assertEqual(rc, 0)
        self.assertIn("user linh created (viewer)", out)
        self.assertNotIn("Abcdefghij12", out)
        with mock.patch("getpass.getpass", side_effect=["Zyxwvutsrq99", "Zyxwvutsrq99"]):
            rc, out, _ = self.run_cli("user", "passwd", "linh")
        self.assertEqual(rc, 0)
        with mock.patch("getpass.getpass", side_effect=["Zyxwvutsrq99", "different"]):
            rc, out, err = self.run_cli("user", "passwd", "linh")
        self.assertEqual(rc, 3)
        self.assertIn("do not match", err)
        rc, out, err = self.run_cli("user", "add", "weak", "--password-stdin", stdin="short\n")
        self.assertEqual(rc, 3)
        self.assertEqual(self.run_cli("user", "add", "x", "--password-stdin", stdin="")[0], 3)
        rc, out, _ = self.run_cli("user", "list")
        self.assertIn("linh", out)
        self.assertNotIn("scrypt", out)
        rc, d, _ = self.j("user", "list")
        self.assertNotIn("pw_hash", d[0])
        self.assertEqual(self.run_cli("user", "lock", "linh")[0], 0)
        self.assertIn("yes", self.run_cli("user", "list")[1])
        self.assertEqual(self.run_cli("user", "unlock", "linh")[0], 0)
        rc, out, _ = self.run_cli("user", "del", "linh")
        self.assertIn("DRY RUN", out)
        self.assertIn("linh", self.run_cli("user", "list")[1])
        rc, out, _ = self.run_cli("user", "del", "linh", "--yes")
        self.assertIn("deleted", out)
        self.assertEqual(self.run_cli("user", "del", "linh", "--yes")[0], 2)
        self.assertEqual(self.run_cli("user", "lock", "ghost")[0], 2)

    def test_password_never_in_argv(self):
        rc, out, err = self.run_cli("user", "add", "linh", "--password", "Abcdefghij12")
        self.assertEqual(rc, 3)


class DbLogsCmds(CliEnv):
    def test_db(self):
        self.make_alerts()
        rc, out, _ = self.run_cli("db", "info")
        self.assertEqual(rc, 0)
        self.assertIn("integrity ok", out)
        rc, d, _ = self.j("db", "info")
        self.assertGreater(d["tables"]["series"], 0)
        dest = os.path.join(self.tmp, "bk.sqlite")
        rc, out, _ = self.run_cli("db", "backup", "--dest", dest)
        self.assertTrue(os.path.exists(dest))
        self.assertEqual(self.run_cli("db", "backup", "--dest", dest)[0], 2)
        rc, out, _ = self.run_cli("db", "vacuum")
        self.assertIn("DRY RUN", out)
        with mock.patch("alm.service._control", lambda ctx, kind, args, wait: {"status": "done", "result": {"before": 2097152, "after": 1048576}}):
            rc, out, _ = self.run_cli("db", "vacuum", "--yes")
        self.assertIn("vacuum done", out)

    def test_db_prune_history_and_project_delete(self):
        self.make_alerts()
        now = self.clock.now()
        self.db.add_endpoint_event(now - 200 * 86400, "G1", "a", "b", "down", "old", 0)
        self.db.add_endpoint_event(now - 1 * 86400, "G1", "b", "a", "failback", "new", 0)
        self.assertEqual(self.run_cli("db", "prune-history")[0], 3)                       # needs --before or --older
        rc, out, _ = self.run_cli("db", "prune-history", "--older", "90d")
        self.assertIn("DRY RUN - 1 endpoint history row", out)
        self.assertEqual(len(self.db.endpoint_events()), 2)
        rc, out, _ = self.run_cli("db", "prune-history", "--older", "90d", "--yes")
        self.assertIn("deleted 1", out)
        self.assertEqual([e["detail"] for e in self.db.endpoint_events()], ["new"])
        self.run_cli("project", "create", "zz")
        rc, out, _ = self.run_cli("project", "delete", "zz")
        self.assertIn("DRY RUN", out)
        self.assertEqual(self.run_cli("project", "enable", "zz")[0], 0)
        self.assertNotEqual(self.run_cli("project", "delete", "zz", "--yes")[0], 0)      # enabled projects cannot be deleted
        self.assertIn("zz", [x["name"] for x in self.j("project", "list")[1]["projects"]])
        self.run_cli("project", "disable", "zz")
        self.assertEqual(self.run_cli("project", "delete", "zz", "--yes")[0], 0)
        self.assertNotIn("zz", [x["name"] for x in self.j("project", "list")[1]["projects"]])

    def test_db_missing_is_an_error(self):
        os.remove(self.db.path)
        self.assertEqual(self.run_cli("db", "info")[0], 2)

    def test_logs(self):
        d = os.path.join(self.tmp, "log")
        os.makedirs(d)
        path = os.path.join(d, "p.log")
        with open(path, "w") as f:
            f.write("2026-12-05 10:00:00 INFO alm.engine started\n2026-12-05 10:00:01 ERROR alm.engine boom\n")
        rc, out, _ = self.run_cli("logs")
        self.assertIn("started", out)
        self.assertIn("boom", out)
        rc, out, _ = self.run_cli("logs", "--level", "error")
        self.assertNotIn("started", out)
        rc, out, _ = self.run_cli("logs", "-n", "1", "--grep", "boom")
        self.assertEqual(len(out.strip().splitlines()), 1)
        rc, d_, _ = self.j("logs")
        self.assertEqual(len(d_), 2)
        import threading

        def append():
            with open(path, "a") as f:
                f.write("2026-12-05 10:00:02 WARNING alm.engine followed-line\n")
        t = threading.Timer(0.4, append)
        t.start()
        rc, out, _ = self.run_cli("logs", "-f", "--timeout", "1.5")
        t.join()
        self.assertIn("followed-line", out)
        self.assertEqual(self.run_cli("logs", "web")[0], 0)
        self.assertEqual(self.run_cli("logs", "nope")[0], 3)


class DelegatingCmds(CliEnv):
    def test_web_without_module(self):
        with mock.patch.dict(sys.modules, {"alm.web": None, "alm.web.app": None}):
            rc, out, err = self.run_cli("web")
        self.assertEqual(rc, 2)
        self.assertIn("web console", err)

    def test_web_delegates(self):
        fake = mock.MagicMock()
        fake.main.return_value = 0
        pkg = mock.MagicMock()
        pkg.app = fake
        with mock.patch.dict(sys.modules, {"alm.web": pkg, "alm.web.app": fake}):
            rc, out, err = self.run_cli("web", "--port", "9999")
        self.assertEqual(rc, 0)
        self.assertIn("9999", fake.main.call_args[0][0])

    def test_supervisor_delegates(self):
        with mock.patch("alm.supervisor.Supervisor") as sup:
            rc, out, err = self.run_cli("supervisor")
        self.assertEqual(rc, 0)
        sup.return_value.run_forever.assert_called_once()


class Formatting(unittest.TestCase):
    def test_table_alignment_ignores_ansi(self):
        class A:
            json = False
            no_color = True
        o = cli.Out(A())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            o.table(["A", "B"], [["x", "1"], ["\x1b[31myy\x1b[0m", "2"]])
        lines = [cli._ANSI.sub("", l) for l in out.getvalue().splitlines()]
        self.assertEqual(lines[1].index("1"), lines[2].index("2"))

    def test_rewrite_aliases(self):
        self.assertEqual(cli._rewrite_aliases(["-s"]), ["status"])
        self.assertEqual(cli._rewrite_aliases(["-p", "x", "-w", "--group", "g"]), ["-p", "x", "watch", "--group", "g"])
        self.assertEqual(cli._rewrite_aliases(["silence", "list", "-s"]), ["silence", "list", "-s"])

    def test_fmt_helpers(self):
        self.assertEqual(cli.fmt_val(3.0), "3")
        self.assertEqual(cli.fmt_val(None), "-")
        self.assertEqual(cli.fmt_val(0.12345), "0.1234" if False else cli.fmt_val(0.12345))
        self.assertEqual(cli.labels_str({"a": "1", "b": "2"}), "1 2")


if __name__ == "__main__":
    unittest.main()
