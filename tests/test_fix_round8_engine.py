"""Round 8, engine side: supersede only after a successful submit (TB-1), stale band retry (THAP-1), history row flag (THAP-2),
and a deterministic model-based fuzz of the durable retry list (I1..I5)."""
from __future__ import annotations

import json
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from alm import engine as engmod  # noqa: E402
from test_engine import Base, disk  # noqa: E402

OPEN = ("alert", "band_up", "flapping", "flap_muted", "improving", "reminder", "nodata")


class Round8(Base):
    def _setup(self, fail=()):
        self.eng.rules_by_id["disk"].for_s = 0
        real = self.eng.notifier.submit
        self.st = {"fail": tuple(fail)}
        self.got = []

        def sub(events, rule):
            if events[0].kind in self.st["fail"] or "all" in self.st["fail"]:
                raise RuntimeError("down")
            real(events, rule)
            self.got.extend(e.kind for e in events)
        self.eng.notifier.submit = sub

    def _rows(self):
        return len(self.db.recent_events(kind="alert", limit=500)) + len(self.db.recent_events(kind="flapping", limit=500))

    def test_failed_newer_alert_keeps_owed_resolved(self):                             # TB-1
        self._setup()
        self.set("G1", "disk_used", [disk("a", 95)]); self.tick(1)
        self.st["fail"] = ("all",)
        self.set("G1", "disk_used", [disk("a", 10)]); self.tick(1)       # Resolved fails -> retry list
        self.assertEqual([r["ev"].kind for r in self.eng._retry_events], ["resolved"])
        self.set("G1", "disk_used", [disk("a", 95)]); self.tick(1)       # reopen: its submit fails too
        self.assertIn("resolved", [r["ev"].kind for r in self.eng._retry_events])
        self.st["fail"] = ()
        self.set("G1", "disk_used", [disk("a", 10)]); self.tick(60)
        self.assertEqual(self.got[-1], "resolved")

    def test_failed_resolved_replaces_older_retry_and_keeps_counter(self):            # TB-1
        self._setup(fail=("all",))
        self.eng.rules_by_id["disk"].for_s = 0
        rule = self.eng.rules_by_id["disk"]
        from alm.events import Event
        from alm.statemachine import Entry
        old = Event(kind="band_up", rule_id="disk", grp="G1", skey="s1", severity="warning", value=95.0, labels={"host": "a"}, ts=1.0)
        self.eng._retry_events = [{"at": self.clock.now(), "rule": "disk", "grp": "G1", "ev": old}]
        new = Event(kind="resolved", rule_id="disk", grp="G1", skey="s1", severity="warning", labels={"host": "a"}, ts=2.0)
        self.eng._dispatch(rule, "G1", Entry("disk", "G1", "s1", {"host": "a"}), [new], self.clock.now())
        self.assertEqual([r["ev"].kind for r in self.eng._retry_events], ["resolved"])
        self.assertEqual(self.eng._submit_fail.get(("disk", "G1", "s1")), 1)

    def test_alert_failed_then_recovered_next_episode_has_history_row(self):          # THAP-2 case A
        self._setup(fail=("alert",))
        self.set("G1", "disk_used", [disk("a", 95)]); self.tick(1)
        self.set("G1", "disk_used", [disk("a", 10)]); self.tick(1)       # recovers before _unswallow: entry gone silently
        self.assertEqual(self.eng._submit_fail, {})
        self.st["fail"] = ()
        n0 = self._rows()
        self.set("G1", "disk_used", [disk("a", 95)]); self.tick(2)
        self.assertEqual(self._rows() - n0, 1)

    def test_nodata_failed_stale_key_does_not_hide_next_alert_row(self):              # THAP-2 case B
        self._setup(fail=("nodata",))
        self.set("G1", "disk_used", [disk("a", 95)]); self.tick(1)
        self.set("G1", "disk_used", []); self.tick(1)
        self.st["fail"] = ()
        self.eng.entries[("disk", "G1")].clear()
        n0 = self._rows()
        self.set("G1", "disk_used", [disk("a", 95)]); self.tick(2)
        self.assertEqual(self._rows() - n0, 1)

    def test_reminder_failed_send_resolved_false_next_alert_row(self):                # THAP-2 case C
        self._setup(fail=("reminder",))
        r = self.eng.rules_by_id["disk"]; r.repeat_s = 30; r.send_resolved = False
        self.set("G1", "disk_used", [disk("a", 95)]); self.tick(3)
        self.st["fail"] = ()
        self.set("G1", "disk_used", [disk("a", 10)]); self.tick(30)
        n0 = self._rows()
        self.set("G1", "disk_used", [disk("a", 95)]); self.tick(2)
        self.assertEqual(self._rows() - n0, 1)

    def test_counter_cleared_after_successful_retry_so_next_failure_is_logged(self):  # M9
        self._setup()
        self.set("G1", "disk_used", [disk("a", 95)]); self.tick(1)
        self.st["fail"] = ("resolved",)
        self.set("G1", "disk_used", [disk("a", 10)]); self.tick(1)       # Resolved fails twice -> retry list, counter 1
        self.st["fail"] = ()
        self.tick(5)                                                       # retry delivered, counter must be cleared
        self.assertEqual(self.eng._retry_events, [])
        self.assertEqual(self.eng._submit_fail, {})
        self.st["fail"] = ("alert", "flapping")                            # a quick reopen is reported as flapping
        def queued():
            return [r for r in self.db.recent_events(kind="rule_error", limit=500) if "could not be queued" in str(r)]
        n0 = len(queued())
        self.set("G1", "disk_used", [disk("a", 95)]); self.tick(1)       # first failure of the new episode
        self.assertEqual(len(queued()) - n0, 1)

    def test_resubmitted_alert_gets_no_second_history_row(self):                       # THAP-2: the re-emit itself is skipped
        self._setup(fail=("alert",))
        self.set("G1", "disk_used", [disk("a", 95)]); self.tick(1)
        n0 = self._rows()
        self.assertEqual(n0, 1)
        self.st["fail"] = ()
        self.tick(2)                                                       # _unswallow re-emits the alert, it is delivered
        self.assertIn("alert", self.got)
        self.assertEqual(self._rows(), n0)


class Fuzz(Base):
    """Fixed seeds, no wall-clock sleeps. I1/I2 last delivered message is not an open one after healing (TTL-jump runs excluded: loss by
    design); I3 no duplicate delivery; I4 saved retry list == memory; I5 cap and TTL respected, retry list empty after heal."""
    RUNS = 90          # ~0.35 s per run on a Mac; 300 runs (same seed) were clean too but take ~100 s
    SEED = 8           # chosen so that the supersede-before-submit mutation is caught within RUNS (seeds 8, 9, 11, 12, 13 do)

    def runTest(self):
        pass

    def _hook(self):
        eng = self.eng
        real = eng.notifier.submit
        ctx = {"in_retry": False}
        orig_rr = eng._run_retry

        def rr():
            ctx["in_retry"] = True
            try:
                orig_rr()
            finally:
                ctx["in_retry"] = False
        eng._run_retry = rr

        def sub(events, rule):
            m = self.mode
            if m == "fail" or (m == "retry_fail" and ctx["in_retry"]) or (m == "disp_fail" and not ctx["in_retry"]):
                raise RuntimeError("down")
            real(events, rule)
            for ev in events:
                if not ev.quiet:
                    self.deliv.append((ev.kind, (ev.kind, ev.skey, round(ev.ts or 0, 3), ev.value)))
        eng.notifier.submit = sub

    def _check_meta(self, bad, where):
        raw = self.db.get_meta(engmod.RETRY_META)
        saved = [(d["ev"]["kind"], d["ev"]["skey"], d["at"]) for d in (json.loads(raw) if raw else [])]
        mem = [(r["ev"].kind, r["ev"].skey, r["at"]) for r in self.eng._retry_events]
        if saved != mem:
            bad.append("I4 meta!=memory %s" % where)
        if len(mem) > engmod.RETRY_CAP:
            bad.append("I5 cap")

    def _one(self, rnd):
        bad = []
        self.deliv, self.mode = [], "ok"
        for_s, rep = rnd.choice([0, 60]), rnd.choice([0, 60])

        def apply_rule():
            rr = self.eng.rules_by_id["disk"]
            rr.for_s = for_s
            rr.repeat_s = rep
        apply_rule()
        self._hook()
        silenced = paused = ttl_jump = False
        trace = []
        for i in range(rnd.randint(3, 12)):
            a = {"val": rnd.choice([None, 10, 10, 80, 95, 95]), "mode": rnd.choice(["ok", "ok", "fail", "fail", "retry_fail", "disp_fail"])}
            x = rnd.random()
            if x < 0.1:
                a["sil"] = not silenced
            elif x < 0.2:
                a["pause"] = not paused
            elif x < 0.27:
                a["restart"] = 1
            elif x < 0.31:
                a["ttl"] = 1
            trace.append(a)
            if "sil" in a:
                silenced = a["sil"]
                if silenced:
                    self.db.add_silence("s-1", "disk", {"host": "a"}, self.clock.now() + 36000, "m", "t")
                else:
                    self.db.delete_silence("s-1")
                self.eng._sil_loaded = 0
            if "pause" in a:
                paused = a["pause"]
                self.eng.paused = paused
                self.db.set_meta("paused", "1" if paused else "0")
            if "restart" in a:
                self.build(keep_ds=True)
                apply_rule()
                self._hook()
                self.eng._sil_loaded = 0
            if "ttl" in a:
                self.clock.advance(1000)
                ttl_jump = True
            self.mode = a["mode"]
            self.set("G1", "disk_used", [] if a["val"] is None else [disk("a", a["val"])])
            t0, ttl = self.clock.now(), self.eng._retry_ttl()
            self.tick(1)
            self._check_meta(bad, "tick")
            if any(t0 - r["at"] > ttl for r in self.eng._retry_events):
                bad.append("I5 expired kept")
        self.mode = "ok"
        if silenced:
            self.db.delete_silence("s-1")
            self.eng._sil_loaded = 0
        self.eng.paused = False
        self.db.set_meta("paused", "0")
        self.set("G1", "disk_used", [disk("a", 10)])
        self.tick(110)
        self._check_meta(bad, "heal")
        keys = [k for _, k in self.deliv]
        if len(keys) != len(set(keys)):
            bad.append("I3 duplicate delivery")
        if self.deliv and self.deliv[-1][0] in OPEN and not ttl_jump:
            bad.append("I1/I2 last delivered %s after heal" % self.deliv[-1][0])
        if self.eng._retry_events:
            bad.append("I5 retry list not empty after heal")
        if any(self.eng.entries.get(("disk", "G1"), {}).values()):
            bad.append("entry survives heal")
        return bad, trace

    def test_fuzz_retry_invariants(self):
        rnd = random.Random(self.SEED)
        failures = []
        for n in range(self.RUNS):
            self.setUp()
            try:
                bad, trace = self._one(rnd)
                if bad:
                    failures.append((n, bad, trace))
            finally:
                self.tearDown()
        self.assertEqual(failures[:2], [])


if __name__ == "__main__":
    unittest.main()
