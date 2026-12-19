"""Round 5 low-priority fixes: shared-log filter fails closed (service.logs), backup ordering by (stamp, n) (cli._backups_of)."""
from __future__ import annotations

import hashlib
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from alm import cli, config as cfgmod, service as s
from helpers import Env


class Round5(Env):
    def _log(self, c, text):
        lp = s.log_file(c, "supervisor")
        os.makedirs(os.path.dirname(lp), exist_ok=True)
        with open(lp, "w") as f:
            f.write(text)
        return [i["msg"] for i in s.logs(c, source="supervisor")]

    def _projects(self, *names):
        for n in names:
            os.makedirs(os.path.join(self.cdir, n), exist_ok=True)
            with open(os.path.join(self.cdir, n, "main.yml"), "w") as f:
                f.write("{}\n")
        with open(os.path.join(self.cdir, "projects.yml"), "w") as f:
            f.write("default: p\nprojects:\n  p: {enabled: true}\n" + "".join("  %s: {enabled: true}\n" % n for n in names))

    def test_unreadable_registry_keeps_only_current_project_lines(self):
        c = self.ctx()
        with open(os.path.join(self.cdir, "projects.yml"), "w") as f:
            f.write("projects: [unclosed\n")
        msgs = self._log(c, "2026-01-01 10:00:00,000 INFO sup engine p started\n"
                            "2026-01-01 10:00:01,000 INFO sup engine secretproj started\n"
                            "2026-01-01 10:00:02,000 INFO sup supervisor tick\n")
        self.assertEqual(len(msgs), 1)
        self.assertIn("engine p started", msgs[0])

    def test_short_name_project_filtered_when_explicit(self):
        self._projects("p1", "secretproj")
        c = self.ctx()
        msgs = self._log(c, "2026-01-01 10:00:00,000 INFO sup engine started project=p1 pid 5\n"
                            "2026-01-01 10:00:01,000 INFO sup engine [p1] reloaded\n"
                            "2026-01-01 10:00:02,000 INFO sup engine 'p1' crashed\n"
                            "2026-01-01 10:00:03,000 INFO sup engine secretproj started\n"
                            "2026-01-01 10:00:04,000 INFO sup supervisor tick p1x ok\n"
                            "2026-01-01 10:00:05,000 INFO sup engine p started\n")
        self.assertEqual(len(msgs), 2)
        self.assertTrue(any("tick" in m for m in msgs) and any("engine p started" in m for m in msgs))

    def test_backups_sorted_by_stamp_and_sequence(self):
        pd = os.path.join(self.tmp, "proj")
        bk = os.path.join(pd, ".backup")
        os.makedirs(bk)
        h = hashlib.sha1(cfgmod._rel(pd, os.path.join(pd, "x")).encode("utf-8")).hexdigest()[:6]
        names = ["x.20261219-100000.%s.2" % h, "x.20261219-100000.%s" % h, "x.20261219-090000.%s.10" % h,
                 "x.20261219-090000.%s.2" % h]
        for n in names:
            open(os.path.join(bk, n), "w").close()
        got = [os.path.basename(p) for p in cli._backups_of(pd, bk, "x")]
        self.assertEqual(got, [names[3], names[2], names[1], names[0]])      # oldest first; plain name sort would put .10 before .2


class NanOnTheWire(unittest.TestCase):
    """NaN/Inf samples are kept since round 5: no output channel may emit the invalid JSON token NaN."""

    def test_cli_json_dump_has_no_nan_token(self):
        import contextlib
        import io
        import json
        from types import SimpleNamespace
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.Out(SimpleNamespace(json=True)).dump({"value": float("nan"), "rows": [float("inf"), 1.5]})
        text = buf.getvalue()
        self.assertNotIn("NaN", text)
        self.assertNotIn("Infinity", text)
        self.assertEqual(json.loads(text, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c))), {"value": None, "rows": [None, 1.5]})

    def test_web_api_json_has_no_nan_token(self):
        from alm.web import app as webapp
        from alm.statemachine import json_safe
        self.assertIs(webapp.json_safe, json_safe)
        self.assertIsNone(json_safe({"v": float("nan")})["v"])

    # the preview duplicate-series collapse is covered by behaviour tests in test_fix_round6_service.py


if __name__ == "__main__":
    unittest.main()
