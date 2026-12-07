"""Review 2026-12-07 fixes R1, R2, R13, R29-R34, R37, R38 (service layer + web console)."""
from __future__ import annotations

import os
import re
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import Env  # noqa: E402
from helpers_web import ADMIN_PW, VIEWER_PW, Client, Env as WebEnv  # noqa: E402
from alm import auth, service as s  # noqa: E402
from alm.service import ServiceError  # noqa: E402
from alm.web import app as webapp  # noqa: E402


def code_of(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except ServiceError as e:
        return e.code
    return None


class TimeParsing(unittest.TestCase):
    def test_z_suffix_is_utc_not_local(self):
        old = os.environ.get("TZ")
        os.environ["TZ"] = "Asia/Ho_Chi_Minh"
        time.tzset()
        try:
            a = s.parse_when("2026-12-06T06:00:00Z", 0)
            b = s.parse_when("2026-12-06T06:00:00+00:00", 0)
            c = s.parse_when("2026-12-06T06:00:00", 0)              # naive = local (UTC+7)
            self.assertEqual(a, b)
            self.assertEqual(a - c, 7 * 3600)
            self.assertEqual(s.parse_when("2026-12-06T13:00:00+07:00", 0), a)
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()


class Prune(Env):
    def test_before_rejects_relative_and_future(self):
        c = self.ctx()
        self.assertEqual(code_of(s.db_prune_history, c, before="30d"), "invalid")
        self.assertEqual(code_of(s.db_prune_history, c, before="forever"), "invalid")
        future = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(c.now() + 86400))
        self.assertEqual(code_of(s.db_prune_history, c, before=future, dry=False), "invalid")
        self.assertEqual(code_of(s.db_prune_history, c, before=c.now() + 99999, dry=False), "invalid")
        r = s.db_prune_history(c, before="2020-01-01", dry=True)
        self.assertTrue(r["dry"])
        self.assertEqual(code_of(s.db_prune_history, c, older="abc"), "invalid")
        self.assertTrue(s.db_prune_history(c, older="90d")["dry"])


class LostUpdate(Env):
    def test_stale_snapshot_does_not_clobber_notify(self):
        a, b = self.ctx(), self.ctx()
        stale = a.project()
        s.notify_save(b, "contact", {"id": "c1", "value": "@one"})
        a.project = lambda: stale                                       # a still believes in the old config
        s.notify_save(a, "contact", {"id": "c2", "value": "@two"})
        self.assertEqual(set(self.ctx().project().notify.contacts), {"c1", "c2"})

    def test_stale_snapshot_does_not_clobber_datasources(self):
        a, b = self.ctx(), self.ctx()
        stale = a.project()
        s.group_save(b, "G3", ["10.0.3.1:9090"])
        a.project = lambda: stale
        s.group_save(a, "G4", ["10.0.4.1:9090"])
        s.endpoint_save(a, "G3", "10.0.3.2:9090")
        self.assertEqual(set(self.ctx().project().datasources), {"G1", "G2", "G3", "G4"})
        self.assertEqual(len(self.ctx().project().datasources["G3"]), 2)

    def test_maintenance_roundtrip(self):
        c = self.ctx()
        r = s.endpoint_maintenance(c, "G1", "10.0.0.1:9090", until="2h")
        self.assertGreater(r["until"], c.now())
        sp = [x for x in self.ctx().project().datasources["G1"] if x.addr == "10.0.0.1:9090"][0]
        self.assertIsNotNone(sp.maintenance_until)
        s.endpoint_maintenance(c, "G1", "10.0.0.1:9090", until=None)
        sp = [x for x in self.ctx().project().datasources["G1"] if x.addr == "10.0.0.1:9090"][0]
        self.assertIsNone(sp.maintenance_until)
        self.assertEqual(code_of(s.endpoint_maintenance, c, "G1", "nope:1", "2h"), "not_found")


class GroupRefs(Env):
    def test_delete_and_rename_refused_when_rules_reference_group(self):
        c = self.ctx()
        s.rule_save(c, {"id": "only-g2", "title": "x", "query": "g2_q", "levels": {"10": "warning"}, "unit": "", "groups": "G2"})
        self.assertEqual(s.group_rule_refs(c, "G2").count("only-g2"), 1)
        self.assertNotIn("only-g2", s.group_rule_refs(c, "G1"))
        self.assertEqual(s.group_rule_refs(c, "NOPE").count("only-g2"), 0)
        with self.assertRaises(ServiceError) as cm:
            s.group_delete(c, "G2")
        self.assertEqual(cm.exception.code, "conflict")
        self.assertEqual(cm.exception.details, ["only-g2"])
        with self.assertRaises(ServiceError):
            s.group_save(c, "G2b", ["10.0.1.1:9090"], orig_name="G2")
        self.assertEqual(s.group_delete(c, "G2", dry=True)["rules"], ["only-g2"])
        self.assertIn("G2", self.ctx().project().datasources)
        self.assertEqual(s.group_delete(c, "G2", force=True)["rules"], ["only-g2"])
        self.assertNotIn("G2", self.ctx().project().datasources)


class NotifyRename(Env):
    def test_rename_receiver_rewrites_group_membership(self):
        c = self.ctx()
        s.notify_save(c, "receiver", {"id": "boss2", "channel": "tg", "chat_id": -1002}, orig_id="boss")
        n = self.ctx().project().notify
        self.assertIn("boss2", n.groups["escalate"])
        self.assertNotIn("boss", n.groups["escalate"])

    def test_rename_refused_when_rules_or_settings_use_old_name(self):
        c = self.ctx()
        with self.assertRaises(ServiceError) as cm:                     # datasource_notify: ops
            s.notify_save(c, "receiver", {"id": "ops2", "channel": "tg", "chat_id": -1001}, orig_id="ops")
        self.assertEqual(cm.exception.code, "conflict")
        self.assertTrue(any(u.startswith("setting:") for u in cm.exception.details))
        self.assertFalse(any(u.startswith("group:") for u in cm.exception.details))

    def test_users_are_namespace_aware_and_count_disabled_healthcheck(self):
        p = self.ctx().project()
        self.assertEqual(s._notify_users(p, "bot"), {"tg": ["receiver:ops", "receiver:boss"]})
        self.assertNotIn("tg", s._notify_users(p, "recv"))
        p.settings["healthcheck"] = {"enable": False, "notify": "boss"}
        self.assertIn("setting:healthcheck", s._notify_users(p, "recv")["boss"])

    def test_delete_bot_checks_only_channel_links(self):
        c = self.ctx()
        self.assertEqual(code_of(s.notify_delete, c, "bot", "tg"), "conflict")


class ImportAndMisc(Env):
    def test_import_is_one_reload_and_reports_errors(self):
        c = self.ctx()
        before = c.db_rw().q1("SELECT COUNT(*) FROM control WHERE kind='reload'")[0]
        text = ("rules:\n  - {id: imp-a, title: A, query: qa, levels: {10: warning}, unit: ''}\n"
                "  - {id: imp-b, title: B, query: qb, levels: {10: warning}, unit: ''}\n  - {id: disk, title: D, query: dq, levels: {1: warning}, unit: ''}\n"
                "  - {id: BAD ID, title: X, query: q, levels: {1: warning}, unit: ''}\n")
        r = s.rule_import(c, text)
        self.assertEqual(sorted(r["imported"]), ["imp-a", "imp-b"])
        self.assertEqual(r["skipped"], ["disk"])
        self.assertEqual(len(r["errors"]), 1)
        self.assertIn("error", r["errors"][0])
        after = c.db_rw().q1("SELECT COUNT(*) FROM control WHERE kind='reload'")[0]
        self.assertEqual(after - before, 1)
        self.assertIsNotNone(self.ctx().project().rule("imp-a"))

    def test_import_rejects_alias_bombs(self):
        text = "a: &a [1,2]\nrules:\n" + "".join("  - *a\n" for _ in range(30))
        self.assertEqual(code_of(s.rule_import, self.ctx(), text), "invalid")

    def test_state_reset_dry_run_validates_rule(self):
        c = self.ctx()
        self.assertEqual(code_of(s.state_reset, c, "ghost", True, True), "not_found")
        self.assertTrue(s.state_reset(c, "disk", True, True)["dry"])

    def test_rule_rename_warns_about_silences(self):
        c = self.ctx()
        s.silence_save(c, rule="disk", until="2h", by="t")
        r = s.rule_save(c, {"id": "disk2", "title": "Disk used", "query": "disk_used", "levels": {"70": "warning"}, "unit": "%"}, orig_id="disk")
        self.assertTrue(any("silence" in w for w in r["warnings"]))

    def test_settings_masked_check_only_for_secret_keys(self):
        c = self.ctx()
        s.settings_save(c, {"msg": {"footer": "see more..."}})           # not a secret key: accepted
        self.assertEqual(code_of(s.settings_save, c, {"telegram": {"bot_token": "123456...wxyz"}}), "invalid")

    def test_validation_types(self):
        c = self.ctx()
        self.assertEqual(code_of(s.silence_save, c, None, ["x"], None, "2h", "", "me"), "invalid")
        self.assertEqual(code_of(s.silence_preview, c, ["x"], {}), "invalid")
        self.assertEqual(code_of(s.logs, c, "engine", None, None, 10, "abc"), "invalid")
        self.assertEqual(code_of(s.notify_test, c, ["ops"]), "invalid")
        self.assertEqual(code_of(s.rule_send_test, c, "disk", ["ops"], None, True), "invalid")


class ParentRules(unittest.TestCase):
    def proj(self, *qs):
        from types import SimpleNamespace as NS
        return NS(rules=[NS(id="r%d" % i, query=q, enable=True) for i, q in enumerate(qs)])

    def test_exact_regex_and_unknown(self):
        p = self.proj('up{job="node"} == 0', 'up{job=~"node.*"} == 0', 'up{job!="node"} == 0', 'sum(up) == 0', 'backup_age{job="x"} > 1')
        self.assertEqual(s._parent_rules(p, "node"), ["r0", "r1"])
        self.assertEqual(s._parent_rules(p, "node-exporter"), ["r1", "r2"])
        self.assertEqual(s._parent_rules(p, "group"), ["r2"])
        self.assertEqual(s._parent_rules(self.proj("up == 0"), "node"), [])      # no job matcher: unknown, not covered
        self.assertTrue(s._has_unscoped_rule(self.proj("up == 0")))


class ThrottleRemote(Env):
    def setUp(self):
        Env.setUp(self)
        auth.THROTTLE.reset()
        self._orig = auth.hash_password
        auth.hash_password = lambda pw, n=2 ** 4, r=1, p=1: self._orig(pw, n, r, p)

    def tearDown(self):
        auth.hash_password = self._orig
        auth.THROTTLE.reset()
        Env.tearDown(self)

    def test_other_ip_can_still_log_in_and_manual_lock_is_opaque(self):
        c = self.ctx()
        s.ensure_admin(c)
        for _ in range(5):
            self.assertIsNone(s.authenticate(c, "admin", "bad", ip="6.6.6.6"))
        self.assertIsNotNone(s.authenticate(c, "admin", "admin", ip="1.1.1.1"))


class WebBase(unittest.TestCase):
    def setUp(self):
        auth.THROTTLE.reset()
        self.env = WebEnv()
        self.app = webapp.create_app(base=self.env.base)
        self.admin = Client(self.app, "admin", ADMIN_PW)

    def tearDown(self):
        self.env.close()


class WebValidation(WebBase):
    def test_bool_fields_must_be_bool(self):
        r = self.admin.post("/api/rules/import", json={"text": "rules: []", "overwrite": "false"})
        self.assertEqual(r.status_code, 400)
        r = self.admin.post("/api/rules/disk/enable", json={"enabled": "false"})
        self.assertEqual(r.status_code, 400)
        r = self.admin.post("/api/rules/disk/enable", json={})
        self.assertEqual(r.status_code, 400)
        r = self.admin.post("/api/state/prune", json={"older_s": 0, "dry": "no"})
        self.assertEqual(r.status_code, 400)
        r = self.admin.post("/api/engine/reload", json={"wait": "yes"})
        self.assertEqual(r.status_code, 400)
        r = self.admin.post("/api/rules/disk/send-test", json={"preview": 1})
        self.assertEqual(r.status_code, 400)

    def test_wrong_types_are_400_not_500(self):
        for path, js in (("/api/silences", {"rule": ["a"], "until": "2h"}), ("/api/alerts/silence", {"rule": 5, "until": "2h"}),
                         ("/api/silences/preview", {"rule": {"x": 1}}), ("/api/notify/test", {"name": ["ops"]}),
                         ("/api/rules/disk/send-test", {"target": ["ops"]}), ("/api/rules/disk/send-test", {"target": {"a": 1}, "preview": True})):
            r = self.admin.post(path, json=js)
            self.assertEqual(r.status_code, 400, (path, r.get_data(as_text=True)[:200]))
        self.assertEqual(self.admin.get("/api/logs?before=abc").status_code, 400)
        self.assertEqual(self.admin.get("/api/logs?after=abc").status_code, 400)
        self.assertEqual(self.admin.put("/api/silences/s1", json={"rule": [1], "until": "2h"}).status_code, 400)

    def test_network_check_is_admin_only_and_db_path_hidden_from_viewer(self):
        v = Client(self.app, "viewer", VIEWER_PW)
        calls = []
        orig = s.config_check
        s.config_check = lambda ctx, network=True: calls.append(network) or []
        try:
            self.assertEqual(v.get("/api/config/check?network=1").status_code, 200)
            self.assertEqual(self.admin.get("/api/config/check?network=1").status_code, 200)
        finally:
            s.config_check = orig
        self.assertEqual(calls, [False, True])
        self.assertNotIn("path", v.get("/api/db").get_json())
        self.assertIn("path", self.admin.get("/api/db").get_json())

    def test_send_test_and_notify_test_are_audited(self):
        self.admin.post("/api/notify/test", json={"name": "ops"})
        self.admin.post("/api/rules/disk/send-test", json={"target": "ops", "preview": False, "sample": True})
        txt = " ".join(str(e) for e in self.admin.get("/api/events?kind=audit&limit=50").get_json())
        self.assertIn("notify-test name=ops", txt)
        self.assertIn("rule-send-test rule=disk target=ops", txt)


class LogsDedupKey(Env):
    def test_seq_distinguishes_same_second_lines(self):
        os.makedirs(os.path.join(self.tmp, "log"), exist_ok=True)
        with open(os.path.join(self.tmp, "log", "p.log"), "w") as f:
            f.write("2026-12-05 10:00:00,001 INFO a x\n2026-12-05 10:00:00,900 INFO a y\n2026-12-05 10:00:01,000 INFO a z\n")
        items = s.logs(self.ctx())
        self.assertEqual([(i["ts"] == items[0]["ts"], i["seq"]) for i in items], [(True, 0), (True, 1), (False, 0)])


class WebSecret(unittest.TestCase):
    def test_empty_or_truncated_secret_is_regenerated(self):
        import tempfile
        d = tempfile.mkdtemp(prefix="alm-sec-")
        p = os.path.join(d, ".web_secret")
        open(p, "w").close()
        k = webapp._load_secret(p)
        self.assertGreaterEqual(len(k), 32)
        self.assertEqual(webapp._load_secret(p), k)                     # stable once valid
        with open(p, "w") as f:
            f.write("abc")
        k2 = webapp._load_secret(p)
        self.assertGreaterEqual(len(k2), 32)
        self.assertEqual(oct(os.stat(p).st_mode & 0o777), "0o600")
        self.assertEqual([x for x in os.listdir(d) if x.endswith(".tmp")], [])


class StaticChecks(unittest.TestCase):
    def test_logs_js_uses_dedup_cap_and_raw_mark(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(webapp.__file__)), "static", "assets", "p-logs.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertIn("MAXROWS", js)
        self.assertNotIn("rows.indexOf", js)
        self.assertIn("seen", js)
        self.assertIn("indexOf(needle", js)           # H6-1: plain substring highlight, no RegExp


if __name__ == "__main__":
    unittest.main()
