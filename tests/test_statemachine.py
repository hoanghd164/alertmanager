"""State machine semantics (memory/ARCH.md rules 1-13). Pure: no clock, no I/O."""
from __future__ import annotations

import copy
import unittest
from types import SimpleNamespace as NS

from alm.statemachine import Ctx, Settings, simulate, step


def states(spec):
    out = []
    for key, name, sev in spec:
        if key.endswith("xx"):
            lo = float(key[0]) * 100
            out.append(NS(key=key, name=name, sev=sev, lo=lo, hi=lo + 99))
        else:
            out.append(NS(key=key, name=name, sev=sev, lo=float(key), hi=float(key)))
    return out


def lvl_rule(**kw):
    d = dict(id="r", title="Disk used", type="levels", when=">=", levels=[(70, "warning"), (80, "warning"), (85, "warning"), (90, "critical")],
             unit="%", hysteresis=0, states=[], overrides=[], for_s=120, repeat_s=0, every_s=30, on_absent="nodata", nodata_expire_s=0, band_change=None)
    d.update(kw)
    return NS(**d)


def st_rule(**kw):
    d = dict(id="h", title="Health", type="states", when=">=", levels=[], unit="", hysteresis=0,
             states=states([("0", "OK", None), ("1", "WARN", "warning"), ("2", "ERR", "critical")]), overrides=[], for_s=60, repeat_s=0,
             every_s=30, on_absent="nodata", nodata_expire_s=0, band_change=None)
    d.update(kw)
    return NS(**d)


def run(rule, values, settings=None, baseline_first=False, interval=30, holds=None, start=1_800_000_000.0):
    """Returns list of (entry, [non-quiet event kinds]) per loop."""
    entry, out, t = None, [], start
    for i, v in enumerate(values):
        entry, ev = step(rule, entry, v, Ctx(t, interval, settings or Settings(), baseline_first and i == 0, (holds or {}).get(i)), {"h": "a"}, "G", "k")
        if entry is not None and entry.state == "gone":
            entry = None
        out.append((copy.deepcopy(entry), [e.kind for e in ev if not e.quiet], ev))
        t += interval
    return out


def kinds(res):
    return [k for _, ks, _ in res for k in ks]


class Levels(unittest.TestCase):
    def test_alert_after_for(self):
        r = run(lvl_rule(), [60, 76, 76, 76, 76])
        self.assertEqual([x[1] for x in r], [[], [], [], [], ["alert"]])
        self.assertEqual(r[-1][0].band, "70")

    def test_spike_shorter_than_for_is_silent(self):
        r = run(lvl_rule(), [76, 76, 76, 60, 60, 60, 60, 60])
        self.assertEqual(kinds(r), [])
        self.assertIsNone(r[-1][0])

    def test_band_change_while_pending_does_not_reset(self):
        r = run(lvl_rule(), [76, 86, 76, 86])
        self.assertEqual(kinds(r), ["alert"])
        self.assertEqual(r[-1][2][0].band, "85")      # announced with the band of the last sample

    def test_band_up_needs_n_loops_and_candidate_resets(self):
        r = run(lvl_rule(), [76] * 4 + [91, 91, 91, 76, 91, 91, 91, 91])
        self.assertEqual(kinds(r), ["alert", "band_up"])
        self.assertEqual([e for _, _, ev in r for e in ev if e.kind == "band_up"][0].severity, "critical")

    def test_band_down_silent_up_only(self):
        r = run(lvl_rule(), [91] * 4 + [76] * 4)
        self.assertEqual(kinds(r), ["alert"])
        self.assertEqual(r[-1][0].band, "70")
        self.assertTrue(any(e.kind == "band_down" and e.quiet for _, _, ev in r for e in ev))

    def test_band_down_improving_and_both(self):
        r = run(lvl_rule(), [91] * 4 + [76] * 4, Settings(band_change="improving"))
        self.assertEqual(kinds(r), ["alert", "improving"])
        r = run(lvl_rule(), [91] * 4 + [76] * 4, Settings(band_change="both"))
        self.assertEqual(kinds(r), ["alert", "band_up"])
        r = run(lvl_rule(band_change="improving"), [91] * 4 + [76] * 4)      # rule override wins
        self.assertEqual(kinds(r), ["alert", "improving"])

    def test_resolved_after_n_ok_and_recovery_reset(self):
        r = run(lvl_rule(), [76] * 4 + [60, 60, 76, 60, 60, 60, 60])
        self.assertEqual(kinds(r), ["alert", "resolved"])
        res = [e for _, _, ev in r for e in ev if e.kind == "resolved"][0]
        self.assertEqual(res.vars["duration_s"], 30 * 10)

    def test_hysteresis(self):
        rule = lvl_rule(hysteresis=3)
        r = run(rule, [76] * 4 + [74, 72, 74, 72])         # never below 67 -> stays in band 70
        self.assertEqual(kinds(r), ["alert"])
        self.assertEqual(r[-1][0].state, "firing")
        r = run(rule, [76] * 4 + [66] * 4)
        self.assertEqual(kinds(r), ["alert", "resolved"])
        # no hysteresis: 76,74,76,74 => resolved/alert churn once N is long enough
        r = run(lvl_rule(for_s=30), [76, 76, 69, 76])
        self.assertEqual(kinds(r), ["alert", "resolved", "flapping"])      # a quick reopen is labelled Flapping
        r = run(lvl_rule(for_s=30, hysteresis=3), [76, 76, 69, 76])      # 69 >= 70-3: still in band 70
        self.assertEqual(kinds(r), ["alert"])

    def test_hysteresis_steps_down_bands(self):
        rule = lvl_rule(hysteresis=3)
        r = run(rule, [91] * 4 + [88] * 4 + [86] * 4)       # 88 >= 87 stays 90; 86 -> band 85 (silent step down)
        self.assertEqual(r[-1][0].band, "85")
        self.assertEqual(kinds(r), ["alert"])

    def test_less_than_operator(self):
        rule = lvl_rule(when="<=", levels=[(20, "warning"), (10, "critical")], unit="%", for_s=30)
        r = run(rule, [50, 15, 15, 8, 8, 30, 30])
        self.assertEqual(kinds(r), ["alert", "band_up", "resolved"])

    def test_overrides_by_label(self):
        rule = lvl_rule(levels=[(70, "warning")], overrides=[{"match": {"h": "a"}, "levels": [(95, "critical")]}], for_s=30)
        r = run(rule, [80, 80, 96, 96])
        self.assertEqual(kinds(r), ["alert"])
        self.assertEqual([e for _, _, ev in r for e in ev if e.kind == "alert"][0].severity, "critical")

    def test_repeat_reminder(self):
        r = run(lvl_rule(repeat_s=120), [76] * 4 + [76] * 10)
        self.assertEqual(kinds(r), ["alert", "reminder", "reminder"][:len(kinds(r))])
        self.assertIn("reminder", kinds(r))

    def test_nan_is_ok(self):
        r = run(lvl_rule(), [float("nan")] * 3)
        self.assertEqual(kinds(r), [])


class StatesRules(unittest.TestCase):
    def test_states_alert_band_up_and_resolved(self):
        r = run(st_rule(for_s=60), [0, 1, 1, 2, 2, 2, 2, 0, 0, 0])
        self.assertEqual(kinds(r), ["alert", "band_up", "resolved"])

    def test_each_bad_change_is_a_message(self):
        r = run(st_rule(for_s=30), [1, 1, 2, 2, 1, 1, 0, 0])
        self.assertEqual(kinds(r), ["alert", "band_up", "band_up", "resolved"])

    def test_unknown_value_is_ok(self):
        r = run(st_rule(for_s=30), [1, 1, 7, 7])
        self.assertEqual(kinds(r), ["alert", "resolved"])

    def test_ranges(self):
        rule = st_rule(states=states([("4xx", "client", "warning"), ("5xx", "server", "critical")]), for_s=30)
        r = run(rule, [200, 404, 404, 418, 418, 503, 503])
        self.assertEqual(kinds(r), ["alert", "band_up"])          # 404 -> 418 is the same range: no message


class Absent(unittest.TestCase):
    def test_absent_in_pending_forgets(self):
        r = run(lvl_rule(), [76, 76, None, None])
        self.assertIsNone(r[-1][0])
        self.assertEqual(kinds(r), [])

    def test_nodata_then_recovery(self):
        r = run(lvl_rule(), [76] * 4 + [None] * 4 + [60] * 4)
        self.assertEqual(kinds(r), ["alert", "nodata", "resolved"])
        self.assertEqual(r[7][0].state, "nodata")

    def test_nodata_data_back_bad_is_silent(self):
        r = run(lvl_rule(), [76] * 4 + [None] * 4 + [76] * 3)
        self.assertEqual(kinds(r), ["alert", "nodata"])
        self.assertEqual(r[-1][0].state, "firing")

    def test_nodata_expire_closes_silently(self):
        r = run(lvl_rule(nodata_expire_s=300), [76] * 4 + [None] * 20)
        self.assertEqual(kinds(r), ["alert", "nodata"])
        self.assertIsNone(r[-1][0])
        self.assertTrue(any(e.kind == "nodata_closed" and e.quiet for _, _, ev in r for e in ev))

    def test_on_absent_resolve(self):
        r = run(lvl_rule(on_absent="resolve"), [76] * 4 + [None] * 4)
        self.assertEqual(kinds(r), ["alert", "resolved"])
        self.assertTrue([e for _, _, ev in r for e in ev if e.kind == "resolved"][0].vars["absent"])


class Flapping(unittest.TestCase):
    S = Settings(flap_window=600, flap_max=2, flap_mute=1800)

    def cyc(self, n):
        return ([76] * 2 + [60] * 2) * n

    def test_reopen_is_flapping_then_muted(self):
        rule = lvl_rule(for_s=60)
        r = run(rule, self.cyc(4), self.S)
        self.assertEqual(kinds(r)[:5], ["alert", "resolved", "flapping", "resolved", "flap_muted"])

    def test_muted_defers_resolved_and_releases_later(self):
        rule = lvl_rule(for_s=60)
        r = run(rule, self.cyc(3) + [76] * 2 + [60] * 2 + [60] * 70, self.S)
        ks = kinds(r)
        self.assertIn("flap_muted", ks)
        self.assertEqual(ks[-1], "resolved")                       # released after the mute ends
        self.assertEqual(ks.count("resolved"), 3)

    def test_after_window_a_new_failure_is_a_fresh_alert(self):
        rule = lvl_rule(for_s=60)
        r = run(rule, [76, 76, 60, 60] + [60] * 25 + [76, 76], self.S)
        self.assertEqual(kinds(r), ["alert", "resolved", "alert"])


class Baseline(unittest.TestCase):
    def test_quiet_entry_no_alert_no_resolved(self):
        r = run(lvl_rule(), [76] * 6 + [60] * 4, baseline_first=True)
        self.assertEqual(kinds(r), [])
        self.assertTrue(any(e.kind == "silenced" for _, _, ev in r for e in ev))

    def test_quiet_escalation_becomes_first_alert(self):
        r = run(lvl_rule(), [76] * 4 + [91] * 4 + [60] * 4, baseline_first=True)
        self.assertEqual(kinds(r), ["alert", "resolved"])

    def test_quiet_de_escalation_stays_silent(self):
        r = run(lvl_rule(), [91] * 4 + [76] * 4, baseline_first=True)
        self.assertEqual(kinds(r), [])

    def test_quiet_flag_only_on_first_evaluation(self):
        r = run(lvl_rule(), [60, 76, 76, 76, 76], baseline_first=False)
        self.assertEqual(kinds(r), ["alert"])


class Holds(unittest.TestCase):
    def test_inhibited_blocks_new_and_freezes_existing(self):
        r = run(lvl_rule(), [76] * 2 + [76] * 8, holds={i: "inhibited" for i in range(0, 10)})
        self.assertEqual(kinds(r), [])
        self.assertIsNone(r[-1][0])
        r = run(lvl_rule(), [76] * 4 + [None] * 10 + [76], holds={i: "inhibited" for i in range(4, 14)})
        self.assertEqual(kinds(r), ["alert"])
        self.assertEqual(r[-1][0].state, "firing")                  # no nodata while held

    def test_parent_pending_ignores_absent_only(self):
        r = run(lvl_rule(), [76] * 4 + [None] * 6, holds={i: "parent_pending" for i in range(4, 10)})
        self.assertEqual(kinds(r), ["alert"])
        self.assertEqual(r[-1][0].state, "firing")


class FlapCarry(unittest.TestCase):
    """Opus V2/V3: a RESOLVED owed because of a flap mute is never silently forgotten; episodes never overlap."""

    def test_episode_invariants_on_random_sequences(self):
        import random
        rnd = random.Random(4242)
        S = Settings(flap_window=600, flap_max=2, flap_mute=300)
        for case in range(4000):
            for_s = rnd.choice([30, 60, 90, 120])
            rule = lvl_rule(for_s=for_s, levels=[(70, "warning")])
            seq = [rnd.choice([60, 60, 76, 76, 76, None]) for _ in range(rnd.randint(8, 70))] + [60] * 40     # always end healthy
            r = run(rule, seq, S)
            open_ = False
            for _, _, ev in r:
                for e in ev:
                    if e.quiet:
                        continue
                    if e.kind in ("alert", "flapping", "flap_muted"):
                        self.assertFalse(open_, ("episode opened twice without a Resolved", case, seq))
                        open_ = True
                    elif e.kind == "resolved":
                        self.assertTrue(open_, ("Resolved without an announced episode", case, seq))
                        open_ = False
            self.assertFalse(open_, ("announced episode never resolved", case, for_s, seq))


class MuteReopen(unittest.TestCase):
    def test_reopen_after_a_long_ok_gap_inside_the_mute_stays_muted(self):
        vals = [90, 0, 90, 0, 90, 0, 90, 0] + [0] * 23 + [90, 90, 90, 0]       # mute from t=180, reopen at t=930 (gap > flap window)
        r = run(lvl_rule(for_s=30, levels=[(80, "warning")]), vals)
        loud = [(i, x.kind) for i, (_e, _k, ev) in enumerate(r) for x in ev if x.kind == "alert" and not x.quiet and i > 0]
        self.assertEqual(loud, [])                          # nothing is sent while the flap mute is active


class Regressions(unittest.TestCase):
    def test_override_escalation_uses_override_levels(self):
        from alm.statemachine import SEV_ORDER
        rule = lvl_rule(levels=[(75, "warning"), (90, "critical")], overrides=[{"match": {"h": "a"}, "levels": [(90, "warning"), (97, "critical")]}], for_s=30)
        r = run(rule, [91, 91, 98, 98])
        evs = [e for _, _, ev in r for e in ev if not e.quiet]
        self.assertEqual([(e.kind, e.severity) for e in evs], [("alert", "warning"), ("band_up", "critical")])

    def test_improving_carries_operator(self):
        rule = lvl_rule(when="<=", levels=[(20, "warning"), (10, "critical")], for_s=30, band_change="improving")
        r = run(rule, [5, 5, 15, 15])
        imp = [e for _, _, ev in r for e in ev if e.kind == "improving"][0]
        self.assertEqual(imp.vars["when"], "<=")


class Simulate(unittest.TestCase):
    def test_simulate_rows(self):
        rows = simulate(lvl_rule(), [60, 76, 76, 76, 76, 91, 91, 91, 91, None, None, None, None, 60, 60, 60, 60], 30,
                        route=lambda sev, ev: ["team"])
        msgs = [m for r in rows for m in r.messages]
        self.assertEqual(len(msgs), 4)
        self.assertTrue(msgs[0].startswith("⚠️ Warning: Disk used 76%"))
        self.assertIn("Critical", msgs[1])
        self.assertIn("No data", msgs[2])
        self.assertIn("Resolved", msgs[3])
        self.assertTrue(rows[1].state.startswith("pending"))


if __name__ == "__main__":
    unittest.main()
