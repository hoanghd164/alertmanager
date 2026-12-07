"""Review 2026-12-07 fixes R9-R12, R25 and the notify LOW/MED items (stub channel, no network)."""
from __future__ import annotations

import io
import logging
import os
import stat
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from alm.channels import base as chbase  # noqa: E402
from alm.channels.base import Channel, SendResult  # noqa: E402
from alm.channels.telegram import TelegramChannel  # noqa: E402
from alm.notify import Notifier  # noqa: E402
from alm.util import FakeClock, atomic_write, scrub  # noqa: E402
from test_notify import ev, make_nc, make_rule, settings  # noqa: E402

FAKE_TOKEN = "123456789:ABCdefGHIjklMNOpqrSTUvwxYZ_0123456"


class StubChannel(Channel):
    type = "stub"
    script = []          # results popped per send()
    sent = []            # (text, max_wait)

    def split(self, text, form="text"):
        return text.split("|")

    def send(self, receiver_cfg, text, timeout=(5, 10), max_wait=None):
        StubChannel.sent.append((text, max_wait))
        return StubChannel.script.pop(0) if StubChannel.script else SendResult(True, "ok")


chbase.register("stub", StubChannel)


def stub_nc():
    nc = make_nc()
    nc.channels = {"st": {"type": "stub"}}
    nc.receivers = {"a": {"channel": "st", "chat_id": 1}, "b": {"channel": "st", "chat_id": 2}}
    nc.groups = {}
    nc.resolve = lambda n: [n] if n in nc.receivers else []
    return nc


class FakeStore(object):
    def __init__(self):
        self.rows, self.n, self.log = {}, 0, []

    def outbox_add(self, item):
        self.n += 1
        self.rows[self.n] = item.text
        self.log.append(("add", self.n))
        return self.n

    def outbox_del(self, oid):
        self.rows.pop(oid, None)
        self.log.append(("del", oid))

    def outbox_load(self, min_ts):
        return []


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        StubChannel.script, StubChannel.sent = [], []

    def mk(self, store=None, **msg):
        st = settings(**msg)
        return Notifier(stub_nc(), st, self.clock, store=store)


class TestChunks(Base):
    def test_resume_from_first_undelivered_chunk(self):
        n = self.mk()
        StubChannel.script = [SendResult(True), SendResult(False, "HTTP 500", retryable=True)]
        n.submit_text("p1|p2|p3", ["a"])
        n.drain_once()
        self.clock.advance(6)
        n.drain_once()
        self.assertEqual([t for t, _ in StubChannel.sent], ["p1", "p2", "p2", "p3"])
        self.assertEqual(n.stats()["sent"], 1)

    def test_non_retryable_failure_logs_lost_parts(self):
        n = self.mk()
        StubChannel.script = [SendResult(True), SendResult(False, "HTTP 400: bad", retryable=False)]
        n.submit_text("p1|p2|p3", ["a"])
        with self.assertLogs("alm.notify", "ERROR") as cm:
            n.drain_once()
        self.assertIn("LOST", cm.output[0])
        self.assertEqual(n.stats()["dropped"], 1)


class TestShutdown(Base):
    def test_retryable_failure_while_stopping_keeps_outbox_row(self):
        store = FakeStore()
        n = self.mk(store=store)
        StubChannel.script = [SendResult(False, "HTTP 500", retryable=True)]
        n.submit_text("x", ["a"])
        n._stop.set()
        n.drain_once()
        self.assertEqual(store.rows, {1: "x"})
        self.assertEqual(n.stats()["dropped"], 0)
        self.assertIn("kept in outbox", n.recent()[-1]["detail"])


class TestQueueOverflow(Base):
    def _fill(self, n, items):
        for kind, sev, text in items:
            n._enqueue(__import__("alm.notify", fromlist=["Item"]).Item("a", text, self.clock.now(), kind, "r", sev))

    def test_low_priority_evicted_first_and_row_deleted(self):
        store = FakeStore()
        n = self.mk(store=store, queue_max_size=2)
        self._fill(n, [("alert", "critical", "c1"), ("reminder", "warning", "rem")])
        self._fill(n, [("resolved", "", "res")])
        texts = [i.text for i in n._queue]
        self.assertEqual(texts, ["c1", "res"])
        self.assertEqual(n.stats()["dropped"], 1)
        self.assertEqual(sorted(store.rows.values()), ["c1", "res"])
        self.assertLess(store.log.index(("add", 3)), store.log.index(("del", 2)))   # incoming persisted before the drop

    def test_oldest_evicted_when_nothing_low(self):
        n = self.mk(queue_max_size=2)
        self._fill(n, [("alert", "critical", "c1"), ("alert", "critical", "c2"), ("alert", "critical", "c3")])
        self.assertEqual([i.text for i in n._queue], ["c2", "c3"])

    def test_low_incoming_dropped_when_queue_full_of_high(self):
        n = self.mk(queue_max_size=1)
        self._fill(n, [("alert", "critical", "c1"), ("reminder", "warning", "r")])
        self.assertEqual([i.text for i in n._queue], ["c1"])
        self.assertEqual(n.stats()["dropped"], 1)

    def test_outbox_add_outside_queue_lock(self):
        held = []

        class S(FakeStore):
            def outbox_add(s, item):
                held.append(n._cond._is_owned())
                return super().outbox_add(item)
        n = self.mk(store=S())
        n.submit_text("x", ["a"])
        self.assertEqual(held, [False])


class TestRetryAfter(Base):
    def test_retry_at_honours_retry_after(self):
        n = self.mk()
        StubChannel.script = [SendResult(False, "HTTP 429", retry_after=300.0, retryable=True)]
        n.submit_text("x", ["a"])
        n.drain_once()
        self.assertEqual(n._queue[0].retry_at - self.clock.now(), 300.0)


class TestBucket(Base):
    def test_burst_capped_at_10_and_per_chunk_charge(self):
        n = self.mk(per_chat_rate=60)
        for i in range(12):
            n.submit_text("m%d" % i, ["a"])
        self.assertEqual(n.drain_once(), 10)
        n2 = self.mk(per_chat_rate=4)
        n2.submit_text("a|b|c", ["a"])      # 3 chunks cost 3 tokens
        n2.submit_text("d", ["a"])
        n2.submit_text("e", ["a"])
        self.assertEqual(n2.drain_once(), 2)  # 4 tokens: 3 + 1, then paced


class TestSendTest(Base):
    def test_waits_for_pacing_and_caps_429(self):
        n = self.mk(per_chat_rate=2, send_msg=False)
        n.send_test("a", "1")
        n.send_test("a", "2")
        t0 = self.clock.now()
        res = n.send_test("a", "3")                       # bucket empty: waits 30s of (fake) clock
        self.assertTrue(res[0][1])
        self.assertGreaterEqual(self.clock.now() - t0, 29)
        self.assertTrue(all(mw == 10.0 for _, mw in StubChannel.sent))

    def test_rate_wait_over_30s_fails_fast(self):
        n = self.mk(per_chat_rate=1)
        n.send_test("a", "1")
        res = n.send_test("a", "2")                       # next token in 60s > 30s
        self.assertFalse(res[0][1])
        self.assertIn("rate limited", res[0][2])


class TestDigest(Base):
    def test_resolved_digest_generic_header_and_durations(self):
        n = Notifier(make_nc(), settings(), self.clock)
        r = make_rule()
        evs = [ev("resolved", sev="", vars={"duration_s": 60 * (i + 1)}, labels={"hostname": "h%d" % i}) for i in range(7)]
        for e in evs:
            e.receivers = ["ops-a"]
        n.submit(evs, r)
        out = []
        n.sink = out.append
        n.flush()
        self.assertEqual(len(out), 1)
        t = out[0].text
        self.assertIn("Severity: Resolved ✅ (7 items)", t)
        self.assertIn("Duration: 1m", t)
        self.assertEqual(t.count("Duration:"), 7)


class TestFlushOrder(Base):
    def test_same_series_order_kept(self):
        n = Notifier(make_nc(), settings(), self.clock)
        r = make_rule()
        a1 = ev("alert", "warning", labels={"hostname": "x"}, receivers=["ops-a"])
        res = ev("resolved", sev="", labels={"hostname": "x"}, receivers=["ops-a"])
        a2 = ev("alert", "warning", labels={"hostname": "x"}, receivers=["ops-a"])
        for e in (a1, res, a2):
            e.skey = "same"
        n.submit([a1, res, a2], r)
        out = []
        n.sink = out.append
        n.flush()
        self.assertEqual([i.kind for i in out], ["alert", "resolved", "alert"])

    def test_other_series_still_merge_and_group_order(self):
        n = Notifier(make_nc(), settings(), self.clock, )
        r = make_rule()
        es = []
        for k, sk in (("alert", "s1"), ("resolved", "s2"), ("alert", "s3")):
            e = ev(k, "warning" if k == "alert" else "", receivers=["ops-a"])
            e.skey = sk
            es.append(e)
        n.submit(es, r)
        out = []
        n.sink = out.append
        n.flush()
        self.assertEqual([i.kind for i in out], ["alert", "alert", "resolved"])   # alerts merged into the first group


class TestSubmitText(Base):
    def test_empty_resolve_warns(self):
        n = self.mk()
        with self.assertLogs("alm.notify", "WARNING") as cm:
            n.submit_text("x", ["ghost"])
        self.assertIn("ghost", cm.output[0])

    def test_resolved_for_removed_receiver_warns(self):
        n = self.mk()
        from alm.notify import Item
        n._enqueue(Item("gone", "r", self.clock.now(), "resolved"))
        with self.assertLogs("alm.notify", "WARNING") as cm:
            n.drain_once()
        self.assertTrue(any("Resolved notification" in m for m in cm.output))


class FakeResp(object):
    def __init__(self, code, body=None, text=""):
        self.status_code, self._b, self.text = code, body, text

    def json(self):
        if self._b is None:
            raise ValueError("no json")
        return self._b


class TestTelegramStrict(unittest.TestCase):
    def mk(self, responses):
        ch = TelegramChannel(settings(), lambda s: None)
        ch.bodies = []
        it = iter(responses)

        def post(cfg, method, body, timeout):
            ch.bodies.append(body)
            return next(it)
        ch._post = post
        return ch

    CFG = {"bot_token": FAKE_TOKEN, "chat_id": 5, "name": "r"}

    def test_200_non_json_is_retryable_failure(self):
        ch = self.mk([FakeResp(200, None, "<html>login</html>")] * 3)
        r = ch.send(self.CFG, "x")
        self.assertFalse(r.ok)
        self.assertTrue(r.retryable)
        self.assertEqual(len(ch.bodies), 3)

    def test_200_without_ok_true_not_success(self):
        ch = self.mk([FakeResp(200, {"result": {}})])
        self.assertFalse(ch.send(self.CFG, "x").ok)

    def test_get_me_non_json_no_exception(self):
        ch = self.mk([FakeResp(200, None)])
        r = ch.get_me(self.CFG)
        self.assertFalse(r.ok)
        ch2 = self.mk([FakeResp(200, ["x"])])
        self.assertFalse(ch2.get_me(self.CFG).ok)

    def test_407_408_retryable(self):
        for code in (407, 408):
            ch = self.mk([FakeResp(code, {"ok": False, "description": "x"})] * 3)
            r = ch.send(self.CFG, "x")
            self.assertTrue(r.retryable)
            self.assertEqual(len(ch.bodies), 3)

    def test_migrate_message(self):
        ch = self.mk([FakeResp(400, {"ok": False, "description": "Bad Request: group chat was upgraded to a supergroup chat",
                                     "parameters": {"migrate_to_chat_id": -100777}})])
        with self.assertLogs("alm.channels.telegram", "ERROR") as cm:
            r = ch.send(self.CFG, "x")
        self.assertFalse(r.retryable)
        self.assertIn("-100777", r.detail)
        self.assertIn("supergroup", cm.output[0])

    def test_parse_entities_retried_once_plain(self):
        ch = self.mk([FakeResp(400, {"ok": False, "description": "Bad Request: can't parse entities"}), FakeResp(200, {"ok": True})])
        r = ch.send(self.CFG, "a_b")
        self.assertTrue(r.ok)
        self.assertIn("parse_mode", ch.bodies[0])
        self.assertNotIn("parse_mode", ch.bodies[1])
        self.assertEqual(ch.bodies[1]["text"], "a_b")

    def test_429_retry_after_returned_uncapped_sleep_capped(self):
        slept = []
        ch = TelegramChannel(settings(), slept.append)
        ch._post = lambda *a: FakeResp(429, {"ok": False, "parameters": {"retry_after": 500}})
        r = ch.send(self.CFG, "x")
        self.assertEqual(r.retry_after, 500.0)
        self.assertTrue(all(s <= 60 for s in slept))
        ch2 = TelegramChannel(settings(), slept.append)
        ch2._post = lambda *a: FakeResp(429, {"ok": False, "parameters": {"retry_after": 500}})
        r2 = ch2.send(self.CFG, "x", max_wait=10)
        self.assertFalse(r2.ok)
        self.assertIn("429", r2.detail)


class TestLogScrub(unittest.TestCase):
    def test_handler_scrubs_exception_and_foreign_logger(self):
        buf = io.StringIO()
        h = logging.StreamHandler(buf)
        h.setFormatter(logging.Formatter("%(message)s"))
        lg = logging.getLogger("urllib3.fixc")
        lg.propagate = False
        lg.addHandler(h)
        lg.setLevel(logging.DEBUG)
        try:
            lg.debug("GET /bot%s/sendMessage", FAKE_TOKEN)
            try:
                raise RuntimeError("boom https://x/bot%s/y" % FAKE_TOKEN)
            except RuntimeError:
                lg.exception("failed")
        finally:
            lg.removeHandler(h)
        self.assertNotIn(FAKE_TOKEN, buf.getvalue())
        self.assertIn("boom", buf.getvalue())
        self.assertNotIn(FAKE_TOKEN, scrub("bot" + FAKE_TOKEN))


class TestAtomicWriteMode(unittest.TestCase):
    def test_mode_preserved_and_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.yml")
            atomic_write(p, "a")
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o644)
            os.chmod(p, 0o664)
            atomic_write(p, "b")
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o664)
            with open(p) as f:
                self.assertEqual(f.read(), "b")
            n = os.path.join(d, "notify.yml")
            atomic_write(n, "a")
            self.assertEqual(stat.S_IMODE(os.stat(n).st_mode), 0o600)
            s = os.path.join(d, "s")
            atomic_write(s, "a", mode=0o640)
            self.assertEqual(stat.S_IMODE(os.stat(s).st_mode), 0o640)


if __name__ == "__main__":
    unittest.main()
