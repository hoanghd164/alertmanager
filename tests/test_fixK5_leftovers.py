"""Leftovers of review round 3: expired-silence edit, masked URL credentials never written back, plain-string notify in the editor."""
from __future__ import annotations

import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from test_web import Base  # noqa: E402


class Leftovers(Base):
    def test_unchanged_until_of_expired_silence_can_be_edited(self):
        past = time.time() - 3600
        self.env.db.add_silence(7, ".*", {}, past, "old reason", "admin", now=past - 60)
        r = self.admin.put("/api/silences/7", json={"rule": ".*", "match": {}, "until": past, "reason": "new reason"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:300])
        # a changed until in the past is still refused
        r = self.admin.put("/api/silences/7", json={"rule": ".*", "match": {}, "until": past - 5, "reason": "x"})
        self.assertEqual(r.status_code, 400)

    def test_masked_url_credentials_are_never_written_back(self):
        r = self.admin.put("/api/settings", json={"patch": {"telegram_proxies": {"ipaddr": "http-proxy.local", "port": 3128}}})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:300])
        r = self.admin.put("/api/settings", json={"patch": {"telegram_proxies": {"ipaddr": "***:***@proxy.local"}}})
        self.assertEqual(r.status_code, 400)
        self.assertIn("masked", r.get_data(as_text=True))

    def test_editor_sends_plain_notify_string_without_critical(self):
        js = open(os.path.join(os.path.dirname(__file__), "..", "alm", "web", "static", "assets", "p-rules.js"), encoding="utf-8").read()
        self.assertIn("d.notify = nm['default'];", js)     # plain string when only a default was picked (see M11)


if __name__ == "__main__":
    unittest.main()
