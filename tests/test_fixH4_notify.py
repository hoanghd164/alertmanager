"""Second review fixes H4-1..H4-6 (stub channel, no network)."""
from __future__ import annotations

import logging
import os
import stat
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from alm.channels.base import SendResult  # noqa: E402
from alm.channels.telegram import TelegramChannel  # noqa: E402
from alm.notify import Item  # noqa: E402
from alm.util import ScrubFilter, atomic_write, scrub  # noqa: E402
from test_fixC_notify import Base, FakeStore, StubChannel  # noqa: E402


class PartsStore(FakeStore):
    def __init__(self):
        super().__init__()
        self.parts = []

    def outbox_set_parts(self, oid, parts, sig=None):
        self.parts.append((oid, parts, sig))


class OldStore(FakeStore):
    def __init__(self):
        super().__init__()
        self.parts = []

    def outbox_set_parts(self, oid, parts):
        self.parts.append((oid, parts))


class TestSplitSig(Base):
    def test_config_change_between_attempts_restarts_at_zero(self):
        store = PartsStore()
        n = self.mk(store=store)
        StubChannel.script = [SendResult(True), SendResult(False, "HTTP 500", retryable=True)]
        n.submit_text("p1|p2|p3", ["a"])
        n.drain_once()
        self.assertTrue(store.parts and store.parts[0][2])
        n.update_config(n.nc, n.settings)
        orig = StubChannel.split
        StubChannel.split = lambda self, text, form="text": text.split("|")
        try:
            n._queue[0].text = "q1|q2"           # different split (and chunk count)
            self.clock.advance(6)
            with self.assertLogs("alm.notify", "WARNING"):
                n.drain_once()
        finally:
            StubChannel.split = orig
        self.assertEqual([t for t, _ in StubChannel.sent][-2:], ["q1", "q2"])

    def test_restart_with_changed_form_and_legacy_row(self):
        store = OldStore()
        n = self.mk(store=store)
        n._queue.append(Item("a", "p1|p2", self.clock.now(), oid=5, sent_parts=1, sent_sig="deadbeef"))
        n.drain_once()
        self.assertEqual([t for t, _ in StubChannel.sent], ["p1", "p2"])
        n2 = self.mk()
        n2._queue.append(Item("a", "p1|p2", self.clock.now(), sent_parts=2))       # sent_parts >= total, no sig
        StubChannel.sent = []
        n2.drain_once()
        self.assertEqual([t for t, _ in StubChannel.sent], ["p1", "p2"])

    def test_same_split_still_resumes_after_load(self):
        n = self.mk()
        it = Item("a", "p1|p2|p3", self.clock.now(), sent_parts=1)
        it.sent_sig = n._split_sig(["p1", "p2", "p3"])
        n._queue.append(it)
        n.drain_once()
        self.assertEqual([t for t, _ in StubChannel.sent], ["p2", "p3"])


class TestAtomicWrite(unittest.TestCase):
    def test_secret_file_tightened_and_explicit_mode_applied(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, ".web_secret")
            open(p, "w").write("x")
            os.chmod(p, 0o644)
            atomic_write(p, "y")
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
            q = os.path.join(d, "plain.txt")
            open(q, "w").write("x")
            os.chmod(q, 0o600)
            atomic_write(q, "y", mode=0o640)
            self.assertEqual(stat.S_IMODE(os.stat(q).st_mode), 0o640)

    def test_symlink_updated_in_place(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "real"))
            tgt = os.path.join(d, "real", "f.txt")
            open(tgt, "w").write("old")
            lnk = os.path.join(d, "link.txt")
            os.symlink(tgt, lnk)
            atomic_write(lnk, "new")
            self.assertTrue(os.path.islink(lnk))
            self.assertEqual(open(tgt).read(), "new")


class TestLockAndTokens(Base):
    def test_db_delete_outside_lock_including_expiry(self):
        seen = []

        class S(FakeStore):
            def outbox_del(s, oid):
                seen.append(n._cond._is_owned())
                super().outbox_del(oid)

        store = S()
        n = self.mk(store=store)
        n._queue.append(Item("a", "x", self.clock.now() - 10 ** 6, oid=9))
        n.drain_once()
        n.submit_text("ok", ["a"])
        n.drain_once()
        self.assertEqual(len(seen), 2)
        self.assertFalse(any(seen))

    def test_tokens_refunded_for_undelivered_chunks(self):
        n = self.mk()
        n.per_chat_rate = 6.0
        StubChannel.script = [SendResult(False, "HTTP 429", retryable=True, retry_after=1)]
        n.submit_text("p1|p2|p3", ["a"])
        key = n._bucket_key(n._queue[0])
        n.drain_once()
        self.assertGreaterEqual(n._buckets[key][0], 5.9)      # cap 6, nothing delivered -> nothing charged


class TestScrub(unittest.TestCase):
    def test_url_credentials_masked_everywhere(self):
        self.assertEqual(scrub("via http://bob:s3cret@10.0.0.1:3128 failed"), "via http://bob:***@10.0.0.1:3128 failed")
        rec = logging.LogRecord("x", logging.ERROR, "f", 1, "proxy %s", ("socks5://u:pw@h:1",), None)
        ScrubFilter().filter(rec)
        self.assertNotIn("pw@", rec.msg)

    def test_proxy_credentials_registered(self):
        ch = TelegramChannel({})
        url = "http://bob:SuperSecretPw@10.0.0.1:3128"
        ch._proxies({"proxy": url})
        self.assertNotIn("SuperSecretPw", scrub(Exception("ProxyError for " + url + " boom")))


class TestStop(Base):
    def test_stop_does_not_wait_for_future_retry(self):
        n = self.mk()
        StubChannel.script = [SendResult(False, "HTTP 500", retryable=True)]
        n.submit_text("x", ["a"])
        n.drain_once()                            # now scheduled 5 s ahead
        th = threading.Thread(target=lambda: None)
        th.start()
        n._threads = [th]
        t0 = time.monotonic()
        n.stop(timeout=5.0)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(len(n._queue), 1)

    def test_start_clears_stop_and_sleep_observes_stop(self):
        n = self.mk()
        n._stop.set()
        n.start(workers=1)
        self.assertFalse(n._stop.is_set())
        n.stop(timeout=1.0)
        slept = []
        n.clock.sleep = lambda s: slept.append(s)
        n._stop.set()
        n._sleep(100)
        self.assertEqual(slept, [])


if __name__ == "__main__":
    unittest.main()
