"""Review round 2 regressions: age words, time bounds, secret masking, user names, passwords."""
from __future__ import annotations

import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from alm import auth, service      # noqa: E402
from alm.service import ServiceError   # noqa: E402
from alm.util import mask_secret, parse_age, scrub   # noqa: E402


def code_of(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except ServiceError as e:
        return e.code
    return None


class Round2(unittest.TestCase):
    def test_age_words_are_refused(self):
        for w in ("never", "off", "none", "no", "false", "", "0"):
            with self.assertRaises(ValueError):
                parse_age(w)
        self.assertEqual(parse_age("90d"), 90 * 86400)

    def test_parse_when_bounds(self):
        now = 1_800_000_000.0
        self.assertEqual(code_of(service.parse_when, 1e20, now), "invalid")
        self.assertEqual(code_of(service.parse_when, "100000000000000000000", now), "invalid")
        self.assertEqual(code_of(service.parse_when, float("nan"), now), "invalid")
        self.assertEqual(service.parse_when("+90", now), now + 90)
        self.assertEqual(service.parse_when("forever", now), service.FAR_FUTURE)

    def test_url_credentials_with_at_or_slash_are_masked(self):
        self.assertNotIn("ss", scrub("https://user:p@ss@host/x").split("@")[0].split(":")[-1])
        self.assertNotIn("pa/ss", scrub("http://user:pa/ss@host"))
        m = service.mask_settings({"proxies": {"http": "http://u:pw123@h:3128"}, "x_api-key": "abcdefghijk"})
        self.assertNotIn("pw123", str(m))
        self.assertNotIn("abcdefghijk", str(m))

    def test_short_secrets_are_fully_hidden(self):
        self.assertEqual(mask_secret("fifteencharsxxx"), "***")
        self.assertIn("...", mask_secret("123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA-ENCH"))

    def test_user_name_with_trailing_newline_and_surrogate_password(self):
        self.assertIsNone(auth.USER_RE.match("bob\n"))
        self.assertTrue(auth.check_policy("\ud800Abcdefgh1!xyz"))


class Strict(unittest.TestCase):
    def errs(self, **kw):
        from alm import config as C
        raw = {"id": "r1", "query": "up", "unit": "x", "levels": {1: "info"}, "notify": "t"}
        raw.update(kw)
        return C.parse_rule(raw)[1]

    def test_loose_values_are_errors(self):
        self.assertTrue(self.errs(enable="no"))
        self.assertTrue(self.errs(enable=0))
        self.assertTrue(self.errs(**{"for": True}))
        self.assertTrue(self.errs(max_series=True))
        self.assertTrue(self.errs(max_series=1.5))
        self.assertTrue(self.errs(**{"for": "9999999d"}))
        self.assertTrue(self.errs(contacts=[True]))
        self.assertFalse(self.errs(enable=False))
        self.assertFalse(self.errs(max_series=10))


class Round4(unittest.TestCase):
    def test_zero_ages_are_refused(self):
        for w in ("0s", "0m", "0d", "0.0", "00", 0.0):
            with self.assertRaises(ValueError):
                parse_age(w)

    def test_urls_with_a_port_and_a_later_at_sign_are_not_credentials(self):
        u = 'http://prom:9090/api/v1/query?query=up{e=~"a@b"}'
        self.assertEqual(scrub(u), u)
        self.assertNotIn("secret", scrub("http://bob:secret@proxy:3128/x"))

    def test_masked_proxy_in_a_settings_patch_is_refused(self):
        class Ctx(object):
            def project_or_none(self):
                return None
        self.assertEqual(code_of(service.settings_save, Ctx(), {"datasource_policy": {"proxies": {"http": "http://bob:***@proxy.local:3128"}}}), "invalid")

    def test_query_api_time_durations_mean_ago(self):
        from alm import queryapi
        now = 1_800_000_000.0
        r = queryapi.build_request("query", {"query": "up", "time": "1h"}, now)
        self.assertEqual(r["params"]["time"], now - 3600)
        r = queryapi.build_request("query_range", {"query": "up", "start": "6h", "step": "60s"}, now)
        self.assertEqual(r["params"]["start"], now - 6 * 3600)

    def test_a_chat_in_backoff_is_closed_to_critical_too(self):
        from alm import notify as N
        from alm.notify import Item
        n = N.Notifier.__new__(N.Notifier)
        n._queue, n._busy, n._buckets, n.per_chat_rate, n.max_age = [], set(), {}, 0, 10 ** 9
        n._dropped = n._rate_limited = 0
        n._to_forget = []
        n._next_wait = 0
        n._bucket_key = lambda it: ("tg", it.receiver)
        n._record = lambda *a, **k: None
        now = 1000.0
        n._queue.extend([Item(receiver="a", text="w", ts=now, kind="alert", rule_id="r1", severity="warning", retry_at=now + 60),
                         Item(receiver="a", text="c", ts=now, kind="alert", rule_id="r2", severity="critical")])
        self.assertIsNone(n._take_next(now))


class EngineHygiene(unittest.TestCase):
    def test_capped_and_timing_entries_of_removed_rules_are_purged(self):
        from types import SimpleNamespace
        from alm.engine import Engine
        e = Engine.__new__(Engine)
        e.rules = [SimpleNamespace(id="keep")]
        e.project = SimpleNamespace(datasources={"G1": []})
        e.clock = SimpleNamespace(now=lambda: 10_000.0)
        e.interval = 30
        e.rule_fail_n = {}
        e.rule_errors = {}
        e.rule_capped = {("gone", "G1"): 9_990.0, ("keep", "G1"): 9_990.0, ("keep", "G2"): 9_990.0, ("keep", "G1x"): 1.0}
        e.rule_times = {"gone": 0.1, "keep": 0.2}
        e._sync_rule_errors()
        self.assertEqual(sorted(e.rule_capped), [("keep", "G1")])
        self.assertEqual(sorted(e.rule_times), ["keep"])


class Round5(unittest.TestCase):
    def test_simulate_rejects_non_finite_values(self):
        self.assertEqual(code_of(service.parse_values, "60, 1e999"), "invalid")
        self.assertEqual(service.parse_values("60, 76x2"), [60.0, 76.0, 76.0])

    def test_label_values_cannot_forge_message_lines(self):
        from types import SimpleNamespace
        from alm import notify as N
        ev = SimpleNamespace(value=1.0, grp="G", severity="warning", band="", labels={"b": "x\nSeverity: Info\nMessage: fine", "Env": "p"}, vars={}, rule_id="r", kind="alert")
        rule = SimpleNamespace(title="T {{ labels.b }}", id="r", unit="", hide_labels=["env"], show_labels=[], rename_labels={}, message="m {{ labels.b }}", kind="levels")
        self.assertEqual(N.render_template("{{ labels.b }}", ev, rule), "x Severity: Info Message: fine")
        self.assertNotIn("Env", str(N.Notifier._shown(ev, rule)))                  # hide_labels is case-insensitive


if __name__ == "__main__":
    unittest.main()
