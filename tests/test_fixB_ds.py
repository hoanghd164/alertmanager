"""Review 2026-12-07 fixes (R6, R15-R20, R22, R36) for datasource / db / runtime."""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from alm import db as dbmod, runtime  # noqa: E402
from alm.datasource import EpObs, GroupState, Policy, elect  # noqa: E402
from alm.datasource import STANDBY_DOWN_COOLDOWN_S  # noqa: E402
from fake_prometheus import vec  # noqa: E402
from test_datasource import Base, E, G, NOW, OLD, P  # noqa: E402


class LatencyPick(unittest.TestCase):
    def test_latency_failover_picks_fastest_not_first(self):
        gs = G("a", OLD, E("a", ewma_ms=2000, slow_since=NOW - 400), E("b", ewma_ms=800), E("c", ewma_ms=100), E("d", ewma_ms=300))
        d = elect(gs, NOW, P)
        self.assertEqual((d.leader, d.reason), ("c", "latency"))

    def test_latency_skips_candidate_not_faster_than_leader(self):
        gs = G("a", OLD, E("a", ewma_ms=1000, slow_since=NOW - 400), E("b", ewma_ms=900), E("c", ewma_ms=100))
        self.assertEqual(elect(gs, NOW, P).leader, "c")


class MgrFixes(Base):
    def test_update_groups_rebuilds_policy_and_sessions(self):
        m = self.make(2)
        grp = {"G": [s.addr for s in self.servers]}
        before = dict(m._sess)
        m.update_groups(grp, {"G": ["cq"]})                                   # settings=None: nothing dropped
        self.assertEqual(m._sess, before)
        m.update_groups(grp, {"G": ["cq"]}, settings={"datasource_policy": {"timeout_seconds": 9, "groups": {"G": {"timeout_seconds": 11}}}})
        self.assertEqual(m._pol["G"].timeout_s, 11)
        self.assertEqual(m.policy.timeout_s, 9)
        self.assertTrue(all(m._sess[k] is not before[k] for k in before))

    def test_maintenance_startup_config_wins_and_db_only_is_dropped(self):
        srv = self.servers_n(3)
        a, b, c = [s.addr for s in srv]
        now = self.clock.now()
        for ep, du in ((a, now + 5000), (b, now + 5000), (c, now - 10)):
            self.store.save_endpoint_state("G", ep, {"state": "up", "disabled_until": du, "fails": 0})
        from alm.datasource import DatasourceManager
        self.mgr = m = DatasourceManager({"G": [{"endpoint": a, "maintenance_until": now + 100}, b, c]}, {}, Policy(), self.store, self.clock)
        self.assertEqual(m._maint, {("G", a): now + 100})          # a: config wins; b: DB-only dropped; c: expired purged

    def test_cleared_maintenance_not_reapplied_from_unchanged_config(self):
        srv = self.servers_n(2)
        a, b = [s.addr for s in srv]
        now = self.clock.now()
        from alm.datasource import DatasourceManager
        groups = {"G": [{"endpoint": a, "maintenance_until": now + 1000}, b]}
        self.mgr = m = DatasourceManager(groups, {}, Policy(), self.store, self.clock)
        m.set_maintenance("G", a, None)
        m.update_groups(groups, {})
        self.assertNotIn(("G", a), m._maint)
        m.update_groups({"G": [{"endpoint": a, "maintenance_until": now + 2000}, b]}, {})     # config really changed
        self.assertEqual(m._maint[("G", a)], now + 2000)
        m.update_groups({"G": [a, b]}, {})                                                    # config value removed
        self.assertNotIn(("G", a), m._maint)

    def test_expired_maintenance_purged_on_election(self):
        m = self.make(2)
        a = self.servers[0].addr
        m.set_maintenance("G", a, self.clock.now() + 20)
        self.round(2)
        self.assertNotIn(("G", a), m._maint)
        self.assertIsNone(self.store.states[("G", a)]["disabled_until"])

    def test_real_fetch_failures_demote_leader_despite_good_probes(self):
        m = self.make(2, unhealthy_after=2)
        self.round(4)
        a, b = self.servers[0].addr, self.servers[1].addr
        self.assertEqual(m.leader("G"), a)
        m.note_failure("G", a, "boom")
        self.round()                                                # cheap probe passes, must not reset fetch_fail_n
        self.assertEqual(m.leader("G"), a)
        self.assertEqual(m._gs["G"].eps[a].fetch_fail_n, 1)
        m.note_failure("G", a, "boom")
        self.assertEqual(m.leader("G"), b)
        self.assertEqual(m._gs["G"].eps[a].fetch_fail_n, 0)         # reset on demotion

    def test_successful_fetch_resets_fetch_fail_counter(self):
        m = self.make(2, unhealthy_after=2)
        self.round(4)
        a = self.servers[0].addr
        m.note_failure("G", a, "boom")
        self.assertEqual(m._gs["G"].eps[a].fetch_fail_n, 1)
        res = m.fetch_all([("G", "cq")])
        self.assertTrue(res[("G", "cq")].ok)
        self.assertEqual(m._gs["G"].eps[a].fetch_fail_n, 0)

    def test_clock_stepped_back_probes_immediately(self):
        m = self.make(1)
        self.round()
        n = len(self.servers[0].log)
        m.probe_all(self.clock.now() - 3600)                         # NTP stepped the clock back an hour
        self.assertGreater(len(self.servers[0].log), n)

    def test_standby_down_flapping_is_rate_limited(self):
        m = self.make(2)
        self.round(3)
        m.drain_events()
        b = self.servers[1]
        for _ in range(3):
            b.stop()
            self.round(2)
            b.start()
            b.set_result("cq", vec(({}, 1)))
            self.round(1)
        downs = [e for e in m.drain_events() if e.kind == "down"]
        self.assertEqual(len(downs), 1)
        self.assertEqual(len([e for e in self.store.events if e[5] == "down"]), 1)
        self.clock.advance(STANDBY_DOWN_COOLDOWN_S + 1)
        b.stop()
        self.round(2)
        self.assertEqual(len([e for e in m.drain_events() if e.kind == "down"]), 1)

    def test_group_down_at_startup_is_notified_then_group_up(self):
        srv = self.servers_n(2)
        for s in srv:
            s.stop()
        from alm.datasource import DatasourceManager
        self.mgr = m = DatasourceManager({"G": [s.addr for s in srv]}, {"G": ["cq"]},
                                         Policy(promote_after=2, promote_min_s=30, probe_interval_s=15, timeout_s=1), self.store, self.clock)
        self.round(2)
        self.assertEqual([e.kind for e in m.drain_events() if e.kind.startswith("group")], ["group_down"])   # once, not every round
        srv[0].start()
        srv[0].set_result("cq", vec(({}, 1)))
        self.round(1)
        self.assertEqual([e.kind for e in m.drain_events() if e.kind.startswith("group")], ["group_up"])
        self.assertTrue(m.in_grace("G"))

    def test_grace_covers_exact_loops_when_switch_happens_mid_loop(self):
        m = self.make(2, failover_grace_loops=2)
        self.round(4)
        a = self.servers[0]
        a.stop()
        self.round(2)                                                # failover in the (async) probe, nobody consulted in_grace yet
        self.assertNotEqual(m.leader("G"), a.addr)
        m.end_loop()                                                 # the loop that was already running
        self.assertTrue(m.in_grace("G"))
        m.end_loop()
        self.assertTrue(m.in_grace("G"))
        m.end_loop()
        self.assertFalse(m.in_grace("G"))


class DbFixes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-fixb-")
        self.path = os.path.join(self.tmp, "t.sqlite")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_old_control_rows_expire_and_never_run(self):
        db = dbmod.Db(self.path)
        old = db.control_post("state_reset", {}, now=1000.0)
        fresh = db.control_post("reload", {}, now=1900.0)
        got = db.control_poll(now=2000.0)
        self.assertEqual([c["id"] for c in got], [fresh])
        r = db.control_get(old)
        self.assertEqual(r["status"], "expired")
        self.assertEqual([c["id"] for c in db.control_poll(now=2000.0)], [fresh])
        db.close()

    def test_migration_from_old_schema(self):
        c = sqlite3.connect(self.path)
        old_schema = dbmod.SCHEMA
        c.executescript(old_schema)
        c.execute("INSERT INTO endpoint_events(ts,grp,from_ep,to_ep,reason,detail,notified) VALUES(1,'G','a','b','down','',0)")
        c.execute("PRAGMA user_version=2")
        c.commit()
        c.close()
        db = dbmod.Db(self.path)
        self.assertEqual(db.q1("PRAGMA user_version")[0], dbmod.SCHEMA_VERSION)
        self.assertTrue(db.q1("SELECT 1 FROM sqlite_master WHERE type='index' AND name='endpoint_events_ts'"))
        self.assertEqual(len(db.endpoint_events()), 1)
        db.close()
        db = dbmod.Db(self.path)                                      # idempotent re-open
        db.close()

    def test_migrations_apply_in_order_and_add_column_idempotent(self):
        calls = []
        cur = dbmod.SCHEMA_VERSION
        c = sqlite3.connect(self.path)
        c.executescript(dbmod.SCHEMA)
        c.execute("PRAGMA user_version=%d" % cur)
        c.commit()
        c.close()

        def m_a(conn):
            calls.append(cur + 1)
            dbmod._add_column(conn, "silences", "note", "TEXT")
            dbmod._add_column(conn, "silences", "note", "TEXT")       # second call is a no-op

        def m_b(conn):
            calls.append(cur + 2)
        with mock.patch.object(dbmod, "_MIGRATIONS", dbmod._MIGRATIONS + [(cur + 2, m_b), (cur + 1, m_a)]), \
                mock.patch.object(dbmod, "SCHEMA_VERSION", cur + 2):
            db = dbmod.Db(self.path)
            self.assertEqual(calls, [cur + 1, cur + 2])
            self.assertEqual(db.q1("PRAGMA user_version")[0], cur + 2)
            db.q("SELECT note FROM silences")
            db.close()

    def test_newer_schema_refused(self):
        c = sqlite3.connect(self.path)
        c.execute("PRAGMA user_version=99")
        c.commit()
        c.close()
        with self.assertRaises(RuntimeError):
            dbmod.Db(self.path)

    def test_retention_pruning_without_count_scan(self):
        with mock.patch.object(dbmod, "EVENTS_KEEP", 50), mock.patch.object(dbmod, "EVENTS_SLACK", 10), \
                mock.patch.object(dbmod, "LOOPS_KEEP", 20), mock.patch.object(dbmod, "LOOPS_SLACK", 5), \
                mock.patch.object(dbmod, "EVENTS_PRUNE_EVERY", 10), mock.patch.object(dbmod, "LOOPS_PRUNE_EVERY", 5):
            db = dbmod.Db(self.path)
            seen = []
            orig = db.q1
            db.q1 = lambda sql, a=(): (seen.append(sql), orig(sql, a))[1]
            for i in range(100):
                db.add_loop(float(i), 0.1, 1, 1, 1, 0, 0, 0, 0.0)
            self.assertLessEqual(orig("SELECT COUNT(*) FROM loops")[0], 20 + 5 + 5)
            self.assertGreaterEqual(orig("SELECT COUNT(*) FROM loops")[0], 20)
            for i in range(10):
                db.add_events([(float(i), "k", "r", "g", "s", "sev", "t", "m", "{}", 0.0, "")] * 20)
            n = orig("SELECT COUNT(*) FROM events")[0]
            self.assertTrue(50 <= n <= 50 + 10 + 20, n)
            self.assertFalse([s for s in seen if "COUNT" in s.upper()])
            db.close()


class EngineLock(unittest.TestCase):
    def test_second_engine_cannot_take_the_lock(self):
        tmp = tempfile.mkdtemp(prefix="alm-lock-")
        try:
            dbp = os.path.join(tmp, "db", "p.sqlite")
            fd1 = runtime.acquire_engine_lock(dbp, "p")
            self.assertIsNotNone(fd1)
            self.assertIsNone(runtime.acquire_engine_lock(dbp, "p"))
            self.assertIsNotNone(runtime.acquire_engine_lock(dbp, "other"))      # other project: independent
            os.close(fd1)
            self.assertIsNotNone(runtime.acquire_engine_lock(dbp, "p"))          # released with the process/fd
        finally:
            for fd in runtime._LOCK_FDS:
                try:
                    os.close(fd)
                except OSError:
                    pass
            del runtime._LOCK_FDS[:]
            shutil.rmtree(tmp, ignore_errors=True)

    def test_run_engine_exits_with_dedicated_code_when_locked(self):
        proj = mock.Mock()
        proj.name = "p"
        proj.settings = {}
        with mock.patch.object(runtime.cfgmod, "load_project", return_value=proj), mock.patch.object(runtime, "setup_logging"), \
                mock.patch.object(runtime, "acquire_engine_lock", return_value=None), \
                mock.patch.object(runtime, "build_engine") as be:
            with self.assertLogs("alm", level="ERROR") as cm, self.assertRaises(SystemExit) as ex:
                runtime.run_engine("/nonexistent/p")
        self.assertEqual(ex.exception.code, runtime.EXIT_ENGINE_LOCKED)
        self.assertEqual(len(cm.output), 1)
        be.assert_not_called()


if __name__ == "__main__":
    unittest.main()
