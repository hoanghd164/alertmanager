"""Review round 4 fixes M1-M7."""
from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import tempfile
import threading
import unittest
from unittest import mock

from alm import paths, projects, supervisor as sv, util
from tests.test_datasource import Base as DsBase
from tests.test_engine import Base as EngBase, disk
from tests.test_supervisor import FakeProc

MAIN_REAL = ("# keep me\r\ndefault:\r\n  interval: 30\r\n  database:\r\n    path: /var/x.sqlite\r\n  logging:\r\n"
             "    dir: /var/log/x\r\n    level: info\r\n")


def _registry(tmp, main_text):
    reg = os.path.join(tmp, "projects.yml")
    os.makedirs(os.path.join(tmp, "src"))
    with open(os.path.join(tmp, "src", "main.yml"), "w", newline="") as f:
        f.write(main_text)
    with open(reg, "w") as f:
        f.write("default: src\nprojects:\n  src: {enabled: false}\n")
    return reg


class M1M2Create(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-m1-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_real_layout_neutralised_and_crlf_kept(self):
        reg = _registry(self.tmp, MAIN_REAL)
        projects.create("cp", copy_from="src", path=reg)
        raw = open(os.path.join(self.tmp, "cp", "main.yml"), newline="").read()
        self.assertNotIn("x.sqlite", raw)
        self.assertNotIn("/var/log/x", raw)
        self.assertIn("level: info", raw)
        self.assertIn("keep me", raw)
        self.assertIn("\r\n", raw)
        self.assertNotIn("\n", raw.replace("\r\n", ""))
        self.assertEqual(len(projects.create_notes), 2)

    def test_per_project_value_kept(self):
        reg = _registry(self.tmp, "default:\n  database:\n    path: db/<project>.sqlite\n")
        projects.create("cp", copy_from="src", path=reg)
        self.assertIn("<project>", open(os.path.join(self.tmp, "cp", "main.yml")).read())
        self.assertEqual(len(projects.create_notes), 0)

    def test_notes_cleared_by_next_create_and_thread_local(self):
        reg = _registry(self.tmp, MAIN_REAL)
        projects.create("cp", copy_from="src", path=reg)
        self.assertEqual(len(projects.create_notes), 2)
        seen = []
        t = threading.Thread(target=lambda: seen.append(len(projects.create_notes)))
        t.start()
        t.join()
        self.assertEqual(seen, [0])                    # another thread does not see them
        projects.create("plain", path=reg)
        self.assertEqual(len(projects.create_notes), 0)

    def test_failure_after_copy_removes_destination(self):
        reg = _registry(self.tmp, MAIN_REAL)
        with mock.patch.object(projects, "_save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                projects.create("cp", copy_from="src", path=reg)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "cp")))
        projects.create("cp", copy_from="src", path=reg)          # a retry works
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, "cp")))

    def test_existing_dir_is_never_removed(self):
        reg = _registry(self.tmp, MAIN_REAL)
        os.makedirs(os.path.join(self.tmp, "cp"))
        with self.assertRaises(FileExistsError):
            projects.create("cp", copy_from="src", path=reg)
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, "cp")))


class M3RuleErrorsPerGroup(EngBase):
    def test_failing_group_keeps_counter_while_other_group_ok(self):
        self.set("G1", "disk_used", "down")
        self.set("G2", "disk_used", [disk("a", 10)])
        self.tick(4)
        self.assertGreaterEqual(self.eng.rule_errors.get("disk", 0), 3)       # RULE_FAIL_LOOPS
        self.assertEqual(self.eng.rule_fail_n.get(("disk", "G1")), self.eng.rule_errors["disk"])
        self.assertNotIn(("disk", "G2"), self.eng.rule_fail_n)
        self.set("G1", "disk_used", [disk("a", 10)])
        self.tick(1)
        self.assertNotIn("disk", self.eng.rule_errors)

    def test_rejected_query_event_is_throttled(self):
        self.set("G1", "disk_used", "reject")
        self.tick(14)
        n = len(self.db.recent_events(kind="rule_error"))
        self.assertGreaterEqual(n, 1)
        self.assertLessEqual(n, 2)

    def test_counters_of_vanished_groups_pruned(self):
        self.eng.rule_fail_n[("disk", "GONE")] = 5
        self.eng.rule_fail_n[("gone-rule", "G1")] = 5
        self.tick(1)
        self.assertNotIn(("disk", "GONE"), self.eng.rule_fail_n)
        self.assertNotIn(("gone-rule", "G1"), self.eng.rule_fail_n)


class M4UnknownNeverKills(unittest.TestCase):
    def _sup(self, reader):
        tmp = tempfile.mkdtemp(prefix="alm-m4-")
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg = os.path.join(tmp, "config")
        os.makedirs(os.path.join(cfg, "a"))
        with open(os.path.join(cfg, "a", "main.yml"), "w") as f:
            f.write("default: {}\n")
        with open(os.path.join(cfg, "projects.yml"), "w") as f:
            f.write("default: a\nprojects:\n  a: {enabled: true}\n")
        self.t = [1000.0]
        self.procs = []

        def spawn(name):
            p = FakeProc()
            self.procs.append(p)
            return p
        sup = sv.Supervisor(base=tmp, spawn=spawn, clock=lambda: self.t[0], sleep=lambda s: None)
        sup.hb_reader = reader
        return sup

    def test_unknown_logged_once_and_exposed(self):
        sup = self._sup(lambda n: sv.UNKNOWN)
        sup.hb_errors["a"] = "OperationalError: unable to open database file"
        sup.step()
        with self.assertLogs("alm.supervisor", level="ERROR") as cm:
            for _ in range(5):
                self.t[0] += sv.START_GRACE + 1
                sup.step()
        self.assertEqual(len([m for m in cm.output if "cannot be read" in m]), 1)
        self.assertFalse(self.procs[0].terminated)
        self.assertIn("unable to open", sup.children["a"].hb_unknown)

    def test_positive_no_row_still_kills(self):
        sup = self._sup(lambda n: None)
        sup.step()
        self.t[0] += sv.START_DEADLINE + sv.START_GRACE + 1
        sup.step()
        self.assertTrue(self.procs[0].terminated)


class M5DbOwnerFailClosed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-m5-")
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

    def test_corrupt_db_keeps_legacy_name_and_warns_once(self):
        with open(self.dbp, "wb") as f:
            f.write(b"this is not a sqlite database" * 50)
        paths._WARNED.clear()
        with self.assertLogs("alm.paths", level="WARNING") as cm:
            n1 = self._name()
            n2 = self._name()
        self.assertEqual(n1, "prod")
        self.assertEqual(n1, n2)
        self.assertEqual(len(cm.output), 1)

    def test_no_meta_table_is_legacy(self):
        c = sqlite3.connect(self.dbp)
        c.execute("CREATE TABLE other(a)")
        c.commit()
        c.close()
        self.assertEqual(self._name(), "prod")

    def test_owner_row_of_someone_else_is_hashed(self):
        c = sqlite3.connect(self.dbp)
        c.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
        c.execute("INSERT INTO meta VALUES('project_dir', '/elsewhere/prod')")
        c.commit()
        c.close()
        self.assertTrue(self._name().startswith("prod-"))


class M6UpdateGroupsRollback(DsBase):
    def _state(self, m):
        return {n: dict(getattr(m, n)) for n in ("_canary", "_pol", "_gs", "_spec", "_maint", "_cfg_maint", "_last_probe", "_sess")}

    def test_sf_failure_restores_everything(self):
        m = self.make(2)
        m._custom_sf = True
        before = self._state(m)
        eps = {g: dict(gs.eps) for g, gs in m._gs.items()}
        leader = {g: gs.leader for g, gs in m._gs.items()}
        calls = []

        def boom(ep):
            calls.append(ep)
            raise RuntimeError("session factory failed")
        m._sf = boom
        newgrp = {"G": [s.addr for s in self.servers], "NEW": ["10.9.9.9:1"]}
        with self.assertRaises(RuntimeError):
            m.update_groups(newgrp, {"G": ["other"], "NEW": ["q"]}, settings=None)
        self.assertTrue(calls)
        self.assertEqual(self._state(m), before)
        self.assertNotIn("NEW", m._gs)
        self.assertEqual({g: dict(gs.eps) for g, gs in m._gs.items()}, eps)
        self.assertEqual({g: gs.leader for g, gs in m._gs.items()}, leader)


class M7BackupDirMode(unittest.TestCase):
    def test_existing_backup_dir_forced_to_0700(self):
        tmp = tempfile.mkdtemp(prefix="alm-m7-")
        self.addCleanup(shutil.rmtree, tmp, True)
        bd = os.path.join(tmp, ".backup")
        os.makedirs(bd)
        os.chmod(bd, 0o755)
        p = os.path.join(tmp, "notify.yml")
        with open(p, "w") as f:
            f.write("a: 1\n")
        util.atomic_write(p, "a: 2\n", backup_dir=bd)
        self.assertEqual(stat.S_IMODE(os.stat(bd).st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()
