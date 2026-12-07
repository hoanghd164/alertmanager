"""Review round 3 fixes K1-K10."""
from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
import unittest
from unittest import mock

from alm import notify as notifymod, paths, projects, supervisor as sv, util
from tests.test_datasource import Base as DsBase
from tests.test_engine import Base as EngBase, disk
from tests.test_supervisor import FakeProc


class K1UpdateGroupsAtomic(DsBase):
    def test_bad_group_value_keeps_old_config_working(self):
        m = self.make(2)
        grp = {"G": [s.addr for s in self.servers]}
        sess = dict(m._sess)
        old_pol = m._pol["G"]
        with self.assertRaises(Exception):
            m.update_groups(grp, {"G": ["cq"]}, settings={"datasource_policy": {"groups": {"G": {"promote_after": "x"}}}})
        self.assertEqual(m._sess, sess)
        self.assertIs(m._pol["G"], old_pol)
        self.round(3)                                   # probe_all still works, group still has a leader
        self.assertIsNotNone(m.leader("G"))


class K2FailedQueryReported(EngBase):
    def test_persistent_failure_is_recorded_and_throttled(self):
        self.set("G1", "disk_used", "down")
        self.tick(14)
        n = len(self.db.recent_events(kind="rule_error"))
        self.assertGreaterEqual(n, 1)
        self.assertLessEqual(n, 2)                      # occurrences 1 and 10
        ev = self.db.recent_events(kind="rule_error")
        self.assertTrue(any("query failed" in str(e) for e in ev))
        self.assertTrue(self.eng.rule_fail_n)
        self.set("G1", "disk_used", [disk("a", 10)])
        self.tick(1)
        self.assertFalse(self.eng.rule_fail_n)          # cleared by a successful evaluation


class K3ProjectName(unittest.TestCase):
    def test_legacy_name_only_for_unowned_or_own_db(self):
        tmp = tempfile.mkdtemp(prefix="alm-k3-")
        self.addCleanup(shutil.rmtree, tmp, True)
        d1 = os.path.join(tmp, "x", "other", "prod")
        d2 = os.path.join(tmp, "y", "other", "prod")
        os.makedirs(d1)
        os.makedirs(d2)
        dbp = os.path.join(tmp, "db", "prod.sqlite")
        os.makedirs(os.path.dirname(dbp))
        with mock.patch.object(paths, "db_path", lambda name, *a, **k: os.path.join(tmp, "db", "%s.sqlite" % name)), \
                mock.patch.object(paths, "config_dir", lambda *a, **k: os.path.join(tmp, "cfg")):
            self.assertTrue(paths.project_name(d1).startswith("prod-"))      # no db yet
            c = sqlite3.connect(dbp)
            c.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
            c.commit()
            self.assertEqual(paths.project_name(d1), "prod")                 # no owner meta: legacy
            c.execute("INSERT INTO meta VALUES('project_dir', ?)", (os.path.realpath(d1),))
            c.commit()
            c.close()
            self.assertEqual(paths.project_name(d1), "prod")                 # owner
            self.assertTrue(paths.project_name(d2).startswith("prod-"))      # other directory


class K4BackupModes(unittest.TestCase):
    def test_backup_of_secret_file_is_0600_and_dir_0700(self):
        tmp = tempfile.mkdtemp(prefix="alm-k4-")
        self.addCleanup(shutil.rmtree, tmp, True)
        p = os.path.join(tmp, "notify.yml")
        with open(p, "w") as f:
            f.write("tok: x\n")
        os.chmod(p, 0o644)
        old = os.umask(0o022)
        try:
            util.atomic_write(p, "tok: y\n", backup_dir=os.path.join(tmp, ".backup"))
        finally:
            os.umask(old)
        bd = os.path.join(tmp, ".backup")
        self.assertEqual(stat.S_IMODE(os.stat(bd).st_mode), 0o700)
        b = os.path.join(bd, os.listdir(bd)[0])
        self.assertEqual(stat.S_IMODE(os.stat(b).st_mode), 0o600)

    def test_backup_copies_source_mode_for_ordinary_file(self):
        tmp = tempfile.mkdtemp(prefix="alm-k4-")
        self.addCleanup(shutil.rmtree, tmp, True)
        p = os.path.join(tmp, "main.yml")
        with open(p, "w") as f:
            f.write("a: 1\n")
        os.chmod(p, 0o644)
        util.atomic_write(p, "a: 2\n", backup_dir=os.path.join(tmp, ".backup"))
        b = os.path.join(tmp, ".backup", os.listdir(os.path.join(tmp, ".backup"))[0])
        self.assertEqual(stat.S_IMODE(os.stat(b).st_mode), 0o644)


class K5UnknownNeverKills(unittest.TestCase):
    def test_unknown_forever_never_kills(self):
        tmp = tempfile.mkdtemp(prefix="alm-k5-")
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg = os.path.join(tmp, "config")
        os.makedirs(os.path.join(cfg, "a"))
        with open(os.path.join(cfg, "a", "main.yml"), "w") as f:
            f.write("default: {}\n")
        with open(os.path.join(cfg, "projects.yml"), "w") as f:
            f.write("default: a\nprojects:\n  a: {enabled: true}\n")
        t = [1000.0]
        procs = []

        def spawn(name):
            p = FakeProc()
            procs.append(p)
            return p
        sup = sv.Supervisor(base=tmp, spawn=spawn, clock=lambda: t[0], sleep=lambda s: None)
        sup.hb_reader = lambda n: sv.UNKNOWN
        sup.step()
        t[0] += sv.START_DEADLINE - 10
        sup.step()
        self.assertFalse(procs[0].terminated)
        t[0] += sv.START_DEADLINE + sv.START_GRACE + 10
        sup.step()
        self.assertFalse(procs[0].terminated)      # M4: an unreadable heartbeat is never a kill reason, however long
        self.assertTrue(sup.children["a"].hb_unknown is not None)


class K6K8Pools(DsBase):
    def test_probe_pool_is_separate_and_rebuilt(self):
        m = self.make(2)
        m.probe_all(self.clock.now(), force=True)
        self.assertIsNotNone(m._probe_pool_obj)
        self.assertIsNot(m._probe_pool_obj, m._pool_obj)
        pp = m._probe_pool_obj
        m.update_groups({"G": [s.addr for s in self.servers]}, {"G": ["cq"]}, settings={"datasource_policy": {}})
        self.assertIsNone(m._probe_pool_obj)
        m.probe_all(self.clock.now() + 100, force=True)
        self.assertIsNot(m._probe_pool_obj, pp)

    def test_submit_many_resubmits_only_unsubmitted(self):
        m = self.make(1)
        done = []

        class P1(object):
            def __init__(s, fail_at):
                s.n = 0
                s.fail_at = fail_at

            def submit(s, fn, *a):
                if s.n == s.fail_at:
                    raise RuntimeError("cannot schedule new futures after shutdown")
                s.n += 1
                from concurrent.futures import Future
                f = Future()
                f.set_result(fn(*a))
                return f
        pools = [P1(2), P1(99)]
        m._pool = lambda workers=None, probe=False: (pools.pop(0), True) if pools else (P1(99), True)
        P1.shutdown = lambda s, wait=False: None
        calls = [(lambda i: done.append(i) or i, (i,)) for i in range(4)]
        self.assertEqual(m._submit_many(calls), [0, 1, 2, 3])
        self.assertEqual(done, [0, 1, 2, 3])            # no call ran twice


class K7NotifyStartStop(unittest.TestCase):
    def test_stop_is_bounded_and_start_waits_for_stuck_worker(self):
        n = notifymod.Notifier(None, {})
        release = threading.Event()

        def stuck():
            release.wait(30)
        t = threading.Thread(target=stuck, daemon=True)
        t.start()
        n._threads = [t]
        n._stop.set()
        t0 = time.monotonic()
        n.stop(wait=True, timeout=10.0)
        self.assertLess(time.monotonic() - t0, 12.5)
        self.assertEqual(n._threads, [t])
        n.start(workers=1, wait=0.2)                    # worker still stuck: retry in background, no duplicate set
        self.assertEqual(n._threads, [t])
        release.set()
        for _ in range(60):
            if len(n._threads) == 1 and n._threads[0] is not t:
                break
            time.sleep(0.1)
        self.assertIsNot(n._threads[0], t)
        n.stop(wait=False)

    def test_concurrent_start_spawns_one_set(self):
        n = notifymod.Notifier(None, {})
        ts = [threading.Thread(target=n.start, kwargs={"workers": 2}) for _ in range(4)]
        for x in ts:
            x.start()
        for x in ts:
            x.join()
        self.assertEqual(len(n._threads), 2)
        n.stop(wait=False)


class K9StopConfirm(unittest.TestCase):
    def test_constant(self):
        self.assertGreaterEqual(sv.STOP_CONFIRM_SECONDS, 10.0)


class K10CopyFrom(unittest.TestCase):
    def test_copy_drops_explicit_db_and_log_paths(self):
        tmp = tempfile.mkdtemp(prefix="alm-k10-")
        self.addCleanup(shutil.rmtree, tmp, True)
        reg = os.path.join(tmp, "projects.yml")
        os.makedirs(os.path.join(tmp, "src"))
        with open(os.path.join(tmp, "src", "main.yml"), "w") as f:
            f.write("# keep me\ndefault:\n  database:\n    path: /var/x.sqlite\n  logging:\n    dir: /var/log/x\n    level: info\n")
        with open(reg, "w") as f:
            f.write("default: src\nprojects:\n  src: {enabled: false}\n")
        projects.create("cp", copy_from="src", path=reg)
        txt = open(os.path.join(tmp, "cp", "main.yml")).read()
        self.assertNotIn("x.sqlite", txt)
        self.assertNotIn("/var/log/x", txt)
        self.assertIn("level: info", txt)
        self.assertIn("keep me", txt)
        self.assertEqual(len(projects.create_notes), 2)
        self.assertIn("x.sqlite", open(os.path.join(tmp, "src", "main.yml")).read())


if __name__ == "__main__":
    unittest.main()
