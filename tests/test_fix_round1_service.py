"""Round 1 review fixes in alm/service.py (items 1-12). Each test failed before its fix."""
from __future__ import annotations

import calendar
import fcntl
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

from alm import auth, service as s
from alm.db import Db
from alm.service import ServiceError
from helpers import Env


def code_of(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except ServiceError as e:
        return e.code
    return None


class Round1(Env):
    def setUp(self):
        Env.setUp(self)
        s._TG_HIST.clear()
        auth.THROTTLE.reset()

    def tearDown(self):
        auth.THROTTLE.reset()
        Env.tearDown(self)

    def _set_notifier(self, **ns):
        st = self.ctx().engine_status()
        st["notifier"] = ns
        st["started"] = self.clock.now() - 100000          # an old engine: lifetime counters say nothing about the last 15 minutes
        self.db.set_meta("status", json.dumps(st))

    def _tg(self, h):
        return [c for c in h["checks"] if c["code"] == "TG_SEND_FAILING"]

    # 1 ------------------------------------------------------------------------------------------------
    def test_tg_failing_uses_windowed_counters(self):
        c = self.ctx()
        self._set_notifier(queued=0, failed=900, sent=1, last_error="old", rate_limited=500,
                           sent_15m=50, failed_15m=0, rate_limited_15m=0)
        self.assertEqual(self._tg(s.health(c)), [])                       # lifetime numbers are bad, the window is clean
        self._set_notifier(queued=0, failed=900, sent=1, last_error="x", rate_limited=0, sent_15m=1, failed_15m=6, rate_limited_15m=0)
        self.assertEqual(self._tg(s.health(c))[0]["severity"], "ERR")
        self._set_notifier(queued=0, failed=0, sent=1, rate_limited=0, sent_15m=100, failed_15m=0, rate_limited_15m=10)
        self.assertEqual(self._tg(s.health(c))[0]["severity"], "WRN")

    def test_tg_failing_fallback_delta_between_snapshots(self):
        c = self.ctx()
        self._set_notifier(queued=0, failed=900, sent=1, last_error="old", rate_limited=0)
        self.assertEqual(self._tg(s.health(c)), [])                       # first snapshot of an old engine: no window yet
        self.clock.advance(60)
        self._set_notifier(queued=0, failed=910, sent=1, last_error="new", rate_limited=0)
        self.assertEqual(self._tg(s.health(c))[0]["severity"], "ERR")     # 10 new failures inside the window
        self.clock.advance(2000)
        self._set_notifier(queued=0, failed=910, sent=1, last_error="new", rate_limited=0)
        self.assertEqual(self._tg(s.health(c)), [])                       # nothing new for 15+ minutes: recovered

    # 2 ------------------------------------------------------------------------------------------------
    def test_endpoint_stats_day_boundary_is_utc(self):
        now = calendar.timegm((2026, 1, 10, 23, 0, 0))
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "Pacific/Kiritimati"                           # UTC+14: local day is already the 11th
        time.tzset()
        try:
            c = self.ctx()
            seen = []
            with mock.patch.object(c, "now", return_value=float(now)), \
                    mock.patch.object(Db, "endpoint_stats", lambda self_, since_day: seen.append(since_day) or []):
                s.endpoint_stats(c, days=1)
        finally:
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()
        self.assertEqual(seen, ["2026-01-09"])

    # 3 ------------------------------------------------------------------------------------------------
    def test_ep_item_validates_strings_and_uses_given_now(self):
        for bad in ("", "   ", "a b:1"):
            self.assertEqual(code_of(s._ep_item, bad), "invalid", bad)
        self.assertEqual(s._ep_item(" h:1 "), "h:1")
        d = s._ep_item({"addr": "h:1", "maintenance_until": "1h"}, 1_000_000.0)
        d2 = s._ep_item({"addr": "h:1", "maintenance_until": "1h"}, 2_000_000.0)
        self.assertNotEqual(d["maintenance_until"], d2["maintenance_until"])     # relative time follows the injected now, not time.time()

    # 4 ------------------------------------------------------------------------------------------------
    def test_alerts_counts_memo_not_mutated_and_keyed_by_project_sig(self):
        self.make_alerts()
        c = self.ctx()
        s.alerts(c)
        memo = [v[2] for v in s._SER_CACHE.values()]
        counts_keys = [k for m in memo for k in m if k[0] == "counts"]
        self.assertTrue(counts_keys and all(len(k) == 2 for k in counts_keys))   # ("counts", psig)
        for m in memo:
            for k, v in m.items():
                if k[0] == "counts":
                    self.assertNotIn("acked", v["extra"])                      # the shared memo is never written to

    def test_acked_alert_leaves_silenced_chip(self):
        self.make_alerts()
        c = self.ctx()
        self.db.control_post("state_reset", {})                # the series come back as baseline-quiet
        self.tick(2)
        r = s.alerts(c)
        n0 = r["counts"]["extra"]["silenced"]
        self.assertGreater(n0, 0)
        aid = [i["id"] for i in r["items"] if i["quiet"]]
        s.alert_ack(c, aid[0], "known", "me")
        r2 = s.alerts(c)
        self.assertEqual(r2["counts"]["extra"]["silenced"], n0 - 1)
        self.assertEqual(r2["counts"]["extra"]["acked"], 1)

    # 5 ------------------------------------------------------------------------------------------------
    def test_config_reset_stale_heartbeat_does_not_delete_state_itself(self):
        self.make_alerts()
        c = self.ctx()
        self.assertTrue(self.db.q("SELECT 1 FROM series"))
        lockp = os.path.join(os.path.dirname(os.path.abspath(c.db_file)), "p.engine.lock")
        fd = os.open(lockp, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)                      # a live engine process owns the lock...
        try:
            self.clock.advance(100000)                                       # ...but its heartbeat is stale
            self.assertFalse(c.engine_alive())
            r = s.config_reset(c, dry=False)
        finally:
            os.close(fd)
        self.assertTrue(self.db.q("SELECT 1 FROM series"))                   # service did not touch the state
        self.assertFalse(r["state_cleared"])
        self.assertTrue(r.get("state_reset_queued"))
        self.assertTrue([k for k in self.db.control_poll() if k["kind"] == "state_reset"])

    def test_config_reset_no_engine_clears_directly_and_reports_post_failure(self):
        self.make_alerts()
        c = self.ctx()
        self.clock.advance(100000)
        r = s.config_reset(c, dry=False)
        self.assertTrue(r["state_cleared"])
        self.assertFalse(self.db.q("SELECT 1 FROM series"))
        c2 = self.ctx()
        with mock.patch.object(c2, "engine_alive", return_value=True), mock.patch.object(s, "_control", side_effect=RuntimeError("db locked")):
            r = s.config_reset(c2, dry=False)
        self.assertFalse(r["state_cleared"])
        self.assertIn("db locked", r["state_reset_error"])

    # 6 ------------------------------------------------------------------------------------------------
    def test_limits_validated(self):
        c = self.ctx()
        self.make_alerts()
        self.assertEqual(code_of(s.alerts, c, limit="abc"), "invalid")
        self.assertEqual(code_of(s.alerts, c, offset="x"), "invalid")
        self.assertEqual(code_of(s.events, c, limit="abc"), "invalid")
        self.assertEqual(code_of(s.events_after, c, 0, limit="abc"), "invalid")
        self.assertEqual(code_of(s.events_after, c, "zz"), "invalid")
        self.assertEqual(code_of(s.loops_after, c, 0, limit=None), "invalid")
        self.assertLessEqual(len(s.events_after(c, 0, limit=10 ** 9)), 2000)
        self.assertEqual(len(s.events_after(c, 0, limit=-5)), 1)             # clamped to 1, not "no limit" (SQLite LIMIT -1)
        self.assertEqual(len(s.loops_after(c, 0, limit=-1)), 1)

    # 7 ------------------------------------------------------------------------------------------------
    def test_passwd_reset_keeps_manual_lock(self):
        c = self.ctx()
        db = c.db_rw()
        s.user_add(c, "u1", "Xk9#mPq2vLz!", "viewer")
        s.user_add(c, "u2", "Xk9#mPq2vLz!", "admin")
        s.user_lock(c, "u1")
        s.user_passwd(c, "u1", "Yt7$wRn4bHc@")
        self.assertGreater(db.get_user("u1")["locked_until"] or 0, time.time())

    # 8 ------------------------------------------------------------------------------------------------
    def test_user_bucket_lock_does_not_block_correct_password(self):
        c = self.ctx()
        s.user_add(c, "adm", "Xk9#mPq2vLz!", "admin")
        old = auth.THROTTLE
        th = auth.Throttle(kind_limits={"user": (3, 300.0, 600.0)})
        auth.THROTTLE = th
        try:
            for i in range(3):
                self.assertIsNone(s.authenticate(c, "adm", "wrong", "10.0.0.%d" % i))
            self.assertEqual(code_of(s.authenticate, c, "adm", "wrong", "10.0.1.1"), "forbidden")     # wrong guesses are refused
            self.assertEqual(s.authenticate(c, "adm", "Xk9#mPq2vLz!", "10.0.2.2")["name"], "adm")     # the owner still gets in
        finally:
            auth.THROTTLE = old

    # 9 ------------------------------------------------------------------------------------------------
    def test_shared_logs_drop_other_projects(self):
        with open(os.path.join(self.cdir, "projects.yml"), "w") as f:
            f.write("default: p\nprojects:\n  p: {enabled: true}\n  secretproj: {enabled: true}\n")
        os.makedirs(os.path.join(self.cdir, "secretproj"))
        with open(os.path.join(self.cdir, "secretproj", "main.yml"), "w") as f:
            f.write("{}\n")
        c = self.ctx()
        lp = s.log_file(c, "supervisor")
        os.makedirs(os.path.dirname(lp), exist_ok=True)
        with open(lp, "w") as f:
            f.write("2026-01-01 10:00:00,000 INFO sup engine p started\n"
                    "2026-01-01 10:00:01,000 INFO sup engine secretproj started (pid 5)\n"
                    "2026-01-01 10:00:02,000 INFO sup supervisor tick\n")
        msgs = [i["msg"] for i in s.logs(c, source="supervisor")]
        self.assertEqual(len(msgs), 2)
        self.assertFalse([m for m in msgs if "secretproj" in m])
        self.assertEqual(len(s.logs(c, source="supervisor", all_projects=True)), 3)

    # 10 -----------------------------------------------------------------------------------------------
    def test_fingerprint_sees_same_size_commit_in_one_mtime_tick(self):
        c = self.ctx()
        ro = c.db_ro()
        real = os.stat
        frozen = real(ro.path)

        def fake_stat(p, *a, **kw):
            if str(p).startswith(ro.path):
                return frozen
            return real(p, *a, **kw)
        with mock.patch.object(os, "stat", fake_stat):
            f1 = s._db_fingerprint(ro.path, ro)
            self.db.set_meta("zz", "1")
            f2 = s._db_fingerprint(ro.path, ro)
        self.assertNotEqual(f1, f2)

    # 11 -----------------------------------------------------------------------------------------------
    def test_prune_nan_inf_and_alert_query_labels_and_where(self):
        c = self.ctx()
        for v in (float("nan"), float("inf"), "x", None):
            self.assertEqual(code_of(s.state_prune, c, v), "invalid", v)
        self.make_alerts()
        row = self.db.q1("SELECT rule_id, grp, skey FROM series WHERE rule_id LIKE 'disk%' LIMIT 1")
        self.db.x("UPDATE series SET labels=? WHERE rule_id=? AND grp=? AND skey=?",
                  (json.dumps({"host": "a", "bad label!": "v", "9x": "w"}), row["rule_id"], row["grp"], row["skey"]))
        aid = [i["id"] for i in s.alerts(c, state="all")["items"] if i["rule"] == row["rule_id"] and i["group"] == row["grp"]][0]
        out = s.alert_query(self.ctx(), aid)
        self.assertNotIn("bad label", out["query"])
        self.assertNotIn("9x", out["query"])
        self.assertEqual(code_of(s.debug_db_rows, c, "series", where=["a"]), "invalid")

    # 12 -----------------------------------------------------------------------------------------------
    def test_db_backup_unwritable_dir_is_a_clear_error(self):
        c = self.ctx()
        blocker = os.path.join(self.tmp, "afile")
        with open(blocker, "w") as f:
            f.write("x")
        try:
            s.db_backup(c, os.path.join(blocker, "sub", "b.sqlite"))
        except ServiceError as e:
            self.assertEqual(e.code, "internal")
            self.assertIn("backup directory", e.message)
        else:
            self.fail("expected ServiceError")


if __name__ == "__main__":
    unittest.main()
