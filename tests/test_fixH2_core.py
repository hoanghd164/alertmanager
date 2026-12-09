"""Second review 2026-12-07 (H2-1..H2-9): supervisor config errors, fetch-failure flapping, project names, projects.yml,
migration races, lock errors, pool races, endpoint_events retention, outbox sent_sig."""
from __future__ import annotations

import errno
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from alm import db as dbmod, paths, runtime, supervisor as sv  # noqa: E402
from alm.datasource import EpObs, GroupState, Policy, elect  # noqa: E402
from fake_prometheus import vec  # noqa: E402
from test_datasource import Base, E, G, NOW, OLD  # noqa: E402
from test_supervisor import FakeProc  # noqa: E402


# ------------------------------------------------------------------ H2-1 / H2-4 / H2-6 supervisor
class SupH2(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-h2sup-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = os.path.join(self.tmp, "config")
        os.makedirs(os.path.join(self.cfg, "a"))
        self.main = os.path.join(self.cfg, "a", "main.yml")
        with open(self.main, "w") as f:
            f.write("default: {}\n")
        self.reg("a: {enabled: true}")
        self.t = [1000.0]
        self.procs = []
        self.sup = sv.Supervisor(base=self.tmp, spawn=self.spawn, clock=lambda: self.t[0], sleep=lambda s: None)

    def reg(self, body):
        with open(os.path.join(self.cfg, "projects.yml"), "w") as f:
            f.write("default: a\nprojects:\n  %s\n" % body)

    def spawn(self, name):
        p = FakeProc()
        p.name = name
        self.procs.append(p)
        return p

    def test_broken_main_yml_does_not_kill_a_healthy_engine(self):
        # a fresh heartbeat in the DB (path derived from the default name because the config cannot be loaded)
        db = dbmod.Db(paths.db_path("a", None, self.tmp))
        self.sup.step()
        p = self.procs[0]
        self.t[0] += sv.START_GRACE + 1
        db.set_meta("heartbeat", self.t[0] - 5)
        with open(self.main, "w") as f:
            f.write("default: {\n  bogus: [\n")                       # typo: unparsable
        with self.assertLogs("alm.supervisor", level="ERROR") as cm:
            for _ in range(3):
                self.sup.step()
                self.t[0] += sv.HB_CHECK_EVERY + 1
                db.set_meta("heartbeat", self.t[0] - 5)
        self.assertEqual(len([m for m in cm.output if "config cannot be loaded" in m]), 1)    # logged once
        self.assertEqual(self.sup._read_heartbeat("a")[1], 30.0)
        self.t[0] += sv.START_DEADLINE
        db.set_meta("heartbeat", self.t[0] - 5)
        self.sup.step()
        self.assertFalse(p.terminated)
        db.close()

    def test_unreadable_reader_never_kills(self):
        self.sup.hb_reader = lambda n: sv.UNKNOWN
        self.sup.step()
        p = self.procs[0]
        self.t[0] += sv.START_DEADLINE - 10
        self.sup.step()
        self.assertFalse(p.terminated)          # within START_DEADLINE: still no verdict (K5: after it, see test_fixK1)

    def test_missing_projects_yml_keeps_children_and_is_not_recreated(self):
        self.sup.step()
        os.unlink(os.path.join(self.cfg, "projects.yml"))
        with self.assertLogs("alm.supervisor", level="ERROR") as cm:
            for _ in range(4):
                self.sup.step()
        self.assertEqual(len(cm.output), 1)
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "projects.yml")))
        self.assertIsNone(self.procs[0].poll())
        self.assertFalse(self.procs[0].terminated)

    def test_locked_retry_is_short(self):
        self.assertLessEqual(sv.LOCKED_BACKOFF, 30.0)
        self.sup.step()
        self.procs[0].rc = sv.EXIT_ENGINE_LOCKED
        self.sup.step()
        self.t[0] += sv.LOCKED_BACKOFF + 1
        self.sup.step()
        self.assertEqual(len(self.procs), 2)

    def test_spawn_passes_config_dir_env(self):
        with mock.patch.object(sv.subprocess, "Popen") as po:
            sv.default_spawn("a", self.tmp, os.path.join(self.tmp, "conf"))
        self.assertEqual(po.call_args[1]["env"]["ALM_CONFIG"], os.path.join(self.tmp, "conf"))


# ------------------------------------------------------------------ H2-2 / H2-7 datasource
class FetchFlap(Base):
    def test_one_bad_query_does_not_count_as_endpoint_failure(self):
        m = self.make(2, unhealthy_after=2, canary=())
        for s in self.servers:
            s.errors["heavy"] = (500, {"status": "error", "error": "boom"})
            s.set_result("cq", vec(({}, 1)))
        self.round(4)
        lead = m.leader("G")
        for _ in range(6):
            m.fetch_all([("G", "cq"), ("G", "heavy")])
            self.round()
        self.assertEqual(m.leader("G"), lead)
        self.assertEqual(m._gs["G"].eps[lead].fetch_fail_n, 0)
        self.assertEqual([e for e in self.store.events if e[5] not in ("elected",)], [])

    def test_all_replicas_failing_every_query_does_not_switch_storm(self):
        m = self.make(2, unhealthy_after=2, canary=(), min_active_s=60)
        for s in self.servers:
            s.errors["heavy"] = (500, {"status": "error", "error": "boom"})
        self.round(4)
        for _ in range(8):
            m.fetch_all([("G", "heavy")])
            self.round()                                   # cheap probes keep passing
        sw = [e for e in self.store.events if e[5] not in ("elected",)]
        self.assertFalse([e for e in sw if e[5] == "group_down"], sw)
        self.assertLessEqual(len(sw), 3, sw)               # bounded: never a switch every loop (120 s simulated)
        for x, y in zip(sw, sw[1:]):
            self.assertGreaterEqual(y[1] - x[1], 60, sw)   # min_active_seconds respected between switches

    def test_elect_keeps_leader_when_nobody_is_better_for_fetch_failures(self):
        p = Policy(unhealthy_after=2, min_active_s=60)
        gs = G("a", OLD, E("a", fetch_fail_n=3), E("b", fetch_fail_n=3))
        d = elect(gs, NOW, p)
        self.assertEqual((d.leader, d.switch), ("a", False))
        gs = G("a", OLD, E("a", fetch_fail_n=3), E("b"))
        self.assertEqual(elect(gs, NOW, p).leader, "b")

    def test_endpoint_demoted_for_fetch_failures_is_not_repromoted_within_min_active(self):
        p = Policy(unhealthy_after=2, min_active_s=60)
        gs = G("b", OLD, E("a", fetch_demoted_at=NOW - 10), E("b", fetch_fail_n=3))
        self.assertEqual(elect(gs, NOW, p).leader, "b")
        gs = G("b", OLD, E("a", fetch_demoted_at=NOW - 100), E("b", fetch_fail_n=3))
        self.assertEqual(elect(gs, NOW, p).leader, "a")
        # a HARD-down leader may still fall back on a cooling endpoint (last resort)
        gs = G("b", OLD, E("a", fetch_demoted_at=NOW - 10), E("b", state="down", fails=5))
        self.assertEqual(elect(gs, NOW, p).leader, "a")

    def test_hot_reload_removing_leader_is_a_graced_notified_failover(self):
        m = self.make(2, failover_grace_loops=2)
        self.round(4)
        m.drain_events()
        a, b = self.servers[0].addr, self.servers[1].addr
        self.assertEqual(m.leader("G"), a)
        m.update_groups({"G": [b]}, {"G": ["cq"]})
        self.round()
        self.assertEqual(m.leader("G"), b)
        ev = [e for e in m.drain_events() if e.kind == "switch"]
        self.assertEqual([(e.from_ep, e.to_ep) for e in ev], [(a, b)])
        self.assertTrue(m.in_grace("G"))


class PoolRace(Base):
    def test_submit_on_shut_down_pool_retries_with_a_fresh_pool(self):
        m = self.make(1)
        pool, _ = m._pool()
        pool.shutdown(wait=False)                          # a concurrent hot reload already shut it down
        self.assertEqual(m._submit_many([(lambda x: x + 1, (1,)), (lambda x: x + 2, (1,))]), [2, 3])
        self.assertIsNot(m._pool()[0], pool)

    def test_pool_created_once_under_threads(self):
        m = self.make(1)
        m._drop_pool()
        got = []
        ts = [threading.Thread(target=lambda: got.append(m._pool()[0])) for _ in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len({id(x) for x in got}), 1)


# ------------------------------------------------------------------ H2-3 project names
class Names(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-h2n-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.dict(os.environ, {"ALM_HOME": self.tmp})
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("ALM_CONFIG", None)

    def mk(self, rel):
        d = os.path.join(self.tmp, rel)
        os.makedirs(d)
        return d

    def test_custom_config_dir_gives_same_name_from_every_caller(self):
        d = self.mk("x/conf/p1")
        open(os.path.join(self.tmp, "x", "conf", "projects.yml"), "w").close()    # what a real -c directory contains
        self.assertEqual(paths.project_name(d), "p1")                    # loader: no config argument
        self.assertEqual(paths.project_name(d, os.path.join(self.tmp, "x", "conf")), "p1")   # service: -c given
        with mock.patch.dict(os.environ, {"ALM_CONFIG": os.path.join(self.tmp, "x", "conf")}):
            self.assertEqual(paths.project_name(d), "p1")                # engine child spawned with ALM_CONFIG

    def test_parent_with_projects_yml_is_standard(self):
        d = self.mk("y/p2")
        open(os.path.join(self.tmp, "y", "projects.yml"), "w").close()
        self.assertEqual(paths.project_name(d), "p2")

    def test_symlinked_project_keeps_its_name(self):
        real = self.mk("elsewhere/realdir")
        os.makedirs(os.path.join(self.tmp, "config"))
        link = os.path.join(self.tmp, "config", "p3")
        os.symlink(real, link)
        self.assertEqual(paths.project_name(link), "p3")

    def test_same_basename_non_standard_dirs_differ_unless_db_exists(self):
        a, b = self.mk("a/prod"), self.mk("b/prod")
        na, nb = paths.project_name(a), paths.project_name(b)
        self.assertNotEqual(na, nb)
        self.assertTrue(na.startswith("prod-"))
        os.makedirs(os.path.join(self.tmp, "db"))
        open(os.path.join(self.tmp, "db", "prod.sqlite"), "w").close()   # legacy DB: keeps its name
        self.assertEqual(paths.project_name(a), "prod")
        self.assertEqual(paths.project_name(b), "prod")


# ------------------------------------------------------------------ H2-5 / H2-8 / H2-9 db + runtime
class DbH2(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-h2db-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "t.sqlite")

    def old_db(self, ver):
        c = sqlite3.connect(self.path)
        c.executescript(dbmod.SCHEMA)
        c.execute("PRAGMA user_version=%d" % ver)
        c.commit()
        c.close()

    def test_add_column_duplicate_error_is_success(self):
        c = sqlite3.connect(self.path)
        c.execute("CREATE TABLE t(a)")
        real = c.execute

        class Wrap(object):
            def execute(self, sql, *a):
                if sql.startswith("PRAGMA table_info"):
                    return real("PRAGMA table_info(nothing_here)")     # check says "missing" ...
                return real(sql, *a)
        c.execute("ALTER TABLE t ADD COLUMN b TEXT")
        dbmod._add_column(Wrap(), "t", "b", "TEXT")                     # ... but the ALTER finds it: no raise

    def test_create_silence_never_overwrites_a_taken_id(self):
        d = dbmod.Db(self.path)
        d.add_silence("s-1", ".*", {}, 9e9, "x", "u")
        d.add_silence("s-2", ".*", {}, 9e9, "y", "u")
        sid = d.create_silence(".*", {}, 9e9, "new", "u")       # COUNT+1 = 3 is free; a racer took s-3 first:
        d.add_silence("s-4", ".*", {}, 9e9, "z", "u")
        sid2 = d.create_silence(".*", {}, 9e9, "new2", "u")
        self.assertEqual((sid, sid2), ("s-3", "s-5"))
        self.assertEqual(len(d.silences()), 5)
        d.close()

    def test_two_connections_racing_migrations(self):
        self.old_db(2)
        errs, dbs = [], []
        barrier = threading.Barrier(4)

        def go():
            try:
                barrier.wait()
                dbs.append(dbmod.Db(self.path))
            except Exception as e:      # pragma: no cover
                errs.append(e)
        ts = [threading.Thread(target=go) for _ in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(errs, [])
        self.assertEqual(dbs[0].q1("PRAGMA user_version")[0], dbmod.SCHEMA_VERSION)
        cols = [r[1] for r in dbs[0].q("PRAGMA table_info(outbox)")]
        self.assertIn("sent_parts", cols)
        self.assertIn("sent_sig", cols)
        [d.close() for d in dbs]

    def test_stale_version_read_does_not_rerun_migration(self):
        self.old_db(2)
        calls = []
        stale = [(3, lambda c: calls.append(3))]
        c = sqlite3.connect(self.path, isolation_level=None)
        c.execute("PRAGMA user_version=%d" % dbmod.SCHEMA_VERSION)       # the racing process already finished
        c.close()
        real_init = dbmod.Db.init

        def init_with_stale_version(self_):
            # simulate: this connection read user_version=2 BEFORE the winner committed -> must re-read inside the transaction
            orig = self_.conn
            real = orig.execute

            class W(object):
                def __getattr__(s_, n):
                    return getattr(orig, n)

                def execute(s_, sql, *a):
                    if sql == "PRAGMA user_version" and not getattr(W, "done", False):
                        W.done = True
                        return real("SELECT 2")
                    return real(sql, *a)
            self_.conn = W()
            try:
                return real_init(self_)
            finally:
                self_.conn = orig
        with mock.patch.object(dbmod, "_MIGRATIONS", stale), mock.patch.object(dbmod.Db, "init", init_with_stale_version):
            dbmod.Db(self.path).close()
        self.assertEqual(calls, [])

    def test_endpoint_events_pruned_by_count(self):
        with mock.patch.object(dbmod, "ENDPOINT_EVENTS_KEEP", 20), mock.patch.object(dbmod, "ENDPOINT_EVENTS_SLACK", 5), \
                mock.patch.object(dbmod, "ENDPOINT_EVENTS_PRUNE_EVERY", 10):
            db = dbmod.Db(self.path)
            for i in range(100):
                db.add_endpoint_event(float(i), "G", "a", "b", "down", "", 0)
            n = db.q1("SELECT COUNT(*) FROM endpoint_events")[0]
            self.assertLessEqual(n, 25 + 10)
            self.assertGreaterEqual(n, 20)
            self.assertEqual(db.q1("SELECT MAX(ts) FROM endpoint_events")[0], 99.0)
            db.close()

    def test_outbox_sent_sig_roundtrip_and_backcompat(self):
        db = dbmod.Db(self.path)

        class It(object):
            ts, receiver, text, kind, rule_id, severity, tag = 1.0, "r", "t", "alert", "x", "warning", ""
        a, b = db.outbox_add(It), db.outbox_add(It)
        db.outbox_set_parts(a, 2, "sig-1")
        db.outbox_set_parts(b, 1)
        rows = {r["id"]: r for r in db.outbox_load(0)}
        self.assertEqual((rows[a]["sent_parts"], rows[a]["sent_sig"]), (2, "sig-1"))
        self.assertEqual((rows[b]["sent_parts"], rows[b]["sent_sig"]), (1, None))
        db.close()

    def test_old_db_gets_sent_sig(self):
        self.old_db(4)
        db = dbmod.Db(self.path)
        self.assertIn("sent_sig", [r[1] for r in db.q("PRAGMA table_info(outbox)")])
        db.close()


class LockErrors(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-h2lock-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_only_would_block_means_locked(self):
        dbp = os.path.join(self.tmp, "x.sqlite")
        for code in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
            with mock.patch.object(runtime.fcntl, "flock", side_effect=OSError(code, "busy")):
                self.assertIsNone(runtime.acquire_engine_lock(dbp, "x"))
        with mock.patch.object(runtime.fcntl, "flock", side_effect=OSError(errno.ENOLCK, "no locks")):
            with self.assertRaises(OSError) as cm:
                runtime.acquire_engine_lock(dbp, "x")
        self.assertIn("cannot take the engine lock", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
