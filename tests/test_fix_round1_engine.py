"""Review round 1, engine side: fetch failure, submit/flush failure, stale counters after downtime, DB migration tolerance,
pending-event cap, receivers on reopen, heartbeat in failing ticks, control_done failure, healthcheck catch-up, db lock,
closed entries expiring under truncation."""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

from alm import engine as engmod
from alm import runtime
from alm.db import Db
from alm.statemachine import Entry
from tests.test_engine import Base, MAIN, disk


class FetchAllRaises(Base):
    def test_item1_fetch_all_exception_is_a_failed_query(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        with mock.patch.object(self.ds, "fetch_all", side_effect=RuntimeError("boom")):
            self.tick(1)
        self.assertGreaterEqual(self.eng.rule_fail_n.get(("disk", "G1"), 0), 1)
        self.assertGreaterEqual(self.eng.last_stats["failed_q"], 1)
        self.assertTrue(self.db.recent_events(kind="rule_error"))
        self.assertEqual(self.eng.rule_errors.get("disk"), 1)


class NotifierFailures(Base):
    def test_item2_submit_failing_once_is_retried(self):
        real = self.eng.notifier.submit
        calls = {"n": 0}

        def flaky(events, rule):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("once")
            return real(events, rule)
        self.eng.notifier.submit = flaky
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.assertTrue(self.sent)                                   # delivered by the retry
        self.assertFalse(self.db.recent_events(kind="rule_error"))

    def test_item2_submit_failing_twice_is_recorded_and_alert_is_announced_later(self):
        real = self.eng.notifier.submit
        state = {"fail": True}

        def bad(events, rule):
            if state["fail"]:
                raise RuntimeError("down")
            return real(events, rule)
        self.eng.notifier.submit = bad
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.assertEqual(self.sent, [])
        self.assertTrue(self.db.recent_events(kind="rule_error"))
        e = list(self.eng.entries[("disk", "G1")].values())[0]
        self.assertFalse(e.announced)
        state["fail"] = False
        self.tick(2)
        self.assertTrue(self.sent)                                   # not lost: announced once the notifier works again

    def test_item2_flush_failing_twice_records_an_error(self):
        with mock.patch.object(self.eng.notifier, "flush", side_effect=RuntimeError("x")) as fl:
            self.tick(1)
        self.assertEqual(fl.call_count, 2)
        self.assertTrue(self.db.recent_events(kind="rule_error"))


class StaleCounters(Base):
    WARM = False

    def test_item3_counters_reset_after_long_downtime_only(self):
        self.tick(1)
        e = Entry("disk", "G1", "sk1", {"host": "a"}, "pending", "70", "warning", 80.0, self.clock.now(), 0.0, 3, 0, 0, "", 0)
        f = Entry("disk", "G1", "sk2", {"host": "b"}, "firing", "70", "warning", 80.0, self.clock.now(), 0.0, 0, 2, 0, "90", 1)
        self.db.flush_series([e, f], [])
        self.db.set_meta("heartbeat", "%f" % (self.clock.now() - 10))
        self.build(keep_ds=True)                                      # quick restart: untouched
        m = self.eng.entries[("disk", "G1")]
        self.assertEqual((m["sk1"].pend_n, m["sk2"].rec_n, m["sk2"].cand_n), (3, 2, 1))
        self.db.set_meta("heartbeat", "%f" % (self.clock.now() - 7200))
        self.build(keep_ds=True)                                      # 2 h down: restart from zero
        m = self.eng.entries[("disk", "G1")]
        self.assertEqual((m["sk1"].pend_n, m["sk2"].rec_n, m["sk2"].cand_n, m["sk2"].cand), (0, 0, 0, ""))


class DbMigration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-mig-")
        self.path = os.path.join(self.tmp, "old.sqlite")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_item4_old_series_and_acks_tables_are_upgraded(self):
        c = sqlite3.connect(self.path)
        c.execute("CREATE TABLE series(rule_id TEXT NOT NULL, grp TEXT NOT NULL, skey TEXT NOT NULL, labels TEXT, state TEXT, "
                  "PRIMARY KEY(rule_id, grp, skey))")
        c.execute("INSERT INTO series VALUES('r','g','k','{}','firing')")
        c.execute("CREATE TABLE acks(id TEXT PRIMARY KEY, since REAL, reason TEXT, created_by TEXT, created REAL, until REAL)")
        c.commit()
        c.close()
        db = Db(self.path)
        try:
            out = db.load_series()
            self.assertEqual(out[("r", "g", "k")].state, "firing")
            self.assertEqual(out[("r", "g", "k")].pend_n, 0)
            self.assertTrue({"rule_id", "grp", "skey", "sev"} <= {r[1] for r in db.conn.execute("PRAGMA table_info(acks)")})
        finally:
            db.close()

    def test_item4_duplicate_column_race_is_tolerated(self):
        from alm import db as dbmod

        class Conn(object):
            def __init__(self, real):
                self.real = real

            def execute(self, sql, *a):
                if sql.startswith("PRAGMA table_info(acks)"):
                    return self.real.execute("SELECT 1, 'rule_id' WHERE 0")      # lies: "column missing" although present
                return self.real.execute(sql, *a)
        c = sqlite3.connect(self.path)
        c.execute("CREATE TABLE acks(id TEXT, sev TEXT)")
        dbmod._add_column(Conn(c), "acks", "sev", "TEXT")                         # ALTER raises "duplicate column name": swallowed
        c.close()


class PendingEventsCap(Base):
    def test_item5_pending_events_are_capped_while_the_db_refuses_writes(self):
        with mock.patch.object(engmod, "PENDING_EVENTS_MAX", 10), mock.patch.object(self.db, "flush_series", side_effect=sqlite3.Error("ro")):
            for i in range(50):
                self.eng._record("rule_error", "disk", "G1", "", "warning", "t", "m%d" % i)
            self.eng._persist()
        self.assertEqual(len(self.eng._pending_events), 10)
        self.assertEqual(self.eng._pending_events[-1][7], "m49")                 # newest kept, oldest dropped


class ReceiversOnReopen(Base):
    def test_item6_reopened_episode_is_routed_afresh(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        e = list(self.eng.entries[("disk", "G1")].values())[0]
        self.assertEqual(set(e.receivers), {"ops", "boss"})                      # critical -> escalate
        self.set("G1", "disk_used", [disk("a", 10)])
        self.tick(4)
        self.set("G1", "disk_used", [disk("a", 75)])                             # warning -> team = ops only
        self.tick(5)
        e = list(self.eng.entries[("disk", "G1")].values())[0]
        self.assertEqual(e.receivers, ["ops"])


class HeartbeatInFailingTicks(Base):
    def _run(self, interval):
        self.eng.interval = interval
        beats = []
        real_set = self.db.set_meta

        def rec(k, v):
            if k == "heartbeat":
                beats.append(self.clock.now())
            return real_set(k, v)
        end = self.clock.now() + 2000

        def sleep(s):
            type(self.clock).sleep(self.clock, s)
            if self.clock.now() > end:
                self.eng.stopping = True
        self.clock.sleep = sleep
        with mock.patch.object(self.db, "set_meta", side_effect=rec), mock.patch.object(self.eng, "tick", side_effect=RuntimeError("x")):
            self.eng.run_forever()
        return beats

    def test_item7_heartbeat_written_while_tick_keeps_failing(self):
        for interval in (30, 60, 90):
            beats = self._run(interval)
            self.assertGreater(len(beats), 5, interval)
            gaps = [b - a for a, b in zip(beats, beats[1:])]
            limit = max(120, 5 * interval)                                       # supervisor kill threshold
            self.assertLess(max(gaps), limit / 2, (interval, max(gaps)))
            self.assertGreater(int(self.db.get_meta("degraded")), 0)
            self.eng.stopping = False


class ControlDoneFailure(Base):
    def test_item8_failing_control_done_does_not_abort_or_replay(self):
        calls = {"n": 0}
        real = self.eng._state_reset

        def counting(rule):
            calls["n"] += 1
            return real(rule)
        self.eng._state_reset = counting
        self.db.control_post("state_reset", {"rule": "disk"})
        with mock.patch.object(self.db, "control_done", side_effect=sqlite3.Error("locked")):
            self.tick(1)                                                         # must not raise
            self.tick(2)
        self.assertEqual(calls["n"], 1)
        self.tick(1)                                                             # db healthy again: status gets written, no replay
        self.assertEqual(calls["n"], 1)


class HealthcheckCatchUp(Base):
    HC = MAIN.replace("datasource_notify: ops", 'datasource_notify: ops\n  healthcheck: {enable: true, schedules: ["23:30"], notify: ops}')

    def _at(self, hh, mm):
        lt = time.localtime(self.clock.now())
        delta = ((hh - lt.tm_hour) * 3600 + (mm - lt.tm_min) * 60 - lt.tm_sec) % 86400
        self.clock.advance(delta)

    def test_item9_restart_after_the_scheduled_time_still_runs_it_once(self):
        for step in (30, 90):
            self.write("main.yml", self.HC)
            self.build()
            self.sent.clear()
            self.db.set_meta("hc:23:30", "2000-01-01:23:30")                    # it has run on earlier days
            self._at(0, 10)                                                      # engine comes back at 00:10
            self.tick(4, step=step)
            self.assertEqual(sum("Health Check" in it.text for it in self.sent), 1, step)
            self.tick(3, step=step)
            self.assertEqual(sum("Health Check" in it.text for it in self.sent), 1, step)

    def test_item9_never_ran_before_has_no_catch_up_for_an_old_time(self):
        self.write("main.yml", self.HC)
        self.build()
        self.sent.clear()
        self._at(6, 0)
        self.tick(3)
        self.assertEqual(sum("Health Check" in it.text for it in self.sent), 0)


class DbLock(unittest.TestCase):
    def test_item10_two_projects_sharing_one_database_file_cannot_both_run(self):
        tmp = tempfile.mkdtemp(prefix="alm-dblock-")
        try:
            dbp = os.path.join(tmp, "db", "shared.sqlite")
            self.assertIsNotNone(runtime.acquire_engine_lock(dbp, "p1"))
            self.assertIsNotNone(runtime.acquire_engine_lock(dbp, "p2"))         # names differ: the name lock alone lets both in
            fd = runtime.acquire_db_lock(dbp)
            self.assertIsNotNone(fd)
            self.assertIsNone(runtime.acquire_db_lock(dbp))                      # same file, whatever the project name
            self.assertIsNone(runtime.acquire_db_lock(os.path.join(tmp, "db", ".", "shared.sqlite")))
            self.assertIsNotNone(runtime.acquire_db_lock(os.path.join(tmp, "db", "other.sqlite")))
        finally:
            for fd in runtime._LOCK_FDS:
                try:
                    os.close(fd)
                except OSError:
                    pass
            del runtime._LOCK_FDS[:]
            shutil.rmtree(tmp, ignore_errors=True)


class ClosedEntriesUnderTruncation(Base):
    def test_item11_closed_entry_still_expires_when_results_are_truncated(self):
        now = self.clock.now()
        e = Entry("disk", "G1", "zz", {"host": "zz"}, "closed", "", "", 1.0, now - 9000, 0.0, closed_at=now - 9000)
        self.eng.entries[("disk", "G1")]["zz"] = e
        self.ds.truncated.add(("G1", "disk_used"))
        self.set("G1", "disk_used", [disk("a", 10)])
        self.tick(2)
        self.assertNotIn("zz", self.eng.entries[("disk", "G1")])

    def test_item11_open_alert_is_not_closed_by_truncation(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.ds.truncated.add(("G1", "disk_used"))
        self.set("G1", "disk_used", [disk("b", 10)])
        self.tick(6)
        e = list(self.eng.entries[("disk", "G1")].values())
        self.assertEqual([x.state for x in e], ["firing"])                       # absence of a cut-off series proves nothing


if __name__ == "__main__":
    unittest.main()
