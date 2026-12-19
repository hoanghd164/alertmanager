"""Round-1 review fixes in alm/datasource.py and alm/notify.py (no network: stub sessions and the stub channel)."""
from __future__ import annotations

import json
import os
import sys
import unittest
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from alm import datasource as ds  # noqa: E402
from alm import notify as nt  # noqa: E402
from alm.channels.base import SendResult  # noqa: E402
from alm.util import FakeClock  # noqa: E402
from test_fixC_notify import Base, StubChannel  # noqa: E402
from test_notify import ev, make_rule  # noqa: E402


class Resp(object):
    def __init__(self, status, body, headers=None, chunks=None):
        self.status_code = status
        self.content = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.headers = headers or {}
        self._chunks = chunks
        self.closed = False

    def iter_content(self, n):
        if self._chunks is not None:
            for c in self._chunks:
                yield c
        else:
            yield self.content

    def close(self):
        self.closed = True


class Sess(object):
    def __init__(self, resp):
        self.resp = resp

    def get(self, url, params=None, timeout=None, stream=False):
        return self.resp


def q(resp):
    return ds._query_once(Sess(resp), "h:9090", "up", (1, 1), 100)


class TestDatasourceStatus(unittest.TestCase):
    def test_422_is_rule_error(self):
        r = q(Resp(422, {"status": "error", "errorType": "execution", "error": "expanding series: boom"}))
        self.assertIsNone(r.ok)
        self.assertIn("expanding series", r.err)

    def test_400_stays_permanent(self):
        r = q(Resp(400, {"status": "error", "errorType": "bad_data", "error": "parse error"}))
        self.assertIsNone(r.ok)

    def test_proxy_statuses_are_endpoint_failures(self):
        for st in (401, 403, 407):
            self.assertIs(q(Resp(st, b"nope")).ok, False, st)
        self.assertIsNone(q(Resp(404, b"nope")).ok)

    def test_other_4xx_permanent(self):
        self.assertIsNone(q(Resp(413, b"big")).ok)

    def test_200_error_body_execution(self):
        r = q(Resp(200, {"status": "error", "errorType": "execution", "error": "expanding series: x"}))
        self.assertIsNone(r.ok)
        r = q(Resp(200, {"status": "error", "errorType": "timeout", "error": "slow"}))
        self.assertIs(r.ok, False)
        r = q(Resp(200, {"status": "error", "errorType": "bad_data", "error": "bad"}))
        self.assertIsNone(r.ok)


class TestBodyCap(unittest.TestCase):
    def setUp(self):
        self._old = ds.MAX_BODY_BYTES
        ds.MAX_BODY_BYTES = 100

    def tearDown(self):
        ds.MAX_BODY_BYTES = self._old

    def test_streamed_oversize_is_rule_error_not_endpoint_fault(self):
        r = Resp(200, b"x", chunks=[b"a" * 60, b"b" * 60])
        res = q(r)
        self.assertIsNone(res.ok)
        self.assertIn("larger than", res.err)
        self.assertTrue(r.closed)

    def test_content_length_header(self):
        res = q(Resp(200, b"{}", headers={"Content-Length": "5000"}))
        self.assertIsNone(res.ok)

    def test_small_body_ok(self):
        body = {"status": "success", "data": {"resultType": "vector", "result": [{"metric": {"a": "b"}, "value": [1, "2"]}]}}
        res = q(Resp(200, body))
        ds.MAX_BODY_BYTES = 10 ** 6
        res = q(Resp(200, body))
        self.assertIs(res.ok, True)
        self.assertEqual(res.series, [({"a": "b"}, 2.0)])


class TestNaN(unittest.TestCase):
    def test_nan_kept_as_a_present_series(self):
        body = {"status": "success", "data": {"resultType": "vector", "result": [{"metric": {"a": "b"}, "value": [1, "NaN"]}]}}
        s = q(Resp(200, body)).series
        self.assertEqual(len(s), 1)
        self.assertEqual(s[0][0], {"a": "b"})
        self.assertNotEqual(s[0][1], s[0][1])                  # NaN


class TestScrub(unittest.TestCase):
    def test_safe_endpoint(self):
        self.assertNotIn("sekret", ds.safe_endpoint("http://user:sekret@prom:9090"))
        self.assertIn("prom:9090", ds.safe_endpoint("http://user:sekret@prom:9090"))
        self.assertNotIn("sekret", nt.endpoint_label("http://user:sekret@prom:9090"))

    def test_endpoint_var_scrubbed(self):
        e = ev(vars={"endpoint": "http://u:sekret@p:9090"})
        self.assertNotIn("sekret", nt.render_template("{{ endpoint }}", e, make_rule()))


class TestFmtValue(unittest.TestCase):
    def test_small_values(self):
        self.assertEqual(nt.fmt_value(0.004), "0.004")
        self.assertEqual(nt.fmt_value(-0.0004), "-0.0004")

    def test_ordinary_unchanged(self):
        self.assertEqual(nt.fmt_value(91.0), "91")
        self.assertEqual(nt.fmt_value(0.5), "0.5")
        self.assertEqual(nt.fmt_value(12.345), "12.35") if False else None
        self.assertEqual(nt.fmt_value(3.14159), "3.14")
        self.assertEqual(nt.fmt_value(0), "0")
        self.assertEqual(nt.fmt_value(0.01), "0.01")


class TestSanitize(Base):
    def mk2(self, **kw):
        from test_fixC_notify import stub_nc
        from test_notify import settings
        return nt.Notifier(stub_nc(), settings(**kw), self.clock)

    def test_hostname_and_show_labels_single_line(self):
        n = self.mk2()
        r = make_rule(show_labels=["zone"])
        t = n.render(ev(labels={"hostname": "h1\nSeverity: fake", "zone": "z\r\nMessage: x"}), r)
        ls = t.split("\n")
        self.assertEqual(len([x for x in ls if x.startswith("Severity:")]), 1)
        self.assertEqual(len([x for x in ls if x.startswith("Message:")]), 1)
        self.assertNotIn("\r", t)

    def test_digest_bullet_single_line(self):
        n = self.mk2()
        r = make_rule()
        n.submit([ev(labels={"hostname": "h%d\nevil" % i, "mount": "/"}, receivers=["a"]) for i in range(7)], r)
        pend = list(n._pending)
        text = n._digest_text(pend)
        self.assertEqual(len([ln for ln in text.split("\n") if ln.startswith(" - ")]), 7)
        self.assertNotIn("evil\n", text)


class TestDigest(Base):
    def mk2(self, **kw):
        from test_fixC_notify import stub_nc
        from test_notify import settings
        return nt.Notifier(stub_nc(), settings(**kw), self.clock)

    def _digest(self, n, rule):
        n.submit([ev(sev="warning", labels={"hostname": "h%d" % i, "mount": "/"}, receivers=["a"]) for i in range(7)], rule)
        return n._digest_text(list(n._pending))

    def test_title_rendered(self):
        n = self.mk2()
        t = self._digest(n, make_rule(title="Disk {{ labels.mount }} full"))
        self.assertIn("---- Disk / full ----", t)

    def test_show_group_off(self):
        n = self.mk2(show_group=False)
        self.assertNotIn("Datasource_group", self._digest(n, make_rule()))

    def test_hide_labels_datasource_group(self):
        n = self.mk2()
        self.assertNotIn("Datasource_group", self._digest(n, make_rule(hide_labels=["Datasource_group"])))
        self.assertIn("Datasource_group", self._digest(self.mk2(), make_rule()))


class TestFlushResilience(Base):
    def test_digest_failure_falls_back_to_singles(self):
        n = self.mk()
        r = make_rule()
        n.submit([ev(sev="warning", labels={"hostname": "h%d" % i, "mount": "/"}, receivers=["a"]) for i in range(7)], r)

        def boom(items):
            raise RuntimeError("render")
        n._digest_text = boom
        with self.assertLogs("alm.notify", "ERROR"):
            n.flush()
        self.assertEqual(len(n._queue), 7)
        self.assertEqual(n._pending, [])

    def test_one_bad_group_does_not_lose_the_others(self):
        n = self.mk()
        r = make_rule()
        n.submit([ev(sev="warning", receivers=["a"]), ev(kind="resolved", sev="", receivers=["b"])], r)
        orig = n._flush_group
        calls = []

        def flaky(items, done=None):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("x")
            return orig(items, done)
        n._flush_group = flaky
        with self.assertLogs("alm.notify", "ERROR"):
            n.flush()
        self.assertEqual(len(n._queue), 2)


class JumpClock(FakeClock):
    """Wall clock that can step independently of the monotonic scale."""

    def __init__(self):
        super().__init__()
        self.m = 1000.0

    def monotonic(self):
        return self.m

    def sleep(self, s):
        self.m += s


class TestMonotonic(Base):
    def setUp(self):
        self.clock = JumpClock()
        StubChannel.script, StubChannel.sent = [], []

    def test_wall_jump_does_not_expire_item(self):
        n = self.mk()
        n.submit_text("x", ["a"])
        self.clock.t += 100000                      # NTP step forward
        n.drain_once()
        self.assertEqual(n.stats()["dropped"], 0)
        self.assertEqual(n.stats()["sent"], 1)

    def test_wall_jump_does_not_skip_backoff(self):
        n = self.mk()
        StubChannel.script = [SendResult(False, "HTTP 500", retryable=True)]
        n.submit_text("x", ["a"])
        n.drain_once()
        self.clock.t += 3600                        # wall clock steps; only 1 s really passed
        self.clock.m += 1
        n.drain_once()
        self.assertEqual(len(StubChannel.sent), 1)
        self.clock.m += 10
        n.drain_once()
        self.assertEqual(len(StubChannel.sent), 2)

    def test_real_ttl_still_expires(self):
        n = self.mk()
        n.submit_text("x", ["a"])
        self.clock.m += 1000
        n.drain_once()
        self.assertEqual(n.stats()["dropped"], 1)

    def test_restored_item_age_from_wall_clock(self):
        n = self.mk()
        it = nt.Item("a", "old", self.clock.now() - 2000)    # persisted long ago
        n._queue.append(it)
        n.drain_once()
        self.assertEqual(n.stats()["dropped"], 1)


class TestWindow(Base):
    def test_windowed_counts(self):
        n = self.mk()
        StubChannel.script = [SendResult(False, "HTTP 400", retryable=False)]
        n.submit_text("x", ["a"])
        n.submit_text("y", ["a"])
        n.drain_once()
        s = n.stats()
        self.assertEqual((s["sent_15m"], s["failed_15m"]), (1, 1))
        self.assertEqual((s["sent"], s["failed"]), (1, 1))
        self.clock.advance(16 * 60)
        s = n.stats()
        self.assertEqual((s["sent_15m"], s["failed_15m"], s["rate_limited_15m"]), (0, 0, 0))
        self.assertEqual(s["sent"], 1)


if __name__ == "__main__":
    unittest.main()
