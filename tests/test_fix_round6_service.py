"""Round 6: service.logs fails closed on a missing/empty registry, rule preview NaN handling, NaN/Inf never on the web wire."""
from __future__ import annotations

import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

from alm import service as s
from helpers import Env

LINES = ("2026-01-01 10:00:00,000 INFO sup engine p started\n"
         "2026-01-01 10:00:01,000 INFO sup engine secretproj started\n"
         "2026-01-01 10:00:02,000 INFO sup supervisor tick\n")


class LogsFailClosed(Env):
    def _log(self, c):
        lp = s.log_file(c, "supervisor")
        os.makedirs(os.path.dirname(lp), exist_ok=True)
        with open(lp, "w") as f:
            f.write(LINES)
        return [i["msg"] for i in s.logs(c, source="supervisor")]

    def test_missing_registry_keeps_only_current_project_lines(self):
        os.remove(os.path.join(self.cdir, "projects.yml"))
        msgs = self._log(self.ctx())
        self.assertEqual(len(msgs), 1)
        self.assertIn("engine p started", msgs[0])

    def test_empty_registry_keeps_only_current_project_lines(self):
        # the registry lists no project the loader keeps (here: the project dir has lost main.yml)
        os.remove(os.path.join(self.pdir, "main.yml"))
        msgs = self._log(self.ctx())
        self.assertEqual(len(msgs), 1)
        self.assertIn("engine p started", msgs[0])

    def test_healthy_single_project_registry_keeps_ordinary_lines(self):
        msgs = self._log(self.ctx())
        self.assertEqual(len(msgs), 3)


class PreviewNan(Env):
    def _preview(self, series, limit=50):
        res = SimpleNamespace(series=series, endpoint="e", truncated=False)
        with mock.patch.object(s, "_live_fetch", return_value=("G1", res, 1.0)):
            return s.rule_test(self.ctx(), "disk", group="G1", limit=limit)

    def test_collapse_keeps_real_value_over_nan_replica(self):
        nan, lab = float("nan"), {"host": "a"}
        for series in ([(lab, nan), (lab, 95.0)], [(lab, 95.0), (lab, nan)]):
            r = self._preview(series)
            self.assertEqual(r["series_count"], 1)
            self.assertEqual(r["rows"][0]["value"], 95.0)

    def test_collapse_treats_inf_as_a_normal_value(self):
        lab = {"host": "a"}
        r = self._preview([(lab, 95.0), (lab, float("inf"))])
        self.assertEqual(r["rows"][0]["value"], float("inf"))

    def test_nan_rows_sort_last(self):
        nan = float("nan")
        r = self._preview([({"host": "n"}, nan), ({"host": "a"}, 75.0), ({"host": "b"}, 95.0), ({"host": "m"}, nan)])
        hosts = [x["labels"]["host"] for x in r["rows"]]
        self.assertEqual(hosts[:2], ["b", "a"])
        self.assertEqual(sorted(hosts[2:]), ["m", "n"])


    def test_nan_sorts_after_negative_finite_only_by_the_nan_term(self):
        # NaN rows are "ok" like the finite -5 row (a NaN is never a band); without the isnan term NaN would map to 0.0 and sort
        # BEFORE -5 (key -v = 5 > 0.0). Rows that fire cannot hold a NaN, so ok rows are the only place this term decides.
        nan = float("nan")
        r = self._preview([({"host": "n"}, nan), ({"host": "neg"}, -5.0), ({"host": "m"}, nan)])
        hosts = [x["labels"]["host"] for x in r["rows"]]
        self.assertEqual(hosts[0], "neg")
        self.assertEqual(sorted(hosts[1:]), ["m", "n"])


class WebWire(unittest.TestCase):
    def test_api_response_has_no_nan_or_infinity_token(self):
        from alm import auth
        from alm.web import app as webapp
        from helpers_web import ADMIN_PW, Client, Env as WEnv
        auth.THROTTLE.reset()
        env = WEnv()
        try:
            app = webapp.create_app(base=env.base)
            admin = Client(app, "admin", ADMIN_PW)
            with mock.patch.object(s, "status", return_value={"v": float("nan"), "w": float("inf")}):
                r = admin.get("/api/status")
            self.assertEqual(r.status_code, 200)

            def strict(c):
                raise ValueError(c)
            self.assertEqual(json.loads(r.get_data(as_text=True), parse_constant=strict), {"v": None, "w": None})
        finally:
            env.close()


if __name__ == "__main__":
    unittest.main()
