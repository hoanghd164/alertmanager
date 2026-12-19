"""Review round 3 web fixes K26-K32."""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_fixH6_web import Base  # noqa: E402
from alm import auth, service  # noqa: E402
from alm.web import app as webapp  # noqa: E402

JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ASSETS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "alm", "web", "static", "assets")


class K26Until(Base):
    def _new(self, until):
        r = self.admin.post("/api/silences", json={"rule": ".*", "match": {}, "until": until, "reason": "r"})
        self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
        return r.get_json()["id"]

    def test_edit_reason_of_forever_silence(self):
        sid = self._new("forever")
        r = self.admin.put("/api/silences/" + sid, json={"rule": ".*", "match": {}, "reason": "new reason"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        # resending the stored value is accepted as well
        cur = [s for s in self.admin.get("/api/silences").get_json() if s["id"] == sid][0]
        r = self.admin.put("/api/silences/" + sid, json={"rule": ".*", "match": {}, "until": cur["until"], "reason": "again"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))

    def test_changed_until_is_still_checked(self):
        sid = self._new("2h")
        for bad in (time.time() - 100, time.time() + 11 * 365 * 86400):
            r = self.admin.put("/api/silences/" + sid, json={"rule": ".*", "match": {}, "until": bad, "reason": "x"})
            self.assertEqual(r.status_code, 400)
        r = self.admin.post("/api/silences", json={"rule": ".*", "match": {}, "until": time.time() - 5, "reason": "x"})
        self.assertEqual(r.status_code, 400)

    def test_check_until_unchanged_expired_value_skips_future_check(self):
        # the route-level rule: `current` equal to the value sent is never re-validated (expired silences stay editable)
        src = open(webapp.__file__).read()
        self.assertIn("float(v) == float(current)", src)

    def test_ui_sends_until_only_when_changed(self):
        s = open(os.path.join(ASSETS, "common.js")).read()
        self.assertIn("if (!ed || v.until !== v0.until) body.until", s)


class K27Paths(Base):
    def test_viewer_log_messages_have_no_directories(self):
        from alm import paths
        d = paths.log_dir(self.env.base, {})
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "web.log"), "a") as f:
            f.write("2026-12-07 10:00:00,1 ERROR alm.web cannot open /opt/alm/db/p.sqlite now\n")
        v = self.viewer.get("/api/logs?source=web&q=cannot+open").get_json()
        a = self.admin.get("/api/logs?source=web&q=cannot+open").get_json()
        self.assertTrue(v and a)
        self.assertNotIn("/opt/alm", v[-1]["msg"])
        self.assertIn("p.sqlite", v[-1]["msg"])
        self.assertIn("/opt/alm/db/p.sqlite", a[-1]["msg"])

    def test_redact_obj_keeps_api_paths(self):
        out = webapp._redact_obj([{"msg": "admin POST /api/silences x /var/lib/a/b.db", "detail": ["/etc/alm/c.yml"], "id": "/keep/me"}])
        self.assertEqual(out[0]["msg"], "admin POST /api/silences x b.db")
        self.assertEqual(out[0]["detail"], ["c.yml"])
        self.assertEqual(out[0]["id"], "/keep/me")

    def test_viewer_events_and_health(self):
        dbf = os.path.join(self.env.base, "db", "p.sqlite")          # events mask the KNOWN install paths only (round 2)
        ev = [{"id": 1, "msg": "boom at %s on /dev/sda1" % dbf}]
        with mock.patch.object(service, "events", return_value=ev):
            self.assertEqual(self.viewer.get("/api/events").get_json()[0]["msg"], "boom at p.sqlite on /dev/sda1")
            self.assertIn(dbf, self.admin.get("/api/events").get_json()[0]["msg"])
        h = {"checks": [{"summary": "s", "detail": ["/opt/alm/db/p.sqlite"]}]}
        with mock.patch.object(service, "health", return_value=h):
            self.assertEqual(self.viewer.get("/api/health").get_json()["checks"][0]["detail"], ["p.sqlite"])


class K28Forge(Base):
    def test_username_is_escaped_in_log_and_audit(self):
        evil = "bad\n2026-12-07 00:00:00 INFO fake"
        t = auth.Throttle(kind_limits={"user": (2, 0, 60)}) if "kind_limits" in auth.Throttle.__init__.__code__.co_varnames else None
        if t is None:
            self.skipTest("Throttle signature differs")
        with self.assertLogs("alm.auth", level="WARNING") as cm:
            t.fail("user", evil)
            t.fail("user", evil)
        self.assertNotIn("\n2026", "".join(cm.output).split("possible", 1)[1])
        self.assertEqual(len(cm.output), 1)

    def test_clean_for_log(self):
        s = auth.clean_for_log("x\n\r2026 INFO fake" + "y" * 200)
        self.assertNotIn("\n", s)
        self.assertLess(len(s), 80)


class K29Parse(unittest.TestCase):
    def test_parse_local_input_roundtrip_rule(self):
        if not os.path.exists(JSC):
            self.skipTest("no jsc")
        src = open(os.path.join(ASSETS, "app.js")).read()
        i = src.index("window.parseLocalInput")
        j = src.index("};", src.index("return d.getTime()", i)) + 2
        code = "var window = {};\n" + src[i:j] + "\nprint(JSON.stringify([window.parseLocalInput('2026-02-31 10:00'), window.parseLocalInput('2026-02-28 10:00') !== null, window.parseLocalInput('2026-13-01 10:00'), window.parseLocalInput('2026-12-07 24:00'), window.parseLocalInput('x')]));"
        p = os.path.join(os.environ.get("TMPDIR", "/tmp"), "k29_parse.js")
        open(p, "w").write(code)
        out = subprocess.run([JSC, p], capture_output=True, text=True).stdout.strip()
        self.assertEqual(out, "[null,true,null,null,null]")


class K30Creds(Base):
    def test_mask_helpers(self):
        o = {"telegram_proxies": {"ipaddr": ["socks5://bob:s3cretpw@1.2.3.4:1080", "bob:s3cretpw@5.6.7.8:1080"]}}
        v = webapp._viewer_secrets(o)
        self.assertNotIn("s3cretpw", str(v))
        a = webapp._mask_obj(o, bare=False)
        self.assertNotIn("s3cretpw", str(a["telegram_proxies"]["ipaddr"][0]))
        self.assertEqual(webapp._mask_creds("see user@example.com ok"), "see user@example.com ok")

    def test_settings_api(self):
        fake = {"telegram_proxies": {"ipaddr": "http://u:fakepw123@h:3128"}, "x": "bob:fakepw123@h", "proxy": "bob:fakepw123@h"}
        with mock.patch.object(service, "settings_get", return_value=dict(fake)):
            body = self.viewer.get("/api/settings").get_data(as_text=True)
            self.assertEqual(body.count("fakepw123"), 1)        # only the plain key "x" keeps its bare user:pass@host text
            self.assertIn('"x":"bob:fakepw123@h"', body.replace(" ", ""))
            self.assertNotIn("fakepw123", self.admin.get("/api/settings").get_data(as_text=True).replace("bob:fakepw123@h", ""))


class K31Tail(Base):
    def test_meta_truncated_and_cursor(self):
        lines = [{"ts": 100.0 + i, "seq": 0, "msg": "m%d" % i, "level": "INFO", "logger": "l", "time": ""} for i in range(5000)]
        with mock.patch.object(service, "logs", return_value=lines):
            r = self.admin.get("/api/logs?after=100&meta=1&limit=10").get_json()
            self.assertTrue(r["truncated"])
            self.assertEqual(len(r["items"]), 10)
            self.assertEqual(r["items"][0]["msg"], "m0")
        with mock.patch.object(service, "logs", return_value=lines[2000:]):
            r = self.admin.get("/api/logs?after=100&meta=1&limit=10").get_json()
            self.assertFalse(r["truncated"])
        with mock.patch.object(service, "logs", return_value=lines[:3]):
            self.assertIsInstance(self.admin.get("/api/logs?after=100").get_json(), list)

    def test_ui_bits(self):
        s = open(os.path.join(ASSETS, "p-logs.js")).read()
        self.assertIn("meta: 1", s)
        self.assertIn("skipnote", s)
        a = open(os.path.join(ASSETS, "app.js")).read()
        self.assertIn("!document.querySelector('.hx.open')) closeAll()", a)


class K32Text(unittest.TestCase):
    def test_login_text(self):
        j = open(os.path.join(ASSETS, "p-login.js")).read()
        self.assertNotIn("account is locked for 60 s", j)
        i = open(os.path.join(ASSETS, "i18n.js")).read()
        self.assertIn("that address itself, are locked for 60 s.", i)


if __name__ == "__main__":
    unittest.main()
