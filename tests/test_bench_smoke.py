"""End-to-end smoke of the bench tooling: gen_project + fake farm + fake telegram + real engine, tiny scale (< 30 s)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BENCH = os.path.join(ROOT, "bench")


def _alive_with(marker):
    try:
        out = subprocess.run(["ps", "-axo", "command"], stdout=subprocess.PIPE, universal_newlines=True).stdout
    except (OSError, PermissionError):               # restricted sandboxes forbid ps: nothing to check there
        return []
    return [ln for ln in out.splitlines() if marker in ln and "ps -axo" not in ln]


class BenchSmoke(unittest.TestCase):
    def test_end_to_end(self):
        sys.path.insert(0, BENCH)
        try:
            import run_bench
        finally:
            sys.path.pop(0)
        fd, jp = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        try:
            cmd = [sys.executable, os.path.join(BENCH, "run_bench.py"), "--groups", "2", "--replicas", "3", "--rules", "12", "--total-series", "200",
                   "--loops", "6", "--duration", "25", "--interval", "1", "--warmup", "1", "--workers", "4", "--json-out", jp, "--quiet",
                   "--ceph-only-leader", "--rotate", "2"]
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=28)
            self.assertEqual(p.returncode, 0, p.stderr[-2000:])
            with open(jp) as f:
                r = json.load(f)
        finally:
            os.unlink(jp)
        self.assertEqual(r["loops_total"], 6)
        self.assertEqual(r["failed_queries_total"], 0)
        self.assertGreater(r["series_per_loop"]["max"], 50)
        self.assertGreater(r["cpu"]["farm_requests"], 10)
        self.assertGreater(r["loop_duration_s"]["max"], 0)
        for k in ("fetch", "evaluate", "persist", "notify_flush"):
            self.assertIn(k, r["phases_s"])
        # no leftover processes / ports
        self.assertEqual(_alive_with(r["project"]["dir"]), [])
        for i in range(r["ports"]["n"]):
            self.assertTrue(run_bench.port_free(r["ports"]["base"] + i), "port %d still bound" % (r["ports"]["base"] + i))

    def test_gen_project_lints_clean(self):
        sys.path.insert(0, ROOT)
        sys.path.insert(0, BENCH)
        try:
            import gen_project
            from alm import config as cfgmod
        finally:
            sys.path.pop(0)
            sys.path.pop(0)
        d = tempfile.mkdtemp(prefix="alm-gen-")
        info = gen_project.generate(d, groups=3, replicas=3, rules=40, total_series=3000, base_port=19500, tg_port=19590)
        proj = cfgmod.load_project(d)
        errs, _ = cfgmod.lint(proj)
        self.assertEqual(errs, [])
        self.assertEqual(len(proj.rules), 40)
        self.assertEqual(len(proj.datasources), 3)
        self.assertTrue(abs(info["series_per_loop_all_due"] - 3000) < 600)


if __name__ == "__main__":
    unittest.main()
