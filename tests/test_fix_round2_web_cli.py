"""Round 2 review fixes: ext guard ordering, known-path redaction, dbread functions, rule export tmp, project delete --json."""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from alm import dbread, service  # noqa: E402
from alm.web import app as webapp  # noqa: E402
from test_cli import CliEnv  # noqa: E402
from test_fixH6_web import Base  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ExtGuardOrder(Base):
    def _token(self):
        self.assertEqual(self.admin.put("/api/settings", json={"patch": {"query_api": {"enable": True}}}).status_code, 200)
        return self.admin.post("/api/query-tokens", json={"name": "t", "hours": 1}).get_json()["token"]

    def test_valid_token_works_after_many_bad_attempts_from_same_ip(self):
        tok = self._token()
        c = self.app.test_client()
        bad = {"Authorization": "Bearer almq_nope"}
        codes = [c.get("/api/ext/groups", headers=bad).status_code for _ in range(webapp.EXT_BAD_PER_MIN + 5)]
        self.assertEqual(codes[-1], 429)
        self.assertEqual(c.get("/api/ext/groups", headers={"Authorization": "Bearer " + tok}).status_code, 200)
        self.assertEqual(c.get("/api/ext/groups", headers=bad).status_code, 429)

    def test_typo_project_with_valid_token_adds_no_bad_hit(self):
        tok = self._token()
        c = self.app.test_client()
        h = {"Authorization": "Bearer " + tok}
        for _ in range(webapp.EXT_BAD_PER_MIN + 5):
            self.assertEqual(c.get("/api/ext/groups?project=ghost", headers=h).status_code, 401)
        self.assertEqual(c.get("/api/ext/groups", headers=h).status_code, 200)


class KnownPathRedaction(Base):
    def test_known_paths_masked_mount_points_kept(self):
        known = ["/opt/alm/config"]
        out = webapp._redact_obj({"rows": ["mountpoint=\"/var/lib/ceph\"", "/dev/sda1 full", "open /opt/alm/config/p/main.yml"]}, known=known)
        self.assertEqual(out["rows"][0], 'mountpoint="/var/lib/ceph"')
        self.assertEqual(out["rows"][1], "/dev/sda1 full")
        self.assertNotIn("/opt/alm", out["rows"][2])
        self.assertIn("config/p/main.yml", out["rows"][2])

    def test_rows_key_is_redacted_in_generic_mode(self):
        self.assertIn("rows", webapp._REDACT_KEYS)
        self.assertEqual(webapp._redact_obj({"rows": ["/opt/x/y.db"]}), {"rows": ["y.db"]})

    def test_viewer_events_keep_mount_points_mask_install(self):
        ctx = mock.Mock(base=self.env.base)
        known = webapp._known_paths(ctx)
        self.assertIn(self.env.base.rstrip("/"), known)
        text = "disk /var/lib/ceph full under %s/db/p.sqlite" % self.env.base
        out = webapp._mask_known(text, known)
        self.assertIn("/var/lib/ceph", out)
        self.assertNotIn(self.env.base + "/", out)


class KnownPathRound3(Base):
    def test_left_and_right_boundary(self):
        known = ["/opt/alm"]
        self.assertEqual(webapp._mask_known("/mnt/opt/alm/data", known), "/mnt/opt/alm/data")
        self.assertEqual(webapp._mask_known("/opt/almost/x", known), "/opt/almost/x")
        self.assertEqual(webapp._mask_known("open /opt/alm/data", known), "open alm/data")
        self.assertEqual(webapp._mask_known("at '/opt/alm'", known), "at 'alm'")

    def test_variants_realpath_abspath_and_short_paths(self):
        real = os.path.join(os.path.realpath(tempfile.mkdtemp()), "alm")
        self.addCleanup(__import__("shutil").rmtree, os.path.dirname(real), True)
        os.makedirs(real)
        link = os.path.join(os.path.dirname(real), "lnk")
        os.symlink(os.path.dirname(real), link)
        ctx = mock.Mock(base=os.path.join(link, "alm"), config_dir="/", db_file="/a")
        known = webapp._known_paths(ctx)
        self.assertNotIn("/", known)
        self.assertNotIn("/a", known)
        self.assertEqual(known, sorted(known, key=len, reverse=True))
        out = webapp._mask_known("err %s/db and /dev/sda1 full, /var/lib/ceph" % real, known)
        self.assertNotIn(real, out)
        self.assertIn("alm/db", out)
        self.assertIn("/dev/sda1 full", out)
        self.assertIn("/var/lib/ceph", out)

    def test_relative_base_is_made_absolute(self):
        ctx = mock.Mock(base="rel/alm", config_dir="", db_file="")
        self.assertIn(os.path.abspath("rel/alm"), webapp._known_paths(ctx))

    def test_viewer_route_masks_install_path_admin_does_not(self):
        msg = "boom at %s/db/p.sqlite" % self.env.base.rstrip("/")
        with mock.patch.object(service, "events", return_value=[{"id": 1, "msg": msg}]):
            v = self.viewer.get("/api/events").get_json()[0]["msg"]
            a = self.admin.get("/api/events").get_json()[0]["msg"]
        self.assertNotIn(self.env.base.rstrip("/") + "/", v)
        self.assertIn("p.sqlite", v)
        self.assertEqual(a, msg)


class DbreadBlobFunctions(unittest.TestCase):
    def test_zeroblob_randomblob_denied(self):
        for f in ("zeroblob", "randomblob", "ZEROBLOB"):
            self.assertEqual(dbread._authorizer(sqlite3.SQLITE_FUNCTION, None, f, None, None), sqlite3.SQLITE_DENY)
        self.assertEqual(dbread._authorizer(sqlite3.SQLITE_FUNCTION, None, "abs", None, None), sqlite3.SQLITE_OK)


class ExportOutput(CliEnv):
    def test_dangling_symlink_refused(self):
        link = os.path.join(self.tmp, "dangling.yml")
        os.symlink(os.path.join(self.tmp, "nowhere.yml"), link)
        rc, out, err = self.run_cli("rule", "export", "-o", link)
        self.assertNotEqual(rc, 0)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "nowhere.yml")))
        self.assertTrue(os.path.islink(link))

    def test_force_keeps_mode_and_leaves_no_tmp(self):
        f = os.path.join(self.tmp, "out.yml")
        with open(f, "w") as fh:
            fh.write("old")
        os.chmod(f, 0o644)                                       # not 0600 = the mkstemp default, so a missing chmod shows
        self.assertEqual(self.run_cli("rule", "export", "-o", f, "--force")[0], 0)
        self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o644)
        self.assertIn("rules", open(f).read())
        self.assertEqual([x for x in os.listdir(self.tmp) if x.endswith(".tmp")], [])


class ProjectDeleteDry(CliEnv):
    def test_enabled_not_last_says_disable_first(self):
        self.assertEqual(self.run_cli("project", "create", "q")[0], 0)
        self.assertEqual(self.run_cli("project", "enable", "q")[0], 0)
        rc, out, err = self.run_cli("project", "delete", "q")
        self.assertNotEqual(rc, 0)
        self.assertNotIn("DRY RUN", out)
        self.assertIn("disable the project first", out + err)

    def test_dry_run_json(self):
        self.assertEqual(self.run_cli("project", "create", "q")[0], 0)
        rc, out, err = self.run_cli("--json", "project", "delete", "q")
        self.assertEqual(rc, 0)
        d = json.loads(out)
        self.assertTrue(d["dry"])
        self.assertEqual(d["project"], "q")


class GitShMenu(unittest.TestCase):
    @unittest.skipUnless(os.path.exists(os.path.join(ROOT, "git.sh")), "git.sh is a git-ignored legacy file")
    def test_menu_goes_to_stderr(self):
        s = open(os.path.join(ROOT, "git.sh"), encoding="utf-8").read()
        self.assertIn('Available Git remotes:" >&2', s)
        self.assertIn('${remotes[$i]}" >&2', s)


if __name__ == "__main__":
    unittest.main()
