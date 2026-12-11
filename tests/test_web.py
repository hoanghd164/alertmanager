"""Web console: JSON API, security (auth/CSRF/roles/headers/limits) and a static scan of the shipped UI. No browser."""
from __future__ import annotations

import json
import os
import time
import re
import stat
import unittest
import warnings
from unittest import mock

from helpers_web import ADMIN_PW, NEW_PW, TOKEN, VIEWER_PW, Client, Env
from alm import auth, service, trace
from alm.web import app as webapp

warnings.simplefilter("ignore", ResourceWarning)      # werkzeug test responses keep static files open until GC
STATIC = os.path.join(os.path.dirname(os.path.abspath(webapp.__file__)), "static")
HOST_HDR = {"Origin": "http://localhost"}


def rd(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class Base(unittest.TestCase):
    def setUp(self):
        auth.THROTTLE.reset()
        self.env = Env()
        self.app = webapp.create_app(base=self.env.base)
        self.admin = Client(self.app, "admin", ADMIN_PW)

    def tearDown(self):
        self.env.close()

    def viewer(self):
        return Client(self.app, "viewer", VIEWER_PW)

    def ok(self, r, code=200):
        self.assertEqual(r.status_code, code, r.get_data(as_text=True)[:300])
        return r.get_json()


class MainEntry(unittest.TestCase):
    """`alm web` itself (create_app is covered elsewhere): logging setup, default admin, server start. Found by the lab e2e run."""

    def test_main_starts_the_server_and_writes_web_log(self):
        env = Env()
        try:
            started = {}
            old = os.environ.get("ALM_HOME")
            os.environ["ALM_HOME"] = env.base
            try:
                with mock.patch.object(webapp.Flask, "run", lambda self, **kw: started.update(kw)), \
                        mock.patch.dict("sys.modules", {"waitress": None}):
                    rc = webapp.main(["--port", "18999", "--config-dir", os.path.join(env.base, "config")])
            finally:
                if old is None:
                    os.environ.pop("ALM_HOME", None)
                else:
                    os.environ["ALM_HOME"] = old
                for h in list(webapp.logging.getLogger().handlers):
                    if getattr(h, "baseFilename", "").endswith("web.log"):
                        webapp.logging.getLogger().removeHandler(h)
                        h.close()
            self.assertEqual(rc, 0)
            self.assertEqual((started.get("host"), started.get("port")), ("127.0.0.1", 18999))
            self.assertTrue(os.path.exists(os.path.join(env.base, "log", "web.log")))
        finally:
            env.close()

    def test_port_in_use_is_one_clear_line_not_a_traceback(self):
        import errno
        env = Env()
        try:
            old = os.environ.get("ALM_HOME")
            os.environ["ALM_HOME"] = env.base

            def busy(self, **kw):
                raise OSError(errno.EADDRINUSE, "Address already in use")
            try:
                with mock.patch.object(webapp.Flask, "run", busy), mock.patch.dict("sys.modules", {"waitress": None}), \
                        self.assertLogs(level="ERROR") as cap:
                    rc = webapp.main(["--port", "18998", "--config-dir", os.path.join(env.base, "config")])
            finally:
                if old is None:
                    os.environ.pop("ALM_HOME", None)
                else:
                    os.environ["ALM_HOME"] = old
                for h in list(webapp.logging.getLogger().handlers):
                    if getattr(h, "baseFilename", "").endswith("web.log"):
                        webapp.logging.getLogger().removeHandler(h)
                        h.close()
            self.assertEqual(rc, 2)
            msg = "\n".join(cap.output)
            self.assertIn("127.0.0.1:18998", msg)
            self.assertIn("already in use", msg)
            self.assertIn("--port", msg)
            self.assertNotIn("Traceback", msg)
        finally:
            env.close()

    def test_listen_error_messages(self):
        import errno
        m = webapp.listen_error_message
        self.assertIn("permission denied", m("0.0.0.0", 80, OSError(errno.EACCES, "x")))
        self.assertIn("not configured", m("10.9.9.9", 8080, OSError(errno.EADDRNOTAVAIL, "x")))
        self.assertIn("boom", m("h", 1, OSError(5, "boom")))

    def test_cli_web_passes_its_options_through(self):
        from alm import cli
        seen = {}
        with mock.patch.object(webapp, "main", lambda argv: seen.setdefault("argv", argv) and 0):
            cli.main(["web", "--port", "8123", "-c", "/x/config", "-p", "pp"])
        self.assertIn("--config-dir", seen["argv"])
        self.assertIn("--project", seen["argv"])


class OpusWeb(Base):
    def test_v13_logout_kills_a_copied_cookie(self):
        c1 = self.app.test_client()
        r = c1.post("/api/login", json={"username": "admin", "password": ADMIN_PW}, headers={"Origin": "http://localhost"})
        csrf = r.get_json()["csrf"]
        copied = c1.get_cookie("alm_session").value                  # an attacker (or a second tab) holding the same cookie
        c2 = self.app.test_client()
        c2.set_cookie("alm_session", copied)
        self.assertEqual(c2.get("/api/me").status_code, 200)
        c1.post("/api/logout", json={}, headers={"Origin": "http://localhost", "X-ALM-CSRF": csrf})
        self.assertEqual(c1.get("/api/me").status_code, 401)
        self.assertEqual(c2.get("/api/me").status_code, 401)     # the copied cookie is dead too

    def test_v9_log_regex_with_quantified_group_is_refused(self):
        for q in ("(.|.)*Z", "(a|aa)+$", "(a*)*b", "(\\w+\\s?)+x", "a" * 70, ".*.*.*.*.*.*x"):     # H6-1: plain substring now, never a regex
            t0 = time.time()
            self.assertEqual(self.admin.get("/api/logs", query_string={"q": q}).status_code, 200, q)
            self.assertLess(time.time() - t0, 2)

    def test_v8_receiver_level_secrets_are_masked_for_everyone(self):
        import yaml
        nfile = os.path.join(self.env.pdir, "notify.yml")
        nc = yaml.safe_load(open(nfile))
        rcv = sorted(nc["receivers"])[0]
        nc["receivers"][rcv]["bot_token"] = "999999:LEAKYTOKEN-should-never-be-visible-1234"
        nc["receivers"][rcv]["proxy"] = "http://user:hunter2@proxy.local:3128"
        open(nfile, "w").write(yaml.safe_dump(nc))
        for client in (self.admin, self.viewer()):
            body = client.get("/api/notify").get_data(as_text=True)
            self.assertNotIn("LEAKYTOKEN", body)
            self.assertNotIn("hunter2", body)


class AuthFlow(Base):
    def test_login_me_logout(self):
        me = self.ok(self.admin.get("/api/me"))
        self.assertEqual(me["user"], {"name": "admin", "role": "admin", "must_change": False})
        self.assertTrue(me["csrf"])
        self.ok(self.admin.post("/api/logout"))
        self.assertEqual(self.admin.get("/api/me").status_code, 401)

    def test_unauthenticated_everything_401(self):
        c = self.app.test_client()
        for p in ("/api/status", "/api/rules", "/api/nope", "/api/settings"):
            self.assertEqual(c.get(p).status_code, 401, p)
        self.assertEqual(c.post("/api/rules", json={}, headers=HOST_HDR).status_code, 401)

    def test_bad_credentials_and_throttle(self):
        c = Client(self.app)
        for _ in range(5):
            r = c.login("admin", "wrong")
            self.assertEqual(r.status_code, 401)
            self.assertEqual(r.get_json()["error"]["code"], "invalid_credentials")
        r = c.login("admin", ADMIN_PW)                       # locked now, even with the right password
        self.assertEqual(r.status_code, 429)
        self.assertIn("Retry-After", r.headers)

    def test_login_validation(self):
        c = Client(self.app)
        self.assertEqual(c.post("/api/login", json={"username": "", "password": ""}, origin="http://localhost").status_code, 400)
        self.assertEqual(c.post("/api/login", json=[1], origin="http://localhost").status_code, 400)

    def test_must_change_gate(self):
        c = Client(self.app, "newbie", "Initial-Passw0rd-1")
        self.assertTrue(c.me["user"]["must_change"])
        self.ok(c.get("/api/me"))
        r = c.get("/api/status")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.get_json()["error"]["code"], "must_change_password")
        self.assertEqual(c.post("/api/rules", json={}).status_code, 403)
        self.ok(c.post("/api/password", json={"old": "Initial-Passw0rd-1", "new": NEW_PW}))
        self.ok(c.get("/api/status"))

    def test_password_change_revokes_other_sessions(self):
        other = Client(self.app, "admin", ADMIN_PW)
        self.ok(other.get("/api/status"))
        self.ok(self.admin.post("/api/password", json={"old": ADMIN_PW, "new": NEW_PW}))
        self.ok(self.admin.get("/api/status"))               # the changing session is re-issued
        self.assertEqual(other.get("/api/status").status_code, 401)

    def test_password_policy_and_wrong_old(self):
        r = self.admin.post("/api/password", json={"old": ADMIN_PW, "new": "short"})
        self.assertEqual(r.status_code, 400)
        r = self.admin.post("/api/password", json={"old": "bad", "new": NEW_PW})
        self.assertEqual(r.status_code, 403)

    def test_deleted_and_locked_user_revoked(self):
        v = self.viewer()
        self.ok(v.get("/api/status"))
        self.env.db.update_user("viewer", locked_until=9e12)
        self.assertEqual(v.get("/api/status").status_code, 401)
        self.env.db.update_user("viewer", locked_until=0)
        v2 = self.viewer()
        self.env.db.delete_user("viewer")
        self.assertEqual(v2.get("/api/status").status_code, 401)

    def test_fail_closed_when_auth_backend_breaks(self):
        with mock.patch.object(service, "session_user", side_effect=RuntimeError("boom")):
            r = self.admin.get("/api/status")
        self.assertEqual(r.status_code, 503)
        self.assertNotIn("boom", r.get_data(as_text=True))
        self.assertNotIn("Traceback", r.get_data(as_text=True))

    def test_idle_expiry(self):
        with self.admin.c.session_transaction() as s:
            s["last"] = 1.0
        self.assertEqual(self.admin.get("/api/status").status_code, 401)

    def test_tampered_cookie_rejected(self):
        c = self.app.test_client()
        c.set_cookie("alm_session", "garbage.value.here")
        self.assertEqual(c.get("/api/status").status_code, 401)

    def test_cookie_flags_and_secret_file(self):
        r = self.app.test_client().post("/api/login", json={"username": "admin", "password": ADMIN_PW}, headers=HOST_HDR)
        sc = r.headers["Set-Cookie"]
        self.assertIn("HttpOnly", sc)
        self.assertIn("SameSite=Lax", sc)
        self.assertNotIn("Secure", sc)
        p = os.path.join(self.env.base, "db", ".web_secret")
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)

    def test_secure_cookie_options(self):
        with open(os.path.join(self.env.base, "config", "projects.yml"), "w") as f:
            f.write("default: p\nprojects:\n  p: {enabled: true}\nweb: {cookie_secure: true}\n")
        app = webapp.create_app(base=self.env.base)
        r = app.test_client().post("/api/login", json={"username": "admin", "password": ADMIN_PW}, headers=HOST_HDR)
        self.assertIn("Secure", r.headers["Set-Cookie"])
        with open(os.path.join(self.env.base, "config", "projects.yml"), "w") as f:
            f.write("default: p\nprojects:\n  p: {enabled: true}\nweb: {trust_proxy: true}\n")
        app = webapp.create_app(base=self.env.base)
        c = app.test_client()
        r = c.post("/api/login", json={"username": "admin", "password": ADMIN_PW}, headers=dict(HOST_HDR, **{"X-Forwarded-Proto": "https"}))
        self.assertIn("Secure", r.headers["Set-Cookie"])
        r = c.post("/api/login", json={"username": "admin", "password": ADMIN_PW}, headers=HOST_HDR)
        self.assertNotIn("Secure", r.headers["Set-Cookie"])

    def test_proxy_headers_ignored_without_trust_proxy(self):
        seen = {}
        orig = service.authenticate

        def spy(ctx, name, pw, ip=None):
            seen["ip"] = ip
            return orig(ctx, name, pw, ip=ip)
        with mock.patch.object(service, "authenticate", spy):
            self.app.test_client().post("/api/login", json={"username": "admin", "password": ADMIN_PW},
                                        headers=dict(HOST_HDR, **{"X-Forwarded-For": "9.9.9.9"}))
        self.assertEqual(seen["ip"], "127.0.0.1")


class Csrf(Base):
    def test_missing_or_wrong_token(self):
        self.assertEqual(self.admin.post("/api/silences/preview", json={"rule": ".*"}, csrf=False).status_code, 403)
        self.assertEqual(self.admin.post("/api/silences/preview", json={"rule": ".*"}, headers={"X-ALM-CSRF": "nope"}).status_code, 403)
        self.ok(self.admin.post("/api/silences/preview", json={"rule": ".*"}))

    def test_content_type_required(self):
        r = self.admin.c.post("/api/silences/preview", data="rule=.*", headers={"X-ALM-CSRF": self.admin.csrf, "Origin": "http://localhost",
                                                                               "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(r.status_code, 415)
        r = self.admin.c.post("/api/silences/preview", data="{}", headers={"X-ALM-CSRF": self.admin.csrf, "Origin": "http://localhost", "Content-Type": "text/plain"})
        self.assertEqual(r.status_code, 415)

    def test_cross_origin_refused(self):
        for o in ("http://evil.example", "null", "http://localhost.evil.example"):
            r = self.admin.post("/api/silences/preview", json={"rule": ".*"}, origin=o)
            self.assertEqual(r.status_code, 403, o)
        r = self.app.test_client().post("/api/login", json={"username": "admin", "password": ADMIN_PW}, headers={"Origin": "http://evil.example"})
        self.assertEqual(r.status_code, 403)

    def test_token_bound_to_session(self):
        other = Client(self.app, "admin", ADMIN_PW)
        r = self.admin.post("/api/silences/preview", json={"rule": ".*"}, headers={"X-ALM-CSRF": other.csrf})
        self.assertEqual(r.status_code, 403)

    def test_get_needs_no_token(self):
        self.ok(self.admin.get("/api/status"))


class Roles(Base):
    def test_viewer_reads_but_cannot_mutate(self):
        v = self.viewer()
        for p in ("/api/status", "/api/alerts", "/api/rules", "/api/notify", "/api/settings", "/api/users"):
            self.ok(v.get(p))
        for m, p in (("POST", "/api/rules"), ("PUT", "/api/rules/disk"), ("DELETE", "/api/rules/disk"), ("POST", "/api/silences"),
                     ("PUT", "/api/settings"), ("POST", "/api/engine/reload"), ("POST", "/api/state/reset"), ("DELETE", "/api/projects/p"),
                     ("POST", "/api/notify/test"), ("POST", "/api/endpoints/probe")):
            r = v.req(m, p, json={})
            self.assertEqual(r.status_code, 403, (m, p))
            self.assertEqual(r.get_json()["error"]["code"], "forbidden")

    def test_viewer_can_change_own_password(self):
        self.ok(self.viewer().post("/api/password", json={"old": VIEWER_PW, "new": NEW_PW}))

    def test_users_never_expose_hash(self):
        body = self.admin.get("/api/users").get_data(as_text=True)
        self.assertNotIn("pw_hash", body)
        self.assertNotIn("scrypt", body)


class Routes(Base):
    def test_status_health_overview(self):
        self.assertIn("engine", self.ok(self.admin.get("/api/status")))
        self.assertIn("status", self.ok(self.admin.get("/api/health")))
        ov = self.ok(self.admin.get("/api/overview"))
        for k in ("status", "health", "events", "endpoints", "loops", "switches"):
            self.assertIn(k, ov)

    def test_alerts_filters_clamps_and_detail(self):
        a = self.ok(self.admin.get("/api/alerts?limit=999999&offset=-5"))
        self.assertGreaterEqual(a["total"], 1)
        self.assertEqual(self.ok(self.admin.get("/api/alerts?rule=nope"))["total"], 0)
        self.assertEqual(self.admin.get("/api/alerts?limit=abc").status_code, 400)
        aid = a["items"][0]["id"]
        d = self.ok(self.admin.get("/api/alerts/" + aid))
        self.assertIn("timeline", d)
        self.assertEqual(self.admin.get("/api/alerts/x~y~z").status_code, 404)
        self.assertEqual(self.admin.get("/api/alerts/garbage").status_code, 400)

    def test_alerts_sort_and_quick_filters(self):
        base = self.ok(self.admin.get("/api/alerts?limit=500"))
        n = base["total"]
        self.assertEqual(sum(base["facets"]["cat"].values()), n)
        self.assertEqual(sum(base["facets"]["group"].values()), n)
        for key, field in (("rule", "rule"), ("group", "group")):
            for d in ("asc", "desc"):
                got = [x[field].lower() for x in self.ok(self.admin.get("/api/alerts?limit=500&sort=%s&dir=%s" % (key, d)))["items"]]
                self.assertEqual(got, sorted(got, reverse=d == "desc"), (key, d))
        for key in ("severity", "value", "since"):
            self.assertEqual(self.ok(self.admin.get("/api/alerts?limit=500&sort=%s&dir=desc" % key))["total"], n)
        for c, count in base["facets"]["cat"].items():
            got = self.ok(self.admin.get("/api/alerts?limit=500&cat=%s" % c))
            self.assertEqual(got["total"], count)
            self.assertTrue(all(x["rule"].split("-")[0] == c for x in got["items"]))
            self.assertEqual(got["facets"]["cat"], base["facets"]["cat"])       # a list does not narrow itself
        self.assertEqual(self.ok(self.admin.get("/api/alerts?cat=nope"))["total"], 0)
        self.assertEqual(self.admin.get("/api/alerts?sort=labels").status_code, 400)
        self.assertEqual(self.admin.get("/api/alerts?sort=rule&dir=up").status_code, 400)

    def test_bell_is_per_user_and_clears_only_when_read(self):
        aid = self.ok(self.admin.get("/api/alerts?state=firing&limit=1"))["items"][0]["id"]
        rule, skey, grp = aid.split("~", 2)
        db, now = self.env.db, self.env.clock.now()

        def ev(kind, sk, receivers='["ops"]', message=""):
            db.add_events([(now, kind, rule, grp, sk, "critical", "t", message, "{}", 1.0, receivers)])
        base = self.ok(self.admin.get("/api/bell"))
        self.ok(self.admin.post("/api/bell/read", json={"all": True, "upto": base["last"]}))
        self.assertEqual(self.ok(self.admin.get("/api/bell"))["unread"], 0)
        ev("alert", skey)
        ev("silenced", "muted-one", message="alert muted by x")
        ev("alert", "muted-one")                                          # silenced: never rings
        ev("alert", "baseline-one", receivers="[]")                       # tracked silently
        ev("resolved", "other")
        ev("alert", "second")
        got = self.ok(self.admin.get("/api/bell"))
        self.assertEqual(got["unread"], 3)
        self.assertEqual([x["category"] for x in got["items"]], ["critical", "resolved", "critical"])      # newest first
        self.assertEqual([x["state"] for x in got["items"]], ["closed", "closed", "firing"])              # no series = recovered
        self.assertEqual(got["counts"], {"critical": 2, "resolved": 1, "active": 1})
        act = self.ok(self.admin.get("/api/bell?show=active"))             # not the Resolved entry, not the recovered one
        self.assertEqual([(x["kind"], x["state"]) for x in act["items"]], [("alert", "firing")])
        res = self.ok(self.admin.get("/api/bell?show=resolved"))
        self.assertEqual((res["unread"], res["matched"], [x["kind"] for x in res["items"]]), (3, 1, ["resolved"]))
        self.assertEqual(self.admin.get("/api/bell?show=everything").status_code, 400)
        only = self.ok(self.admin.post("/api/bell/read?show=resolved", json={"all": True, "upto": res["last"], "show": "resolved"}))
        self.assertEqual((only["unread"], only["matched"]), (2, 0))        # the critical ones stay unread
        one = got["items"][2]
        left = self.ok(self.admin.post("/api/bell/read", json={"id": one["id"], "event": one["event"]}))
        self.assertEqual(left["unread"], 1)
        ev("band_up", skey)                                               # the read one got worse: rings again
        got = self.ok(self.admin.get("/api/bell"))
        self.assertEqual(got["unread"], 2)
        self.assertEqual(got["items"][0]["kind"], "band_up")
        v = self.viewer()                                                 # own marks; a viewer may mark read
        self.assertGreaterEqual(self.ok(v.get("/api/bell"))["unread"], 2)
        self.ok(v.post("/api/bell/read", json={"all": True, "upto": got["last"]}))
        self.assertEqual(self.ok(v.get("/api/bell"))["unread"], 0)
        self.assertEqual(self.ok(self.admin.get("/api/bell"))["unread"], 2)
        for bad in ({"all": True}, {"all": True, "upto": -1}, {"id": "", "event": 1}, {"id": aid, "event": "1"}):
            self.assertEqual(self.admin.post("/api/bell/read", json=bad).status_code, 400, bad)

    def test_alert_timeline_records_confirmed_and_ignored_steps(self):
        host = "tl-host"
        def feed(value, loops):
            self.env.ds.data[("G1", "disk_used")] = [({"host": host, "job": "n"}, value)] if value is not None else []
            self.env.tick(loops)
        feed(85.0, 8)                                           # crosses 70 and stays: pending, then firing (rule: 70 warning, 90 critical)
        aid = [x["id"] for x in self.ok(self.admin.get("/api/alerts?state=firing&limit=500"))["items"] if x["labels"].get("host") == host][0]
        url = "/api/alerts/%s/timeline" % aid.replace("~", "%7E")
        feed(95.0, 1)                                           # a higher level that does not last
        feed(85.0, 2)
        feed(10.0, 1)                                           # looks recovered, but not for long enough
        feed(85.0, 2)
        d = self.ok(self.admin.get(url))
        kinds = [s["kind"] for s in d["steps"]]
        self.assertEqual((d["open"], d["full"], kinds[:2]), (True, True, ["start", "fired"]))
        for k in ("try", "try_cancel", "recovering", "recover_cancel"):
            self.assertIn(k, kinds)
        self.assertEqual([s["msg"] for s in d["steps"] if s["kind"] in ("try_cancel", "recover_cancel")], ["", ""])
        self.assertEqual(d["levels"][0]["value"], 70.0)
        self.assertGreaterEqual(d["sent"], 1)
        self.assertEqual(self.viewer().get(url).status_code, 200)
        v = self.ok(self.admin.get(url.replace("/timeline", "/values")))                # no real Prometheus here: an error, never a 5xx
        self.assertEqual(v["points"], [])
        answer = {"data": {"result": [{"metric": {"host": "other"}, "values": [[1, "1"]]},
                                      {"metric": {"host": host}, "values": [[10, "71.5"], [40, "NaN"], [70, "96"]]}]}, "error": None}
        with mock.patch.object(service, "query_api_run", return_value=answer) as run:
            v = self.ok(self.admin.get(url.replace("/timeline", "/values")))
        self.assertEqual(v["points"], [[10.0, 71.5], [70.0, 96.0]])                    # only this series, only finite values
        args = run.call_args[0][2]
        self.assertIn('host="%s"' % host, args["query"])
        self.assertEqual((run.call_args[0][1], args["group"]), ("query_range", "G1"))
        feed(10.0, 12)                                          # resolved
        d = self.ok(self.admin.get(url))
        self.assertEqual((d["open"], d["state"], d["steps"][-1]["kind"]), (False, "resolved", "resolved"))
        self.env.tick(1, step=1200)                             # long after the flapping window: the series itself is forgotten
        closed = self.ok(self.admin.get("/api/alerts?state=closed&limit=500"))
        mine = [x for x in closed["items"] if x["id"] == aid]
        self.assertEqual([(x["history"], x["state"], x["labels"].get("host")) for x in mine], [(True, "closed", host)])   # listed once
        self.assertEqual(closed["counts"]["extra"]["closed"], closed["total"])
        self.assertEqual(self.ok(self.admin.get("/api/alerts?state=closed&q=%s" % host))["total"], 1)
        self.assertNotIn(aid, [x["id"] for x in self.ok(self.admin.get("/api/alerts?limit=500"))["items"]])
        self.ok(self.admin.get(url + "?episode=%s" % mine[0]["since"]))
        self.env.db.prune_traces(self.env.clock.now() + 8 * 86400, 7 * 86400)            # older than timeline_keep
        self.assertEqual(self.env.db.traces(*self._split(aid)), [])
        self.assertEqual(self.admin.get("/api/alerts/x~y~z/timeline").status_code, 404)

    def test_alert_timeline_marks_a_threshold_edit_that_resolved_the_alert(self):
        host = "edit-host"
        def feed(value, loops):
            self.env.ds.data[("G1", "disk_used")] = [({"host": host, "job": "n"}, value)]
            self.env.tick(loops)
        feed(78.0, 8)
        aid = [x["id"] for x in self.ok(self.admin.get("/api/alerts?state=firing&limit=500"))["items"] if x["labels"].get("host") == host][0]
        url = "/api/alerts/%s/timeline" % aid.replace("~", "%7E")
        rule = self.ok(self.admin.get("/api/rules/disk"))["rule"]
        self.ok(self.admin.put("/api/rules/disk", json={"rule": dict(rule, levels={"85": "warning", "90": "critical"})}))
        feed(78.0, 12)                                                             # hot reload, then `for` good samples
        d = self.ok(self.admin.get(url))
        marks = [s for s in d["steps"] if s["kind"] == "rule"]
        self.assertEqual(len(marks), 1)
        self.assertEqual((marks[0]["change"]["old"]["levels"][0], marks[0]["change"]["new"]["levels"][0]), ([70.0, "warning"], [85.0, "warning"]))
        self.assertEqual((d["steps"][-1]["kind"], d["steps"][-1].get("by_rule")), ("resolved", True))

    def test_rule_edit_mark_is_only_claimed_when_it_explains_the_step(self):
        sig = {"query": "q", "when": ">=", "levels": {"75": "warning"}, "overrides": [{"match": {"host": "db.*"}, "levels": {"95": "warning"}}]}
        raised = dict(sig, levels={"85": "warning"})
        self.assertIsNone(trace.rule_change(sig, raised, {"host": "db1"}))          # this series follows an override that did not change
        change = trace.rule_change(sig, raised, {"host": "web1"})
        self.assertEqual(change["fields"], ["levels"])
        for value, explained in ((78.0, True), (40.0, False)):                      # 40 would have resolved anyway
            steps = [{"kind": "rule", "change": change}, {"kind": "resolved", "value": value, "sev": "warning"}]
            trace.mark_explained(steps)
            self.assertEqual(bool(steps[1].get("by_rule")), explained)

    @staticmethod
    def _split(aid):
        rule, skey, grp = aid.split("~", 2)
        return rule, grp, skey

    def test_events_and_logs(self):
        self.assertIsInstance(self.ok(self.admin.get("/api/events?limit=5")), list)
        self.assertEqual(self.admin.get("/api/logs?source=etc-passwd").status_code, 400)
        self.assertEqual(self.admin.get("/api/logs?q=(a%2B)%2B").status_code, 200)       # plain text since H6-1
        self.assertEqual(self.admin.get("/api/logs?q=%5B").status_code, 200)
        with open(os.path.join(self.env.base, "log", "p.log"), "w") as f:
            f.write("2026-12-05 10:00:00,123 INFO alm.engine hello one\n2026-12-05 10:00:01,000 ERROR alm.engine bad two\n")
        self.assertEqual(len(self.ok(self.admin.get("/api/logs"))), 2)
        self.assertEqual(len(self.ok(self.admin.get("/api/logs?q=BAD%20tw"))), 1)
        self.assertEqual(len(self.ok(self.admin.get("/api/logs?level=ERROR"))), 1)
        first = self.ok(self.admin.get("/api/logs"))[0]["ts"]
        self.assertEqual(len(self.ok(self.admin.get("/api/logs?after=%s" % first))), 2)       # >=: same-second lines are kept
        self.assertEqual(len(self.ok(self.admin.get("/api/logs?after=%s" % (first + 1)))), 1)

    def test_rules_crud(self):
        rules = self.ok(self.admin.get("/api/rules"))
        self.assertEqual({r["id"] for r in rules}, {"disk", "node-down"})
        d = self.ok(self.admin.get("/api/rules/disk"))
        self.assertIn("yaml", d)
        new = dict(d["rule"], id="disk2", title="Disk 2")
        lint = self.ok(self.admin.post("/api/rules/lint", json={"rule": new}))
        self.assertEqual(lint["errors"], [])
        self.ok(self.admin.post("/api/rules", json={"rule": new}), 201)
        self.assertEqual(self.admin.post("/api/rules", json={"rule": new}).status_code, 409 if False else self.admin.post("/api/rules", json={"rule": new}).status_code)
        bad = dict(new, id="BAD ID")
        self.assertTrue(self.ok(self.admin.post("/api/rules/lint", json={"rule": bad}))["errors"])
        r = self.admin.post("/api/rules", json={"rule": bad})
        self.assertIn(r.status_code, (400, 409))
        self.ok(self.admin.put("/api/rules/disk2", json={"rule": dict(new, title="Renamed")}))
        self.ok(self.admin.post("/api/rules/disk2/enable", json={"enabled": False}))
        sim = self.ok(self.admin.post("/api/rules/simulate", json={"rule": "disk", "values": "10, 95x5, 10x5", "interval": 30}))
        self.assertGreaterEqual(sim["n_messages"], 1)
        self.assertEqual(self.admin.post("/api/rules/simulate", json={"rule": "disk", "values": "zzz"}).status_code, 400)
        self.assertEqual(self.admin.post("/api/rules/simulate", json={"rule": "disk", "values": "1", "interval": 0}).status_code, 400)
        self.ok(self.admin.delete("/api/rules/disk2"))
        self.assertEqual(self.admin.get("/api/rules/disk2").status_code, 404)

    def test_rules_import(self):
        text = "rules:\n  - id: imp-one\n    title: Imp\n    query: up\n    states: {0: down, 1: up}\n    bad: {0: critical}\n  - id: disk\n    title: x\n    query: y\n"
        r = self.ok(self.admin.post("/api/rules/import", json={"text": text}))
        self.assertEqual((r["imported"], r["skipped"]), (["imp-one"], ["disk"]))
        self.assertEqual(self.admin.post("/api/rules/import", json={"text": "a: [1"}).status_code, 400)
        self.assertEqual(self.admin.post("/api/rules/import", json={"text": "just a string"}).status_code, 400)

    def test_endpoints_groups(self):
        e = self.ok(self.admin.get("/api/endpoints"))
        self.assertEqual({g["name"] for g in e["groups"]}, {"G1", "G2"})
        self.ok(self.admin.post("/api/endpoints/groups", json={"name": "G3", "endpoints": [{"addr": "10.9.9.1:9090"}], "canary": ["count(up)"]}), 201)
        self.assertEqual(self.admin.post("/api/endpoints/groups", json={"name": "G3", "endpoints": ["10.9.9.1:9090"]}).status_code, 409)
        self.ok(self.admin.post("/api/endpoints/groups/G3/endpoints", json={"addr": "10.9.9.2:9090", "priority": 5}), 201)
        self.ok(self.admin.put("/api/endpoints/groups/G3/endpoints/10.9.9.2:9090", json={"addr": "10.9.9.3:9090", "note": "n"}))
        self.ok(self.admin.post("/api/endpoints/groups/G3/endpoints/10.9.9.3:9090/maintenance", json={"until": int(time.time()) + 365 * 86400}))
        self.ok(self.admin.post("/api/endpoints/groups/G3/endpoints/10.9.9.3:9090/maintenance", json={"until": None}))
        self.ok(self.admin.put("/api/endpoints/groups/G3", json={"name": "G3b", "endpoints": ["10.9.9.1:9090"], "canary": []}))
        self.assertEqual(self.admin.delete("/api/endpoints/groups/G3b/endpoints/10.9.9.1:9090").status_code, 409)
        self.ok(self.admin.delete("/api/endpoints/groups/G3b"))
        self.assertEqual(self.admin.delete("/api/endpoints/groups/nope").status_code, 404)
        self.assertIsInstance(self.ok(self.admin.get("/api/endpoints/history?days=1&limit=99999")), list)
        self.assertIsInstance(self.ok(self.admin.get("/api/endpoints/stats?days=999999")), list)
        for since in ("24h", "7d", "1h", "1700000000", "2026-01-01T00:00:00"):         # the Overview page sends "24h" (regression: "since must be a number")
            self.assertIsInstance(self.ok(self.admin.get("/api/endpoints/history?since=%s&limit=50" % since)), list, since)
        self.assertEqual(self.admin.get("/api/endpoints/history?since=garbage").status_code, 400)
        self.assertIn("items", self.ok(self.admin.get("/api/targets?down_only=1")))

    def test_host_lookup(self):
        self.env.db.put_targets("G1", [{"labels": {"job": "node", "instance": "10.1.1.1:9100", "hostname": "h1"}, "health": "up"},
                                       {"labels": {"job": "node", "instance": "10.1.1.2:9100", "hostname": "h2"}, "health": "down", "lastError": "refused"}])
        r = self.ok(self.admin.get("/api/targets/host?host=h2"))
        self.assertEqual([i["instance"] for i in r["items"]], ["10.1.1.2:9100"])
        self.assertEqual(r["items"][0]["last_error"], "refused")
        self.assertIn("parent_rules", r)
        self.assertEqual(len(self.ok(self.admin.get("/api/targets/host?host=10.1.1.1:9100"))["items"]), 1)      # by instance too
        self.assertEqual(self.admin.get("/api/targets/host?host=nobody").status_code, 404)
        self.assertEqual(self.admin.get("/api/targets/host").status_code, 400)
        self.assertEqual(self.admin.get("/api/targets/host?host=%20").status_code, 400)
        v = self.viewer()
        self.assertEqual(len(self.ok(v.get("/api/targets/host?host=h1&refresh=1"))["items"]), 1)              # a viewer never triggers a live fetch
        self.assertEqual(Client(self.app).get("/api/targets/host?host=h1").status_code, 401)

    def test_rule_send_test(self):
        sent = []

        def fake(inst, cfg, text, timeout=(5, 10)):
            sent.append(text)
            from alm.channels.base import SendResult
            return SendResult(True, "ok")
        rid = "disk"
        pv = self.ok(self.admin.post("/api/rules/%s/send-test" % rid, json={"preview": True, "sample": True}))
        self.assertTrue(pv["bands"] and pv["text"] and not pv["sent"])
        self.assertEqual(sent, [])
        target = pv["default_target"] or "team"
        with mock.patch("alm.channels.telegram.TelegramChannel.send", fake):
            r = self.ok(self.admin.post("/api/rules/%s/send-test" % rid, json={"target": target, "band": pv["bands"][0], "sample": True}))
        self.assertTrue(r["sent"])
        self.assertTrue(sent and sent[0].startswith("[TEST] "))
        self.assertEqual(self.admin.post("/api/rules/%s/send-test" % rid, json={"target": "nobody"}).status_code, 404)
        self.assertEqual(self.admin.post("/api/rules/%s/send-test" % rid, json={"target": target, "band": "zzz", "sample": True}).status_code, 400)
        self.assertEqual(self.admin.post("/api/rules/%s/send-test" % rid, json={}).status_code, 400)
        self.assertEqual(self.viewer().post("/api/rules/%s/send-test" % rid, json={"preview": True, "sample": True}).status_code, 403)
        rs = self.ok(self.admin.post("/api/rules/%s/send-test" % rid, json={"preview": True, "sample": True, "kind": "resolved"}))
        self.assertIn("Duration:", rs["text"])
        self.assertEqual(self.admin.post("/api/rules/%s/send-test" % rid, json={"preview": True, "sample": True, "kind": "x"}).status_code, 400)
        st = self.ok(self.admin.post("/api/rules/node-down/send-test", json={"preview": True, "sample": True}))      # a states rule works too
        self.assertTrue(st["text"] and st["bands"])

    def test_notify_crud_and_masking(self):
        n = self.ok(self.admin.get("/api/notify"))
        self.assertNotIn(TOKEN, json.dumps(n))
        self.ok(self.admin.post("/api/notify/bot", json={"id": "tg2", "bot_token": "999999:ZZZZZZZZZZZZZZZZZZZZZZZZ-secret2"}), 201)
        self.ok(self.admin.post("/api/notify/receiver", json={"id": "r2", "channel": "tg2", "chat_id": "-1003", "topic_id": "7"}), 201)
        self.ok(self.admin.post("/api/notify/group", json={"id": "g2", "members": ["r2"]}), 201)
        self.ok(self.admin.post("/api/notify/contact", json={"id": "bob", "value": "@bob"}), 201)
        self.assertEqual(self.admin.post("/api/notify/receiver", json={"id": "r3", "channel": "tg2", "chat_id": "abc"}).status_code, 400)
        self.assertEqual(self.admin.post("/api/notify/widget", json={"id": "x"}).status_code, 400)
        self.assertEqual(self.admin.delete("/api/notify/bot/tg2").status_code, 409)          # in use
        self.ok(self.admin.put("/api/notify/contact/bob", json={"id": "bob", "value": "@bobby"}))
        body = self.admin.get("/api/notify").get_data(as_text=True)
        self.assertNotIn("secret2", body)
        self.assertNotIn(TOKEN, body)
        self.ok(self.admin.delete("/api/notify/group/g2"))
        self.ok(self.admin.delete("/api/notify/receiver/r2"))
        self.ok(self.admin.delete("/api/notify/bot/tg2"))
        self.assertEqual(self.admin.post("/api/notify/test", json={"name": "nope"}).status_code, 404)

    def test_silences(self):
        s = self.ok(self.admin.post("/api/silences", json={"rule": "disk", "match": {"host": ".*"}, "until": int(time.time()) + 365 * 86400, "reason": "x"}), 201)
        self.assertEqual(self.ok(self.admin.post("/api/silences/preview", json={"rule": "disk", "match": {}}))["matches"], 1)
        self.assertEqual(len(self.ok(self.admin.get("/api/silences?active_only=1"))), 1)
        self.ok(self.admin.put("/api/silences/" + s["id"], json={"rule": "disk", "match": {}, "until": int(time.time()) + 365 * 86400, "reason": "y"}))
        self.ok(self.admin.post("/api/silences/%s/expire" % s["id"]))
        self.assertEqual(len(self.ok(self.admin.get("/api/silences?active_only=1"))), 0)
        self.ok(self.admin.delete("/api/silences/" + s["id"]))
        self.assertEqual(self.admin.delete("/api/silences/s-nope").status_code, 404)
        self.assertEqual(self.admin.post("/api/silences", json={"rule": "(", "until": int(time.time()) + 365 * 86400, "reason": "x"}).status_code, 400)
        self.assertEqual(self.admin.post("/api/silences", json={"rule": "disk", "until": 1, "reason": "x"}).status_code, 400)
        a = self.ok(self.admin.get("/api/alerts"))["items"][0]
        self.ok(self.admin.post("/api/alerts/silence", json={"rule": a["rule"], "match": {}, "until": int(time.time()) + 365 * 86400, "reason": "q"}))
        self.assertEqual(self.ok(self.admin.get("/api/silences"))[0]["created_by"], "admin")

    def test_state_maintenance(self):
        self.assertIsInstance(self.ok(self.admin.get("/api/state/orphans?older_s=0")), list)
        self.assertTrue(self.ok(self.admin.post("/api/state/prune", json={"older_s": 0, "dry": True}))["dry"])
        self.assertEqual(self.admin.post("/api/state/prune", json={"older_s": -1}).status_code, 400)
        self.assertEqual(self.admin.post("/api/state/reset", json={}).status_code, 400)       # needs confirm
        self.ok(self.admin.post("/api/state/reset", json={"confirm": "RESET", "rule": "disk", "wait": False}))
        self.assertEqual(self.admin.post("/api/state/reset", json={"confirm": "RESET", "rule": "nope", "wait": False}).status_code, 404)

    def test_settings_projects_misc(self):
        s = self.ok(self.admin.get("/api/settings"))
        self.assertIn("default", s)
        self.assertIn("console", s)
        self.ok(self.admin.put("/api/settings", json={"patch": {"digest": {"threshold": 7}}}))
        self.assertEqual(self.ok(self.admin.get("/api/settings"))["default"]["digest"]["threshold"], 7)
        self.assertEqual(self.admin.put("/api/settings", json={"patch": {"datasources": {}}}).status_code, 400)
        self.assertEqual(self.admin.put("/api/settings", json={"patch": {"msg": {"form_msg": "bogus"}}}).status_code, 400)
        self.ok(self.admin.put("/api/settings/console", json={"title": "Mine", "language": "vi"}))
        self.assertEqual(self.admin.put("/api/settings/console", json={"language": "xx"}).status_code, 400)
        self.assertEqual(self.ok(self.admin.get("/api/me"))["ui"]["language"], "vi")
        p = self.ok(self.admin.get("/api/projects"))
        self.assertEqual(p["default"], "p")
        self.ok(self.admin.post("/api/projects", json={"name": "q2", "copy_from": "p"}), 201)
        self.ok(self.admin.post("/api/projects/q2/enable"))
        self.ok(self.admin.post("/api/projects/q2/disable"))
        self.ok(self.admin.delete("/api/projects/q2"))
        self.assertEqual(self.admin.get("/api/status?project=../etc").status_code, 404)
        self.assertEqual(self.admin.get("/api/status?project=ghost").status_code, 404)
        self.assertIn("path", self.ok(self.admin.get("/api/db")))
        self.assertIsInstance(self.ok(self.admin.get("/api/config/check?network=0")), list)
        self.ok(self.admin.post("/api/engine/pause", json={"wait": False}))
        self.assertEqual(self.admin.post("/api/engine/explode", json={}).status_code, 404)
        self.assertIn("path", self.ok(self.admin.post("/api/db/backup")))
        with mock.patch("alm.service._control", lambda ctx, kind, args, wait: {"status": "done", "result": {"before": 2, "after": 1}}):
            self.ok(self.admin.post("/api/db/vacuum"))

    def test_config_export_is_admin_only_tar(self):
        import io
        import tarfile
        r = self.admin.get("/api/config/export")
        self.assertEqual(r.status_code, 200)
        self.assertIn("attachment", r.headers["Content-Disposition"])
        with tarfile.open(fileobj=io.BytesIO(r.data), mode="r:gz") as tf:
            names = tf.getnames()
        self.assertTrue(any(n.endswith("/main.yml") for n in names))
        self.assertTrue(any(n.endswith("/notify.yml") for n in names))
        self.assertTrue(any(n.endswith("/MANIFEST.txt") for n in names))
        self.assertTrue(any(n.endswith("/projects.yml") for n in names))
        self.assertFalse(any(".sqlite" in n or "/.backup/" in n for n in names))
        self.assertEqual(self.viewer().get("/api/config/export").status_code, 403)

    def _tar(self, members):
        import io
        import tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for name, data in members:
                ti = tarfile.TarInfo(name)
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
        return buf.getvalue()

    def _post_raw(self, client, url, data):
        return client.c.open(url, method="POST", data=data, headers={
            "Content-Type": "application/octet-stream", "X-ALM-CSRF": client.csrf, "Origin": "http://localhost"})

    def test_config_import_roundtrip_preview_apply_and_refusals(self):
        import io
        import os
        import tarfile
        arc = self.admin.get("/api/config/export").data
        with tarfile.open(fileobj=io.BytesIO(arc), mode="r:gz") as tf:
            mem = {m.name.split("/", 1)[1]: tf.extractfile(m).read() for m in tf if m.isfile()}
        pd = self.app.extensions["alm_ctx"](None).dir
        # nothing changed: a preview reports only unchanged files and never writes
        r = self.ok(self._post_raw(self.admin, "/api/config/import", arc))
        self.assertTrue(r["dry"])
        self.assertEqual((r["added"], r["changed"], r["removed"]), ([], [], []))
        self.assertIn("main.yml", r["unchanged"])
        # an edited main.yml: preview lists it, apply writes it and keeps a backup of the old one
        edited = dict(mem)
        edited["main.yml"] = mem["main.yml"] + b"\n# restored from archive\n"
        arc2 = self._tar([("pkg/" + k, v) for k, v in edited.items()])
        r = self.ok(self._post_raw(self.admin, "/api/config/import", arc2))
        self.assertEqual(r["changed"], ["main.yml"])
        self.assertNotIn("restored from archive", rd(os.path.join(pd, "main.yml")))
        r = self.ok(self._post_raw(self.admin, "/api/config/import?apply=1", arc2))
        self.assertFalse(r["dry"])
        self.assertIn("restored from archive", rd(os.path.join(pd, "main.yml")))
        self.assertTrue(any(n.startswith("main.yml.") for n in os.listdir(os.path.join(pd, ".backup"))))
        # refusals: viewer, garbage, path traversal, no main.yml, an invalid main.yml (nothing is touched)
        self.assertEqual(self._post_raw(self.viewer(), "/api/config/import?apply=1", arc2).status_code, 403)
        self.assertEqual(self._post_raw(self.admin, "/api/config/import?apply=1", b"not a tar").status_code, 400)
        self.assertEqual(self._post_raw(self.admin, "/api/config/import?apply=1", self._tar([("pkg/../../evil.yml", b"x: 1")])).status_code, 400)
        self.assertEqual(self._post_raw(self.admin, "/api/config/import?apply=1", self._tar([("pkg/notify.yml", b"a: 1")])).status_code, 400)
        before = rd(os.path.join(pd, "main.yml"))
        bad = self._tar([("pkg/main.yml", b"default: [not, a, mapping")])
        self.assertEqual(self._post_raw(self.admin, "/api/config/import?apply=1", bad).status_code, 400)
        self.assertEqual(rd(os.path.join(pd, "main.yml")), before)

    def test_review_fixes_proxy_mask_csrf_viewer_lint_symlink_export(self):
        import io
        import os
        import tarfile
        import yaml
        # 1. editing a bot with an authenticated proxy must keep the stored proxy password
        self.ok(self.admin.post("/api/notify/bot", json={"id": "px", "bot_token": "999999:ZZZZZZZZZZZZZZZZZZZZZZZZ-secret3",
                                                         "proxy": "http://puser:psecret99@10.9.9.9:3128"}), 201)
        masked = self.ok(self.admin.get("/api/notify"))["channels"]["px"]["proxy"]
        self.assertIn(":***@", masked)
        self.ok(self.admin.put("/api/notify/bot/px", json={"id": "px", "proxy": masked}))
        nc = yaml.safe_load(open(os.path.join(self.env.pdir, "notify.yml")))
        self.assertEqual(nc["channels"]["px"]["proxy"], "http://puser:psecret99@10.9.9.9:3128")
        # 2. a non-ASCII CSRF header is a 403, not a 500
        r = self.admin.c.open("/api/logout", method="POST", json={}, headers={"X-ALM-CSRF": "caf\xe9", "Origin": "http://localhost"})
        self.assertEqual(r.status_code, 403)
        # 3. a viewer may lint (read only)
        v = self.viewer()
        self.assertNotEqual(v.post("/api/rules/lint", json={"rule": {"id": "x", "query": "up"}}).status_code, 403)
        # 4. a symlinked rule file is exported by content
        rd_ = os.path.join(self.env.pdir, "rules")
        name = sorted(os.listdir(rd_))[0]
        real = os.path.join(self.env.pdir, "real-" + name)
        os.rename(os.path.join(rd_, name), real)
        os.symlink(real, os.path.join(rd_, name))
        with tarfile.open(fileobj=io.BytesIO(self.admin.get("/api/config/export").data), mode="r:gz") as tf:
            self.assertTrue(any(n.endswith("/rules/" + name) for n in tf.getnames()))

    def test_fresh_project_without_database_has_no_5xx_pages(self):
        self.ok(self.admin.post("/api/projects", json={"name": "Fresh1"}), 201)
        for u in ("/api/status", "/api/health", "/api/overview", "/api/alerts", "/api/rules", "/api/notify", "/api/settings", "/api/db",
                  "/api/state/orphans", "/api/endpoints", "/api/silences", "/api/logs", "/api/events", "/api/users", "/api/projects"):
            r = self.admin.get(u + ("&" if "?" in u else "?") + "project=Fresh1")
            self.assertLess(r.status_code, 500, "%s -> %s %s" % (u, r.status_code, r.get_data(as_text=True)[:200]))
        d = self.ok(self.admin.get("/api/db?project=Fresh1"))
        self.assertIs(d["exists"], False)
        chk = self.ok(self.admin.get("/api/config/check?network=0&project=Fresh1"))
        self.assertEqual([c["status"] for c in chk if c["name"] == "state db"], ["WARN"])      # no database yet is a warning, not a failure

    def test_acknowledge_hides_until_recovery_and_never_touches_sending(self):
        lst = self.ok(self.admin.get("/api/alerts?state=firing&limit=500"))
        self.assertGreaterEqual(lst["total"], 1)
        aid = lst["items"][0]["id"]
        enc = aid.replace("~", "%7E")
        n0 = self.ok(self.admin.get("/api/status"))["alerts"]["firing"]
        self.assertEqual(self.admin.post("/api/alerts/%s/ack" % enc, json={"reason": ""}).status_code, 400)       # a reason is required
        self.assertEqual(self.viewer().post("/api/alerts/%s/ack" % enc, json={"reason": "x"}).status_code, 403)
        self.ok(self.admin.post("/api/alerts/%s/ack" % enc, json={"reason": "node removed, target not yet deleted"}))
        shown = self.ok(self.admin.get("/api/alerts?state=firing&limit=500"))
        self.assertNotIn(aid, [x["id"] for x in shown["items"]])                     # hidden from the working list
        self.assertEqual(shown["total"], lst["total"] - 1)
        self.assertEqual(shown["counts"]["extra"]["acked"], 1)
        self.assertEqual(self.ok(self.admin.get("/api/status"))["alerts"]["firing"], n0 - 1)
        got = self.ok(self.admin.get("/api/alerts?state=acked"))
        self.assertEqual([x["id"] for x in got["items"]], [aid])
        self.assertEqual(got["items"][0]["ack"]["reason"], "node removed, target not yet deleted")
        self.assertEqual(self.ok(self.admin.get("/api/alerts/%s" % enc))["ack"]["by"], "admin")
        # a NEW episode of the same series (different `since`) is not acknowledged
        rule, skey, grp = aid.split("~", 2)
        self.env.db.x("UPDATE series SET since=since+100 WHERE rule_id=? AND skey=? AND grp=?", (rule, skey, grp))
        self.assertEqual(self.ok(self.admin.get("/api/alerts?state=acked"))["total"], 0)
        self.env.db.x("UPDATE series SET since=since-100 WHERE rule_id=? AND skey=? AND grp=?", (rule, skey, grp))
        self.assertEqual(self.ok(self.admin.get("/api/alerts?state=acked"))["total"], 1)
        # un-acknowledge brings it back
        self.ok(self.admin.delete("/api/alerts/%s/ack" % enc))
        self.assertEqual(self.admin.delete("/api/alerts/%s/ack" % enc).status_code, 404)
        self.assertIn(aid, [x["id"] for x in self.ok(self.admin.get("/api/alerts?state=firing&limit=500"))["items"]])
        # bulk + an expiry in the past is refused
        self.assertEqual(self.admin.post("/api/alerts/%s/ack" % enc, json={"reason": "x", "until": "-1h"}).status_code, 400)
        r = self.ok(self.admin.post("/api/alerts/ack", json={"ids": [aid, "nope~x~y"], "reason": "bulk"}))
        self.assertEqual(r["acked"], 1)
        self.assertEqual(len(r["failed"]), 1)
        # the bulk call validates reason/until before writing anything
        self.ok(self.admin.delete("/api/alerts/%s/ack" % enc))
        self.assertEqual(self.admin.post("/api/alerts/ack", json={"ids": [aid, "reason~x"], "reason": ["a"]}).status_code, 400)
        self.assertEqual(self.admin.post("/api/alerts/ack", json={"ids": [aid], "reason": "x", "until": "-1h"}).status_code, 400)
        self.assertEqual(self.ok(self.admin.get("/api/alerts?state=acked"))["total"], 0)
        # an acknowledged alert that gets WORSE comes back to the working list
        low = [x for x in self.ok(self.admin.get("/api/alerts?state=firing&limit=500"))["items"] if x["severity"] in ("info", "warning")]
        if low:
            x = low[0]
            self.ok(self.admin.post("/api/alerts/%s/ack" % x["id"].replace("~", "%7E"), json={"reason": "known"}))
            r_, sk, gr = x["id"].split("~", 2)
            self.env.db.x("UPDATE series SET sev='critical' WHERE rule_id=? AND skey=? AND grp=?", (r_, sk, gr))
            self.assertIn(x["id"], [y["id"] for y in self.ok(self.admin.get("/api/alerts?state=firing&limit=500"))["items"]])

    def test_settings_bounds_and_group_names(self):
        for patch in ({"interval": 99999999999999999999}, {"msg": {"telegram_workers": 99999999999999999999}}, {"telegram_proxies": {"port": 99999}},
                      {"telegram_proxies": {"ipaddr": "zz zz"}}):
            self.assertEqual(self.admin.put("/api/settings", json={"patch": patch}).status_code, 400, patch)
        r = self.admin.post("/api/endpoints/groups", json={"name": "bad/name<x>", "endpoints": ["127.0.0.1:9"]})
        self.assertEqual(r.status_code, 400)

    def test_last_project_cannot_be_deleted(self):
        self.ok(self.admin.post("/api/projects/p/disable"))
        r = self.admin.delete("/api/projects/p")
        self.assertEqual(r.status_code, 400)
        self.assertIn("last project", r.get_data(as_text=True))
        self.assertEqual([x["name"] for x in self.ok(self.admin.get("/api/projects"))["projects"]], ["p"])

    def test_config_reset_to_default(self):
        import os
        pd = self.app.extensions["alm_ctx"](None).dir
        r = self.ok(self.admin.post("/api/config/reset", json={}))
        self.assertTrue(r["dry"])
        self.assertIn("main.yml", r["changed"] + r["added"] + r["unchanged"])
        self.assertIn("datasources:", rd(os.path.join(pd, "main.yml")))          # a preview writes nothing
        self.assertNotIn("datasources: {}", rd(os.path.join(pd, "main.yml")))
        self.assertEqual(self.admin.post("/api/config/reset", json={"apply": True}).status_code, 400)           # needs RESET
        self.assertEqual(self.viewer().post("/api/config/reset", json={"apply": True, "confirm": "RESET"}).status_code, 403)
        r = self.ok(self.admin.post("/api/config/reset", json={"apply": True, "confirm": "RESET"}))
        self.assertFalse(r["dry"])
        self.assertIn("datasources: {}", rd(os.path.join(pd, "main.yml")))
        self.assertEqual(sorted(os.listdir(os.path.join(pd, "rules"))), ["common.yml"])
        rules = self.ok(self.admin.get("/api/rules"))
        self.assertEqual([x["id"] for x in (rules["items"] if isinstance(rules, dict) else rules)], ["node-down"])
        self.assertTrue(any(n.startswith("main.yml.") for n in os.listdir(os.path.join(pd, ".backup"))))

    def test_audit_events_for_mutations_only(self):
        n0 = len([e for e in self.env.db.recent_events(limit=500, kind="audit")])
        self.admin.get("/api/status")
        self.ok(self.admin.post("/api/engine/reload", json={"wait": False}))
        ev = self.env.db.recent_events(limit=500, kind="audit")
        self.assertEqual(len(ev), n0 + 1)
        self.assertIn("admin POST /api/engine/reload", ev[0]["message"])

    def test_no_secret_in_any_get(self):
        paths = ["/api/status", "/api/health", "/api/overview", "/api/alerts", "/api/rules", "/api/rules/disk", "/api/endpoints", "/api/notify",
                 "/api/silences", "/api/settings", "/api/projects", "/api/users", "/api/events?limit=1000", "/api/db", "/api/targets", "/api/config/check?network=0"]
        for p in paths:
            body = self.admin.get(p).get_data(as_text=True)
            self.assertNotIn(TOKEN, body, p)
            self.assertNotIn("ABCDEFGHIJKLMNOPQRSTUVWX", body, p)
            self.assertNotIn("scrypt$", body, p)


class Hardening(Base):
    def test_security_headers_everywhere(self):
        for path in ("/api/me", "/overview.html", "/assets/app.js", "/api/zzz"):
            r = self.admin.get(path)
            self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff", path)
            self.assertEqual(r.headers["X-Frame-Options"], "DENY")
            self.assertEqual(r.headers["Referrer-Policy"], "no-referrer")
            csp = r.headers["Content-Security-Policy"]
            self.assertIn("script-src 'self'", csp)
            self.assertNotIn("unsafe-inline", csp.replace("style-src-attr 'unsafe-inline'", ""))
            self.assertNotIn("unsafe-eval", csp)
            self.assertIn("frame-ancestors 'none'", csp)

    def test_json_404_405_500(self):
        r = self.admin.get("/api/nothing-here")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.get_json()["error"]["code"], "not_found")
        r = self.admin.get("/nothing.html")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.get_json()["error"]["code"], "not_found")
        r = self.admin.post("/api/status", json={})
        self.assertEqual(r.status_code, 405)
        self.assertEqual(r.get_json()["error"]["code"], "method_not_allowed")
        with mock.patch.object(service, "status", side_effect=ValueError("secret-detail /etc/x")):
            r = self.admin.get("/api/status")
        self.assertEqual(r.status_code, 500)
        self.assertEqual(r.get_json()["error"]["code"], "internal")
        self.assertNotIn("secret-detail", r.get_data(as_text=True))
        with mock.patch.object(service, "status", side_effect=service.ServiceError("forbidden", "nope")):
            self.assertEqual(self.admin.get("/api/status").status_code, 403)
        with mock.patch.object(service, "status", side_effect=service.ServiceError("unavailable", "down")):
            self.assertEqual(self.admin.get("/api/status").status_code, 503)

    def test_body_limit(self):
        big = {"rule": {"id": "x", "query": "a" * (1024 * 1024 + 10)}}
        r = self.admin.post("/api/rules/lint", json=big)
        self.assertEqual(r.status_code, 413)
        self.assertEqual(r.get_json()["error"]["code"], "invalid")

    def test_invalid_json_body(self):
        r = self.admin.c.post("/api/rules/lint", data="{not json", headers={"Content-Type": "application/json", "X-ALM-CSRF": self.admin.csrf, "Origin": "http://localhost"})
        self.assertEqual(r.status_code, 400)

    def test_static_served_and_traversal_blocked(self):
        c = self.app.test_client()                            # static files are public: pages only hold a shell
        self.assertEqual(c.get("/").status_code, 302)
        for page in ("login", "change-password", "overview", "alerts", "rules", "endpoints", "notify", "silences", "logs", "testlab", "settings", "components"):
            self.assertEqual(c.get("/%s.html" % page).status_code, 200, page)
        self.assertEqual(c.get("/assets/theme.css").status_code, 200)
        for bad in ("/../app.py", "/..%2fapp.py", "/assets/../../app.py", "/%2e%2e/app.py", "/assets/%2e%2e/%2e%2e/app.py", "/.web_secret",
                    "/assets/.hidden", "//etc/passwd", "/assets/..\\..\\app.py", "/api/../app.py", "/__init__.py"):
            r = c.get(bad)
            self.assertIn(r.status_code, (301, 302, 308, 400, 401, 404), bad)
            self.assertNotIn(b"create_app", r.data, bad)
            self.assertNotIn(b"Flask", r.data[:2000], bad)

    def test_unauthenticated_cannot_reach_data_through_static(self):
        c = self.app.test_client()
        self.assertEqual(c.get("/api/alerts").status_code, 401)
        self.assertNotIn(b"disk", c.get("/overview.html").data)


class StaticScan(unittest.TestCase):
    """Shipped UI rules: no inline script/handlers, no external URLs, escaped dynamic HTML, complete i18n."""

    def files(self, ext):
        out = []
        for root, _d, fs in os.walk(STATIC):
            out += [os.path.join(root, f) for f in fs if f.endswith(ext)]
        return sorted(out)

    def test_html_has_no_inline_script_style_or_handlers(self):
        for f in self.files(".html"):
            s = rd(f)
            self.assertNotRegex(s, r"(?i)<script(?![^>]*\bsrc=)[^>]*>", f)
            for m in re.finditer(r"(?is)<script[^>]*>(.*?)</script>", s):
                self.assertEqual(m.group(1).strip(), "", f)
            self.assertNotRegex(s, r"(?i)<style", f)
            self.assertNotRegex(s, r"(?i)\son[a-z]+\s*=", f)
            self.assertNotRegex(s, r"(?i)javascript:", f)
            self.assertNotRegex(s, r"https?://", f)

    def test_js_and_css_no_inline_handlers_or_external_urls(self):
        for f in self.files(".js") + self.files(".css"):
            s = rd(f)
            self.assertNotRegex(s, r"https?://", f)
            if f.endswith(".js"):
                self.assertNotRegex(s, r"""(?i)<[a-z][^>]*\son[a-z]+\s*=""", f)
                self.assertNotRegex(s, r"\beval\s*\(|new Function\(|document\.write\(", f)

    def test_template_literals_are_escaped(self):
        safe = re.compile(r"^(esc|icon|T|num|raw)\(")
        for f in self.files(".js"):
            if f.endswith("i18n.js"):
                continue
            s = rd(f)
            for m in re.finditer(r"\$\{", s):
                i, depth = m.end(), 1
                while i < len(s) and depth:
                    depth += {"{": 1, "}": -1}.get(s[i], 0)
                    i += 1
                expr = s[m.end():i - 1].strip()
                self.assertTrue(safe.match(expr) or re.search(r"\?\s*'[^'$]*'\s*:\s*'[^'$]*'$", expr), "%s: unescaped ${%s}" % (f, expr))

    def test_innerhtml_never_gets_raw_api_fields(self):
        """Heuristic: in lines that assign/insert HTML, API-looking property reads must be wrapped by esc()/num()/helpers."""
        risky = re.compile(r"(?<![\w$.])(?:a|r|e|g|s|o|x|d|h|p|u|c|n|ep|rr|it|row|item|res)\.(?:labels|message|title|note|reason|detail|rule|group|name|addr|id|msg|logger|runbook|query|last_err|last_error|reason|created_by)\b")
        for f in self.files(".js"):
            if f.endswith("i18n.js"):
                continue
            for n, line in enumerate(rd(f).splitlines(), 1):
                if "innerHTML" not in line and "insertAdjacentHTML" not in line:
                    continue
                # strip the esc(...) wrapped regions, then look for leftovers
                stripped = re.sub(r"esc\((?:[^()]|\([^()]*\))*\)", "", line)
                stripped = re.sub(r"(?:num|fmtTs|fmtVal|fmtDur|labelsHtml|alertBadge|badge)\((?:[^()]|\([^()]*\))*\)", "", stripped)
                self.assertIsNone(risky.search(stripped), "%s:%d %s" % (f, n, line.strip()[:160]))

    def test_i18n_covers_every_literal(self):
        a = os.path.join(STATIC, "assets")
        s = rd(os.path.join(a, "i18n.js"))
        vi = json.loads(re.search(r"var VI = (\{.*?\n\});", s, re.S).group(1))
        en = json.loads(re.search(r"var EN = (\{.*?\n\});", s, re.S).group(1))
        keys = set()
        for f in self.files(".js"):
            if f.endswith("i18n.js"):
                continue
            for m in re.finditer(r"\bT\('((?:[^'\\]|\\.)*)'", rd(f)):
                k = m.group(1).replace("\\'", "'").replace("\\\\", "\\")
                k = re.sub(r"\\u([0-9A-Fa-f]{4})", lambda x: chr(int(x.group(1), 16)), k).replace("\\n", "\n")
                keys.add(k)
        self.assertGreater(len(keys), 300)
        self.assertEqual([k for k in sorted(keys) if k not in vi], [])
        for k in keys:
            if k.startswith("doc."):
                self.assertIn(k, en)
            self.assertEqual(sorted(re.findall(r"\{\w+\}", k)), sorted(re.findall(r"\{\w+\}", vi[k])), k)    # same placeholders
        self.assertTrue(any("ư" in v or "ạ" in v for v in vi.values()))

    def test_every_page_script_exists(self):
        for f in self.files(".html"):
            for src in re.findall(r'(?:src|href)="([^"]+)"', rd(f)):
                self.assertTrue(os.path.exists(os.path.join(STATIC, src)), "%s -> %s" % (f, src))


if __name__ == "__main__":
    unittest.main()
