"""Review round 4 leftovers: masked secrets in lists, URL-safe path redaction, bare cred false positives, logs -f tail, silence 404."""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

from alm import cli, service  # noqa: E402
from alm.web import app as webapp  # noqa: E402
from test_cli import CliEnv  # noqa: E402
from test_web import Base  # noqa: E402


class M16(Base):
    def test_masked_in_lists_refused(self):
        for patch in ({"telegram_proxies": {"ipaddr": ["http://***:***@h:1"]}}, {"x": [{"api_key": "abc...wxyz"}]}):
            r = self.admin.put("/api/settings", json={"patch": patch})
            self.assertEqual(r.status_code, 400, r.get_data(as_text=True)[:200])


class M17M18(unittest.TestCase):
    def test_urls_untouched(self):
        for s in ("GET http://prom:9090/api/v1/query", "https://prom.example.com/metrics/x", "socks5://u:p@h"):
            self.assertEqual(webapp._redact_paths(s), s.replace("u:p@h", "u:p@h"))
        self.assertEqual(webapp._redact_paths("open /etc/alm/p.sqlite failed"), "open p.sqlite failed")

    def test_bare_false_positives(self):
        for s in ("at 12:30@node", "lbl=cpu:5@x"):
            self.assertEqual(webapp._mask_creds(s), s)
        self.assertEqual(webapp._mask_creds("use bob:s3cretpw@host"), "use ***:***@host")


class M19(CliEnv):
    def test_last_record_flushed_at_timeout(self):
        path = os.path.join(self.tmp, "y.log")
        open(path, "w").write("")
        n = {"i": 0}

        def fake_sleep(_):
            if n["i"] == 0:
                with open(path, "a") as f:
                    f.write("2026-12-07 10:00:00 ERROR a lastrec\n2026-12-07 10:00:01 ERROR a tailnonl")
            n["i"] += 1
        with mock.patch.object(service, "log_file", lambda c, s: path), mock.patch.object(cli.time, "sleep", fake_sleep):
            rc, out, err = self.run_cli("logs", "-f", "--timeout", "1")
        self.assertEqual(rc, 0, err)
        self.assertIn("lastrec", out)
        self.assertIn("tailnonl", out)


class M20(Base):
    def test_put_missing_silence_is_404(self):
        r = self.admin.put("/api/silences/999", json={"rule": ".*", "match": {}, "reason": "x"})
        self.assertEqual(r.status_code, 404, r.get_data(as_text=True)[:200])


if __name__ == "__main__":
    unittest.main()
