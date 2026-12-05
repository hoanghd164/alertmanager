"""Supervisor logic with fake child processes and a manual clock (no real processes, no sleeping)."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest

from alm import supervisor as sv


class FakeProc(object):
    _pid = 1000

    def __init__(self):
        FakeProc._pid += 1
        self.pid = FakeProc._pid
        self.rc = None
        self.terminated = self.killed = False

    def poll(self):
        return self.rc

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True
        self.rc = -9

    def wait(self, t=None):
        return self.rc


class SupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-sup-")
        os.makedirs(os.path.join(self.tmp, "config"))
        self.t = [1000.0]
        self.procs = []
        self.hb = {}
        self.write_registry({"a": True, "b": True, "c": False})
        self.sup = sv.Supervisor(base=self.tmp, spawn=self.spawn, clock=lambda: self.t[0], sleep=lambda s: self.advance(s),
                                 hb_reader=lambda n: self.hb.get(n))
        for n in ("a", "b", "c"):
            os.makedirs(os.path.join(self.tmp, "config", n))
            with open(os.path.join(self.tmp, "config", n, "main.yml"), "w") as f:
                f.write("default: {}\n")
        self.write_registry({"a": True, "b": True, "c": False})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_registry(self, enabled):
        with open(os.path.join(self.tmp, "config", "projects.yml"), "w") as f:
            f.write("default: a\nprojects:\n" + "".join("  %s: {enabled: %s}\n" % (k, str(v).lower()) for k, v in enabled.items()))

    def advance(self, s):
        self.t[0] += s

    def spawn(self, name):
        p = FakeProc()
        p.name = name
        self.procs.append(p)
        return p

    def alive(self, name):
        return [p for p in self.procs if p.name == name and p.rc is None]

    def test_one_child_per_enabled_project_only(self):
        self.sup.step()
        self.assertEqual(sorted(p.name for p in self.procs), ["a", "b"])
        self.sup.step()
        self.assertEqual(len(self.procs), 2)                         # no duplicate spawn

    def test_restart_with_doubling_backoff_capped_at_60(self):
        self.write_registry({"a": True})
        waits = []
        for _ in range(7):
            self.sup.step()
            p = self.alive("a")[0]
            p.rc = 1
            t0 = self.t[0]
            self.sup.step()                                          # notices the exit
            while not self.alive("a"):
                self.advance(1)
                self.sup.step()
            waits.append(round(self.t[0] - t0))
        self.assertEqual(waits, [5, 10, 20, 40, 60, 60, 60])

    def test_backoff_resets_after_stable_run(self):
        self.write_registry({"a": True})
        for _ in range(3):
            self.sup.step()
            self.alive("a")[0].rc = 1
            self.sup.step()
            self.advance(70)
        self.sup.step()
        self.advance(sv.STABLE_AFTER + 1)
        self.alive("a")[0].rc = 1
        self.sup.step()
        self.assertEqual(self.sup.children["a"].next_start - self.t[0], sv.BACKOFF_MIN)

    def test_hot_reload_start_and_stop(self):
        self.sup.step()
        self.write_registry({"a": True, "b": False, "c": True})
        self.sup.step()
        self.assertTrue(self.alive("c"))
        b = [p for p in self.procs if p.name == "b"][0]
        self.assertTrue(b.terminated)
        self.advance(sv.KILL_AFTER + 1)
        self.sup.step()
        self.assertTrue(b.killed)                                    # did not obey SIGTERM within 15 s
        self.sup.step()
        self.assertNotIn("b", self.sup.children)
        self.assertEqual(len([p for p in self.procs if p.name == "b"]), 1)    # never restarted

    def test_hung_engine_restarted(self):
        self.write_registry({"a": True})
        self.sup.step()
        p = self.alive("a")[0]
        self.advance(sv.START_GRACE + 1)
        self.hb["a"] = (30.0, 30.0)
        self.sup.step()
        self.assertFalse(p.terminated)                               # healthy heartbeat
        self.hb["a"] = (500.0, 30.0)
        self.sup.step()
        self.assertTrue(p.terminated)
        p.rc = -15
        self.sup.step()
        self.advance(6)
        self.hb.pop("a")
        self.sup.step()
        self.assertEqual(len(self.alive("a")), 1)
        self.assertEqual(len([x for x in self.procs if x.name == "a"]), 2)

    def test_hung_threshold_scales_with_interval(self):
        self.write_registry({"a": True})
        self.sup.step()
        p = self.alive("a")[0]
        self.advance(sv.START_GRACE + 1)
        self.hb["a"] = (200.0, 60.0)                                 # 5 x 60 = 300 s allowed
        self.sup.step()
        self.assertFalse(p.terminated)
        self.hb["a"] = (301.0, 60.0)
        self.sup.step()
        self.assertTrue(p.terminated)

    def test_no_hung_check_during_start_grace(self):
        self.write_registry({"a": True})
        self.sup.step()
        self.hb["a"] = (9999.0, 30.0)
        self.sup.step()
        self.assertFalse(self.alive("a")[0].terminated)

    def test_stop_all_sigterm_then_kill(self):
        self.sup.step()
        stubborn = self.alive("a")[0]
        polite = self.alive("b")[0]
        orig = polite.terminate
        polite.terminate = lambda: (orig(), setattr(polite, "rc", 0))
        self.sup.stop_all()
        self.assertTrue(stubborn.terminated and stubborn.killed)
        self.assertTrue(polite.terminated and not polite.killed)

    def test_heartbeat_file(self):
        self.sup.step()
        with open(os.path.join(self.tmp, "db", "supervisor.json")) as f:
            d = json.load(f)
        self.assertEqual(sorted(d["children"]), ["a", "b"])
        self.assertEqual(d["pid"], os.getpid())
        self.assertEqual(d["ts"], self.t[0])

    def test_spawn_failure_is_retried_with_backoff(self):
        self.write_registry({"a": True})
        n = {"c": 0}

        def bad(name):
            n["c"] += 1
            raise OSError("no fork")
        self.sup.spawn = bad
        self.sup.step()
        self.sup.step()
        self.assertEqual(n["c"], 1)                                  # not retried immediately
        self.advance(6)
        self.sup.step()
        self.assertEqual(n["c"], 2)

    def test_unreadable_registry_keeps_children(self):
        self.sup.step()
        with open(os.path.join(self.tmp, "config", "projects.yml"), "w") as f:
            f.write("projects: [unclosed\n")
        self.sup.step()
        self.assertEqual(len(self.alive("a")), 1)


if __name__ == "__main__":
    unittest.main()
