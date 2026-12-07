"""Second-review fixes H1-1..H1-5."""
from __future__ import annotations

import os
import time
import unittest
from unittest import mock

from alm.statemachine import Settings
from tests.test_engine import Base, disk
from tests.test_statemachine import lvl_rule, run


class FlapMuteKept(unittest.TestCase):
    def test_long_incident_inside_mute_emits_no_alert(self):
        S = Settings(flap_window=600, flap_max=2, flap_mute=1800)
        vals = ([76] * 2 + [60] * 2) * 3 + [76] * 30 + [60] * 2 + [76] * 3
        res = run(lvl_rule(for_s=30), vals, S)
        muted_at = None
        for i, (e, k, ev) in enumerate(res):
            ks = [x.kind for x in ev if not x.quiet]
            if "flap_muted" in ks:
                muted_at = i
            elif muted_at is not None and (i - muted_at) * 30 < 1800:
                self.assertNotIn("alert", ks)
                self.assertNotIn("flapping", ks)
        self.assertIsNotNone(muted_at)


class Unswallow(Base):
    def _alerts(self):
        return [t for t in self.texts() if "on a" in t]

    def test_recovering_at_expiry_no_stale_alert(self):
        self.db.add_silence("s-1", "disk", {"host": "a"}, self.clock.now() + 300, "m", "t")
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(9)
        self.set("G1", "disk_used", [disk("a", 10)])
        self.tick(4)
        self.assertEqual(self._alerts(), [])

    def test_absent_at_expiry_no_stale_alert(self):
        self.db.add_silence("s-1", "disk", {"host": "a"}, self.clock.now() + 300, "m", "t")
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(9)
        self.set("G1", "disk_used", [])
        self.tick(4)
        self.assertEqual(self._alerts(), [])

    def test_bad_again_after_recovery_announces(self):
        self.db.add_silence("s-1", "disk", {"host": "a"}, self.clock.now() + 300, "m", "t")
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(9)
        self.set("G1", "disk_used", [disk("a", 10)])
        self.tick(2)
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.assertGreaterEqual(len(self._alerts()), 1)


class ApplyOrder(Base):
    def setUp(self):
        super().setUp()
        self.eng.notifier_factory = lambda *a: self.eng.notifier     # enables the update_config path on reload

    def _touch_rules(self):
        self.write("rules/r.yml", open(os.path.join(self.pdir, "rules", "r.yml")).read() + "\n# touched\n")
        os.utime(os.path.join(self.pdir, "rules", "r.yml"), (self.clock.now() + 10,) * 2)

    def test_ds_failure_rolls_notifier_back(self):
        old = self.eng.project
        calls = []
        if not hasattr(self.eng.notifier, "update_config"):
            self.skipTest("no update_config")
        orig = self.eng.notifier.update_config
        self.eng.notifier.update_config = lambda n, s: (calls.append(n), orig(n, s))[1]
        self.ds.update_groups = mock.Mock(side_effect=RuntimeError("boom"))
        self._touch_rules()
        self.tick(1)
        self.assertIs(self.eng.project, old)
        self.assertEqual(len(calls), 2)
        self.assertIs(calls[-1], old.notify)

    def test_notifier_failure_leaves_ds_untouched(self):
        if not hasattr(self.eng.notifier, "update_config"):
            self.skipTest("no update_config")
        self.eng.notifier.update_config = mock.Mock(side_effect=RuntimeError("bad cfg"))
        self.ds.update_groups = mock.Mock()
        self._touch_rules()
        self.tick(1)
        self.ds.update_groups.assert_not_called()


class SeriesErrorThrottle(Base):
    def test_internal_error_throttled(self):
        self.set("G1", "disk_used", [disk("a", 95)])

        def bad(rule, grp, entry, events, now):
            raise ValueError("x")
        self.eng._dispatch = bad
        self.tick(14)
        n = len(self.db.recent_events(kind="rule_error"))
        self.assertGreaterEqual(n, 1)
        self.assertLessEqual(n, 2)             # occurrences 1 and 10 only


class HealthcheckMarker(Base):
    def test_failed_submit_not_retried_every_tick_and_schedules_isolated(self):
        self.write("main.yml", open(os.path.join(self.pdir, "main.yml")).read().replace(
            "datasource_notify: ops", 'datasource_notify: ops\n  healthcheck: {enable: true, schedules: ["00:00", "00:00"], notify: ops}'))
        self.build()
        lt = time.localtime(self.clock.now())
        self.clock.advance((23 - lt.tm_hour) * 3600 + (59 - lt.tm_min) * 60 + (60 - lt.tm_sec))
        with mock.patch.object(self.eng.notifier, "submit_text", side_effect=RuntimeError("down")) as m:
            self.tick(3, step=5)
        self.assertEqual(m.call_count, 1)                      # one attempt, no resend every tick (same marker for duplicate schedules)
        self.assertIsNotNone(self.db.get_meta("hc:00:00"))
