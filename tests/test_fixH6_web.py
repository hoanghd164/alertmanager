"""Second web review fixes H6-1 .. H6-9."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers_web import ADMIN_PW, VIEWER_PW, Client, Env as WebEnv  # noqa: E402
from alm import auth  # noqa: E402
from alm.web import app as webapp  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        auth.THROTTLE.reset()
        self.env = WebEnv()
        self.app = webapp.create_app(base=self.env.base)
        self.admin = Client(self.app, "admin", ADMIN_PW)
        self.viewer = Client(self.app, "viewer", VIEWER_PW)

    def tearDown(self):
        self.env.close()

    def raw(self, method, path, text):
        h = {"X-ALM-CSRF": self.admin.csrf, "Origin": "http://localhost"}
        return self.admin.c.open(path, method=method, data=text, content_type="application/json", headers=h)


class LogSearch(Base):
    def test_old_redos_pattern_is_plain_text_and_fast(self):
        t0 = time.time()
        r = self.admin.get("/api/logs?source=web&q=.*.*.*.*.*.*x")
        self.assertEqual(r.status_code, 200)
        self.assertLess(time.time() - t0, 2)

    def test_substring_case_insensitive(self):
        d = os.path.join(self.env.base, "log")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "web.log"), "w") as f:
            f.write("2026-12-07 10:00:00,1 INFO alm.web Hello (World) a.b\n2026-12-07 10:00:01,1 INFO alm.web other\n")
        from alm import paths
        if os.path.abspath(paths.log_dir(self.env.base, {})) != os.path.abspath(d):
            self.skipTest("log dir differs")
        r = self.admin.get("/api/logs?source=web&q=%28world%29").get_json()
        self.assertEqual([x["msg"] for x in r], ["Hello (World) a.b"])


class AuthSpray(Base):
    def test_many_ips_do_not_lock_admin_and_audit_is_written(self):
        c = self.app.test_client()
        for i in range(52):
            c.post("/api/login", json={"username": "admin", "password": "bad"}, headers={"Origin": "http://localhost"},
                   environ_base={"REMOTE_ADDR": "10.9.%d.%d" % (i // 200, i % 200 + 1)})
        r = c.post("/api/login", json={"username": "admin", "password": ADMIN_PW}, headers={"Origin": "http://localhost"},
                   environ_base={"REMOTE_ADDR": "2.2.2.2"})
        self.assertEqual(r.status_code, 200)
        ev = self.admin.get("/api/events?kind=audit&limit=100").get_json()
        self.assertTrue(any("possible password spraying on admin" in json.dumps(e) for e in (ev if isinstance(ev, list) else ev.get("items", ev.get("events", [])))))


class NonFinite(Base):
    def test_nan_infinity_rejected(self):
        for path, m in (("/api/settings", "PUT"), ("/api/rules/disk", "PUT")):
            self.assertEqual(self.raw(m, path, '{"x": Infinity}').status_code, 400)
        self.assertEqual(self.raw("POST", "/api/silences", '{"rule":".*","until":NaN,"reason":"r"}').status_code, 400)
        self.assertEqual(self.raw("POST", "/api/silences", '{"rule":".*","until":1e999,"reason":"r"}').status_code, 400)
        self.assertEqual(self.raw("POST", "/api/endpoints/groups/G1/endpoints/10.0.0.1:9090/maintenance", '{"until":NaN}').status_code, 400)

    def test_until_range(self):
        far = time.time() + 20 * 365 * 86400
        r = self.admin.post("/api/silences", json={"rule": ".*", "until": far, "reason": "r"})
        self.assertEqual(r.status_code, 400)
        r = self.admin.post("/api/silences", json={"rule": ".*", "until": time.time() - 5, "reason": "r"})
        self.assertEqual(r.status_code, 400)
        r = self.admin.post("/api/silences", json={"rule": ".*", "until": "forever", "reason": "r"})
        self.assertEqual(r.status_code, 201)
        r = self.admin.post("/api/silences", json={"rule": ".*", "until": "2h", "reason": "r"})
        self.assertEqual(r.status_code, 201)


class WrongTypes(Base):
    def test_group_lists(self):
        for body in ({"name": "G2", "endpoints": [{"endpoint": "10.0.1.1:9090"}], "canary": "up"},
                     {"name": "G2", "endpoints": "1.1.1.1:9090", "canary": []},
                     {"name": "G2", "endpoints": ["1.1.1.1:9090"], "canary": -5},
                     {"name": "G2", "endpoints": ["1.1.1.1:9090"], "canary": True},
                     {"name": "G2", "endpoints": ["1.1.1.1:9090"], "canary": [1]}):
            self.assertEqual(self.admin.put("/api/endpoints/groups/G2", json=body).status_code, 400, body)
        self.assertEqual(self.admin.post("/api/endpoints/groups", json={"name": "G7", "endpoints": "x", "canary": []}).status_code, 400)

    def test_list_fields_reject_strings(self):
        r = self.admin.post("/api/notify/group", json={"id": "g9", "members": "ops"})
        self.assertEqual(r.status_code, 400)
        r = self.admin.put("/api/rules/disk", json={"id": "disk", "query": "disk_used", "levels": {"70": "warning"}, "contacts": "@x"})
        self.assertEqual(r.status_code, 400)
        r = self.admin.put("/api/settings", json={"rule_defaults": {"drop_labels": "job"}})
        self.assertEqual(r.status_code, 400)

    def test_bool_as_number_rejected(self):
        self.assertEqual(self.admin.post("/api/rules/disk/test", json={"limit": True}).status_code, 400)
        self.assertEqual(self.admin.post("/api/state/prune", json={"older_s": True}).status_code, 400)


class ViewerRedaction(Base):
    def test_config_check_has_no_directories(self):
        out = self.viewer.get("/api/config/check").get_json()
        txt = json.dumps(out)
        self.assertNotIn(self.env.base, txt)

    def test_basenames(self):
        self.assertEqual(webapp._basenames("db /opt/x/db/p.sqlite ok, log /var/log/alm"), "db p.sqlite ok, log alm")

    def test_token_masked_for_viewer(self):
        txt = json.dumps(self.viewer.get("/api/notify").get_json())
        self.assertNotIn("ABCDEFGH", txt)
        self.assertNotIn("123456", txt)
        self.assertIn("***", txt)


class SecretRace(unittest.TestCase):
    def test_parallel_first_start_agree(self):
        d = tempfile.mkdtemp(prefix="alm-sec-")
        p = os.path.join(d, ".web_secret")
        out = []
        ts = [threading.Thread(target=lambda: out.append(webapp._load_secret(p))) for _ in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(set(out)), 1)
        self.assertTrue(os.path.exists(p + ".lock"))


class StaticHelp(unittest.TestCase):
    def test_nohelp_fields(self):
        base = os.path.join(os.path.dirname(webapp.__file__), "static", "assets")
        for fn, frag in (("common.js", "label: T('Until'), nohelp: true"), ("p-settings.js", "label: T('Name'), nohelp: true")):
            self.assertIn(frag, open(os.path.join(base, fn)).read())
        self.assertIn("x.nohelp", open(os.path.join(base, "app.js")).read())
        self.assertNotIn("new RegExp(S.q", open(os.path.join(base, "p-logs.js")).read())


if __name__ == "__main__":
    unittest.main()
