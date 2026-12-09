from __future__ import annotations

import io
import logging
import os
import sys
import unittest
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from alm.events import Event  # noqa: E402
from alm.notify import Notifier  # noqa: E402
from alm.util import FakeClock  # noqa: E402
from alm.channels.telegram import TelegramChannel, getMe  # noqa: E402
from fake_telegram import FakeTelegram  # noqa: E402

TOKEN = "123456789:ABCdefGHIjklMNOpqrSTUvwxYZ_0123456"
TOKEN2 = "SECRETTOKENvalue-not-matching-regex"


def make_nc(token=TOKEN):
    receivers = {
        "ops-a": {"channel": "tg", "chat_id": -1001, "topic_id": None},
        "ops-b": {"channel": "tg", "chat_id": -1002, "topic_id": 12},
        "boss": {"channel": "tg", "chat_id": -1003, "topic_id": None},
    }
    groups = {"team-a": ["ops-a"], "team-b": ["ops-b", "boss"], "both": ["ops-a", "ops-b"]}
    nc = NS(channels={"tg": {"type": "telegram", "bot_token": token, "proxy": "none"}}, receivers=receivers,
            groups=groups, contacts={"hoanghd3": "@hoanghd3"})

    def resolve(name):
        if name in groups:
            return list(groups[name])
        if name in receivers:
            return [name]
        return []
    nc.resolve = resolve
    return nc


def make_rule(**kw):
    d = dict(id="disk-used", title="Disk used", unit="%", notify={"default": "team-a", "critical": "team-b"},
             contacts=["hoanghd3", "linhnt"], runbook="https://rb/x", message="Disk used {{ value }}{{ unit }} on {{ labels.mount }}",
             resolved_message="Disk OK on {{ labels.mount }}", repeat_s=0)
    d.update(kw)
    r = NS(**d)
    r.route_name = lambda sev: r.notify.get(sev) or r.notify["default"]
    return r


def ev(kind="alert", sev="critical", value=91.0, labels=None, **kw):
    return Event(kind=kind, rule_id="disk-used", grp=kw.pop("grp", "CEPH-HCM01"), skey="k",
                 severity=sev, value=value, band="85",
                 labels=labels if labels is not None else {"hostname": "ceph-hcm01-12", "mount": "/var/lib/ceph"}, **kw)


def settings(url="http://127.0.0.1:1", **msg):
    m = {"send_msg": True, "form_msg": "markdown", "queue_max_size": 1000, "queue_max_age_seconds": 900,
         "telegram_workers": 2, "per_chat_rate": 20}
    m.update(msg)
    return {"msg": m, "telegram_proxies": {"enable": False}, "telegram_api_base": url,
            "digest": {"threshold": 5, "max_items": 20}}


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.captured = []
        self.fake = None

    def tearDown(self):
        if self.fake:
            self.fake.close()

    def mk(self, nc=None, net=False, digest=None, **msg):
        url = "http://127.0.0.1:1"
        if net:
            self.fake = FakeTelegram()
            url = self.fake.url
        st = settings(url, **msg)
        if digest:
            st["digest"] = digest
        return Notifier(nc or make_nc(), st, self.clock, sink=self.captured.append)


class TestRouting(Base):
    def test_route_per_severity(self):
        n = self.mk()
        r = make_rule()
        self.assertEqual(n.route(r, "warning"), ["ops-a"])
        self.assertEqual(n.route(r, "critical"), ["ops-b", "boss"])

    def test_route_unknown_and_dedupe(self):
        n = self.mk()
        r = make_rule(notify={"default": "nope"})
        self.assertEqual(n.route(r, "warning"), [])
        r2 = make_rule(notify={"default": "both"})
        self.assertEqual(n.route(r2, "info"), ["ops-a", "ops-b"])

    def test_fanout_and_quiet_and_resolved_stored(self):
        n = self.mk()
        r = make_rule()
        n.submit([ev(receivers=["ops-b", "boss"]), ev(quiet=True, receivers=["ops-a"])], r)
        n.submit([ev("resolved", sev="", receivers=["ops-a"], vars={"duration_s": 390})], r)
        n.flush()
        self.assertEqual([(i.receiver, i.kind) for i in self.captured],
                         [("ops-b", "alert"), ("boss", "alert"), ("ops-a", "resolved")])

    def test_submit_routes_when_no_receivers(self):
        n = self.mk()
        n.submit([ev(sev="warning")], make_rule())
        n.flush()
        self.assertEqual([i.receiver for i in self.captured], ["ops-a"])

    def test_submit_text(self):
        n = self.mk()
        n.submit_text("Datasource switched", ["team-b"], "ds")
        self.assertEqual([(i.receiver, i.tag) for i in self.captured], [("ops-b", "ds"), ("boss", "ds")])


class TestRender(Base):
    def render(self, e, rule=None):
        n = self.mk()
        return n.render(e, rule or make_rule())

    def test_alert_layout(self):
        t = self.render(ev())
        self.assertEqual(t.split("\n"), [
            "---- Disk used ----", "Datasource_group: CEPH-HCM01", "Hostname: ceph-hcm01-12", "Severity: Critical \U0001f525",
            "Message: Disk used 91% on /var/lib/ceph", "Runbook: https://rb/x", "Contacts: hoanghd3, linhnt"])

    def test_resolved_duration(self):
        t = self.render(ev("resolved", sev="", vars={"duration_s": 390}))
        self.assertIn("Severity: Resolved ✅", t)
        self.assertIn("Message: Disk OK on /var/lib/ceph", t)
        self.assertIn("Duration: 6m 30s", t)
        self.assertNotIn("Runbook", t)

    def test_nodata(self):
        t = self.render(ev("nodata", vars={"last_value": 91}))
        self.assertIn("No data ❓", t)
        self.assertIn("Message: No data: metric stopped, last value 91 %", t)

    def test_reminder(self):
        t = self.render(ev("reminder", vars={"duration_s": 7200}))
        self.assertIn("Severity: Reminder \U0001f514 (still alerting after 2h) · Critical \U0001f525", t)

    def test_flapping_and_muted(self):
        t = self.render(ev("flapping", sev="warning", vars={"flaps": 3, "window_s": 600}))
        self.assertIn("Flapping \U0001f501 (3 reopens in 10 min) · Warning", t)
        t = self.render(ev("flap_muted", vars={"mute_s": 1800}))
        self.assertIn("Flap muted ⏸ (muted for 30 min)", t)

    def test_improving(self):
        t = self.render(ev("improving", sev="warning", vars={"old_band": "85"}) )
        self.assertIn("Improving ⬇️ (was ≥ 85 → now ≥ 85)", t)
        e = ev("improving", sev="warning", vars={"old_band": "85", "when": "<"})
        e.band = "75"
        t = self.render(e)
        self.assertIn("Improving ⬆️ (was < 85 → now < 75)", t)

    def test_placeholders_unknown_empty(self):
        r = make_rule(message="v={{value}} u={{ unit }} s={{ state }} r={{ rule }} g={{ group }} x=[{{ labels.nope }}] y=[{{ foo.bar }}] z={{ __class__ }}")
        t = self.render(ev(vars={"state": "ERR"}), r)
        self.assertIn("Message: v=91 u=% s=ERR r=disk-used g=CEPH-HCM01 x=[] y=[] z=", t)

    def test_no_hostname_shows_labels(self):
        t = self.render(ev(labels={"pool": "rbd"}))
        self.assertIn("Labels: pool=rbd", t)


class TestDigest(Base):
    def _many(self, n, kind="alert", rule=None):
        r = rule or make_rule()
        n_ = n
        evs = [ev(kind, labels={"hostname": "h%02d" % i, "mount": "/m"}, receivers=["ops-a"]) for i in range(n_)]
        return evs, r

    def test_at_threshold_no_digest(self):
        n = self.mk()
        evs, r = self._many(5)
        n.submit(evs, r)
        n.flush()
        self.assertEqual(len(self.captured), 5)

    def test_over_threshold_digest_with_more(self):
        n = self.mk(digest={"threshold": 5, "max_items": 3})
        evs, r = self._many(7)
        n.submit(evs, r)
        n.flush()
        self.assertEqual(len(self.captured), 1)
        t = self.captured[0].text
        self.assertIn("Count: 7", t)
        self.assertEqual(t.count("\n - "), 3)
        self.assertIn("… and 4 more", t)
        self.assertIn(" - hostname=h00, mount=/m · Disk used 91% on /m", t)

    def test_digest_per_receiver_and_kind(self):
        n = self.mk(digest={"threshold": 2, "max_items": 20})
        r = make_rule()
        evs = [ev(labels={"hostname": "h%d" % i, "mount": "/"}, receivers=["ops-a", "boss"]) for i in range(3)]
        evs += [ev("resolved", sev="", labels={"hostname": "r%d" % i, "mount": "/"}, receivers=["ops-a"]) for i in range(2)]
        n.submit(evs, r)
        n.flush()
        got = sorted((i.receiver, i.kind, "Count" in i.text) for i in self.captured)
        self.assertEqual(got, [("boss", "alert", True), ("ops-a", "alert", True), ("ops-a", "resolved", False), ("ops-a", "resolved", False)])


class TestDelivery(Base):
    def test_send_and_stats_and_topic(self):
        n = self.mk(net=True)
        n.submit([ev(receivers=["ops-a", "ops-b"])], make_rule())
        n.flush()
        self.assertEqual(n.drain_once(), 2)
        st = n.stats()
        self.assertEqual((st["sent"], st["failed"], st["queued"]), (2, 0, 0))
        bodies = {r["body"]["chat_id"]: r["body"] for r in self.fake.sends()}
        self.assertNotIn("message_thread_id", bodies[-1001])
        self.assertEqual(bodies[-1002]["message_thread_id"], 12)
        self.assertEqual(bodies[-1001]["parse_mode"], "Markdown")
        self.assertTrue(bodies[-1001]["text"].startswith("```\n---- Disk used ----"))
        self.assertIn("/bot%s/sendMessage" % TOKEN, self.fake.sends()[0]["path"])
        self.assertEqual(len(n.recent()), 2)
        self.assertTrue(n.recent()[0]["ok"])

    def test_html_escaping(self):
        n = self.mk(net=True, form_msg="html")
        r = make_rule(message="a<b & c> `x`")
        n.submit([ev(receivers=["ops-a"], labels={"hostname": "h<1>&"})], r)
        n.flush()
        n.drain_once()
        b = self.fake.sends()[0]["body"]
        self.assertEqual(b["parse_mode"], "HTML")
        self.assertTrue(b["text"].startswith("<pre>") and b["text"].endswith("</pre>"))
        self.assertIn("h&lt;1&gt;&amp;", b["text"])
        self.assertIn("a&lt;b &amp; c&gt; `x`", b["text"])
        self.assertNotIn("<1>", b["text"])

    def test_markdown_backticks_do_not_break_block(self):
        n = self.mk(net=True)
        r = make_rule(message="run `rm -rf` and ``` here")
        n.submit([ev(receivers=["ops-a"])], r)
        n.flush()
        n.drain_once()
        t = self.fake.sends()[0]["body"]["text"]
        self.assertEqual(t.count("```"), 2)

    def test_text_form_has_no_parse_mode(self):
        n = self.mk(net=True, form_msg="text")
        n.submit_text("hello", ["ops-a"])
        n.drain_once()
        b = self.fake.sends()[0]["body"]
        self.assertNotIn("parse_mode", b)
        self.assertEqual(b["text"], "hello")

    def test_splitting(self):
        n = self.mk(net=True)
        lines = ["line %04d %s" % (i, "x" * 80) for i in range(120)]
        n.submit_text("\n".join(lines), ["ops-a"])
        n.drain_once()
        texts = self.fake.texts()
        self.assertGreater(len(texts), 1)
        for t in texts:
            self.assertLessEqual(len(t), 4096)
        joined = "\n".join(t[4:-4] for t in texts)
        self.assertEqual(joined.replace("ˋ", "`"), "\n".join(lines))
        self.assertEqual(n.stats()["sent"], 1)

    def test_split_html_escape_growth(self):
        n = self.mk(net=True, form_msg="html")
        n.submit_text("\n".join(["<&>" * 40] * 100), ["ops-a"])
        n.drain_once()
        self.assertTrue(all(len(t) <= 4096 for t in self.fake.texts()))

    def test_long_single_line(self):
        n = self.mk(net=True)
        n.submit_text("y" * 10000, ["ops-a"])
        n.drain_once()
        self.assertTrue(all(len(t) <= 4096 for t in self.fake.texts()))
        self.assertEqual(sum(len(t) - 8 for t in self.fake.texts()), 10000)

    def test_429_honours_retry_after(self):
        n = self.mk(net=True)
        self.fake.script = [("429", 7)]
        t0 = self.clock.now()
        n.submit_text("hi", ["ops-a"])
        n.drain_once()
        self.assertEqual(len(self.fake.sends()), 2)
        self.assertGreaterEqual(self.clock.now() - t0, 7)
        st = n.stats()
        self.assertEqual((st["sent"], st["failed"], st["rate_limited"]), (1, 0, 1))

    def test_429_longer_than_the_inline_cap_is_not_retried_inline(self):
        n = self.mk(net=True)
        self.fake.script = [("429", 500), "ok"]
        t0 = self.clock.now()
        n.submit_text("hi", ["ops-a"])
        n.drain_once()
        self.assertEqual(self.clock.now() - t0, 0)                 # no sleep, no second POST inside the flood-wait window
        self.assertEqual(len(self.fake.sends()), 1)

    def test_429_within_the_cap_sleeps_inline(self):
        n = self.mk(net=True)
        self.fake.script = [("429", 45), "ok"]
        t0 = self.clock.now()
        n.submit_text("hi", ["ops-a"])
        n.drain_once()
        self.assertEqual(self.clock.now() - t0, 45)

    def test_full_queue_never_evicts_a_critical_for_a_warning(self):
        n = self.mk(net=True)
        n.queue_max = 2
        from alm.notify import Item
        mk = lambda t, sev, r: Item(receiver="ops-a", text=t, ts=self.clock.now(), kind="alert", rule_id=r, severity=sev)
        for it in (mk("crit", "critical", "r1"), mk("warn1", "warning", "r2"), mk("warn2", "warning", "r3")):
            n._enqueue(it)
        self.assertEqual(sorted(q.text for q in n._queue), ["crit", "warn2"])      # the older warning went, the critical stayed

    def test_critical_goes_before_warnings_but_never_before_its_own_alert(self):
        n = self.mk(net=True)
        n.per_chat_rate = 0
        from alm.notify import Item
        a = Item(receiver="ops-a", text="w1", ts=self.clock.now(), kind="alert", rule_id="r1", severity="warning")
        b = Item(receiver="ops-a", text="c", ts=self.clock.now(), kind="alert", rule_id="r2", severity="critical")
        c = Item(receiver="ops-a", text="r1 resolved", ts=self.clock.now(), kind="resolved", rule_id="r1", severity="warning")
        with n._cond:
            n._queue.extend([a, c, b])
            first = n._take_next(self.clock.now())[0]
            n._busy.clear()
            second = n._take_next(self.clock.now())[0]
        self.assertEqual((first.text, second.text), ("c", "w1"))   # critical first; the Resolved of r1 waits behind r1's own alert

    def test_400_not_retried_description_kept(self):
        n = self.mk(net=True)
        self.fake.script = [("400", "Bad Request: can't parse entities")] * 2     # retried ONCE as plain text, then dropped
        n.submit_text("hi", ["ops-a"])
        n.drain_once()
        self.assertEqual(len(self.fake.sends()), 2)
        st = n.stats()
        self.assertEqual(st["failed"], 1)
        self.assertIn("can't parse entities", st["last_error"])
        self.assertFalse(n.recent()[-1]["ok"])

    def test_401_not_retried(self):
        n = self.mk(net=True)
        self.fake.script = [("401",)]
        n.submit_text("hi", ["ops-a"])
        n.drain_once()
        self.assertEqual(len(self.fake.sends()), 1)

    def test_5xx_retried_then_ok(self):
        n = self.mk(net=True)
        self.fake.script = [("500",), ("500",)]
        n.submit_text("hi", ["ops-a"])
        n.drain_once()
        self.assertEqual(len(self.fake.sends()), 3)
        self.assertEqual(n.stats()["sent"], 1)

    def test_5xx_retried_then_fail(self):
        n = self.mk(net=True)
        self.fake.script = [("500",)] * 5
        t0 = self.clock.now()
        n.submit_text("hi", ["ops-a"])
        n.drain_once()
        self.assertEqual(len(self.fake.sends()), 3)
        self.assertEqual(n.stats()["failed"], 1)
        self.assertEqual(self.clock.now() - t0, 3)   # backoff 1s + 2s, no real sleeping

    def test_connection_drop_retried(self):
        n = self.mk(net=True)
        self.fake.script = [("drop",), "ok"]
        n.submit_text("hi", ["ops-a"])
        n.drain_once()
        self.assertEqual(len(self.fake.sends()), 2)
        self.assertEqual(n.stats()["sent"], 1)

    def test_slow_response_times_out(self):
        self.fake = FakeTelegram()
        self.fake.script = [("slow", 0.5)]
        ch = TelegramChannel(settings(self.fake.url), sleep=lambda s: None)
        cfg = dict(make_nc().channels["tg"], chat_id=1, name="x")
        res = ch.send(cfg, "hi", timeout=(1, 0.15))
        self.assertTrue(res.ok)   # first try times out, retry (fast) succeeds
        self.assertEqual(len(self.fake.sends()), 2)

    def test_unknown_receiver_fails(self):
        n = self.mk(net=True)
        n._enqueue(__import__("alm.notify", fromlist=["Item"]).Item("ghost", "x", self.clock.now()))
        n.drain_once()
        self.assertEqual(n.stats()["failed"], 1)
        self.assertIn("unknown receiver", n.stats()["last_error"])

    def test_send_msg_false(self):
        n = self.mk(send_msg=False)
        n.submit_text("hi", ["ops-a"])
        self.assertEqual(len(self.captured), 1)
        self.assertEqual(n.stats()["queued"], 0)
        self.assertEqual(n.drain_once(), 0)
        self.assertTrue(n.recent()[0]["ok"])

    def test_send_test_is_sent_even_when_send_msg_is_false(self):
        n = self.mk(net=True, send_msg=False)
        res = n.send_test("ops-b", "hello")
        self.assertEqual([(r, ok) for r, ok, _ in res], [("ops-b", True)])
        self.assertNotIn("not sent", res[0][2])
        self.assertTrue(any("[TEST] hello" in t for t in self.fake.texts()))    # reached the (fake) Telegram
        n.submit_text("an alert", ["ops-b"])                                     # while real alerts are still held back
        self.assertEqual(n.stats()["queued"], 0)

    def test_send_test(self):
        n = self.mk(net=True)
        res = n.send_test("team-b", "hello")
        self.assertEqual([(r, ok) for r, ok, _ in res], [("ops-b", True), ("boss", True)])
        self.assertTrue(all(t.endswith("[TEST] hello\n```") or "[TEST] hello" in t for t in self.fake.texts()))
        self.assertEqual(n.send_test("nobody", "x")[0][1], False)

    def test_send_test_failure_detail(self):
        n = self.mk(net=True)
        self.fake.script = [("400", "chat not found")]
        res = n.send_test("ops-a", "x")
        self.assertFalse(res[0][1])
        self.assertIn("chat not found", res[0][2])

    def test_getme(self):
        self.fake = FakeTelegram()
        r = getMe(make_nc().channels["tg"], settings(self.fake.url))
        self.assertTrue(r.ok)
        self.assertIn("fake_bot", r.detail)


class TestQueue(Base):
    def test_ttl_drop(self):
        n = self.mk(net=True, queue_max_age_seconds=100)
        n.submit_text("old", ["ops-a"])
        self.clock.advance(101)
        n.submit_text("new", ["ops-a"])
        n.drain_once()
        self.assertEqual(self.fake.texts() and len(self.fake.texts()), 1)
        st = n.stats()
        self.assertEqual((st["dropped"], st["sent"]), (1, 1))

    def test_queue_full_drop(self):
        n = self.mk(net=True, queue_max_size=2)
        for i in range(4):
            n.submit_text("m%d" % i, ["ops-a"])
        st = n.stats()
        self.assertEqual((st["queued"], st["dropped"]), (2, 2))
        n.drain_once()
        self.assertEqual(len(self.fake.sends()), 2)

    def test_pacing_token_bucket(self):
        n = self.mk(net=True, per_chat_rate=2)
        for i in range(5):
            n.submit_text("m%d" % i, ["ops-a"])
        self.assertEqual(n.drain_once(), 2)           # burst = 2
        self.assertEqual(n.stats()["queued"], 3)
        self.assertEqual(n.stats()["rate_limited"], 3)
        self.assertEqual(n.drain_once(), 0)
        self.clock.advance(30)                         # 2/min -> 1 token per 30s
        self.assertEqual(n.drain_once(), 1)
        self.clock.advance(60)
        self.assertEqual(n.drain_once(), 2)
        self.assertEqual(self.fake.texts(), ["```\nm%d\n```" % i for i in range(5)])

    def test_pacing_independent_per_chat(self):
        n = self.mk(net=True, per_chat_rate=1)
        n.submit_text("a1", ["ops-a"])
        n.submit_text("a2", ["ops-a"])
        n.submit_text("b1", ["ops-b"])
        self.assertEqual(n.drain_once(), 2)
        self.assertEqual(sorted(r["body"]["chat_id"] for r in self.fake.sends()), [-1002, -1001][::-1] if False else [-1002, -1001])

    def test_workers_deliver(self):
        n = self.mk(net=True)
        n.start(2)
        try:
            for i in range(6):
                n.submit_text("w%d" % i, ["ops-a", "ops-b"])
        finally:
            n.stop(wait=True)
        self.assertEqual(n.stats()["sent"], 12)
        a = [r["body"]["text"] for r in self.fake.sends() if r["body"]["chat_id"] == -1001]
        self.assertEqual(a, ["```\nw%d\n```" % i for i in range(6)])   # per-chat order kept


class TestTokenSecrecy(Base):
    def test_token_never_logged_or_returned(self):
        buf = io.StringIO()
        h = logging.StreamHandler(buf)
        h.setLevel(logging.DEBUG)
        root = logging.getLogger()
        old = root.level
        root.addHandler(h)
        root.setLevel(logging.DEBUG)
        try:
            for tok in (TOKEN, TOKEN2):
                n = self.mk(nc=make_nc(tok), net=True)
                self.fake.script = [("500",), ("400", "bad token %s" % tok), ("500",), ("drop",), ("429", 1), ("500",), ("401",)]
                for i in range(4):
                    n.submit_text("x", ["ops-a"])
                    n.drain_once()
                n.send_test("ops-a", "t")
                out = repr(n.stats()) + repr(n.recent()) + repr(n.send_test("ops-a", "t"))
                self.assertNotIn(tok, out)
                self.fake.close()
                self.fake = None
                # network failure whose exception text embeds the URL (with token)
                n2 = Notifier(make_nc(tok), settings("http://127.0.0.1:1"), self.clock)
                n2.submit_text("x", ["ops-a"])
                n2.drain_once()
                self.assertNotIn(tok, repr(n2.stats()) + repr(n2.recent()))
                self.assertGreaterEqual(n2.stats()["failed"], 1)
        finally:
            root.removeHandler(h)
            root.setLevel(old)
        logs = buf.getvalue()
        self.assertTrue(logs)
        self.assertNotIn(TOKEN, logs)
        self.assertNotIn(TOKEN2, logs)


class Outage(Base):
    """Opus V4: a transient Telegram/proxy outage must not lose a message; the TTL (queue_max_age_seconds) bounds the retrying."""

    def test_transient_outage_is_retried_not_lost(self):
        n = self.mk(net=True)
        self.fake.script = [("500",)] * 3                    # the channel's own 3 tries all fail
        n.submit_text("ALERT disk full", ["ops-a"])
        n.drain_once()
        st = n.stats()
        self.assertEqual((st["sent"], st["queued"], st["retried"], st["dropped"]), (0, 1, 1, 0))     # kept for a later retry
        n.drain_once()
        self.assertEqual(n.stats()["sent"], 0)               # backoff has not elapsed yet
        self.clock.advance(6)
        n.drain_once()
        self.assertEqual((n.stats()["sent"], n.stats()["queued"]), (1, 0))
        self.assertIn("ALERT disk full", self.fake.sends()[-1]["body"]["text"])

    def test_retrying_stops_at_the_ttl(self):
        n = self.mk(net=True, queue_max_age_seconds=60)
        self.fake.script = [("500",)] * 100
        n.submit_text("x", ["ops-a"])
        for _ in range(30):
            n.drain_once()
            self.clock.advance(10)
        st = n.stats()
        self.assertEqual((st["sent"], st["queued"], st["dropped"]), (0, 0, 1))

    def test_not_retryable_errors_are_dropped_at_once(self):
        n = self.mk(net=True)
        self.fake.script = [("400", "chat not found")]
        n.submit_text("x", ["ops-a"])
        n.drain_once()
        st = n.stats()
        self.assertEqual((st["queued"], st["dropped"], st["retried"]), (0, 1, 0))

    def test_outbox_survives_a_restart(self):
        import tempfile
        from alm.db import Db
        d = tempfile.mkdtemp(prefix="alm-outbox-")
        db = Db(d + "/o.sqlite")
        a = Notifier(make_nc(), settings("http://127.0.0.1:1"), self.clock, store=db)          # nothing listens: delivery fails, message kept
        a.submit_text("ALERT must survive", ["ops-a"])
        a.drain_once()
        self.assertEqual(len(db.q("SELECT * FROM outbox")), 1)
        self.fake = FakeTelegram()
        b = Notifier(make_nc(), settings(self.fake.url), self.clock, store=db)                 # "restarted" engine
        self.assertEqual(b.load_outbox(), 1)
        b.drain_once()
        self.assertEqual(b.stats()["sent"], 1)
        self.assertEqual(db.q("SELECT * FROM outbox"), [])
        self.assertIn("ALERT must survive", self.fake.sends()[0]["body"]["text"])
        db.close()

    def test_outbox_drops_stale_rows(self):
        import tempfile
        from alm.db import Db
        db = Db(tempfile.mkdtemp(prefix="alm-outbox-") + "/o.sqlite")
        a = Notifier(make_nc(), settings("http://127.0.0.1:1"), self.clock, store=db)
        a.submit_text("old news", ["ops-a"])
        self.clock.advance(5000)
        b = Notifier(make_nc(), settings("http://127.0.0.1:1"), self.clock, store=db)
        self.assertEqual(b.load_outbox(), 0)
        db.close()


class Utf16Split(unittest.TestCase):
    def test_telegram_limit_counts_utf16_units(self):
        from alm.channels.telegram import TelegramChannel, format_text
        ch = TelegramChannel({"msg": {"form_msg": "text"}})
        text = "\n".join("🔥" * 40 for _ in range(60))          # ~2400 chars but ~4800 UTF-16 units
        parts = ch.split(text, "text")
        self.assertGreater(len(parts), 1)
        for p in parts:
            self.assertLessEqual(len(format_text(p, "text").encode("utf-16-le")) // 2, 4096)


class RegressionsNotify(unittest.TestCase):
    def test_placeholders_and_rename(self):
        from types import SimpleNamespace as NS
        from alm.events import Event
        from alm.notify import Notifier, render_template
        rule = NS(id="r1", title="T", unit="%", message="{{ title }}|{{ severity }}|{{ band }}|{{ flaps }}|{{ duration }}", resolved_message="", contacts=[],
                  runbook="", notify={"default": "g"}, rename_labels={"hostname": "node"}, route_name=lambda s: "g")
        ev = Event("alert", "r1", "G", "k", "critical", 91.0, "90", {"foo": "bar"}, {"flaps": 2, "duration_s": 125})
        self.assertEqual(render_template(rule.message, ev, rule), "T|critical|90|2|2m 5s")
        nc = NS(channels={}, receivers={}, groups={}, contacts={}, resolve=lambda n: [])
        n = Notifier(nc, {"msg": {"send_msg": False}})
        ev2 = Event("alert", "r1", "G", "k", "warning", 1.0, "1", {"zone": "z1"}, {})
        self.assertIn("Labels: zone=z1", n.render(ev2, rule))
        rule.rename_labels = {"zone": "az"}
        self.assertIn("Labels: az=z1", n.render(ev2, rule))


if __name__ == "__main__":
    unittest.main()
