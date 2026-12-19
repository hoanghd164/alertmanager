"""Round 6, engine side: retry ordering/supersede (TB-1), +/-Inf compare normally (TB-2), retry pause/silence/log throttle, cap/load/rule-removed gaps."""
from __future__ import annotations

import json
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from alm import engine as engmod  # noqa: E402
from alm.events import Event  # noqa: E402
from alm.notify import fmt_value  # noqa: E402
from alm.statemachine import Entry, classify, fmt_thr  # noqa: E402
from test_engine import disk  # noqa: E402
from test_fix_round5_engine import DurableRetry, _saved  # noqa: E402

INF = float("inf")


def _ev(kind, skey="s1", rule="disk", grp="G1"):
    return Event(kind=kind, rule_id=rule, grp=grp, skey=skey, severity="warning", value=95.0, labels={"host": "a"}, ts=1.0)


def _entry(at, ev, rule="disk", grp="G1"):
    return {"at": at, "rule": rule, "grp": grp, "ev": ev}


def _is_res(t):
    return "Back to normal" in t or "Resolved" in t


class RetryOrder(DurableRetry):
    def test_stale_resolved_is_dropped_when_series_refires(self):
        self._fire_then_resolve_with_failing_submit()                   # Resolved fails, kept for retry
        self.assertEqual(len(self.eng._retry_events), 1)
        self.eng.rules_by_id["disk"].for_s = 0
        self.set("G1", "disk_used", [disk("a", 95)])
        self.sent.clear()
        self.tick(6)
        texts = self.texts()
        self.assertTrue([t for t in texts if "Disk 95%" in t])
        res_idx = [i for i, t in enumerate(texts) if _is_res(t)]
        alert_idx = [i for i, t in enumerate(texts) if "Disk 95%" in t]
        if res_idx:                                                     # either dropped or sent BEFORE the alert, never after
            self.assertLess(max(res_idx), min(alert_idx))
        self.assertEqual(self.eng._retry_events, [])
        self.assertEqual(_saved(self.db), [])
        self.assertEqual(self.eng._submit_fail, {})

    def test_healthy_notifier_resolved_leaves_before_new_alert(self):
        real = self._fire_then_resolve_with_failing_submit()
        self.eng.notifier.submit = real
        self.eng.rules_by_id["disk"].for_s = 0
        self.set("G1", "disk_used", [disk("a", 95)])
        self.sent.clear()
        self.tick(2)
        texts = self.texts()
        res_idx = [i for i, t in enumerate(texts) if _is_res(t)]
        alert_idx = [i for i, t in enumerate(texts) if "Disk 95%" in t]
        self.assertTrue(res_idx and alert_idx)
        self.assertLess(max(res_idx), min(alert_idx))

    def test_new_alert_still_gets_history_row_while_old_retry_pending(self):
        self._fire_then_resolve_with_failing_submit()
        self.assertTrue(self.eng._submit_fail)                          # stale key present, and NO clock jump: the TTL drop must not hide the bug
        n = lambda: len(self.db.recent_events(kind="alert", limit=500)) + len(self.db.recent_events(kind="flapping", limit=500))  # noqa: E731
        n0 = n()
        self.eng.rules_by_id["disk"].for_s = 0
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(1)
        self.assertEqual(n() - n0, 1)

    def test_band_up_retry_dropped_by_newer_resolved(self):
        rule = self.eng.rules_by_id["disk"]
        self.eng._retry_events = [_entry(self.clock.now(), _ev("band_up"))]
        self.eng._submit_fail[("disk", "G1", "s1")] = 1
        self.eng._retry_dirty = True
        self.eng._dispatch(rule, "G1", Entry("disk", "G1", "s1", {"host": "a"}), [_ev("resolved")], self.clock.now())
        self.assertEqual(self.eng._retry_events, [])
        self.assertNotIn(("disk", "G1", "s1"), self.eng._submit_fail)
        self.assertTrue(self.eng._retry_dirty)

    def test_supersede_clears_stale_submit_fail_key(self):
        self.eng._retry_events = [_entry(self.clock.now(), _ev("resolved"))]
        self.eng._submit_fail[("disk", "G1", "s1")] = 1
        self.eng._supersede_retry("disk", "G1", "s1")
        self.assertEqual(self.eng._submit_fail, {})
        self.assertEqual(self.eng._retry_events, [])

    def test_supersede_only_same_series(self):
        rule = self.eng.rules_by_id["disk"]
        other = _entry(self.clock.now(), _ev("resolved", skey="s2"))
        self.eng._retry_events = [_entry(self.clock.now(), _ev("band_up")), other]
        self.eng._dispatch(rule, "G1", Entry("disk", "G1", "s1", {"host": "a"}), [_ev("alert")], self.clock.now())
        self.assertEqual(self.eng._retry_events, [other])

    def test_retry_runs_before_rules_in_tick(self):
        real = self._fire_then_resolve_with_failing_submit()
        self.eng.notifier.submit = real
        order = []
        orig = self.eng._evaluate
        self.eng._evaluate = lambda *a, **k: (order.append("eval"), orig(*a, **k))[1]
        orig_run = self.eng._run_retry
        self.eng._run_retry = lambda: (order.append("retry"), orig_run())[1]
        self.tick(1)
        self.assertEqual(order[0], "retry")


class RetryPauseSilenceThrottle(DurableRetry):
    def test_paused_keeps_band_retry_stored_and_unsent(self):
        self.eng.rules_by_id["disk"].for_s = 0
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(2)
        cur = next(iter(self.eng.entries[("disk", "G1")].values()))        # a real firing entry: the held event still matches its band
        ev = _ev("band_up", skey=cur.skey)
        ev.band = cur.band
        self.eng._retry_events = [_entry(self.clock.now(), ev)]
        self.eng.paused = True
        self.sent.clear()
        self.tick(2)
        self.assertEqual(len(self.eng._retry_events), 1)
        self.assertFalse(self.sent)
        self.eng.paused = False
        self.tick(1)
        self.assertEqual(self.eng._retry_events, [])

    def test_paused_still_sends_retried_resolved_even_past_ttl(self):          # D3
        real = self._fire_then_resolve_with_failing_submit()
        self.eng.notifier.submit = real
        self.eng.paused = True
        self.sent.clear()
        self.tick(40)                                                   # 20 min paused, longer than the 900 s TTL
        self.assertEqual(self.eng._retry_events, [])
        self.assertTrue([t for t in self.texts() if _is_res(t)])

    def test_silenced_band_retry_dropped_resolved_kept(self):
        self.db.add_silence("s-1", "disk", {"host": "a"}, self.clock.now() + 3600, "maint", "t")
        now = self.clock.now()
        band = _entry(now, _ev("band_up"))
        res = _entry(now, _ev("resolved", skey="s2"))
        res["ev"].labels = {"host": "a"}
        self.eng._retry_events = [band, res]
        self.sent.clear()
        self.eng._run_retry()
        self.assertEqual([r["ev"].kind for r in self.eng._retry_events], [])      # resolved was submitted OK, band dropped
        self.eng.notifier.flush()
        self.assertEqual(len(self.sent), 1)                                       # only the resolved went out

    def test_always_failing_event_logs_only_a_handful_of_warnings(self):
        self.eng._retry_events = [_entry(self.clock.now(), _ev("resolved"))]

        def bad(events, rule):
            raise RuntimeError("down")
        self.eng.notifier.submit = bad
        with self.assertLogs("alm.engine" if engmod.LOG.name == "alm.engine" else engmod.LOG.name, level="WARNING") as cm:
            for _ in range(120):
                self.eng._run_retry()
        lines = [l for l in cm.output if "retry failed" in l]
        self.assertEqual(len(lines), 3)                                  # attempts 1, 10, 100
        self.assertEqual(len(self.eng._retry_events), 1)


class RetryCapLoadRemoved(DurableRetry):
    def test_cap_drops_oldest_keeps_newest(self):
        rule = self.eng.rules_by_id["disk"]

        def bad(events, r):
            raise RuntimeError("down")
        self.eng.notifier.submit = bad
        for i in range(1, 1006):
            self.eng._dispatch(rule, "G1", Entry("disk", "G1", "k%d" % i, {"host": "a"}), [_ev("resolved", skey="k%d" % i)], self.clock.now())
        keys = [r["ev"].skey for r in self.eng._retry_events]
        self.assertEqual(len(keys), 1000)
        self.assertEqual(keys[0], "k6")
        self.assertEqual(keys[-1], "k1005")
        self.assertNotIn("k5", keys)

    def test_load_keeps_last_1000_of_a_longer_saved_list(self):
        rows = [{"at": 1.0, "rule": "disk", "grp": "G1",
                 "ev": {"kind": "resolved", "rule_id": "disk", "grp": "G1", "skey": "k%d" % i, "severity": "warning"}} for i in range(1, 1206)]
        self.db.set_meta(engmod.RETRY_META, json.dumps(rows))
        got = self.eng._load_retry()
        self.assertEqual(len(got), 1000)
        self.assertEqual(got[0]["ev"].skey, "k206")
        self.assertEqual(got[-1]["ev"].skey, "k1205")

    def test_event_of_removed_rule_dropped_existing_rule_kept(self):
        calls = []
        self.eng.notifier.submit = lambda events, rule: calls.append((events[0].skey, rule.id))
        now = self.clock.now()
        self.eng._retry_events = [_entry(now, _ev("resolved", skey="gone", rule="nope"), rule="nope"), _entry(now, _ev("resolved", skey="live"))]
        self.eng._submit_fail[("nope", "G1", "gone")] = 1
        self.eng._run_retry()
        self.assertEqual(calls, [("live", "disk")])
        self.assertEqual(self.eng._retry_events, [])
        self.assertNotIn(("nope", "G1", "gone"), self.eng._submit_fail)

    def test_removed_rule_dropped_even_when_paused_is_false_and_notifier_down(self):
        def bad(events, rule):
            raise RuntimeError("down")
        self.eng.notifier.submit = bad
        now = self.clock.now()
        self.eng._retry_events = [_entry(now, _ev("resolved", skey="gone", rule="nope"), rule="nope"), _entry(now, _ev("resolved", skey="live"))]
        self.eng._run_retry()
        self.assertEqual([r["ev"].skey for r in self.eng._retry_events], ["live"])


class InfCompares(DurableRetry):
    def test_firing_series_turning_inf_stays_firing(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.sent.clear()
        self.set("G1", "disk_used", [disk("a", INF)])
        self.tick(6)
        self.assertFalse([t for t in self.texts() if _is_res(t)])
        st = [e.state for m in self.eng.entries.values() for e in m.values()]
        self.assertIn("firing", st)

    def test_inf_replica_collapse_is_a_normal_comparable(self):
        self.set("G1", "disk_used", [({"host": "a", "prometheus_replica": "r1"}, 50), ({"host": "a", "prometheus_replica": "r2"}, INF)])
        self.tick(5)
        self.assertTrue([e for m in self.eng.entries.values() for e in m.values() if e.state == "firing"])

    def test_nan_still_resolves(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.sent.clear()
        self.set("G1", "disk_used", [disk("a", float("nan"))])
        self.tick(6)
        self.assertTrue([t for t in self.texts() if _is_res(t)])

    def test_classify_inf_levels(self):
        ge = SimpleNamespace(kind="levels", levels=[(5, "warning")], when=">=", hysteresis=0)
        lt = SimpleNamespace(kind="levels", levels=[(5, "warning")], when="<", hysteresis=0)
        self.assertIsNotNone(classify(ge, {}, INF))
        self.assertIsNone(classify(ge, {}, -INF))
        self.assertIsNotNone(classify(lt, {}, -INF))
        self.assertIsNone(classify(lt, {}, INF))
        self.assertIsNone(classify(ge, {}, float("nan")))

    def test_inf_hysteresis_stays_in_band(self):
        ge = SimpleNamespace(kind="levels", levels=[(5, "warning")], when=">=", hysteresis=1)
        self.assertEqual(classify(ge, {}, INF, "5").key, "5")

    def test_inf_text(self):
        self.assertEqual(fmt_value(INF), "Inf")
        self.assertEqual(fmt_value(-INF), "-Inf")
        self.assertEqual(fmt_thr(INF), "Inf")
        rule = self.eng.rules_by_id["disk"]
        self.assertIn("Inf", self.eng._summary(rule, Event(kind="alert", rule_id="disk", grp="G1", skey="s", value=INF)))

    def test_inf_message_renders_and_json_is_null(self):
        self.set("G1", "disk_used", [disk("a", INF)])
        self.tick(5)
        self.assertTrue([t for t in self.texts() if "Inf" in t])
        for m in self.eng.entries.values():
            for e in m.values():
                json.dumps(engmod.json_safe({"v": e.value}), allow_nan=False)


class SupersedeOnlySubmitted(DurableRetry):
    """Review round 7 (D1, D2, D7): a retry is superseded only by an event that is really submitted, right before its submit."""

    def _failing_resolved(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        real = self.eng.notifier.submit
        st = {"fail": True}

        def bad(events, rule):
            if events[0].kind == "resolved" and st["fail"]:
                raise RuntimeError("down")
            return real(events, rule)
        self.eng.notifier.submit = bad
        self.set("G1", "disk_used", [disk("a", 10)])
        self.tick(5)
        return st

    def _kinds(self):
        return ["R" if _is_res(t) else ("A" if "Disk 95%" in t else "?") for t in self.texts() if t]

    def test_same_tick_resolved_then_alert_stale_resolved_not_sent_later(self):       # D1
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        e = next(iter(self.eng.entries[("disk", "G1")].values()))
        now = self.clock.now()
        e.state, e.closed_at, e.band, e.sev = "closed", now - 30, "", ""
        e.flap_until, e.flaps = now - 1, 3
        e.pending_resolved = {"severity": "critical", "value": 95.0, "band": "", "vars": {"title": "Disk used", "unit": "%"}}
        real = self.eng.notifier.submit
        st = {"fail": True}

        def bad(events, rule):
            if events[0].kind == "resolved" and st["fail"]:
                raise RuntimeError("down")
            return real(events, rule)
        self.eng.notifier.submit = bad
        self.eng.rules_by_id["disk"].for_s = 0
        self.sent.clear()
        self.tick(1)
        st["fail"] = False
        self.tick(2)
        kinds = self._kinds()
        self.assertIn("A", kinds)
        self.assertNotIn("R", kinds)                                    # the failed Resolved was dropped, never sent after the Alert
        self.assertEqual(self.eng._retry_events, [])

    def test_silenced_refire_keeps_pending_resolved(self):                             # D2
        st = self._failing_resolved()
        self.assertEqual(len(self.eng._retry_events), 1)
        self.db.add_silence("s-1", "disk", {"host": "a"}, self.clock.now() + 3600, "maint", "t")
        self.eng._sil_loaded = 0
        self.eng.rules_by_id["disk"].for_s = 0
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(1)
        self.assertEqual([r["ev"].kind for r in self.eng._retry_events], ["resolved"])
        st["fail"] = False
        self.sent.clear()
        self.tick(1)
        self.assertEqual(self.eng._retry_events, [])
        self.assertTrue([t for t in self.texts() if _is_res(t)])

    def test_paused_refire_keeps_pending_resolved(self):                               # D2
        self._failing_resolved()
        self.eng.paused = True
        self.eng.rules_by_id["disk"].for_s = 0
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(1)
        self.assertEqual([r["ev"].kind for r in self.eng._retry_events], ["resolved"])

    def test_superseded_key_not_cleared_for_other_series(self):                        # D7
        self.eng._retry_events = [_entry(self.clock.now(), _ev("resolved", skey="s2"))]
        self.eng._submit_fail[("disk", "G1", "s1")] = 3
        self.eng._supersede_retry("disk", "G1", "s1")
        self.assertEqual(self.eng._submit_fail, {("disk", "G1", "s1"): 3})
        self.assertEqual(len(self.eng._retry_events), 1)

    def test_always_failing_alert_keeps_rule_error_throttle_with_other_retry_pending(self):     # D7
        def bad(events, rule):
            raise RuntimeError("x")
        self.eng.notifier.submit = bad
        self.eng._retry_events = [_entry(self.clock.now() + 10 ** 6, _ev("resolved", skey="other"))]
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(25)
        self.assertLessEqual(len(self.db.recent_events(kind="rule_error", limit=1000)), 3)

    def test_successful_submit_clears_failure_counter(self):                           # D7
        rule = self.eng.rules_by_id["disk"]
        self.eng._submit_fail[("disk", "G1", "s1")] = 2
        self.eng._dispatch(rule, "G1", Entry("disk", "G1", "s1", {"host": "a"}), [_ev("alert")], self.clock.now())
        self.assertNotIn(("disk", "G1", "s1"), self.eng._submit_fail)

    def test_supersede_not_run_for_nodata_and_reminder(self):                          # M2
        rule = self.eng.rules_by_id["disk"]
        for kind in ("nodata", "reminder"):
            self.eng._retry_events = [_entry(self.clock.now(), _ev("resolved"))]
            self.eng._dispatch(rule, "G1", Entry("disk", "G1", "s1", {"host": "a"}), [_ev(kind)], self.clock.now())
            self.assertEqual([r["ev"].kind for r in self.eng._retry_events], ["resolved"], kind)


class HeldBandRetry(DurableRetry):
    def _held(self):
        self.eng.rules_by_id["disk"].for_s = 0
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(2)
        cur = next(iter(self.eng.entries[("disk", "G1")].values()))
        ev = _ev("band_up", skey=cur.skey)
        ev.band = cur.band
        self.eng._retry_events = [_entry(self.clock.now(), ev)]
        return cur

    def test_held_band_retry_older_than_ttl_dropped_while_paused(self):                # M10
        self._held()
        self.eng.paused = True
        self.clock.advance(1000)                                        # past the 900 s TTL
        self.eng._run_retry()
        self.assertEqual(self.eng._retry_events, [])

    def test_band_retry_dropped_when_entry_band_moved_on(self):                        # THAP-1
        cur = self._held()
        cur.band = "other-band"
        calls = []
        self.eng.notifier.submit = lambda events, rule: calls.append(events[0].kind)
        self.eng._run_retry()
        self.assertEqual(self.eng._retry_events, [])
        self.assertEqual(calls, [])                                     # dropped, not submitted

    def test_band_retry_dropped_when_entry_closed(self):                               # THAP-1
        cur = self._held()
        cur.state = "closed"
        calls = []
        self.eng.notifier.submit = lambda events, rule: calls.append(events[0].kind)
        self.eng._run_retry()
        self.assertEqual(self.eng._retry_events, [])
        self.assertEqual(calls, [])

    def test_band_retry_sent_when_band_still_matches(self):                            # THAP-1 control
        self._held()
        self.sent.clear()
        self.tick(1)
        self.assertEqual(self.eng._retry_events, [])
        self.assertTrue(self.sent)


class InfText(unittest.TestCase):
    def test_sim_text_and_cli_print_inf_nan_like_notify(self):                         # D5
        from alm import cli
        from alm.statemachine import _sim_text
        self.assertEqual([cli.fmt_val(INF), cli.fmt_val(-INF), cli.fmt_val(float("nan"))], ["Inf", "-Inf", "NaN"])
        rule = SimpleNamespace(kind="levels", title="T", unit="%")
        x = Event(kind="alert", rule_id="r", grp="g", skey="s", severity="warning", value=INF)
        self.assertIn("Inf%", _sim_text(rule, x, lambda s: str(s)))


if __name__ == "__main__":
    unittest.main()
