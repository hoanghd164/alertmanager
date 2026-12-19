"""Round 5, engine side: durable retry of failed resolved/band events (A) and NaN/Inf samples kept through the datasource (B)."""
from __future__ import annotations

import json
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from alm import datasource as ds  # noqa: E402
from alm import engine as engmod  # noqa: E402
from alm.events import Event  # noqa: E402
from alm.notify import fmt_value  # noqa: E402
from alm.statemachine import dumps_safe  # noqa: E402
from test_engine import Base, disk  # noqa: E402

NAN = float("nan")


def _saved(db):
    raw = db.get_meta(engmod.RETRY_META)
    return json.loads(raw) if raw else []


class DurableRetry(Base):
    def _fire_then_resolve_with_failing_submit(self, hosts=("a",)):
        self.set("G1", "disk_used", [disk(h, 95) for h in hosts])
        self.tick(4)
        real = self.eng.notifier.submit

        def bad(events, rule):
            if events[0].kind == "resolved":
                raise RuntimeError("down")
            return real(events, rule)
        self.eng.notifier.submit = bad
        self.set("G1", "disk_used", [disk(h, 10) for h in hosts])
        self.sent.clear()
        self.tick(5)
        return real

    def test_failure_persists_and_is_delivered_after_restart(self):
        self._fire_then_resolve_with_failing_submit()
        self.assertEqual(len(self.eng._retry_events), 1)             # still failing: kept, not dropped
        saved = _saved(self.db)
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["ev"]["kind"], "resolved")
        self.assertFalse([t for t in self.texts() if "Resolved" in t])
        self.build(keep_ds=True)                                     # restart: same db, healthy notifier
        self.assertEqual(len(self.eng._retry_events), 1)
        self.sent.clear()
        self.tick(1)
        self.assertTrue([t for t in self.texts() if "Back to normal" in t or "Resolved" in t])
        self.assertEqual(self.eng._retry_events, [])
        self.assertEqual(_saved(self.db), [])                        # removed once submitted

    def test_success_removes_from_store(self):
        real = self._fire_then_resolve_with_failing_submit()
        self.assertEqual(len(_saved(self.db)), 1)
        self.eng.notifier.submit = real                              # notifier healthy again
        self.sent.clear()
        self.tick(1)
        self.assertTrue(self.sent)
        self.assertEqual(self.eng._retry_events, [])
        self.assertEqual(_saved(self.db), [])

    def test_cap_drops_oldest(self):
        old = engmod.RETRY_CAP
        engmod.RETRY_CAP = 3
        try:
            self._fire_then_resolve_with_failing_submit(hosts=("a", "b", "c", "d", "e"))
        finally:
            engmod.RETRY_CAP = old
        self.assertEqual(len(self.eng._retry_events), 3)
        self.assertEqual(len(_saved(self.db)), 3)

    def test_expired_event_is_dropped_not_sent(self):
        real = self._fire_then_resolve_with_failing_submit()
        self.assertEqual(len(self.eng._retry_events), 1)
        self.eng.notifier.submit = real
        self.clock.advance(self.eng.notifier.max_age + 60)
        self.sent.clear()
        self.eng._retry_dirty = False
        self.tick(1)
        self.assertEqual(self.eng._retry_events, [])
        self.assertEqual(_saved(self.db), [])
        self.assertFalse([t for t in self.texts() if "Back to normal" in t])

    def test_unreadable_saved_value_is_ignored(self):
        self.db.set_meta(engmod.RETRY_META, "{not json")
        self.build(keep_ds=True)
        self.assertEqual(self.eng._retry_events, [])


class NanSamples(Base):
    def test_parse_series_keeps_nan_and_inf(self):
        inst = {"resultType": "vector", "result": [{"metric": {"__name__": "m", "h": "a"}, "value": [1, "NaN"]},
                                                   {"metric": {"h": "b"}, "value": [1, "+Inf"]},
                                                   {"metric": {"h": "c"}, "value": [1, "5"]}]}
        out, _ = ds._parse_series(inst, 0)
        self.assertEqual([m["h"] for m, _ in out], ["a", "b", "c"])
        self.assertTrue(math.isnan(out[0][1]))
        self.assertTrue(math.isinf(out[1][1]))
        mat = {"resultType": "matrix", "result": [{"metric": {"h": "a"}, "values": [[1, "1"], [2, "NaN"]]}]}
        self.assertTrue(math.isnan(ds._parse_series(mat, 0)[0][0][1]))
        sc = {"resultType": "scalar", "result": [1, "NaN"]}
        self.assertTrue(math.isnan(ds._parse_series(sc, 0)[0][0][1]))

    def test_firing_series_turning_nan_resolves_normally_not_as_absent(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.assertTrue([t for t in self.texts() if "Disk 95%" in t])
        self.sent.clear()
        self.set("G1", "disk_used", [disk("a", NAN)])
        self.tick(6)
        res = [t for t in self.texts() if "Back to normal" in t or "Resolved" in t]
        self.assertTrue(res)
        self.assertFalse([t for t in self.texts() if "absent" in t or "No data" in t])
        self.assertTrue(self.db.recent_events(kind="resolved"))

    def test_nan_replica_does_not_replace_real_value(self):
        self._replica_case([({"host": "a", "prometheus_replica": "r1"}, 95), ({"host": "a", "prometheus_replica": "r2"}, NAN)])

    def test_nan_replica_first_does_not_hide_real_value(self):
        self._replica_case([({"host": "a", "prometheus_replica": "r1"}, NAN), ({"host": "a", "prometheus_replica": "r2"}, 95)])

    def _replica_case(self, rows):
        self.set("G1", "disk_used", rows)
        self.tick(4)
        self.assertTrue([t for t in self.texts() if "Disk 95%" in t], rows)

    def test_all_nan_replicas_stay_ok_without_error(self):
        self.set("G1", "disk_used", [({"host": "a", "prometheus_replica": "r1"}, NAN), ({"host": "a", "prometheus_replica": "r2"}, NAN)])
        self.tick(5)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.db.recent_events(kind="rule_error"), [])

    def test_nan_entry_value_survives_persist_and_reload(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.set("G1", "disk_used", [disk("a", NAN)])
        self.tick(1)
        self.eng._persist()
        self.build(keep_ds=True)                                     # reload entries from the db
        self.tick(6)
        self.assertEqual(self.db.recent_events(kind="rule_error"), [])


class NanRendering(unittest.TestCase):
    def test_fmt_value_non_finite(self):
        self.assertEqual(fmt_value(NAN), "NaN")
        self.assertEqual(fmt_value(float("inf")), "Inf")
        self.assertEqual(fmt_value(float("-inf")), "-Inf")
        self.assertEqual(fmt_value(5.0), "5")

    def test_event_with_nan_serialises_to_strict_json(self):
        ev = Event(kind="resolved", rule_id="r", grp="g", skey="s", value=NAN, vars={"last_value": NAN, "x": [float("inf")]})
        text = dumps_safe({"value": ev.value, "vars": ev.vars})
        self.assertNotIn("NaN", text)
        self.assertNotIn("Infinity", text)
        self.assertEqual(json.loads(text), {"value": None, "vars": {"last_value": None, "x": [None]}})
        self.assertEqual(dumps_safe({"a": 1.5}), '{"a": 1.5}')


class NanEngineRender(Base):
    def test_summary_and_save_with_nan_value(self):
        ev = Event(kind="resolved", rule_id="disk", grp="G1", skey="s", value=NAN)
        rule = self.eng.rules_by_id["disk"]
        self.assertNotIn("nan", self.eng._summary(rule, ev))
        self.assertIn("NaN", self.eng._summary(rule, ev))
        self.eng._retry_events.append({"at": self.clock.now(), "rule": "disk", "grp": "G1", "ev": ev})
        self.eng._retry_dirty = True
        self.eng._save_retry()
        saved = _saved(self.db)
        self.assertIsNone(saved[0]["ev"]["value"])
        self.assertNotIn("NaN", self.db.get_meta(engmod.RETRY_META))


if __name__ == "__main__":
    unittest.main()
