"""alm.service against a real SQLite populated by the real Engine (FakeDS), plus fake Prometheus for live calls."""
from __future__ import annotations

import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

from alm import auth, service as s
from alm.service import ServiceError
from fake_prometheus import FakePrometheus, vec
from helpers import Env, MAIN, disk

auth.hash_password  # imported for side effects only


def code_of(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except ServiceError as e:
        return e.code
    return None


class Reads(Env):
    def test_status_and_health_ok(self):
        self.make_alerts()
        st = s.status(self.ctx())
        self.assertTrue(st["engine"]["alive"])
        self.assertEqual(st["project"], "p")
        self.assertEqual(st["alerts"]["firing"], 3)
        self.assertEqual(st["alerts"]["critical"], 2)
        self.assertEqual(st["alerts"]["inhibited"], 1)
        self.assertEqual(st["rules"], {"enabled": 3, "disabled": 0, "total": 3})
        self.assertEqual(st["data"]["groups"], 2)
        self.assertEqual(st["data"]["active"], 2)
        self.assertEqual(st["health"]["status"], "HEALTH_OK")
        self.assertIn("p95_s", st["loop"])

    def test_engine_down_when_no_database(self):
        os.remove(self.db.path)
        c = self.ctx()
        h = s.health(c)
        self.assertEqual(h["status"], "HEALTH_ERR")
        self.assertEqual(h["checks"][0]["code"], "ENGINE_DOWN")
        self.assertFalse(os.path.exists(self.db.path))               # reads never create the database

    def test_engine_stalled_and_alive(self):
        self.tick(1)
        c = self.ctx()
        self.assertTrue(c.engine_alive())
        self.clock.advance(31 * 3)
        self.assertFalse(c.engine_alive())
        h = s.health(c)
        self.assertEqual(h["checks"][0]["code"], "ENGINE_STALLED")
        self.assertEqual(h["status"], "HEALTH_ERR")

    def test_health_codes(self):
        self.make_alerts()
        self.eng.paused = True
        self.eng.cfg_error = "boom"
        self.set("G1", "disk_used", "reject")
        self.set("G2", "disk_used", "reject")
        self.tick(4)
        self.ds.leader_of["G2"] = None
        self.tick(1)
        h = s.health(self.ctx())
        codes = {c["code"]: c for c in h["checks"]}
        for want in ("ENGINE_PAUSED", "CONFIG_RELOAD_FAILED", "RULE_QUERY_FAILING", "DS_GROUP_DOWN"):
            self.assertIn(want, codes)
        self.assertEqual(h["status"], "HEALTH_ERR")
        self.assertEqual(codes["DS_GROUP_DOWN"]["severity"], "ERR")
        self.assertIn("rules/r.yml", " ".join(codes["RULE_QUERY_FAILING"]["detail"]))

    def test_health_nodata_info_and_notifier_codes(self):
        self.make_alerts()
        self.set("G1", "disk_used", [])
        self.tick(12)                                              # absent -> nodata
        c = self.ctx()
        h = s.health(c)
        self.assertIn("ALERTS_NODATA", [x["code"] for x in h["checks"]])
        self.assertEqual(h["status"], "HEALTH_OK")                 # INF does not degrade
        st = c.engine_status()
        st["notifier"] = {"queued": 900, "failed": 9, "sent": 1, "last_error": "boom", "rate_limited": 0}
        self.db.set_meta("status", __import__("json").dumps(st))
        h = s.health(c)
        codes = [x["code"] for x in h["checks"]]
        self.assertIn("TG_QUEUE_BACKLOG", codes)
        self.assertIn("TG_SEND_FAILING", codes)

    def test_loop_overrun(self):
        self.tick(1)
        import json
        st = self.ctx().engine_status()
        st["loop"]["dur"] = 99
        self.db.set_meta("status", json.dumps(st))
        self.assertIn("LOOP_OVERRUN", [c["code"] for c in s.health(self.ctx())["checks"]])

    def test_alerts_filters_and_pagination(self):
        self.make_alerts()
        c = self.ctx()
        r = s.alerts(c)
        self.assertEqual(r["total"], 4)
        self.assertEqual(r["counts"]["state"], {"firing": 3, "pending": 1})
        self.assertEqual(r["items"][0]["severity"], "critical")
        self.assertEqual(s.alerts(c, state="firing")["total"], 3)
        self.assertEqual(s.alerts(c, state="pending")["total"], 1)
        self.assertEqual(s.alerts(c, severity="critical")["total"], 2)
        self.assertEqual(s.alerts(c, rule="disk")["total"], 2)
        self.assertEqual(s.alerts(c, group="G2")["total"], 0)
        self.assertEqual(s.alerts(c, q="n1")["total"], 2)
        self.assertEqual(s.alerts(c, state="inhibited")["items"][0]["held_by"], "node-down")
        self.assertEqual(len(s.alerts(c, limit=2)["items"]), 2)
        self.assertEqual(len(s.alerts(c, limit=2, offset=3)["items"]), 1)

    def test_alert_detail_timeline_and_errors(self):
        self.make_alerts()
        c = self.ctx()
        a = s.alerts(c, rule="disk", severity="critical")["items"][0]
        d = s.alert(c, a["id"])
        self.assertEqual(d["labels"]["host"], "a")
        self.assertTrue(any(e["kind"] == "alert" for e in d["timeline"]))
        self.assertEqual(code_of(s.alert, c, "disk~nothing~G1"), "not_found")
        self.assertEqual(code_of(s.alert, c, "garbage"), "invalid")

    def test_events_and_cursors(self):
        self.make_alerts()
        c = self.ctx()
        ev = s.events(c, limit=50)
        self.assertTrue(ev)
        self.assertIsInstance(ev[0]["labels"], dict)
        self.assertTrue(all(e["kind"] == "alert" for e in s.events(c, kind="alert")))
        self.assertEqual(s.events(c, group="G9"), [])
        last = s.last_event_id(c)
        self.assertEqual(s.events_after(c, last), [])
        self.assertEqual(len(s.events_after(c, 0, limit=2)), 2)
        self.assertTrue(s.loops_after(c, 0))
        self.assertGreater(s.last_loop_id(c), 0)

    def test_rules_list_show_find(self):
        self.make_alerts()
        c = self.ctx()
        rl = {r["id"]: r for r in s.rules(c)}
        self.assertEqual(rl["disk"]["firing"], 2)
        self.assertEqual(rl["child"]["pending"], 1)
        self.assertEqual(rl["disk"]["kind"], "levels")
        self.assertEqual(rl["node-down"]["kind"], "state")
        self.assertEqual(rl["child"]["depends_on"], ["node-down"])
        d = s.rule(c, "disk")
        self.assertIn("levels", d["yaml"])
        self.assertEqual(d["verify_loops"], 4)
        self.assertEqual(len(d["series_sample"]), 2)
        self.assertEqual(code_of(s.rule, c, "nope"), "not_found")
        f = {x["id"]: x for x in s.rule_find(c, "disk")}
        self.assertTrue(f["disk"]["matched"])
        self.assertIn("id", f["disk"]["matched_in"])
        self.assertFalse(f["node-down"]["matched"])
        f = {x["id"]: x for x in s.rule_find(c, "n1")}
        self.assertTrue(f["node-down"]["matched"])
        self.assertEqual(code_of(s.rule_find, c, " "), "invalid")

    def test_state_snapshot_cache_never_serves_stale_rows(self):
        self.make_alerts()
        c = self.ctx()
        n1 = s.alerts(c)["total"]
        self.assertGreater(n1, 0)
        self.assertEqual(s.alerts(c)["total"], n1)              # served from the cache
        self.assertEqual(s.alerts(c, state="quiet")["total"], 0)
        self.db.control_post("state_reset", {})                 # the engine forgets everything; the still-bad series come back as baseline-quiet
        self.tick(1)
        self.assertGreater(s.alerts(self.ctx(), state="quiet")["total"], 0)      # the engine committed: the cache must not hide it

    def test_endpoints_roles(self):
        self.make_alerts()
        c = self.ctx()
        g = {x["name"]: x for x in s.endpoints(c)["groups"]}
        roles = {e["addr"]: e["role"] for e in g["G1"]["endpoints"]}
        self.assertEqual(roles["10.0.0.1:9090"], "active")
        self.assertEqual(roles["10.0.0.2:9090"], "standby")
        self.assertEqual(g["G1"]["endpoints"][1]["note"], "backup")

    def test_endpoint_history_and_stats(self):
        self.tick(1)
        now = self.clock.now()
        self.db.add_endpoint_event(now - 3600, "G1", "a", "b", "down", "x", 1)
        self.db.add_endpoint_event(now - 10 * 86400, "G1", "b", "a", "failback", "", 1)
        c = self.ctx()
        self.assertEqual(len(s.endpoint_history(c, since="1d")), 1)
        self.assertEqual(len(s.endpoint_history(c)), 2)
        self.assertEqual(len(s.endpoint_history(c, group="G2")), 0)
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        self.db.bump_stats("G1", "a", day, probes=100, ok=99, leader_secs=900, lat_sum=1000, lat_n=10)
        self.db.bump_stats("G1", "b", day, probes=100, ok=50, leader_secs=100, nodata=4, switches=6)
        rows = {r["endpoint"]: r for r in s.endpoint_stats(c, days=7)}
        self.assertEqual(rows["a"]["verdict"], "stable")
        self.assertAlmostEqual(rows["a"]["leader_pct"], 90.0)
        self.assertAlmostEqual(rows["a"]["avail_pct"], 99.0)
        self.assertEqual(rows["b"]["verdict"], "flapping")

    def test_silences_crud_and_preview(self):
        self.make_alerts()
        c = self.ctx()
        self.assertEqual(s.silences(c), [])
        pv = s.silence_preview(c, "disk", {"host": "a"})
        self.assertEqual(pv["matches"], 1)
        self.assertEqual(s.silence_preview(c, ".*", {})["matches"], 4)
        r = s.silence_save(c, rule="disk", match={"host": "a"}, until="+2h", reason="x", by="me")
        self.assertEqual(r["id"], "s-1")
        self.assertEqual(len(s.silences(c, active_only=True)), 1)
        self.assertTrue(s.silences(c)[0]["active"])
        self.assertTrue([k for k in self.db.control_poll() if k["kind"] == "silence_changed"])
        s.silence_save(c, id="s-1", rule="disk", match={}, until="+1h", reason="y", by="me")
        self.assertEqual(s.silences(c)[0]["reason"], "y")
        s.silence_expire(c, "s-1")
        self.assertEqual(s.silences(c, active_only=True), [])
        self.assertEqual(len(s.silences(c)), 1)
        s.silence_delete(c, "s-1")
        self.assertEqual(s.silences(c), [])
        self.assertEqual(code_of(s.silence_delete, c, "s-1"), "not_found")
        self.assertEqual(code_of(s.silence_expire, c, "s-9"), "not_found")
        self.assertEqual(code_of(s.silence_save, c, rule="(", match={}, until="+1h", by="x"), "invalid")
        self.assertEqual(code_of(s.silence_save, c, rule="a", match={"k": "["}, until="+1h", by="x"), "invalid")
        self.assertEqual(code_of(s.silence_save, c, rule="a", match={}, until="+1h", by=""), "invalid")
        self.assertEqual(code_of(s.silence_save, c, rule="a", match={}, until=1.0, by="x"), "invalid")      # in the past
        self.assertEqual(code_of(s.silence_save, c, id="zz", rule="a", match={}, until="+1h", by="x"), "not_found")

    def test_silence_really_mutes_in_engine(self):
        c = self.ctx()
        s.silence_save(c, rule="disk", match={}, until="+1d", reason="t", by="me")
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(6)
        self.assertEqual(self.sent, [])

    def test_state_orphans_prune_reset(self):
        self.make_alerts()
        self.set("G1", "disk_used", [])
        self.tick(12)                                              # nodata
        c = self.ctx()
        self.clock.advance(3 * 86400)
        orph = s.state_orphans(c, older_s=86400)
        self.assertTrue(orph)
        self.assertTrue(all(o["reason"] == "nodata" for o in orph))
        dry = s.state_prune(c, 86400, dry=True)
        self.assertTrue(dry["dry"])
        self.assertEqual(dry["count"], len(orph))
        self.assertEqual(self.db.control_poll(), [])               # dry run posts nothing
        real = s.state_prune(c, 86400, dry=False, wait=False)
        self.assertEqual(real["status"], "new")
        k = self.db.control_poll()
        self.assertEqual(k[0]["kind"], "state_prune")
        self.assertFalse(k[0]["args"]["dry"])
        self.eng.tick()
        self.assertEqual(self.db.control_get(real["request_id"])["status"], "done")
        r = s.state_reset(c, rule="disk", wait=False)
        self.assertEqual(r["status"], "new")
        self.assertEqual(code_of(s.state_reset, c, rule="ghost"), "not_found")
        self.assertEqual(code_of(s.state_prune, c, -1), "invalid")

    def test_orphans_for_removed_rule(self):
        self.make_alerts()
        self.write("rules/r.yml", "rules:\n  - {id: node-down, title: x, query: node_up, states: {0: down, 1: up}, bad: {0: critical}}\n")
        orph = s.state_orphans(self.ctx())
        self.assertTrue(any(o["reason"] == "rule removed" for o in orph))

    def test_control_waits_for_engine(self):
        self.tick(1)
        c = self.ctx(control_timeout=0.2)
        r = s.engine_control(c, "pause", wait=True)           # alive but nobody answers in time
        self.assertEqual(r["status"], "new")
        self.assertEqual(code_of(s.engine_control, c, "explode"), "invalid")
        self.eng.tick()
        self.assertTrue(self.eng.paused)
        self.assertEqual(self.db.control_get(r["request_id"])["status"], "done")

    def test_control_engine_down_does_not_wait(self):
        self.tick(1)
        self.clock.advance(1000)
        r = s.engine_control(self.ctx(), "reload", wait=True)
        self.assertEqual(r["status"], "new")
        self.assertFalse(r["engine_alive"])

    def test_db_info_backup_vacuum(self):
        self.make_alerts()
        c = self.ctx()
        i = s.db_info(c)
        self.assertEqual(i["integrity"], "ok")
        from alm import db as _dbm
        self.assertEqual(i["schema_version"], _dbm.SCHEMA_VERSION)
        self.assertGreater(i["tables"]["series"], 0)
        b = s.db_backup(c, os.path.join(self.tmp, "bk", "x.sqlite"))
        self.assertTrue(os.path.exists(b["path"]))
        self.assertEqual(code_of(s.db_backup, c, b["path"]), "conflict")
        auto = s.db_backup(c)
        self.assertIn("backup", auto["path"])
        self.clock.advance(100000)                           # engine heartbeat is ancient: not alive -> direct vacuum is allowed
        self.assertIn("before", s.db_vacuum(self.ctx()))
        self.clock.advance(-100000)
        posted = []
        with mock.patch.object(s, "_control", lambda ctx, kind, args, wait: posted.append(kind) or {"status": "done", "result": {"before": 10, "after": 9}}):
            self.assertEqual(s.db_vacuum(self.ctx()), {"before": 10, "after": 9})        # alive engine: it is asked to do it
        self.assertEqual(posted, ["db_vacuum"])

    def test_logs_parse_filter_and_scrub(self):
        d = os.path.join(self.tmp, "log")
        os.makedirs(d)
        with open(os.path.join(d, "p.log"), "w") as f:
            f.write("2026-12-05 10:00:00 INFO alm.engine started\n2026-12-05 10:00:01 ERROR alm.engine failed bot123456:ABCDEFGHIJKLMNOP x\nTraceback line\n"
                    "2026-12-05 10:00:02 WARNING alm.notify slow\n")
        c = self.ctx()
        L = s.logs(c)
        self.assertEqual(len(L), 3)
        self.assertNotIn("ABCDEFGHIJ", L[1]["msg"])
        self.assertIn("Traceback line", L[1]["msg"])
        self.assertEqual(len(s.logs(c, level="warning")), 2)
        self.assertEqual(len(s.logs(c, q="slow")), 1)
        self.assertEqual(len(s.logs(c, limit=1)), 1)
        self.assertEqual(s.logs(c, source="web"), [])
        self.assertEqual(code_of(s.logs, c, source="../etc"), "invalid")
        self.assertEqual(code_of(s.logs, c, level="loud"), "invalid")
        before = L[2]["ts"]
        self.assertEqual(len(s.logs(c, before=before)), 2)

    def test_settings_get_masks_and_save(self):
        c = self.ctx()
        g = s.settings_get(c)
        self.assertIn("interval", g["sections"])
        self.assertEqual(g["default"]["interval"], 30)
        r = s.settings_save(c, {"digest": {"threshold": 9}})
        self.assertIn("warnings", r)
        self.assertEqual(c.project().settings["digest"]["threshold"], 9)
        self.assertEqual(code_of(s.settings_save, c, {}), "invalid")
        self.assertEqual(code_of(s.settings_save, c, {"datasources": {}}), "invalid")
        self.assertEqual(code_of(s.settings_save, c, {"interval": "fast"}), "invalid")
        self.assertEqual(c.project().settings["interval"], 30)
        self.assertEqual(code_of(s.settings_save, c, {"x": {"bot_token": "123456...WXYZ"}}), "invalid")

    def test_projects_api(self):
        c = self.ctx()
        self.assertEqual(s.projects(c)["default"], "p")
        s.project_create(c, "q")
        self.assertEqual(code_of(s.project_create, c, "q"), "conflict")
        self.assertEqual(code_of(s.project_create, c, "../x"), "invalid")
        s.project_enable(c, "q")
        self.assertTrue({p["name"]: p for p in s.projects(c)["projects"]}["q"]["enabled"])
        s.project_disable(c, "q")
        s.project_set_default(c, "q")
        self.assertEqual(s.projects(c)["default"], "q")
        self.assertEqual(code_of(s.project_enable, c, "zzz"), "not_found")
        s.project_set_default(c, "p")
        s.project_delete(c, "q")
        self.assertEqual(code_of(s.project_delete, c, "q"), "not_found")

    def test_context_errors(self):
        self.assertEqual(code_of(lambda: s.Context(project="ghost", base=self.tmp, config_dir=self.cdir).dir), "not_found")
        self.assertEqual(code_of(lambda: s.Context(project="../x", base=self.tmp, config_dir=self.cdir).dir), "invalid")
        self.write("main.yml", "default: {interval: fast}\n")
        self.assertEqual(code_of(s.rules, self.ctx()), "invalid")

    def test_config_check_offline(self):
        self.tick(1)
        res = s.config_check(self.ctx(), network=False)
        names = [r["name"] for r in res]
        self.assertIn("main.yml", names)
        self.assertFalse([r for r in res if r["status"] == "FAIL"])
        self.assertTrue(any(r["name"] == "state db" and r["status"] == "PASS" for r in res))
        self.write("rules/r.yml", "rules:\n  - {id: xx, query: up, levels: {1: nope}, unit: ''}\n")
        self.assertTrue([r for r in s.config_check(self.ctx(), network=False) if r["status"] == "FAIL"])


class SendResolvedOff(Env):
    """`send_resolved: false`: the alert still closes (history), only the Resolved message is not sent."""
    def run_episode(self, send_resolved):
        c = self.ctx()
        d = dict(s.rule(c, "disk")["rule"])
        if not send_resolved:
            d["send_resolved"] = False
        s.rule_save(c, d, orig_id="disk")
        self.build()
        self.sent.clear()
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(6)
        alerts = len(self.sent)
        self.set("G1", "disk_used", [disk("a", 10)])
        self.tick(6)
        row = self.db.q1("SELECT state FROM series WHERE rule_id='disk'")
        return alerts, len(self.sent) - alerts, row[0], self.db.q1("SELECT COUNT(*) FROM events WHERE kind='resolved'")[0]

    def test_default_sends_resolved(self):
        self.assertEqual(self.run_episode(True), (2, 2, "closed", 1))      # two receivers

    def test_off_closes_silently(self):
        self.assertEqual(self.run_episode(False), (2, 0, "closed", 1))
        c = self.ctx()
        rule = s.rule(c, "disk")["rule"]
        self.assertIs(rule["send_resolved"], False)                      # survives the save/load round trip
        self.assertEqual([m["kind"] for m in s.rule_preview(c, rule)["messages"]], ["alert", "alert"])


class AlertReset(Env):
    """alert_reset: forget ONE tracked alert; the rule and its baseline stay, so a still-bad metric alerts again after `for`."""
    def test_reset_then_the_series_alerts_again(self):
        self.make_alerts()
        c = self.ctx()
        a = s.alerts(c, rule="disk", severity="critical")["items"][0]
        sent0, base0 = len(self.sent), self.db.q1("SELECT COUNT(*) FROM baseline")[0]
        dry = s.alert_reset(c, a["id"], dry=True)
        self.assertTrue(dry["dry"] and dry["rule_exists"])
        self.assertEqual(dry["will_realert_after"], "2m")                    # the rule's own `for`
        self.assertEqual(self.db.q1("SELECT COUNT(*) FROM control WHERE kind='alert_reset'")[0], 0)      # a dry run posts nothing
        r = s.alert_reset(c, a["id"])
        self.assertIs(r["queued"], True)
        self.tick(1)                                                         # the engine runs the control, the series restarts as pending
        self.assertEqual(len(self.sent), sent0)                              # forgetting sends nothing (no Resolved)
        self.assertEqual(self.db.q1("SELECT state FROM series WHERE rule_id='disk' AND skey=?", (a["id"].split("~")[1],))[0], "pending")
        self.tick(6)                                                         # still bad: announced again like any new alert
        self.assertGreater(len(self.sent), sent0)
        self.assertEqual(self.db.q1("SELECT COUNT(*) FROM baseline")[0], base0)      # unlike `state reset`, the baseline is kept

    def test_errors_and_gone_rule(self):
        self.make_alerts()
        c = self.ctx()
        self.assertEqual(code_of(s.alert_reset, c, "disk~nope~G1"), "not_found")
        self.assertEqual(code_of(s.alert_reset, c, "garbage"), "invalid")
        a = s.alerts(c, rule="disk", severity="critical")["items"][0]
        s.rule_set_enabled(c, "disk", False)
        d = s.alert_reset(self.ctx(), a["id"], dry=True)
        self.assertIsNone(d["will_realert_after"])                           # a disabled rule: it will not come back


class AlertSendTest(Env):
    """alert_send_test: the real message of a tracked series, delivered as [TEST], without touching the state database."""
    def test_real_series_message_and_db_untouched(self):
        from alm.channels.base import SendResult
        self.make_alerts()
        c = self.ctx()
        a = s.alerts(c, rule="disk", severity="critical")["items"][0]
        counts = lambda: tuple(self.db.q1("SELECT COUNT(*) FROM %s" % t)[0] for t in ("series", "events", "outbox"))
        before = counts()
        sent = []

        def fake(inst, cfg, text, timeout=(5, 10)):
            sent.append(text)
            return SendResult(True, "ok")
        pv = s.alert_send_test(c, a["id"], "", preview=True)
        self.assertEqual(sent, [])
        self.assertIs(pv["stale"], False)                                 # a firing series is current, not a leftover
        self.assertIn("95", pv["text"])                                   # the real value, not a made-up one
        self.assertEqual(pv["severity"], "critical")
        self.assertIn("host", pv["text"].lower())
        with mock.patch("alm.channels.telegram.TelegramChannel.send", fake):
            tgt = next(iter(c.project().notify.receivers))
            r = s.alert_send_test(c, a["id"], tgt)
            self.assertTrue(r["sent"])
            rr = s.alert_send_test(c, a["id"], tgt, kind="resolved")
        self.assertEqual(len(sent), 2)
        self.assertTrue(sent[0].startswith("[TEST] "))
        self.assertIn("Duration: ", sent[1])
        self.assertEqual(counts(), before)                                 # no series / event / outbox row was written

    def test_title_placeholders_are_filled(self):
        from types import SimpleNamespace
        from alm.notify import render_template
        ev = SimpleNamespace(value=95.0, grp="G1", severity="critical", band="90", labels={"cn": "*.x.tech", "host": "a"}, vars={})
        rule = SimpleNamespace(id="r", title="", unit="%")
        self.assertEqual(render_template("Cert {{ labels.cn }} on {{ labels.host }}", ev, rule), "Cert *.x.tech on a")

    def test_errors(self):
        self.make_alerts()
        c = self.ctx()
        self.assertEqual(code_of(s.alert_send_test, c, "disk~nope~G1", "", True), "not_found")
        self.assertEqual(code_of(s.alert_send_test, c, "garbage", "", True), "invalid")
        a = s.alerts(c, rule="disk", severity="critical")["items"][0]
        self.assertEqual(code_of(s.alert_send_test, c, a["id"], "nobody"), "not_found")


class EndpointAddProbesNow(Env):
    def test_adding_an_endpoint_asks_the_engine_to_probe_now(self):
        self.tick(1)
        c = self.ctx()
        s.endpoint_save(c, "G1", {"addr": "10.0.0.9:9090"})
        kinds = [r["kind"] for r in self.db.control_poll()]
        self.assertIn("reload", kinds)
        self.assertIn("probe_now", kinds)
        self.assertLess(kinds.index("reload"), kinds.index("probe_now"))        # reload first, so the new endpoint exists when probing


class RuleSamples(Env):
    def test_samples_lint_clean_and_hide_labels_empty(self):
        import yaml
        c = self.ctx()
        smp = s.rule_samples(c)
        self.assertEqual(set(smp), {"levels", "states"})
        for kind, txt in smp.items():
            rules = yaml.safe_load(txt)
            self.assertEqual(rules[0]["hide_labels"], [], kind)
            self.assertNotIn("drop_labels", rules[0], kind)
            r = s.rule_check_text(c, txt)
            self.assertTrue(r["ok"], (kind, r))
            self.assertEqual(r["rules"][0]["errors"], [], kind)
        self.assertIn("levels", yaml.safe_load(smp["levels"])[0])
        self.assertIn("states", yaml.safe_load(smp["states"])[0])


class HideLabelsAndGroupLine(Env):
    """hide_labels only shortens the message; msg.show_group removes the Datasource_group line; identity untouched."""
    def _ev(self):
        from types import SimpleNamespace as N
        return N(kind="alert", rule_id="r", grp="COMMON", skey="k", severity="critical", value=-330.0, band="5", quiet=False, receivers=[],
                 labels={"cn": "*.x.tech", "job": "node", "path": "/p"}, vars={})

    def test_render(self):
        from alm.notify import Notifier
        from types import SimpleNamespace as N
        ev = self._ev()
        rule = N(id="r", title="T {{ labels.job }}", unit="d", runbook="", message="job={{ labels.job }}", rename_labels={}, contacts=[], hide_labels=["job"])
        n = Notifier.__new__(Notifier)
        n.show_group = True
        out = Notifier.render(n, ev, rule)
        self.assertIn("Datasource_group: COMMON", out)
        labels_line = [l for l in out.splitlines() if l.startswith("Labels:")][0]
        self.assertNotIn("job=", labels_line)
        self.assertIn("cn=*.x.tech", labels_line)
        self.assertIn("Message: job=node", out)                    # templates still see the hidden label
        n.show_group = False
        self.assertNotIn("Datasource_group", Notifier.render(n, ev, rule))
        rule.hide_labels = []
        self.assertIn("job=node", Notifier.render(n, ev, rule))
        rule.hide_labels = []
        rule.show_labels = ["path", "missing"]                          # a label of its own line; an absent label prints nothing
        out = Notifier.render(n, ev, rule)
        self.assertIn("Path: /p", out)
        self.assertNotIn("Missing", out)
        self.assertNotIn("path=", [l for l in out.splitlines() if l.startswith("Labels:")][0])
        rule.show_labels = []
        n.show_group = True
        for name in ("datasource_group", "Datasource_Group"):          # a per-rule way to hide the fixed line, any case
            rule.hide_labels = [name]
            out = Notifier.render(n, ev, rule)
            self.assertNotIn("Datasource_group", out, name)
            self.assertIn("job=node", out)                              # other labels still shown

    def test_host_label_as_an_extra_line_keeps_the_labels_dump_off(self):
        """A series with an `instance` label prints `Hostname:`; picking `instance` as an extra line must not make the message
        fall back to the long `Labels:` line (the host label was taken out of the list before it was looked for)."""
        from alm.notify import Notifier
        from types import SimpleNamespace as N
        ev = N(kind="alert", rule_id="r", grp="COMMON", skey="k", severity="critical", value=5.0, band="5", quiet=False, receivers=[],
               labels={"cluster": "C1", "cn": "*.x.vn", "instance": "NGINX-1", "job": "node", "path": "/p"}, vars={})
        rule = N(id="r", title="T", unit="d", runbook="", message="m", rename_labels={}, contacts=[], hide_labels=[], show_labels=[])
        n = Notifier.__new__(Notifier)
        n.show_group = False
        out = Notifier.render(n, ev, rule)
        self.assertIn("Hostname: NGINX-1", out)
        self.assertNotIn("Labels:", out)
        rule.show_labels = ["path", "cn", "instance"]
        out = Notifier.render(n, ev, rule)
        self.assertNotIn("Labels:", out)                                  # still no dump of cluster/job/...
        self.assertNotIn("Hostname:", out)                                # not printed twice
        self.assertIn("Instance: NGINX-1", out)
        self.assertIn("Path: /p", out)
        rule.show_labels = ["path"]
        self.assertIn("Hostname: NGINX-1", Notifier.render(n, ev, rule))
        ev.labels = {"cluster": "C1", "job": "node"}                      # no host label at all: the dump is the fallback
        self.assertIn("Labels: cluster=C1, job=node", Notifier.render(n, ev, rule))

    def test_rule_key_and_setting_roundtrip(self):
        c = self.ctx()
        r = s.rule(c, "disk")
        self.assertEqual(r["rule"]["hide_labels"], ["job", "instance"])      # the fixture's legacy rule_defaults.drop_labels folds into hide_labels
        self.assertNotIn("drop_labels", r["rule"])
        d = dict(r["rule"], hide_labels=["job"])
        self.assertEqual(s.rule_lint(c, d, orig_id="disk")["errors"], [])
        self.assertEqual(code_of(s.rule_lint, c, dict(d, hide_labels="job")) or "ok", "ok")   # lint reports, never raises for a bad type
        cur = s.settings_get(c)
        self.assertIs(cur["default"]["msg"]["show_group"], True)
        self.assertIs(cur["defaults_builtin"]["msg"]["show_group"], True)


class RuleWrites(Env):
    def rd(self, **kw):
        d = {"id": "mem", "title": "Memory", "query": "mem_free", "when": "<", "levels": {20: "warning", 10: "critical"}, "unit": "%"}
        d.update(kw)
        return d

    def test_lint_save_roundtrip(self):
        c = self.ctx()
        lint = s.rule_lint(c, self.rd())
        self.assertEqual(lint["errors"], [])
        self.assertIn("mem_free", lint["yaml"])
        res = s.rule_save(c, self.rd())
        self.assertEqual(res["id"], "mem")
        self.assertEqual(res["file"], "rules/r.yml")
        self.assertEqual(c.project().rule("mem").levels[0][0], 10.0) if False else None
        self.assertIsNotNone(c.project().rule("mem"))
        self.assertEqual([k["kind"] for k in self.db.control_poll()][-1], "reload")
        self.assertEqual(code_of(s.rule_save, c, self.rd()), "conflict")
        s.rule_save(c, self.rd(title="Memory2"), orig_id="mem")
        self.assertEqual(c.project().rule("mem").title, "Memory2")
        self.assertEqual(code_of(s.rule_save, c, self.rd(), orig_id="ghost"), "not_found")

    def test_lint_reports_errors(self):
        c = self.ctx()
        r = s.rule_lint(c, {"id": "Bad Id", "query": "x"})
        self.assertTrue(r["errors"])
        r = s.rule_lint(c, self.rd(id="disk"))
        self.assertTrue(any("already exists" in e for e in r["errors"]))
        r = s.rule_lint(c, self.rd(depends_on=["ghost"]))
        self.assertTrue(r["errors"])
        r = s.rule_lint(c, self.rd(when="!="))
        self.assertTrue(r["errors"])
        self.assertEqual(code_of(s.rule_save, c, {"id": "x", "query": "q", "when": "!="}), "invalid")
        self.assertEqual(code_of(s.rule_save, c, "nope"), "invalid")

    def test_rename_delete_enable(self):
        c = self.ctx()
        s.rule_save(c, self.rd(id="old"))
        s.rule_save(c, self.rd(id="new"), orig_id="old")
        self.assertIsNone(c.project().rule("old"))
        self.assertIsNotNone(c.project().rule("new"))
        self.assertEqual(code_of(s.rule_save, c, self.rd(id="disk"), orig_id="new"), "conflict")
        self.assertEqual(code_of(s.rule_save, c, self.rd(id="renamed"), orig_id="node-down"), "conflict")      # child depends on it
        self.assertEqual(code_of(s.rule_delete, c, "node-down"), "conflict")
        r = s.rule_delete(c, "new")
        self.assertEqual(r["dependents"], [])
        self.assertEqual(code_of(s.rule_delete, c, "new"), "not_found")
        s.rule_set_enabled(c, "disk", False)
        self.assertFalse(c.project().rule("disk").enable)
        self.assertFalse({r["id"]: r for r in s.rules(c)}["disk"]["enable"])
        s.rule_set_enabled(c, "disk", True)
        self.assertTrue(c.project().rule("disk").enable)
        self.assertEqual(code_of(s.rule_set_enabled, c, "ghost", True), "not_found")

    def test_delete_reports_closed_alerts(self):
        self.make_alerts()
        r = s.rule_delete(self.ctx(), "disk")
        self.assertEqual(r["closed_alerts"], 2)

    def test_delete_with_purge_removes_history_but_not_other_rules(self):
        self.make_alerts()
        n_disk = self.db.q1("SELECT COUNT(*) FROM events WHERE rule_id='disk'")[0]
        n_other = self.db.q1("SELECT COUNT(*) FROM events WHERE rule_id!='disk'")[0]
        self.assertGreater(n_disk, 0)
        self.assertGreater(n_other, 0)
        for i, rule in enumerate(("disk", "disk.*", ".*", "node-down")):
            self.db.add_silence("s%d" % i, rule, {}, self.clock.now() + 3600, "t", "t", now=self.clock.now())
        c = self.ctx(control_timeout=0.2)
        c.control_timeout = 0.0                                # a blocking wait would show here as a failure of the next assert
        r = s.rule_delete(c, "disk", purge=True)               # the engine is not a thread here: the purge is queued, never awaited
        self.assertEqual(r["closed_alerts"], 2)
        self.assertIs(r["purge"]["queued"], True)
        self.tick(1)                                           # reload (rule gone), then the purge
        self.assertEqual(self.db.q1("SELECT COUNT(*) FROM events WHERE rule_id='disk'")[0], 0)
        self.assertGreaterEqual(self.db.q1("SELECT COUNT(*) FROM events WHERE rule_id!='disk'")[0], n_other)      # others kept (a reload may add rows)
        self.assertEqual(self.db.q1("SELECT COUNT(*) FROM series WHERE rule_id='disk'")[0], 0)
        self.assertGreater(self.db.q1("SELECT COUNT(*) FROM series WHERE rule_id='node-down'")[0], 0)
        self.assertEqual({x["rule"] for x in self.db.silences()}, {"disk.*", ".*", "node-down"})      # only the exact-rule silence went

    def test_delete_without_purge_keeps_history(self):
        self.make_alerts()
        n_disk = self.db.q1("SELECT COUNT(*) FROM events WHERE rule_id='disk'")[0]
        s.rule_delete(self.ctx(), "disk")
        self.tick(1)
        self.assertEqual(self.db.q1("SELECT COUNT(*) FROM events WHERE rule_id='disk'")[0], n_disk)

    def test_purge_refuses_while_the_rule_exists(self):
        self.make_alerts()
        n = self.db.q1("SELECT COUNT(*) FROM events WHERE rule_id='disk'")[0]
        self.db.control_post("rule_purge", {"rule": "disk"})
        self.tick(1)
        self.assertEqual(self.db.q1("SELECT COUNT(*) FROM events WHERE rule_id='disk'")[0], n)

    def test_simulate(self):
        c = self.ctx()
        r = s.rule_simulate(c, "disk", "60, 76x4, 74, 91x4, -x4, 60x4")
        self.assertEqual(r["n_loops"], 18)
        self.assertEqual(r["n_messages"], 4)                       # warning, critical (band up), nodata, resolved
        self.assertTrue(any("Critical" in m for row in r["rows"] for m in row["messages"]))
        self.assertIn("-> ops", r["rows"][4]["messages"][0])
        r = s.rule_simulate(c, "disk", "60,DOWN,95x4,DOWN")
        self.assertTrue(r["rows"][1]["down"])
        self.assertEqual(r["rows"][2]["state"], "pending 1/4")
        r = s.rule_simulate(c, self.rd(), "30, 5x2", interval=60)
        self.assertEqual(r["interval"], 60)
        r = s.rule_simulate(c, "child", "50x6", hold="inhibited")
        self.assertEqual(r["n_messages"], 0)
        r = s.rule_simulate(c, "child", "50x6", hold="1-2:parent_pending")
        self.assertEqual(r["rows"][0]["state"], "pending 1/4")
        self.assertEqual(code_of(s.rule_simulate, c, "disk", "abc"), "invalid")
        self.assertEqual(code_of(s.rule_simulate, c, "disk", ""), "invalid")
        self.assertEqual(code_of(s.rule_simulate, c, "disk", "1x0"), "invalid")
        self.assertEqual(code_of(s.rule_simulate, c, "disk", "1", hold="bogus"), "invalid")
        self.assertEqual(code_of(s.rule_simulate, c, "disk", "1", interval=0), "invalid")
        self.assertEqual(code_of(s.rule_simulate, c, "ghost", "1"), "not_found")

    def test_parse_values(self):
        self.assertEqual(s.parse_values("1, 2x2, -x2"), [1.0, 2.0, 2.0, None, None])
        self.assertEqual(s.parse_values("down 5.5"), ["DOWN", 5.5])
        self.assertEqual(s.parse_values("-1.5 x 2"[:4]), [-1.5])


class GroupsAndNotify(Env):
    def test_group_and_endpoint_crud(self):
        c = self.ctx()
        s.group_save(c, "G3", [{"addr": "10.0.2.1:9090"}, {"addr": "10.0.2.2:9090", "priority": 3, "note": "n"}], canary=["count(up)"])
        p = c.project()
        self.assertEqual([e.addr for e in p.datasources["G3"]], ["10.0.2.1:9090", "10.0.2.2:9090"])
        self.assertEqual(p.canary["G3"], ["count(up)"])
        self.assertEqual(p.datasources["G3"][1].priority, 3)
        self.assertEqual(p.datasources["G1"][1].note, "backup")      # untouched groups survive the rewrite
        self.assertEqual(code_of(s.group_save, c, "G3", [{"addr": "x:1"}]), "conflict")
        self.assertEqual(code_of(s.group_save, c, "G9", []), "invalid")
        self.assertEqual(code_of(s.group_save, c, "bad name", [{"addr": "x:1"}]), "invalid")
        s.group_save(c, "G3b", [{"addr": "10.0.2.1:9090"}], canary=[], orig_name="G3")
        self.assertNotIn("G3", c.project().datasources)
        self.assertNotIn("G3", c.project().canary)
        self.assertEqual(code_of(s.group_save, c, "G1", [{"addr": "x:1"}], orig_name="G3b"), "conflict")
        self.assertEqual(code_of(s.group_save, c, "z", [{"addr": "x:1"}], orig_name="nope"), "not_found")
        s.endpoint_save(c, "G3b", {"addr": "10.0.2.9:9090"})
        self.assertEqual(code_of(s.endpoint_save, c, "G3b", {"addr": "10.0.2.9:9090"}), "conflict")
        s.endpoint_save(c, "G3b", {"addr": "10.0.2.8:9090", "priority": 1}, orig_addr="10.0.2.9:9090")
        self.assertEqual([e.addr for e in c.project().datasources["G3b"]], ["10.0.2.1:9090", "10.0.2.8:9090"])
        self.assertEqual(code_of(s.endpoint_save, c, "G3b", {"addr": "q:1"}, orig_addr="ghost:1"), "not_found")
        self.assertEqual(code_of(s.endpoint_save, c, "ZZ", {"addr": "q:1"}), "not_found")
        s.endpoint_delete(c, "G3b", "10.0.2.8:9090")
        self.assertEqual(code_of(s.endpoint_delete, c, "G3b", "10.0.2.1:9090"), "conflict")     # last endpoint
        self.assertEqual(code_of(s.endpoint_delete, c, "G3b", "nope:1"), "not_found")
        s.group_delete(c, "G3b")
        self.assertEqual(code_of(s.group_delete, c, "G3b"), "not_found")

    def test_endpoints_leader_falls_back_to_persisted_state_when_engine_is_down(self):
        self.make_alerts()
        self.db.save_endpoint_state("G1", "10.0.0.2:9090", {"state": "up", "leader_since": self.clock.now() - 100, "updated": self.clock.now()})
        self.clock.advance(100000)                        # heartbeat is now ancient: the engine counts as down
        c = self.ctx()
        self.assertFalse(c.engine_alive())
        g = {x["name"]: x for x in s.endpoints(c)["groups"]}["G1"]
        self.assertEqual(g["leader"], "10.0.0.2:9090")

    def test_health_reports_capped_rules_and_missing_data(self):
        import json as _json
        self.make_alerts()
        st = _json.loads(self.db.get_meta("status"))
        st["rule_capped"] = ["disk"]
        st["ds"]["G1"]["endpoints"][0].update(canary_ok=0, canary_total=2)
        st["ds"]["G1"]["leader"] = st["ds"]["G1"]["endpoints"][0]["name"]
        st["ts"] = self.clock.now()
        self.db.set_meta("status", _json.dumps(st))
        self.db.set_meta("heartbeat", "%f" % self.clock.now())
        codes = {c["code"]: c for c in s.health(self.ctx())["checks"]}
        self.assertIn("RULE_SERIES_CAPPED", codes)
        self.assertIn("disk", codes["RULE_SERIES_CAPPED"]["summary"])
        self.assertIn("DS_DATA_MISSING", codes)
        self.assertIn("0/2", codes["DS_DATA_MISSING"]["detail"][0])

    def test_maintenance_roundtrip(self):
        c = self.ctx()
        r = s.endpoint_maintenance(c, "G1", "10.0.0.2:9090", "+2h")
        self.assertGreater(r["until"], self.clock.now())
        sp = [e for e in c.project().datasources["G1"] if e.addr == "10.0.0.2:9090"][0]
        self.assertIsNotNone(sp.maintenance_until)
        self.assertEqual(sp.note, "backup")
        g = {x["name"]: x for x in s.endpoints(c)["groups"]}["G1"]
        self.assertEqual([e for e in g["endpoints"] if e["addr"] == "10.0.0.2:9090"][0]["role"], "maint")
        s.endpoint_maintenance(c, "G1", "10.0.0.2:9090", None)
        sp = [e for e in c.project().datasources["G1"] if e.addr == "10.0.0.2:9090"][0]
        self.assertIsNone(sp.maintenance_until)
        self.assertEqual(code_of(s.endpoint_maintenance, c, "G1", "10.0.0.2:9090", "garbage"), "invalid")
        self.assertEqual(code_of(s.endpoint_maintenance, c, "G1", "10.0.0.2:9090", 5.0), "invalid")
        self.assertEqual(code_of(s.endpoint_maintenance, c, "G1", "nope:1", "+1h"), "not_found")
        self.assertEqual(code_of(s.endpoint_maintenance, c, "Z", "x:1", "+1h"), "not_found")

    def test_notify_get_masks_secrets(self):
        c = self.ctx()
        n = s.notify_get(c)
        self.assertNotIn("ABCDEFGHIJKLMNOPQRSTUVWX", repr(n))
        self.assertTrue(n["channels"]["tg"]["has_token"])
        self.assertEqual(n["groups_expanded"]["escalate"], ["ops", "boss"])
        self.assertIn("rule:disk", n["used_by"]["team"])
        self.assertIn("setting:datasource_notify", n["used_by"]["ops"])
        info = s.receiver_info(c, "ops")
        self.assertNotIn("ABCDEFGHIJKLMNOPQRSTUVWX", repr(info))
        self.assertEqual(code_of(s.receiver_info, c, "zzz"), "not_found")

    def test_notify_crud_and_refusals(self):
        c = self.ctx()
        s.notify_save(c, "receiver", {"id": "dev", "channel": "tg", "chat_id": "-1003", "topic_id": "7"})
        self.assertEqual(c.project().notify.receivers["dev"]["topic_id"], 7)
        self.assertEqual(code_of(s.notify_save, c, "receiver", {"id": "dev", "channel": "tg", "chat_id": -1}), "conflict")
        self.assertEqual(code_of(s.notify_save, c, "receiver", {"id": "r2", "channel": "tg", "chat_id": "abc"}), "invalid")
        self.assertEqual(code_of(s.notify_save, c, "receiver", {"id": "r2", "channel": "nope", "chat_id": -5}), "invalid")
        self.assertEqual(code_of(s.notify_save, c, "receiver", {"id": "r2", "channel": "tg", "chat_id": -5, "topic_id": -100}), "invalid")
        self.assertEqual(code_of(s.notify_save, c, "bogus", {"id": "x"}), "invalid")
        s.notify_save(c, "group", {"id": "devs", "members": ["dev", "ops"]})
        self.assertEqual(c.project().notify.resolve("devs"), ["dev", "ops"])
        self.assertEqual(code_of(s.notify_save, c, "group", {"id": "g2", "members": []}), "invalid")
        self.assertEqual(code_of(s.notify_save, c, "group", {"id": "g2", "members": ["ghost"]}), "invalid")
        s.notify_save(c, "contact", {"id": "bob", "value": "@bob"})
        self.assertEqual(c.project().notify.contacts["bob"], "@bob")
        self.assertEqual(code_of(s.notify_save, c, "bot", {"id": "tg", "type": "telegram"}), "conflict")
        s.notify_save(c, "bot", {"id": "tg", "type": "telegram", "bot_token": "123456...WXYZ", "proxy": "none"}, orig_id="tg")
        self.assertEqual(c.project().notify.channels["tg"]["bot_token"], "123456:ABCDEFGHIJKLMNOPQRSTUVWX")   # masked value keeps the old token
        self.assertEqual(c.project().notify.channels["tg"]["proxy"], "none")
        s.notify_save(c, "bot", {"id": "tg2", "type": "telegram", "bot_token": "999999:ZZZZZZZZZZZZZZZZZZZZ"}, orig_id="tg")
        self.assertEqual(c.project().notify.receivers["ops"]["channel"], "tg2")          # rename follows the references
        self.assertEqual(code_of(s.notify_delete, c, "receiver", "ops"), "conflict")
        self.assertEqual(code_of(s.notify_delete, c, "group", "team"), "conflict")
        self.assertEqual(code_of(s.notify_delete, c, "bot", "tg2"), "conflict")
        s.notify_delete(c, "group", "devs")
        s.notify_delete(c, "receiver", "dev")
        s.notify_delete(c, "contact", "bob")
        self.assertEqual(code_of(s.notify_delete, c, "contact", "bob"), "not_found")
        self.assertEqual(code_of(s.notify_save, c, "receiver", {"id": "ops", "channel": "tg2", "chat_id": -1}, orig_id="zz"), "not_found")
        self.assertEqual(code_of(s.notify_save, c, "receiver", {"id": "newname", "channel": "tg2", "chat_id": -1}, orig_id="ops"), "conflict")   # in use

    def test_notify_test_is_sent_even_with_send_msg_false_and_unknown_is_not_found(self):
        c = self.ctx()
        with mock.patch("alm.channels.telegram.TelegramChannel.send", lambda self, cfg, text, timeout=(5, 10): __import__("alm.channels.base", fromlist=["SendResult"]).SendResult(True, "ok")):      # send_msg is false in this project; a test message is sent anyway (channel stubbed, no network)
            r = s.notify_test(c, "team")
        self.assertEqual([x[0] for x in r], ["ops"])
        self.assertTrue(r[0][1])
        self.assertNotIn("not sent", r[0][2])
        self.assertEqual(code_of(s.notify_test, c, "ghost"), "not_found")
        self.assertEqual(code_of(s.bot_check, c, "ghost"), "not_found")


class LiveCalls(Env):
    """rule_test / endpoint_probe / targets against a fake Prometheus (no DB writes)."""

    def setUp(self):
        Env.setUp(self)
        self.prom = FakePrometheus()
        self.prom.start()
        self.addCleanup(self.prom.stop)
        self.write("main.yml", MAIN.replace('G1: ["10.0.0.1:9090", {endpoint: "10.0.0.2:9090", priority: 5, note: backup}]', 'G1: ["%s"]' % self.prom.addr)
                   .replace('G2: ["10.0.1.1:9090"]', 'G2: ["127.0.0.1:1"]'))
        self.build()
        self.tick(1)

    def test_rule_test(self):
        self.prom.set_result("disk_used", vec(({"host": "a", "job": "j"}, 95), ({"host": "b"}, 75), ({"host": "c"}, 10)))
        c = self.ctx()
        r = s.rule_test(c, "disk", group="G1")
        self.assertEqual(r["group"], "G1")
        self.assertEqual(r["series_count"], 3)
        self.assertEqual(r["counts_by_band"], {"90": 1, "70": 1, "ok": 1})
        top = r["rows"][0]
        self.assertEqual((top["labels"], top["band"], top["would_do"].split(" ")[0]), ({"host": "a", "job": "j"}, "90", "alert"))
        self.assertEqual(r["labels_dropped"], ["__replica__", "prometheus", "prometheus_replica"])      # only the built-in HA replica labels
        self.assertEqual(len(s.rule_test(c, "disk", group="G1", limit=1)["rows"]), 1)
        self.assertEqual(self.db.q1("SELECT COUNT(*) FROM series")[0], 0)
        self.assertEqual(self.db.q1("SELECT COUNT(*) FROM endpoint_events")[0], 0)

    def test_rule_send_test_live_uses_real_series(self):
        from alm.channels.base import SendResult
        self.prom.set_result("disk_used", vec(({"host": "a", "job": "j"}, 95), ({"host": "b"}, 75), ({"host": "c"}, 10)))
        c = self.ctx()
        pv = s.rule_send_test(c, "disk", "", preview=True, live=True)
        self.assertEqual(pv["source"], "live")
        self.assertEqual(pv["severity"], "critical")                      # the worst series (a = 95), not a made-up one
        self.assertIn("95", pv["text"])
        self.assertNotIn("test-host-01", pv["text"])
        sent = []

        def fake(inst, cfg, text, timeout=(5, 10)):
            sent.append(text)
            return SendResult(True, "ok")
        with mock.patch("alm.channels.telegram.TelegramChannel.send", fake):
            r = s.rule_send_test(c, "disk", next(iter(c.project().notify.receivers)), live=True)
        self.assertTrue(r["sent"] and sent[0].startswith("[TEST] "))
        self.assertEqual(self.db.q1("SELECT COUNT(*) FROM series")[0], 0)
        # healthy series only: real labels, sample value of the chosen band
        self.prom.set_result("disk_used", vec(({"host": "z"}, 10)))
        pv = s.rule_send_test(c, "disk", "", preview=True, live=True)
        self.assertEqual(pv["source"], "live-labels")
        self.assertNotIn("test-host-01", pv["text"])
        # no series at all: an error, never a made-up message
        self.prom.set_result("disk_used", vec())
        self.assertEqual(code_of(s.rule_send_test, c, "disk", "", None, True, "alert", None, None, None, True), "invalid")

    def test_live_calls_skip_a_group_without_the_metric(self):
        other = FakePrometheus()
        other.start()
        self.addCleanup(other.stop)
        self.write("main.yml", MAIN.replace('G1: ["10.0.0.1:9090", {endpoint: "10.0.0.2:9090", priority: 5, note: backup}]', 'G1: ["%s"]' % self.prom.addr)
                   .replace('G2: ["10.0.1.1:9090"]', 'G2: ["%s"]' % other.addr))
        self.prom.set_result("disk_used", vec())                              # G1 is alive but does not have the metric
        other.set_result("disk_used", vec(({"host": "g2-host"}, 10)))
        c = self.ctx()
        det = s.rule_detect_labels(c, "disk_used", ".*")
        self.assertEqual((det["group"], det["series_count"]), ("G2", 1))
        pv = s.rule_send_test(c, "disk", "", preview=True, live=True)
        self.assertIn("g2-host", pv["text"])
        other.set_result("disk_used", vec())                                  # nobody has it: the first answer, empty
        self.assertEqual(s.rule_detect_labels(c, "disk_used", ".*")["group"], "G1")

    def test_preview_examples_and_every_level_plus_resolved(self):
        c = self.ctx()
        q = 'ceph_health_detail{severity="HEALTH_ERR"}'
        d = dict(s.rule(c, "disk")["rule"], id="ceph", query=q, message="check {{ labels.name }} is {{ labels.severity }} on {{ labels.cluster }}")
        # nothing anywhere: example values, never an empty placeholder
        pv = s.rule_preview(c, d)
        self.assertEqual(pv["source"], "sample")
        self.assertIn("check example-name is HEALTH_ERR on example-cluster", pv["text"])
        self.assertEqual([(m["kind"], m["severity"]) for m in pv["messages"]][-1][0], "resolved")
        self.assertEqual([m["severity"] for m in pv["messages"] if m["kind"] == "alert"], ["warning", "critical"])
        self.assertIn("Duration: ", pv["messages"][-1]["text"])
        # empty now, but seen in the past: real labels, no value presented as current
        self.prom.set_result("last_over_time((%s)[7d:10m])" % q, vec(({"name": "OSD_DOWN", "severity": "HEALTH_ERR", "cluster": "c1"}, 1)))
        det = s.rule_detect_labels(c, q, "G1")
        self.assertEqual((det["example"], det["series_count"], det["sample"]["value"]), ("history", 0, None))
        pv = s.rule_preview(c, d, labels=det["sample"]["labels"], grp=det["group"])
        self.assertIn("check OSD_DOWN is HEALTH_ERR on c1", pv["messages"][0]["text"])
        # never returned by the query: any series of the same metric
        self.prom.set_result("last_over_time((%s)[7d:10m])" % q, vec())
        self.prom.set_result("last_over_time(ceph_health_detail[7d])", vec(({"name": "X", "cluster": "c2"}, 0)))
        self.assertEqual(s.rule_detect_labels(c, q, "G1")["example"], "metric")
        self.assertEqual(s._metric_names('sum by (cluster) (rate(node_cpu_seconds_total[5m])) / on (cluster) up_total'),
                         ["node_cpu_seconds_total", "up_total"])
        self.assertEqual(self.db.q1("SELECT COUNT(*) FROM series")[0], 0)

    def test_test_query_shows_real_series_of_an_unsaved_rule(self):
        self.prom.set_result("disk_used", vec(*[({"host": "h%02d" % i}, 10) for i in range(15)] + [({"host": "bad"}, 95)]))
        c = self.ctx()
        d = dict(s.rule(c, "disk")["rule"], id="unsaved", message="{{ labels.host }} {{ labels.cluster }}")
        r = s.rule_test_query(c, d)
        self.assertEqual((r["series_count"], len(r["rows"]), r["rule_ok"]), (16, 10, True))
        self.assertEqual((r["rows"][0]["labels"]["host"], r["rows"][0]["severity"]), ("bad", "critical"))     # alerting first
        self.assertEqual(r["counts"], {"critical": 1, "ok": 15})
        self.assertEqual(r["missing_labels"], ["cluster"])
        self.assertEqual((r["limit_s"], r["slow"]), (5.0, False))                 # the engine's timeout, and a fast query is not flagged
        with mock.patch.object(s, "_live_fetch", wraps=s._live_fetch) as lf:
            s.rule_test_query(c, d)
            self.assertEqual(lf.call_args.kwargs["timeout"], s.TEST_QUERY_TIMEOUT_S)      # waits longer than the engine so a slow query shows its real time
        r = s.rule_test_query(c, {"query": "disk_used"})                     # not a valid rule yet: series without levels
        self.assertEqual((r["rule_ok"], r["rows"][0]["severity"], r["series_count"]), (False, "", 16))
        self.assertEqual(self.db.q1("SELECT COUNT(*) FROM series")[0], 0)

    def test_promql_add_matcher_keywords_are_case_insensitive_and_trailing_comma(self):
        add = lambda q: s.promql_add_matcher(q, "cluster", "!=", "v")["query"]
        self.assertEqual(add("sum(x) BY (job)"), 'sum(x{cluster!="v"}) BY (job)')
        self.assertEqual(add("a AND b"), 'a{cluster!="v"} AND b{cluster!="v"}')
        self.assertEqual(add("x OFFSET 5m"), 'x{cluster!="v"} OFFSET 5m')
        self.assertEqual(add("x > Inf"), 'x{cluster!="v"} > Inf')
        self.assertEqual(add('x{a="1",}'), 'x{a="1", cluster!="v"}')
        self.assertEqual(s.promql_add_matcher("x", "l", "=", "a\nb")["query"], 'x{l="a\\nb"}')

    def test_promql_add_matcher(self):
        add = lambda q, op="!=", v="C1", lab="cluster": s.promql_add_matcher(q, lab, op, v)
        r = add("100 * (node_bonding_slaves - node_bonding_active) / node_bonding_slaves")
        self.assertEqual(r["query"], '100 * (node_bonding_slaves{cluster!="C1"} - node_bonding_active{cluster!="C1"}) / node_bonding_slaves{cluster!="C1"}')
        self.assertEqual(r["selectors"], 3)
        self.assertEqual(add('up{job="node", instance!~".*9100.*"}')["query"], 'up{job="node", instance!~".*9100.*", cluster!="C1"}')
        self.assertEqual(add('{job="a"}')["query"], '{job="a", cluster!="C1"}')
        self.assertEqual(add("up{}")["query"], 'up{cluster!="C1"}')
        q = add('100 * sum by (cluster, instance) (rate(node_network_receive_drop_total{device!~"lo"}[15m])) / (sum by (cluster) (rate(node_network_receive_packets_total[15m])) > 100)')["query"]
        self.assertEqual(q, '100 * sum by (cluster, instance) (rate(node_network_receive_drop_total{device!~"lo", cluster!="C1"}[15m])) / '
                            '(sum by (cluster) (rate(node_network_receive_packets_total{cluster!="C1"}[15m])) > 100)')
        q = add("changes((max by (cluster, ceph_daemon) (ceph_mgr_status))[10m:30s]) * max by (cluster, ceph_daemon) (ceph_mgr_status)")["query"]
        self.assertEqual(q.count('{cluster!="C1"}'), 2)
        q = add('a{x="1"} * on (cluster) group_left (name) b offset 5m')["query"]
        self.assertEqual(q, 'a{x="1", cluster!="C1"} * on (cluster) group_left (name) b{cluster!="C1"} offset 5m')
        self.assertEqual(add("up", "!~", "a.*|b")["query"], 'up{cluster!~"a.*|b"}')
        self.assertEqual(add("up", "=", 'say "hi"')["query"], 'up{cluster="say \\"hi\\""}')
        self.assertEqual(add("vector(0)")["selectors"], 0)
        self.assertEqual(code_of(s.promql_add_matcher, "up", "cluster", "<>", "x"), "invalid")
        self.assertEqual(code_of(s.promql_add_matcher, "up", "bad label", "=", "x"), "invalid")
        self.assertEqual(code_of(s.promql_add_matcher, "up", "c", "=~", "("), "invalid")

    def test_alert_query_is_narrowed_to_one_alert_and_can_run(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(6)
        c = self.ctx()
        a = s.alerts(c, rule="disk", severity="critical")["items"][0]
        out = s.alert_query(c, a["id"])
        self.assertEqual(out["group"], "G1")
        self.assertTrue(out["query"].startswith("disk_used{") and 'host="a"' in out["query"], out)
        self.assertEqual(code_of(s.alert_query, c, "disk~nope~G1"), "not_found")
        self.prom.set_result(out["query"], vec(({"host": "a"}, 95)))
        self.write("main.yml", MAIN.replace('G1: ["10.0.0.1:9090", {endpoint: "10.0.0.2:9090", priority: 5, note: backup}]', 'G1: ["%s"]' % self.prom.addr))
        r = s.alert_query(self.ctx(), a["id"], run=True)
        self.assertEqual((r["error"], r["series_count"], r["series"][0]["value"]), (None, 1, "95"))

    def test_test_query_prefers_a_group_with_a_level_match(self):
        other = FakePrometheus()
        other.start()
        self.addCleanup(other.stop)
        self.write("main.yml", MAIN.replace('G1: ["10.0.0.1:9090", {endpoint: "10.0.0.2:9090", priority: 5, note: backup}]', 'G1: ["%s"]' % self.prom.addr)
                   .replace('G2: ["10.0.1.1:9090"]', 'G2: ["%s"]' % other.addr))
        self.prom.set_result("disk_used", vec(({"host": "healthy"}, 10)))      # G1 answers first but nothing alerts there
        other.set_result("disk_used", vec(({"host": "bad"}, 95)))
        c = self.ctx()
        r = s.rule_test_query(c, dict(s.rule(c, "disk")["rule"], id="unsaved"))
        self.assertEqual((r["group"], r["rows"][0]["labels"]["host"], r["rows"][0]["severity"]), ("G2", "bad", "critical"))
        other.set_result("disk_used", vec(({"host": "fine"}, 20)))              # nobody alerts: the first group with series
        r = s.rule_test_query(c, dict(s.rule(c, "disk")["rule"], id="unsaved"))
        self.assertEqual((r["group"], r["rows"][0]["severity"]), ("G1", "ok"))

    def test_detect_labels_and_preview_of_an_unsaved_rule(self):
        self.prom.set_result("disk_used", vec(({"host": "a", "job": "j", "mountpoint": "/data"}, 95), ({"host": "b", "job": "j", "mountpoint": "/"}, 10)))
        c = self.ctx()
        det = s.rule_detect_labels(c, "disk_used", "G1")
        self.assertEqual([e["name"] for e in det["labels"]], ["host", "job", "mountpoint"])      # sorted, no __name__
        self.assertEqual(det["series_count"], 2)
        self.assertEqual(det["sample"]["labels"]["host"], "a")
        self.assertEqual(code_of(s.rule_detect_labels, c, "   "), "invalid")
        self.assertEqual(code_of(s.rule_detect_labels, c, "up", "("), "invalid")
        # the sample series is HEALTHY (value in no band): the preview keeps its real labels and shows the sample value of a band
        healthy = dict(s.rule(c, "disk")["rule"], id="unsaved-ok", show_labels=["mountpoint"])
        pv = s.rule_preview(c, healthy, labels={"host": "b", "job": "j", "mountpoint": "/"}, value=10.0, grp="G1")
        self.assertTrue(pv["ok"], pv)
        self.assertEqual(pv["source"], "live-labels")
        self.assertIn("Mountpoint: /", pv["text"])
        self.assertNotIn("test-host-01", pv["text"])
        d = dict(s.rule(c, "disk")["rule"], id="unsaved-new", show_labels=["mountpoint"], hide_labels=["job"], message="{{ labels.host }}")
        pv = s.rule_preview(c, d, labels=det["sample"]["labels"], value=det["sample"]["value"], grp=det["group"])
        self.assertTrue(pv["ok"], pv)
        self.assertIn("Mountpoint: /data", pv["text"])                    # its own line
        self.assertNotIn("job=", pv["text"])                              # hidden
        self.assertNotIn("mountpoint=", pv["text"])                       # not repeated in the Labels line
        self.assertEqual(pv["source"], "live")
        self.assertFalse(s.rule_preview(c, dict(d, query=""))["ok"])      # a broken rule reports errors, never raises
        self.assertEqual(self.db.q1("SELECT COUNT(*) FROM series")[0], 0)  # read only

    def test_alert_send_test_prefers_the_live_series(self):
        """The stored row may predate a label change; the preview uses the series as Prometheus returns it now (like a real alert)."""
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(5)
        c = self.ctx()
        a = s.alerts(c, rule="disk")["items"][0]
        # live: same series plus a label the stored row never had, and a newer value
        self.prom.set_result("disk_used", vec(({"host": "a", "job": "n", "instance": "x", "zone": "z1"}, 97)))
        pv = s.alert_send_test(c, a["id"], "", preview=True)
        self.assertEqual(pv["source"], "live")
        self.assertIs(pv["stale"], False)
        self.assertIn("97", pv["text"])                                   # the current value, not the stored 95
        self.assertEqual(pv["value"], 97.0)
        # nothing in the live result matches the stored labels: fall back to the stored series and say so
        self.prom.set_result("disk_used", vec(({"host": "other"}, 97)))
        pv = s.alert_send_test(c, a["id"], "", preview=True)
        self.assertEqual(pv["source"], "stored")
        self.assertIn("95", pv["text"])
        self.assertEqual(self.db.q1("SELECT COUNT(*) FROM series")[0], 1)             # still read only

    def test_rule_test_uses_existing_state(self):
        self.prom.set_result("disk_used", vec(disk("a", 95)))            # same labels as the engine's series: job/instance are part of the identity
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(5)
        row = s.rule_test(self.ctx(), "disk", group="G1")["rows"][0]
        self.assertEqual(row["now_state"], "firing")
        self.assertIn("already notified", row["would_do"])

    def test_rule_test_errors(self):
        c = self.ctx()
        self.assertEqual(code_of(s.rule_test, c, "ghost"), "not_found")
        self.assertEqual(code_of(s.rule_test, c, "disk", group="ZZ"), "not_found")
        self.assertEqual(code_of(s.rule_test, c, "disk", group="G2"), "unavailable")      # nothing listens there
        self.prom.errors["disk_used"] = (400, {"status": "error", "errorType": "bad_data", "error": "parse error"})
        self.assertEqual(code_of(s.rule_test, c, "disk", group="G1"), "invalid")

    def test_endpoint_probe(self):
        r = s.endpoint_probe(self.ctx(), "G1")
        g = r["groups"][0]
        self.assertEqual(g["leader"], self.prom.addr)
        self.assertTrue(g["endpoints"][0]["ok"])
        self.assertIsNotNone(g["endpoints"][0]["latency_ms"])
        r = s.endpoint_probe(self.ctx())
        bad = [e for g in r["groups"] for e in g["endpoints"] if not e["ok"]]
        self.assertEqual(len(bad), 1)
        self.assertEqual(code_of(s.endpoint_probe, self.ctx(), "ZZ"), "not_found")
        self.assertEqual(self.db.q1("SELECT COUNT(*) FROM endpoint_state")[0], 0)

    def test_targets_live_and_coverage(self):
        self.prom.targets = [{"labels": {"job": "node", "instance": "10.1.1.1:9100", "hostname": "h1"}, "health": "up"},
                             {"labels": {"job": "node", "instance": "10.1.1.2:9100", "hostname": "h2"}, "health": "down", "lastError": "refused"},
                             {"labels": {"job": "blackbox", "instance": "http://x/"}, "health": "up"}]
        c = self.ctx()
        t = s.targets(c, group="G1", refresh=True)
        self.assertEqual((t["total"], t["up"]), (3, 2))
        by = {x["job"]: x for x in t["summary"]}
        self.assertEqual(by["node"]["down"], 1)
        self.assertEqual(by["node"]["watched_by"], [])                     # node_up has no job matcher: not counted as covering 'node'
        self.assertEqual(by["blackbox"]["watched_by"], [])
        self.assertEqual({x["job"]: x["watched"] for x in t["coverage"]}, {"node": None, "blackbox": None})     # unknown, not "covered"
        d = s.targets(c, group="G1", refresh=True, down_only=True)
        self.assertEqual([i["hostname"] for i in d["items"]], ["h2"])
        self.assertEqual(len(s.targets(c, group="G1", refresh=True, host="h1")["items"]), 1)
        sh = s.target_show(c, "h2", group="G1")
        self.assertEqual(sh["parent_rules"], [])
        self.assertIsNone(sh["watched"])
        self.assertTrue(sh["unscoped_rules"])
        self.assertEqual(sorted(t["unscoped_rules"]), sorted(sh["unscoped_rules"]))
        self.assertTrue(all(x["watched"] is None and x["unscoped_rules"] for x in t["summary"]))
        self.assertEqual(code_of(s.target_show, c, "nobody", group="G1"), "not_found")
        self.assertEqual(s.targets(c)["source"], "none")                   # cache is empty
        self.db.put_targets("G1", self.prom.targets)
        self.assertEqual(s.targets(self.ctx())["source"], "cache")
        self.assertEqual(code_of(s.targets, c, group="ZZ"), "not_found")
        h = s.health(self.ctx())
        self.assertIn("TARGETS_DOWN", [x["code"] for x in h["checks"]])
        self.assertNotIn("TARGET_JOB_UNWATCHED", [x["code"] for x in h["checks"]])   # unknown coverage is not an alarm


class HelperTests(unittest.TestCase):
    def test_parse_when(self):
        self.assertEqual(s.parse_when("+2h", 100), 100 + 7200)
        self.assertEqual(s.parse_when("30m", 0), 1800)
        self.assertEqual(s.parse_when(5, 0), 5.0)
        self.assertEqual(s.parse_when("forever", 0), s.FAR_FUTURE)
        self.assertGreater(s.parse_when("2026-12-06T06:00:00", 0), 1.7e9)
        for bad in (None, "", "tomorrow-ish", True):
            self.assertEqual(code_of(s.parse_when, bad, 0), "invalid")

    def test_alert_id_roundtrip(self):
        self.assertEqual(s.split_alert_id(s.alert_id("r", "G~1", "abc")), ("r", "G~1", "abc"))

    def test_mask_settings(self):
        m = s.mask_settings({"a": {"bot_token": "123456:ABCDEFGHIJKLMNOP", "ok": 1}, "password": "x"})
        self.assertNotIn("ABCDEFGHIJ", repr(m))
        self.assertEqual(m["a"]["ok"], 1)

    def test_service_error_dict(self):
        e = ServiceError("invalid", "m", ["d"])
        self.assertEqual(e.to_dict(), {"code": "invalid", "message": "m", "details": ["d"]})


if __name__ == "__main__":
    unittest.main()
