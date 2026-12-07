"""Round-5 final fixes N1 .. N7."""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from alm import config as C, paths, projects, service  # noqa: E402
from tests.test_datasource import Base as DsBase  # noqa: E402
from tests.test_fixM2_config import Base, R, W, RULE  # noqa: E402


class N1DbOwnerFailOpen(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-n1-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.d = os.path.join(self.tmp, "x", "other", "prod")
        os.makedirs(self.d)
        self.dbp = os.path.join(self.tmp, "db", "prod.sqlite")
        os.makedirs(os.path.dirname(self.dbp))

    def _name(self):
        with mock.patch.object(paths, "db_path", lambda name, *a, **k: os.path.join(self.tmp, "db", "%s.sqlite" % name)), \
                mock.patch.object(paths, "config_dir", lambda *a, **k: os.path.join(self.tmp, "cfg")), \
                mock.patch.object(paths.time, "sleep", lambda s: None):
            return paths.project_name(self.d)

    def test_read_error_keeps_legacy(self):
        with open(self.dbp, "wb") as f:
            f.write(b"garbage" * 100)
        paths._WARNED.clear()
        self.assertEqual(self._name(), "prod")

    def test_successful_read_other_owner_is_hashed(self):
        c = sqlite3.connect(self.dbp)
        c.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
        c.execute("INSERT INTO meta VALUES('project_dir', '/elsewhere/prod')")
        c.commit()
        c.close()
        self.assertTrue(self._name().startswith("prod-"))

    def test_no_db_is_hashed(self):
        self.assertTrue(self._name().startswith("prod-"))


class N2BareListStable(Base):
    def test_two_writes_keep_untouched_rules_and_dash_column(self):
        text = ("# head\n- id: aa\n  query: up\n  labels:\n    a: b  # eol\n  levels:\n    1: warning\n"
                "- id: bb\n  query: up\n  levels: {1: warning}\n- id: cc\n  query: up\n  levels:\n    2: warning\n")
        W(self.d, "rules/r.yml", text)

        def rule(i):
            return {"id": i, "query": "up", "levels": {"3": "warning"}}
        C.write_rule(self.d, rule("bb"), file="rules/r.yml")
        t1 = R(self.d, "rules/r.yml")
        C.write_rule(self.d, rule("bb"), file="rules/r.yml")
        t2 = R(self.d, "rules/r.yml")
        self.assertEqual(t1, t2)
        self.assertTrue(t1.startswith("# head\n- id: aa\n  query: up\n  labels:\n    a: b  # eol\n"))
        self.assertIn("\n- id: cc\n  query: up\n  levels:\n    2: warning\n", t1)

    def test_sample_indent_bare_with_nested_map(self):
        self.assertEqual(C._sample_indent("- id: a\n  labels:\n    k: v\n")[2], 0)
        self.assertEqual(C._sample_indent("﻿- id: a\n  labels:\n    k: v\n")[2], 0)


class N3NotifyKey(unittest.TestCase):
    JS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "alm", "web", "static", "assets", "p-rules.js")

    def test_js_writes_to_source_key(self):
        s = open(self.JS, encoding="utf-8").read()
        self.assertIn("var nsrc = nm['default'] ? 'default' : (nm.warning ? 'warning' : 'default')", s)   # by truthiness, same as toModel
        self.assertIn("if (m.notify) nm[nsrc] = m.notify; else delete nm[nsrc];", s)
        self.assertIn("toLowerCase()", s)
        self.assertNotIn("http://", s)

    def test_server_round_trip_warning_key(self):
        r = C.Rule.from_dict({"id": "a", "query": "up", "levels": {"1": "warning"}, "notify": {"warning": "escalate", "critical": "team"}})
        # what the editor now sends after changing the select to `team`: the `warning` key itself is replaced
        r2 = C.Rule.from_dict(dict(r.to_dict(), notify={"warning": "team", "critical": "team"}))
        self.assertEqual(r2.route_name("warning"), "team")
        self.assertNotIn("default", r2.notify)


class N4DeleteLast(Base):
    def test_no_trailing_newline_block_scalar_kept(self):
        W(self.d, "rules/r.yml", "- id: aa\n  query: up\n  levels: {1: warning}\n  note: |\n    text\n- id: bb\n  query: up\n  levels: {1: warning}")
        C.delete_rule(self.d, "bb")
        t = R(self.d, "rules/r.yml")
        self.assertTrue(t.endswith("\n"))
        import yaml
        self.assertEqual(yaml.safe_load(t)[0]["note"], "text\n")

    def test_crlf_only_rule_no_trailing_eol(self):
        W(self.d, "rules/r.yml", "rules:\r\n  - id: aa\r\n    query: up\r\n    levels: {1: warning}")
        C.delete_rule(self.d, "aa")
        t = R(self.d, "rules/r.yml")
        self.assertTrue(t.endswith("\r\n"), repr(t))
        self.assertEqual(self.ids(), [])


class N5ProjectCreateNotes(unittest.TestCase):
    def test_notes_returned(self):
        ctx = mock.Mock(projects_file="x")
        def fake(*a):
            projects.create_notes.clear()
            projects.create_notes.extend(["note one"])
        with mock.patch.object(service.projmod, "create", fake):
            res = service.project_create(ctx, "n", "src")
        self.assertEqual(res["notes"], ["note one"])


class N6CreateMkdir(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-n6-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.reg = os.path.join(self.tmp, "projects.yml")
        with open(self.reg, "w") as f:
            f.write("default: a\nprojects:\n  a: {enabled: false}\n")
        os.makedirs(os.path.join(self.tmp, "a"))
        with open(os.path.join(self.tmp, "a", "main.yml"), "w") as f:
            f.write("default: {}\n")

    def test_preexisting_dir_never_removed(self):
        keep = os.path.join(self.tmp, "b")
        os.makedirs(keep)
        with open(os.path.join(keep, "mine.txt"), "w") as f:
            f.write("x")
        for src in (None, "a"):
            with self.assertRaises(Exception):
                projects.create("b", copy_from=src, path=self.reg)
            self.assertTrue(os.path.exists(os.path.join(keep, "mine.txt")))

    def test_race_mkdir_loses_cleanly(self):
        real = os.path.exists
        keep = os.path.join(self.tmp, "c")

        def fake_exists(p):
            if p == keep:
                os.makedirs(keep, exist_ok=True)
                with open(os.path.join(keep, "mine.txt"), "w") as f:
                    f.write("x")
                return False                       # the check "passed", then someone created it
            return real(p)
        with mock.patch.object(projects.os.path, "exists", fake_exists):
            with self.assertRaises(FileExistsError):
                projects.create("c", copy_from="a", path=self.reg)
        self.assertTrue(real(os.path.join(keep, "mine.txt")))


class N7SnapshotCoversForget(DsBase):
    def test_failed_reload_keeps_grace_and_targets(self):
        m = self.make(2)
        m._grace["G"] = 123.0
        m._targets["G"] = (1.0, "l", ["a"])
        m._grace_used["G"] = True
        m._nodata_flag.add("G")
        m._standby_down_at[("G", "e")] = 5.0
        with self.assertRaises(Exception):
            m.update_groups({"NEW": [None]}, {}, settings=None)      # forgets G, then fails building NEW
        self.assertEqual(m._grace.get("G"), 123.0)
        self.assertEqual(m._targets.get("G"), (1.0, "l", ["a"]))
        self.assertTrue(m._grace_used.get("G"))
        self.assertIn("G", m._nodata_flag)
        self.assertEqual(m._standby_down_at.get(("G", "e")), 5.0)


if __name__ == "__main__":
    unittest.main()
