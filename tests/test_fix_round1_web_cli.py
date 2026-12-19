"""Round 1 review fixes: web (redaction, session lifetime, viewers, ext guard, login log), queryapi, dbread, CLI, git.sh."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from alm import dbread, queryapi, service  # noqa: E402
from alm.web import app as webapp  # noqa: E402
from test_cli import CliEnv  # noqa: E402
from test_fixH6_web import Base  # noqa: E402
from helpers_web import ADMIN_PW, VIEWER_PW, Client  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "alm", "web", "static", "assets")
SECRET_PATH = "/opt/alm/config/p/main.yml"


def _status_with_paths(*a, **k):
    return {"project": "p", "engine": {"alive": True, "cfg_error": "bad yaml in %s line 3" % SECRET_PATH},
            "health": {"checks": [{"code": "x", "severity": "warn", "summary": "s", "detail": ["see %s" % SECRET_PATH]}]}}


class RedactPaths(Base):
    def test_status_viewer_gets_basenames_admin_full(self):
        with mock.patch.object(service, "status", _status_with_paths):
            v = self.viewer.get("/api/status").get_data(as_text=True)
            a = self.admin.get("/api/status").get_data(as_text=True)
        self.assertNotIn("/opt/alm", v)
        self.assertIn("main.yml", v)
        self.assertIn(SECRET_PATH, a)

    def test_overview_viewer_cfg_error_redacted(self):
        with mock.patch.object(service, "status", _status_with_paths):
            v = self.viewer.get("/api/overview").get_data(as_text=True)
        self.assertNotIn("/opt/alm", v)

    def test_redact_obj_knows_cfg_error(self):
        out = webapp._redact_obj({"engine": {"cfg_error": "x " + SECRET_PATH}})
        self.assertNotIn("/opt/alm", str(out))


class DbreadFixes(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="alm-dbr-")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.d, ignore_errors=True))
        self.path = os.path.join(self.d, "t.sqlite")
        c = sqlite3.connect(self.path)
        c.execute("create table t(a text)")
        c.executemany("insert into t values(?)", [("x" * 1000,)] * 50)
        c.commit()
        c.close()

    def test_pragma_functions_forbidden(self):
        for sql in ("select * from pragma_database_list", "select file from pragma_database_list()", "select * from pragma_table_info('t')"):
            with self.assertRaises(dbread.DbReadError) as cm:
                dbread.select(self.path, sql)
            self.assertEqual(cm.exception.code, "forbidden", sql)

    def test_authorizer_denies_pragma_function_and_table(self):
        D = sqlite3.SQLITE_DENY
        self.assertEqual(dbread._authorizer(sqlite3.SQLITE_FUNCTION, None, "pragma_database_list", None, None), D)
        self.assertEqual(dbread._authorizer(sqlite3.SQLITE_READ, "pragma_database_list", "file", "main", None), D)
        self.assertEqual(dbread._authorizer(sqlite3.SQLITE_FUNCTION, None, "abs", None, None), sqlite3.SQLITE_OK)

    def test_prohibited_message_maps_to_forbidden(self):
        class Boom(object):
            def execute(self, *a, **k):
                raise sqlite3.DatabaseError("access to main.t.a is prohibited")

            def close(self):
                pass
        with mock.patch.object(dbread, "_connect", lambda p: Boom()):
            with self.assertRaises(dbread.DbReadError) as cm:
                dbread.select(self.path, "select 1")
        self.assertEqual(cm.exception.code, "forbidden")

    def test_total_bytes_cap(self):
        with mock.patch.object(dbread, "MAX_TOTAL", 10000):
            r = dbread.select(self.path, "select a from t", limit=2000)
        self.assertTrue(r["truncated"])
        self.assertLess(len(r["rows"]), 50)
        r = dbread.select(self.path, "select a from t", limit=2000)
        self.assertFalse(r["truncated"])


class SessionAndViewers(Base):
    def test_absolute_session_lifetime(self):
        self.assertEqual(self.admin.get("/api/me").status_code, 200)
        with self.admin.c.session_transaction() as s:
            self.assertIn("iat", s)
            s["iat"] = time.time() - webapp.SESSION_MAX_SECONDS - 60          # long ago, but the session is still active (`last` is fresh)
        r = self.admin.get("/api/me")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.admin.get("/api/me").status_code, 401)

    def test_session_without_iat_is_refused(self):
        with self.admin.c.session_transaction() as s:
            s.pop("iat", None)
        self.assertEqual(self.admin.get("/api/me").status_code, 401)

    def test_users_list_is_admin_only_viewer_sees_self(self):
        names = [u["name"] for u in self.admin.get("/api/users").get_json()]
        self.assertGreaterEqual(len(names), 2)
        self.assertEqual([u["name"] for u in self.viewer.get("/api/users").get_json()], ["viewer"])


class ExtGuard(Base):
    def test_unknown_project_does_not_reread_projects_or_spam_log(self):
        calls = []
        real = service.projects

        def counting(ctx, *a, **k):
            calls.append(1)
            return real(ctx, *a, **k)
        c = self.app.test_client()
        h = {"Authorization": "Bearer almq_nope"}
        with mock.patch.object(service, "projects", counting):
            with self.assertLogs("alm.web", level="WARNING") as lg:
                for _ in range(10):
                    self.assertEqual(c.get("/api/ext/groups?project=ghost", headers=h).status_code, 401)
        self.assertLessEqual(len(calls), 1)
        self.assertLessEqual(len(lg.records), 1)

    def test_bad_token_is_rate_limited_per_ip(self):
        c = self.app.test_client()
        h = {"Authorization": "Bearer almq_nope"}
        codes = [c.get("/api/ext/groups", headers=h).status_code for _ in range(webapp.EXT_BAD_PER_MIN + 5)]
        self.assertEqual(codes[0], 401)
        self.assertEqual(codes[-1], 429)
        # another address is not affected
        r = c.get("/api/ext/groups", headers=h, environ_base={"REMOTE_ADDR": "9.9.9.9"})
        self.assertEqual(r.status_code, 401)

    def test_debug_output_has_no_install_paths(self):
        self.assertEqual(self.admin.put("/api/settings", json={"patch": {"query_api": {"enable": True, "debug_enable": True}}}).status_code, 200)
        tok = self.admin.post("/api/query-tokens", json={"name": "dbg", "hours": 1, "scope": "debug"}).get_json()["token"]
        real_path = os.path.join(self.env.base, "config", "p", "main.yml")      # debug masks the KNOWN install paths only (round 2)
        with mock.patch.object(service, "status", lambda *a, **k: {"engine": {"cfg_error": "bad yaml in %s" % real_path}}):
            r = self.app.test_client().get("/api/ext/debug/status", headers={"Authorization": "Bearer " + tok})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(self.env.base, r.get_data(as_text=True))
        r = self.app.test_client().get("/api/ext/debug/db", headers={"Authorization": "Bearer " + tok})
        self.assertNotIn('"path"', r.get_data(as_text=True))


class LoginLog(Base):
    def test_failed_login_warns_about_shared_proxy_ip(self):
        c = self.app.test_client()
        with self.assertLogs("alm.web", level="WARNING") as lg:
            c.post("/api/login", json={"username": "admin", "password": "bad"},
                   headers={"Origin": "http://localhost", "X-Forwarded-For": "1.2.3.4"})
        text = "\n".join(r.getMessage() for r in lg.records)
        self.assertIn("login failed", text)
        self.assertIn("trust_proxy", text)


class HitsPruned(unittest.TestCase):
    def test_hits_of_expired_or_revoked_tokens_are_dropped(self):
        class FakeDb(object):
            def __init__(self):
                self.m = {}

            def get_meta(self, k):
                return self.m.get(k)

            def set_meta(self, k, v):
                self.m[k] = v
        queryapi._HITS.clear()
        db = FakeDb()
        now = 1000.0
        a = queryapi.token_create(db, "a", 1, now=now)
        b = queryapi.token_create(db, "b", 5, now=now)
        queryapi.token_check(db, a["token"], now=now + 1)
        queryapi.token_check(db, b["token"], now=now + 1)
        self.assertEqual(set(queryapi._HITS), {a["id"], b["id"]})
        queryapi.token_check(db, b["token"], now=now + 3601 + 10)           # a has expired by now
        self.assertEqual(set(queryapi._HITS), {b["id"]})
        queryapi.token_revoke(db, b["id"])
        self.assertNotIn(b["id"], queryapi._HITS)
        queryapi._HITS.clear()


class StaticJs(unittest.TestCase):
    def read(self, n):
        with open(os.path.join(ASSETS, n), encoding="utf-8") as f:
            return f.read()

    def test_fmt_functions_return_raw_text(self):
        s = self.read("app.js")
        self.assertNotIn("return esc(ts)", s)
        self.assertNotIn(": esc(v); };", s)

    def test_overview_leader_strips_scheme(self):
        s = self.read("p-overview.js")
        self.assertNotIn("lead.addr.split(':')[0]", s)
        self.assertIn("[A-Za-z][A-Za-z0-9+.-]*:", s)


class CliFixes(CliEnv):
    def test_project_delete_dry_run_validates(self):
        rc, out, err = self.run_cli("project", "delete", "ghost")
        self.assertEqual(rc, 2)
        self.assertNotIn("DRY RUN", out)
        rc, out, err = self.run_cli("project", "delete", "p")                 # enabled (and the only one)
        self.assertNotEqual(rc, 0)
        self.assertNotIn("DRY RUN", out)
        self.assertEqual(self.run_cli("project", "create", "q")[0], 0)
        rc, out, err = self.run_cli("project", "delete", "q")                 # disabled, not last: the dry run is fine
        self.assertEqual(rc, 0)
        self.assertIn("DRY RUN", out)
        self.assertEqual(self.run_cli("project", "disable", "p")[0], 0)
        self.assertEqual(self.run_cli("project", "delete", "q", "--yes")[0], 0)
        rc, out, err = self.run_cli("project", "delete", "p")                 # last project now
        self.assertNotEqual(rc, 0)
        self.assertNotIn("DRY RUN", out)

    def _sc(self, text):
        f = os.path.join(self.tmp, "sc.yml")
        with open(f, "w") as fh:
            fh.write(text)
        return f

    def test_sim_list_values_accept_down(self):
        f = self._sc("series:\n  - {rule: node-down, labels: {host: n1}, values: [1, DOWN, down, 0]}\n")
        rc, out, err = self.run_cli("sim", f)
        self.assertEqual(rc, 0, err)
        self.assertIn("ds down", out)

    def test_sim_override_must_be_mapping(self):
        f = self._sc("override: [1, 2]\nseries:\n  - {rule: node-down, labels: {host: n1}, values: '1x2'}\n")
        rc, out, err = self.run_cli("sim", f)
        self.assertEqual(rc, 3)
        self.assertIn("override", out + err)
        f = self._sc("override: {node-down: 5}\nseries:\n  - {rule: node-down, labels: {host: n1}, values: '1x2'}\n")
        self.assertEqual(self.run_cli("sim", f)[0], 3)

    def test_rule_export_atomic_and_refuses_symlink(self):
        target = os.path.join(self.tmp, "real.yml")
        with open(target, "w") as fh:
            fh.write("keep: me\n")
        link = os.path.join(self.tmp, "link.yml")
        os.symlink(target, link)
        rc, out, err = self.run_cli("rule", "export", "disk", "-o", link)
        self.assertEqual(rc, 3)
        with open(target) as fh:
            self.assertEqual(fh.read(), "keep: me\n")
        rc, out, err = self.run_cli("rule", "export", "disk", "-o", link, "--force")
        self.assertEqual(rc, 0, err)
        with open(target) as fh:
            self.assertEqual(fh.read(), "keep: me\n")                       # the link was replaced, the target never touched
        self.assertFalse(os.path.islink(link))
        self.assertEqual([n for n in os.listdir(self.tmp) if n.endswith(".tmp")], [])

    def test_rule_lint_accepts_single_bare_rule(self):
        f = self._sc("id: mem-used\ntitle: Memory used\nquery: mem_used_pct\nlevels: {80: warning, 95: critical}\nunit: '%'\nnotify: {default: team}\n")
        rc, out, err = self.run_cli("rule", "lint", f)
        self.assertIn("error(s)", out, err)
        self.assertNotIn("expected a `rules:` list", out + err)
        self.assertEqual(rc, 0, out + err)

    def test_endpoint_stats_hours(self):
        self.assertEqual(self.run_cli("endpoint", "stats", "--since", "48h")[0], 0)
        rc, out, err = self.run_cli("endpoint", "stats", "--since", "12h")
        self.assertEqual(rc, 3)
        self.assertIn("whole days", out + err)
        self.assertEqual(self.run_cli("endpoint", "stats", "--since", "36h")[0], 3)

    def test_no_dead_no_ctx(self):
        with open(os.path.join(ROOT, "alm", "cli.py"), encoding="utf-8") as f:
            self.assertNotIn("NO_CTX", f.read())


class DbreadOldPython(unittest.TestCase):
    """Python < 3.11 raises sqlite3.Warning for a second statement and old SQLite words a denied read 'authorization denied'."""

    class _Conn(object):
        def __init__(self, exc):
            self.exc = exc

        def execute(self, sql):
            raise self.exc

        def close(self):
            pass

    def _code(self, exc):
        from unittest import mock
        from alm import dbread
        with mock.patch.object(dbread, "_connect", return_value=self._Conn(exc)):
            with self.assertRaises(dbread.DbReadError) as cm:
                dbread.select("x.db", "select 1")
        return cm.exception.code

    def test_second_statement_warning_is_invalid_not_a_crash(self):
        self.assertEqual(self._code(sqlite3.Warning("You can only execute one statement at a time.")), "invalid")

    def test_old_sqlite_denial_wording_is_forbidden(self):
        self.assertEqual(self._code(sqlite3.DatabaseError("authorization denied")), "forbidden")


@unittest.skipUnless(os.path.exists(os.path.join(ROOT, "git.sh")), "git.sh is a git-ignored legacy file")
class GitShAndDeploy(unittest.TestCase):
    def test_git_sh_confirms_and_uses_lease(self):
        with open(os.path.join(ROOT, "git.sh"), encoding="utf-8") as f:
            s = f.read()
        self.assertNotIn("push --force --", s)
        self.assertIn("--force-with-lease", s)
        self.assertIn("grep -qx", s)
        self.assertGreaterEqual(s.count("Type 'yes'"), 2)

    def test_deploy_md_backup_lines(self):
        with open(os.path.join(ROOT, "DEPLOY.md"), encoding="utf-8") as f:
            s = f.read()
        self.assertNotIn("alm db backup --dest /root", s)
        self.assertNotIn("alm db backup >/dev/null 2>&1", s)
        self.assertIn("-mtime +14 -delete", s)


if __name__ == "__main__":
    unittest.main()
