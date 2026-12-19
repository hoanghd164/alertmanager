"""Review round 2, engine side: rule-specific 422 must not flap the leader (D1), submit-failure throttle and retry (D2, D3),
flush fallback without duplicates (D4), body closed on Content-Length refusal (D5), tick_errors in status and heartbeat cutoff (D6),
owed Resolved after a flap reopen goes to the old episode's receivers."""
from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from alm import datasource as ds  # noqa: E402
from alm import engine as engmod  # noqa: E402
from alm.statemachine import Ctx, Entry, Settings, step  # noqa: E402
from test_datasource import Base as DsBase  # noqa: E402
from test_engine import Base, disk  # noqa: E402
from test_fix_round1_notify import Resp  # noqa: E402
from test_fixC_notify import Base as NBase  # noqa: E402
from test_notify import ev, make_rule  # noqa: E402
from test_statemachine import lvl_rule  # noqa: E402


class Rule422DoesNotFlapLeader(DsBase):
    def test_deterministic_422_is_a_rule_error_leader_unchanged(self):
        m = self.make()
        self.round(4)
        leader = m.leader("G")
        m.drain_events()
        body = {"status": "error", "errorType": "execution", "error": "many-to-many matching not allowed"}
        for s in self.servers:
            s.errors["broken_q"] = (422, body)
        for _ in range(8):
            self.round()
            res = m.fetch_all([("G", "broken_q")])
            r = res[("G", "broken_q")]
            self.assertIsNone(r.ok)
            self.assertIn("many-to-many", r.err)
            self.assertEqual(m.leader("G"), leader)
            self.assertFalse(m.in_grace("G"))
            m.end_loop()
        self.assertEqual([e for e in m.drain_events() if e.kind == "switch"], [])


class EngineRule422(Base):
    def test_rejected_query_records_rule_error_no_grace(self):
        self.set("G1", "disk_used", "reject")
        self.tick(7)
        self.assertGreaterEqual(self.eng.rule_fail_n.get(("disk", "G1"), 0), 6)
        rows = self.db.recent_events(kind="rule_error")
        self.assertTrue(rows)
        self.assertFalse(self.ds.in_grace("G1"))


class SubmitFailures(Base):
    def test_d2_persistent_double_failure_is_throttled(self):
        def bad(events, rule):
            raise RuntimeError("down")
        self.eng.notifier.submit = bad
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(30)
        errs = [r for r in self.db.recent_events(kind="rule_error", limit=500) if "could not be queued" in (r.get("message") or r.get("msg") or str(r))]
        self.assertLessEqual(len(errs), 3)
        self.assertGreaterEqual(len(errs), 1)
        alerts = self.db.recent_events(kind="alert", limit=500)
        self.assertEqual(len(alerts), 1)                              # no history row per retry tick

    def test_d3_resolved_failing_twice_is_retried_in_the_same_tick(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.sent.clear()
        real = self.eng.notifier.submit
        calls = {"n": 0}

        def flaky(events, rule):
            if events[0].kind == "resolved":
                calls["n"] += 1
                if calls["n"] <= 2:
                    raise RuntimeError("x")
            return real(events, rule)
        self.eng.notifier.submit = flaky
        self.set("G1", "disk_used", [disk("a", 10)])
        self.tick(6)
        self.assertGreaterEqual(sum("Resolved" in t for t in self.texts()), 1)
        self.assertEqual(self.eng._retry_events, [])

    def test_r3_successful_retry_clears_submit_fail_so_next_episode_has_history(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        real = self.eng.notifier.submit
        calls = {"n": 0}

        def flaky(events, rule):
            if events[0].kind == "resolved":
                calls["n"] += 1
                if calls["n"] <= 2:
                    raise RuntimeError("x")
            return real(events, rule)
        self.eng.notifier.submit = flaky
        self.set("G1", "disk_used", [disk("a", 10)])
        self.tick(5)                                                   # the retry runs at the START of the next tick
        self.assertGreaterEqual(calls["n"], 3)                        # two failures + the successful retry
        self.assertEqual(self.eng._submit_fail, {})                    # stale key gone
        before = len(self.db.recent_events(kind="alert", limit=500))
        self.clock.advance(7200)                                       # well outside the flap window
        self.set("G1", "disk_used", [disk("a", 96)])                   # NEW episode
        self.tick(4)
        self.assertGreater(len(self.db.recent_events(kind="alert", limit=500)), before)


class FlushFallbackNoDuplicates(NBase):
    def test_d4_items_already_enqueued_are_not_resent(self):
        n = self.mk()
        r = make_rule()
        n.submit([ev(sev="warning", labels={"hostname": "h%d" % i, "mount": "/"}, receivers=["a"]) for i in range(3)], r)
        real = n._enqueue
        seen = []

        def enq(item):
            seen.append(item.text)
            if len(seen) == 2:
                raise RuntimeError("second fails once")
            return real(item)
        n._enqueue = enq
        with self.assertLogs("alm.notify", "ERROR"):
            n.flush()
        # items 0 (ok), 1 (failed in group, retried as single), 2: item 0 is never enqueued twice
        self.assertEqual(seen.count(seen[0]), 1)
        self.assertEqual(len(n._queue), 3)


class BodyClosedOnContentLength(unittest.TestCase):
    def test_d5_response_closed_before_toobig(self):
        old = ds.MAX_BODY_BYTES
        ds.MAX_BODY_BYTES = 100
        try:
            r = Resp(200, b"x", headers={"Content-Length": "5000"})
            with self.assertRaises(ds._TooBig):
                ds._collect(r)
            self.assertTrue(r.closed)
        finally:
            ds.MAX_BODY_BYTES = old


class TickErrorsInStatus(Base):
    def _status(self):
        return json.loads(self.db.get_meta("status"))

    def test_d6_status_carries_tick_errors_when_ticks_fail(self):
        self.tick(1)
        self.assertEqual(self._status()["tick_errors"], 0)
        self.eng._beat(3)
        self.assertEqual(self._status()["tick_errors"], 3)
        self.assertIsInstance(self._status()["tick_errors"], int)
        self.eng._beat(0)
        self.assertEqual(self._status()["tick_errors"], 0)

    def test_d6_status_written_even_without_a_previous_status(self):
        self.db.set_meta("status", "")
        self.eng._beat(2)
        self.assertEqual(self._status()["tick_errors"], 2)

    def test_r3_unreadable_status_is_not_wiped_but_heartbeat_still_written(self):
        self.db.set_meta("status", "not json")
        self.db.set_meta("heartbeat", "1.000000")               # a stale heartbeat from setup: the call below must replace it
        self.eng._beat(2)
        self.assertEqual(self.db.get_meta("status"), "not json")
        self.assertNotEqual(self.db.get_meta("heartbeat"), "1.000000")

    def test_r3_readable_status_keeps_other_fields(self):
        self.tick(1)
        keys = set(self._status())
        self.eng._beat(2)
        self.assertEqual(set(self._status()), keys)

    def test_r3_error_run_then_recovery_then_new_failure_restarts_cutoff(self):
        clock = {"m": 1000.0}
        self.eng._mono = lambda: clock["m"]
        self.eng._beat(1)
        clock["m"] += 700
        self.clock.advance(100)
        self.eng._beat(2)
        hb_stuck = self.db.get_meta("heartbeat")                       # cutoff reached: not refreshed
        self.eng._beat(0)                                              # recovery
        clock["m"] += 10
        self.clock.advance(10)
        self.eng._beat(1)                                              # NEW failure
        hb_new = self.db.get_meta("heartbeat")
        self.assertNotEqual(hb_new, hb_stuck)                          # heartbeat written again
        clock["m"] += 500                                              # 500 s after the new failure (< cutoff)
        self.clock.advance(500)
        self.eng._beat(2)
        self.assertNotEqual(self.db.get_meta("heartbeat"), hb_new)
        clock["m"] += 200                                              # 700 s after the new failure
        self.clock.advance(200)
        hb_mid = self.db.get_meta("heartbeat")
        self.eng._beat(3)
        self.assertEqual(self.db.get_meta("heartbeat"), hb_mid)

    def test_d6_heartbeat_stops_after_10_minutes_of_errors(self):
        clock = {"m": 1000.0}
        self.eng._mono = lambda: clock["m"]
        self.eng._beat(1)
        hb1 = self.db.get_meta("heartbeat")
        self.clock.advance(100)
        clock["m"] += 500
        self.eng._beat(2)
        hb2 = self.db.get_meta("heartbeat")
        self.assertNotEqual(hb1, hb2)                                  # still beating inside the 10 minutes
        self.clock.advance(300)
        clock["m"] += 200                                              # 700 s since the first failure
        self.eng._beat(3)
        self.assertEqual(self.db.get_meta("heartbeat"), hb2)           # no longer refreshed: the supervisor restarts us
        self.assertEqual(self._status()["tick_errors"], 3)
        self.eng._beat(0)                                              # recovery restores beating
        self.clock.advance(10)
        self.assertNotEqual(self.db.get_meta("heartbeat"), hb2)


class DigestMarksAllDone(NBase):
    def test_r3_digest_enqueued_marks_every_item_done(self):
        n = self.mk()
        r = make_rule()
        n.submit([ev(sev="warning", labels={"hostname": "h%d" % i, "mount": "/"}, receivers=["a"]) for i in range(7)], r)
        items = list(n._pending)
        done = []
        n._flush_group(items, done)
        self.assertEqual(len(n._queue), 1)                             # one digest
        self.assertEqual(len(done), 7)


class OwedResolvedReceivers(unittest.TestCase):
    def test_owed_resolved_after_flap_reopen_goes_to_old_episode_receivers(self):
        rule = lvl_rule(for_s=30, levels=[(80, "warning")])
        now = 1_800_000_000.0
        e = Entry("r", "G", "k", {"h": "a"})
        e.state, e.band, e.sev, e.value = "closed", "", "", 0.0
        e.receivers = ["old_team"]
        e.pending_resolved = {"severity": "warning", "value": 90.0, "band": "80", "vars": {}}
        e.flap_until, e.closed_at, e.since, e.flaps = now - 5, now - 60, now - 300, 1
        new, evs = step(rule, e, 90.0, Ctx(now, 30, Settings(flap_window=600, flap_max=2, flap_mute=300), False, None), {"h": "a"}, "G", "k")
        res = [x for x in evs if x.kind == "resolved"]
        self.assertEqual(len(res), 1)
        self.assertEqual(list(res[0].receivers), ["old_team"])
        self.assertEqual(new.receivers, [])                           # reset for the new episode


if __name__ == "__main__":
    unittest.main()
