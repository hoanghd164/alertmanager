"""Fix batch A: flap decay (R7), silence/pause swallow (R8), transactional reload (R14), settings on reload (R15),
persisted pause (R19), clock guard (R20), healthcheck/series isolation."""
from __future__ import annotations

import os
import time
import unittest
from unittest import mock

from alm.statemachine import Settings
from tests.test_engine import Base, disk
from tests.test_statemachine import lvl_rule, run, kinds


def _touch(path, t):
    os.utime(path, (t, t))


class FlapDecay(unittest.TestCase):
    S = Settings(flap_window=600, flap_max=2, flap_mute=1800)

    def test_long_incidents_with_short_gaps_never_flap_mute(self):
        rule = lvl_rule(for_s=60)
        long_bad = [76] * 40            # 40 loops * 30s = 20 min > window
        vals = long_bad + [60] * 2 + long_bad + [60] * 2 + long_bad + [60] * 2 + long_bad
        ks = kinds(run(rule, vals, self.S))
        self.assertNotIn("flap_muted", ks)
        self.assertNotIn("flapping", ks)

    def test_short_episodes_still_flap(self):
        rule = lvl_rule(for_s=60)
        ks = kinds(run(rule, ([76] * 2 + [60] * 2) * 4, self.S))
        self.assertIn("flap_muted", ks)


class Swallow(Base):
    def test_silence_expiry_announces_once(self):
        self.db.add_silence("s-1", "disk", {"host": "a"}, self.clock.now() + 300, "m", "t")
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.assertEqual(self.sent, [])
        self.tick(14)                                   # silence expires (until = +300s), still firing
        n = len([t for t in self.texts() if "on a" in t])
        self.assertGreaterEqual(n, 1)                   # critical routes to 2 receivers: one alert event = 2 messages
        self.assertEqual(len(self.db.recent_events(kind="alert")), 2)    # the swallowed one + the single re-announce
        self.tick(6)
        self.assertEqual(len([t for t in self.texts() if "on a" in t]), n)    # nothing more

    def test_pause_resume_announces_once(self):
        self.db.control_post("pause")
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.db.get_meta("paused"), "1")
        self.db.control_post("resume")
        self.tick(3)
        self.assertGreaterEqual(len([t for t in self.texts() if "on a" in t]), 1)
        self.assertEqual(len(self.db.recent_events(kind="alert")), 2)
        self.assertEqual(self.db.get_meta("paused"), "0")

    def test_baseline_quiet_entry_is_not_announced(self):
        self.WARM = False
        self.set("G1", "disk_used", [disk("c", 95)])
        self.build()
        self.db.x("DELETE FROM baseline")
        self.eng.baselines = set()
        self.tick(6)
        self.assertEqual([t for t in self.texts() if "on c" in t], [])


class PausePersist(Base):
    def test_paused_restored_at_startup(self):
        self.db.set_meta("paused", "1")
        self.build(keep_ds=True)
        self.assertTrue(self.eng.paused)


class ReloadTransaction(Base):
    def test_apply_failure_keeps_old_project_and_retries(self):
        old_project, old_rules = self.eng.project, self.eng.rules
        boom = {"on": True}
        orig = self.ds.update_groups

        def flaky(groups, canary, settings=None):
            if boom["on"]:
                raise RuntimeError("boom")
            return orig(groups, canary, settings=settings)
        self.ds.update_groups = flaky
        self.write("rules/r.yml", open(os.path.join(self.pdir, "rules", "r.yml")).read() + "\n# touched\n")
        _touch(os.path.join(self.pdir, "rules", "r.yml"), self.clock.now() + 10)
        self.tick(1)
        self.assertIs(self.eng.project, old_project)
        self.assertIs(self.eng.rules, old_rules)
        self.assertTrue(self.db.recent_events(kind="config_error"))
        boom["on"] = False
        self.tick(1)                                    # retried without any further file change
        self.assertIsNot(self.eng.project, old_project)
        self.assertIsNone(self.eng.cfg_error)

    def test_update_groups_gets_settings(self):
        self.write("rules/r.yml", open(os.path.join(self.pdir, "rules", "r.yml")).read() + "\n# touched\n")
        _touch(os.path.join(self.pdir, "rules", "r.yml"), self.clock.now() + 10)
        self.tick(1)
        self.assertIs(self.ds.last_settings, self.eng.project.settings)


class ClockGuard(Base):
    def test_wall_clock_going_back_does_not_stall_run_forever(self):
        calls = {"n": 0}

        def tick():
            calls["n"] += 1
            self.clock.t -= 3600                         # NTP step backwards on every tick
            if calls["n"] >= 3:
                self.eng.stopping = True
        self.eng.tick = tick
        self.eng.interval = 30
        t0 = time.monotonic()
        self.eng.run_forever()
        self.assertEqual(calls["n"], 3)
        self.assertLess(time.monotonic() - t0, 5)        # FakeClock sleep is instant; nothing waits on the stepped clock


class Isolation(Base):
    def test_healthcheck_failure_does_not_abort_tick_and_is_not_resent(self):
        self.write("main.yml", open(os.path.join(self.pdir, "main.yml")).read().replace(
            "datasource_notify: ops", 'datasource_notify: ops\n  healthcheck: {enable: true, schedules: ["00:00"], notify: ops}'))
        self.build()
        lt = time.localtime(self.clock.now())
        self.clock.advance((23 - lt.tm_hour) * 3600 + (59 - lt.tm_min) * 60 + (60 - lt.tm_sec))
        with mock.patch.object(self.eng.notifier, "submit_text", side_effect=RuntimeError("down")):
            self.tick(1, step=5)
        self.assertIsNotNone(self.db.get_meta("hc:00:00"))               # H1-5: marker written first, a lost heartbeat is not retried
        self.assertTrue(self.db.q("SELECT 1 FROM loops"))                # add_loop still ran
        self.tick(1, step=5)
        self.assertEqual(sum("Health Check" in it.text for it in self.sent), 0)

    def test_one_bad_series_does_not_stop_the_others(self):
        self.set("G1", "disk_used", [disk("a", 95), disk("b", 95)])
        real = self.eng._dispatch
        seen = []

        def bad(rule, grp, entry, events, now):
            if entry.labels.get("host") == "a":
                raise RuntimeError("x")
            return real(rule, grp, entry, events, now)
        self.eng._dispatch = bad
        self.tick(4)
        self.assertTrue(any("on b" in t for t in self.texts()))
        n = len(self.db.recent_events(kind="rule_error"))
        self.assertGreaterEqual(n, 1)
        self.assertLessEqual(n, 4)                                       # one per loop, not per series
