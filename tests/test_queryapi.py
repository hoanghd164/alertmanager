"""Read-only query API: switch, tokens (expiry, revoke, only the hash stored), GET only, tokens work nowhere else."""
from __future__ import annotations

import os
import re
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from alm import queryapi                   # noqa: E402
from alm.web import app as webapp          # noqa: E402
from fake_prometheus import FakePrometheus, vec          # noqa: E402
from helpers_web import ADMIN_PW, VIEWER_PW, Client, Env, MAIN      # noqa: E402


class QueryApiWeb(unittest.TestCase):
    def setUp(self):
        queryapi._HITS.clear()
        self.prom = FakePrometheus()
        self.prom.start()
        self.addCleanup(self.prom.stop)
        self.env = Env()
        self.addCleanup(self.env.close)
        self.main = re.sub(r"(\n\s*G1:)[^\n]*", r'\1 ["%s"]' % self.prom.addr, MAIN)
        self.assertIn(self.prom.addr, self.main)
        self.env.write("main.yml", self.main)
        self.app = webapp.create_app(base=self.env.base)
        self.admin = Client(self.app, "admin", ADMIN_PW)
        self.prom.set_result("up", vec(({"job": "a"}, 1), ({"job": "b"}, 0)))

    def switch(self, on):
        r = self.admin.put("/api/settings", json={"patch": {"query_api": {"enable": on}}})
        self.assertEqual(r.status_code, 200, r.get_json())

    def token(self, name="claude", hours=1):
        r = self.admin.post("/api/query-tokens", json={"name": name, "hours": hours})
        self.assertEqual(r.status_code, 200, r.get_json())
        return r.get_json()

    def call(self, token, path="/api/ext/query?query=up&group=G1"):
        return self.app.test_client().get(path, headers={"Authorization": "Bearer " + token} if token else {})

    def test_off_by_default_then_on_then_revoked(self):
        t = self.token()
        self.assertTrue(t["token"].startswith("almq_"))
        r = self.call(t["token"])
        self.assertEqual(r.status_code, 403)                       # valid token, API switched off
        self.assertEqual(self.prom.queries(), [])
        self.switch(True)
        j = self.call(t["token"]).get_json()
        self.assertEqual((j["group"], j["series_count"], j["error"]), ("G1", 2, None), j)
        self.assertEqual(j["data"]["result"][0]["metric"], {"job": "a"})
        self.assertGreaterEqual(j["took_ms"], 0)
        j = self.call(t["token"], "/api/ext/query?query=up&group=G1&limit=1").get_json()
        self.assertEqual((len(j["data"]["result"]), j["truncated"], j["series_count"]), (1, True, 2))
        self.prom.errors["nope("] = (400, {"status": "error", "error": "unknown function"})
        j = self.call(t["token"], "/api/ext/query?query=nope(&group=G1").get_json()
        self.assertIn("unknown", j["error"])                       # a PromQL error is reported, not a 500
        self.assertIn("G1", self.call(t["token"], "/api/ext/groups").get_json()["groups"])
        listed = self.admin.get("/api/query-tokens").get_json()["tokens"]
        self.assertEqual([x["name"] for x in listed], ["claude"])
        self.assertTrue(listed[0]["last_used"])
        self.assertNotIn("hash", listed[0])
        self.assertNotIn(t["token"], self.env.db.get_meta(queryapi.META_KEY))      # only the hash is stored
        self.assertEqual(self.admin.delete("/api/query-tokens/" + t["id"]).status_code, 200)
        self.assertEqual(self.call(t["token"]).status_code, 401)

    def test_only_get_and_only_the_ext_paths(self):
        self.switch(True)
        tok = self.token()["token"]
        h = {"Authorization": "Bearer " + tok}
        c = self.app.test_client()
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            self.assertEqual(c.open("/api/ext/query?query=up", method=method, headers=h).status_code, 405, method)
        for path in ("/api/rules", "/api/settings", "/api/query-tokens", "/api/alerts", "/api/users"):
            self.assertEqual(c.get(path, headers=h).status_code, 401, path)        # a token is not a login
        self.assertEqual(c.put("/api/settings", json={"patch": {}}, headers=h).status_code, 401)
        self.assertEqual(c.get("/api/ext/rules", headers=h).status_code, 404)
        self.assertEqual(self.admin.get("/api/ext/query?query=up").status_code, 401)  # and a login is not a token
        for bad in ("", "almq_wrong", "x" * 500):
            self.assertEqual(self.call(bad).status_code, 401)

    def test_expiry_and_admin_only(self):
        self.switch(True)
        tok = self.token(hours=1)
        row = queryapi._load(self.env.db)
        row[0]["expires"] = time.time() - 1
        queryapi._store(self.env.db, row)
        self.assertEqual(self.call(tok["token"]).status_code, 401)
        for body in ({"name": "x", "hours": 0}, {"name": "x", "hours": 10000}, {"name": "x"}, {"name": "x", "hours": True}, {"name": "", "hours": 1}):
            self.assertEqual(self.admin.post("/api/query-tokens", json=body).status_code, 400, body)
        v = Client(self.app, "viewer", VIEWER_PW)
        self.assertEqual(v.get("/api/query-tokens").status_code, 403)
        self.assertEqual(v.post("/api/query-tokens", json={"name": "v", "hours": 1}).status_code, 403)

    def test_rate_limit_and_bounds(self):
        self.switch(True)
        tok = self.token()["token"]
        codes = [self.call(tok, "/api/ext/groups").status_code for _ in range(queryapi.RATE_PER_MIN + 1)]
        self.assertEqual((codes[0], codes[-1]), (200, 429))
        queryapi._HITS.clear()
        self.assertEqual(self.admin.put("/api/settings", json={"patch": {"query_api": {"rate_per_min": 0}}}).status_code, 200)
        codes = [self.call(tok, "/api/ext/groups").status_code for _ in range(queryapi.RATE_PER_MIN + 5)]
        self.assertEqual(set(codes), {200})                           # 0 = unlimited
        self.assertEqual(self.admin.put("/api/settings", json={"patch": {"query_api": {"rate_per_min": 3}}}).status_code, 200)
        queryapi._HITS.clear()
        codes = [self.call(tok, "/api/ext/groups").status_code for _ in range(5)]
        self.assertEqual(codes, [200, 200, 200, 429, 429])
        self.assertEqual(self.admin.put("/api/settings", json={"patch": {"query_api": {"rate_per_min": -1}}}).status_code, 400)
        now = time.time()
        for kind, args in (("query", {}), ("query", {"query": "x" * 5000}), ("series", {}), ("nope", {"query": "up"}),
                           ("query_range", {"query": "up", "start": now - 86400, "end": now, "step": 1}),
                           ("query_range", {"query": "up", "start": now - 90 * 86400, "end": now})):
            self.assertRaises(queryapi.QueryApiError, queryapi.build_request, kind, args, now)
        req = queryapi.build_request("query_range", {"query": "up"}, now)
        self.assertEqual((req["path"], req["params"]["end"] - req["params"]["start"]), ("/api/v1/query_range", 3600))


class DebugApi(QueryApiWeb):
    """Tokens of scope `debug`: alm's own state, logs and database, read only, behind a second switch."""

    def dswitch(self, on):
        r = self.admin.put("/api/settings", json={"patch": {"query_api": {"enable": True, "debug_enable": on}}})
        self.assertEqual(r.status_code, 200, r.get_json())

    def dtoken(self, name="dbg"):
        r = self.admin.post("/api/query-tokens", json={"name": name, "hours": 1, "scope": "debug"})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["scope"], "debug")
        return r.get_json()["token"]

    def test_scopes_and_switches(self):
        qtok = self.token()["token"]
        dtok = self.dtoken()
        self.switch(True)
        self.assertEqual(self.call(dtok, "/api/ext/debug/status").status_code, 403)          # debug switch still off
        self.dswitch(True)
        self.assertEqual(self.call(dtok, "/api/ext/debug/status").status_code, 200)
        self.assertEqual(self.call(qtok, "/api/ext/debug/status").status_code, 403)          # a query token never reaches debug routes
        self.assertEqual(self.call(dtok).status_code, 200)                                    # a debug token may also query Prometheus
        self.assertEqual(self.admin.post("/api/query-tokens", json={"name": "x", "hours": 1, "scope": "root"}).status_code, 400)
        self.assertEqual({t["scope"] for t in self.admin.get("/api/query-tokens").get_json()["tokens"]}, {"query", "debug"})
        self.assertEqual(self.app.test_client().post("/api/ext/debug/status", headers={"Authorization": "Bearer " + dtok}).status_code, 405)
        self.assertEqual(self.app.test_client().get("/api/ext/debug/rules").status_code, 401)

    def test_reads_what_the_console_shows(self):
        self.dswitch(True)
        h = self.dtoken()
        for path in ("status", "alerts", "events", "logs?source=web", "rules", "rules/disk", "silences", "endpoints", "targets", "settings", "notify",
                     "config-check", "db"):
            r = self.call(h, "/api/ext/debug/" + path)
            self.assertEqual(r.status_code, 200, (path, r.get_data(as_text=True)[:200]))
        self.assertEqual(self.call(h, "/api/ext/debug/logs?source=nope").status_code, 400)
        aid = self.call(h, "/api/ext/debug/alerts?limit=1").get_json()["items"][0]["id"]
        self.assertEqual(self.call(h, "/api/ext/debug/alerts/%s/timeline" % aid.replace("~", "%7E")).status_code, 200)
        text = self.call(h, "/api/ext/debug/notify").get_data(as_text=True)
        self.assertNotIn("123456:ABC", text)                                                   # bot tokens stay masked

    def test_database_is_read_only_and_credential_tables_are_closed(self):
        self.dswitch(True)
        h = self.dtoken()
        tables = {t["table"]: t for t in self.call(h, "/api/ext/debug/db/tables" if False else "/api/ext/debug/db").get_json()["tables"]}
        self.assertTrue(tables["series"]["readable"] and tables["events"]["readable"])
        self.assertFalse(tables["users"]["readable"] or tables["meta"]["readable"])
        rows = self.call(h, "/api/ext/debug/db/series?limit=3").get_json()
        self.assertTrue(rows["rows"] and rows["columns"][0] == "_rowid")
        self.assertEqual(self.call(h, "/api/ext/debug/db/users").status_code, 403)
        self.assertEqual(self.call(h, "/api/ext/debug/db/nope").status_code, 404)
        self.assertEqual(self.call(h, "/api/ext/debug/db/series?where_nope=1").status_code, 400)
        ok = self.call(h, "/api/ext/debug/db/sql?sql=" + "select count(*) as n from series").get_json()
        self.assertEqual(ok["columns"], ["n"])
        for bad in ("select * from users", "select value from meta", "select * from (select * from users)", "select name from sqlite_master; drop table series",
                    "delete from series", "update series set state='x'", "with x as (select 1) delete from series", "pragma table_info(series)",
                    "attach database '/tmp/x' as x", "select load_extension('x')"):
            r = self.call(h, "/api/ext/debug/db/sql?sql=" + bad)
            self.assertIn(r.status_code, (400, 403), (bad, r.get_data(as_text=True)[:150]))
        self.assertGreater(self.env.db.q1("SELECT COUNT(*) FROM series")[0], 0)               # nothing was dropped or changed
        self.assertEqual(self.call(h, "/api/ext/debug/db/sql?limit=2&sql=select+*+from+events").get_json()["truncated"], True)

    def test_a_long_statement_is_stopped(self):
        self.dswitch(True)
        h = self.dtoken()
        from alm import dbread
        with mock.patch.object(dbread, "MAX_SECONDS", 0.05):
            from urllib.parse import quote
            r = self.call(h, "/api/ext/debug/db/sql?sql=" + quote("with recursive c(x) as (select 1 union all select x+1 from c) select count(*) from c"))
        self.assertEqual(r.status_code, 400)
        self.assertIn("stopped", r.get_json()["error"]["message"] if "error" in r.get_json() else str(r.get_json()))


class StaticTokenCopy(unittest.TestCase):
    def test_the_settings_page_has_its_own_copy_helper(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "alm", "web", "static", "assets", "p-settings.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertIn("function copyText(", js)            # page scripts are isolated: the one of p-rules.js is not visible here
        self.assertIn("copyText(r.token)", js)


class DurationArgs(unittest.TestCase):
    def test_step_and_since_take_durations(self):
        from alm import queryapi
        r = queryapi.build_request("query_range", {"query": "up", "since": "10m", "step": "60s"}, 1_800_000_000.0)
        self.assertEqual(r["params"]["step"], 60.0)
        with self.assertRaises(queryapi.QueryApiError):
            queryapi.build_request("query_range", {"query": "up", "step": "abc"}, 1_800_000_000.0)


if __name__ == "__main__":
    unittest.main()
