"""alm.auth: scrypt hashing, policy, default admin, throttling; plus the service-level authenticate()."""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from alm import auth, service
from alm.db import Db
from alm.service import Context, ServiceError

FAST = dict(n=2 ** 4, r=1, p=1)


class HashTests(unittest.TestCase):
    def test_format_and_roundtrip(self):
        h = auth.hash_password("Correct-Horse-9", **FAST)
        parts = h.split("$")
        self.assertEqual(parts[0], "scrypt")
        self.assertEqual(parts[1:4], ["16", "1", "1"])
        self.assertEqual(len(bytes.fromhex(parts[4])), 16)
        self.assertTrue(auth.verify_password("Correct-Horse-9", h))
        self.assertFalse(auth.verify_password("correct-horse-9", h))

    def test_salt_is_random(self):
        self.assertNotEqual(auth.hash_password("x", **FAST), auth.hash_password("x", **FAST))

    def test_malformed_hashes_never_raise(self):
        for bad in ("", "plain", "scrypt$a$b$c$d$e", "md5$1$1$1$00$00", "scrypt$16$1$1$zz$00", None,
                    "scrypt$%d$8$1$00$00" % (2 ** 30)):
            self.assertFalse(auth.verify_password("x", bad))

    def test_unicode_password(self):
        h = auth.hash_password("pässwörd-Ünï-1234", **FAST)
        self.assertTrue(auth.verify_password("pässwörd-Ünï-1234", h))

    def test_fingerprint_changes_with_hash(self):
        a, b = auth.hash_password("x", **FAST), auth.hash_password("x", **FAST)
        self.assertEqual(auth.fingerprint(a), auth.fingerprint(a))
        self.assertNotEqual(auth.fingerprint(a), auth.fingerprint(b))


class PolicyTests(unittest.TestCase):
    def test_good(self):
        self.assertEqual(auth.check_policy("Abcdefghij12"), [])

    def test_each_rule(self):
        self.assertTrue(auth.check_policy("Abc1"))                      # too short
        self.assertTrue(any("upper" in p for p in auth.check_policy("abcdefghij12")))
        self.assertTrue(any("lower" in p for p in auth.check_policy("ABCDEFGHIJ12")))
        self.assertTrue(any("digit" in p for p in auth.check_policy("Abcdefghijkl")))
        self.assertTrue(any("admin" in p for p in auth.check_policy("admin")))
        self.assertTrue(any("differ" in p for p in auth.check_policy("Abcdefghij12", old="Abcdefghij12")))
        self.assertTrue(any("user name" in p for p in auth.check_policy("Alice1234567", name="alice1234567")))
        self.assertTrue(auth.check_policy("A1a" * 100))                 # too long

    def test_exactly_12_ok(self):
        self.assertEqual(auth.check_policy("Aa1" + "x" * 9), [])
        self.assertTrue(auth.check_policy("Aa1" + "x" * 8))


class ThrottleTests(unittest.TestCase):
    def test_lock_after_five_and_expiry(self):
        t = [1000.0]
        th = auth.Throttle(clock=lambda: t[0])
        for _ in range(4):
            th.fail("user", "u")
        self.assertEqual(th.locked("user", "u"), 0)
        th.fail("user", "u")
        self.assertAlmostEqual(th.locked("user", "u"), 60, delta=1)
        t[0] += 61
        self.assertEqual(th.locked("user", "u"), 0)

    def test_idle_keys_are_forgotten(self):
        t = [1000.0]
        th = auth.Throttle(clock=lambda: t[0], window_s=60)
        for i in range(3000):
            th.fail("user", "u%d" % i)                    # failed once, never locked
        t[0] += 120
        th.fail("user", "fresh")
        self.assertLess(len(th._d), 10)

    def test_flood_of_distinct_names_is_bounded_and_fast(self):
        import time as _t
        th = auth.Throttle(max_fails=1, max_keys=1000)            # every failure locks: the worst case for retention
        t0 = _t.time()
        for i in range(20000):
            th.fail("user", "x%d" % i)
        self.assertLess(_t.time() - t0, 3.0)                      # was O(n^2): 42 s for 50k
        self.assertEqual(sum(1 for k in th._d if k[0] == "user"), 1000)
        self.assertGreater(th.locked("user", "x0"), 0)             # keys that were tracked keep their lock
        th.fail("ip", "1.2.3.4")                                   # a different kind has its own budget
        self.assertGreater(th.locked("ip", "1.2.3.4"), 0)

    def test_idle_entries_are_swept_periodically(self):
        t = [1000.0]
        th = auth.Throttle(clock=lambda: t[0], window_s=60, sweep_s=10)
        for i in range(500):
            th.fail("user", "u%d" % i)
        t[0] += 120
        th.fail("user", "fresh")
        self.assertEqual(len([k for k in th._d if k[0] == "user"]), 1)

    def test_old_failures_do_not_add_up(self):
        t = [1000.0]
        th = auth.Throttle(clock=lambda: t[0], window_s=60)
        for _ in range(4):
            th.fail("user", "u")
        t[0] += 300
        th.fail("user", "u")
        self.assertEqual(th.locked("user", "u"), 0)

    def test_success_resets_and_keys_are_separate(self):
        th = auth.Throttle(clock=lambda: 1.0)
        for _ in range(4):
            th.fail("ip", "1.2.3.4")
        th.ok("ip", "1.2.3.4")
        th.fail("ip", "1.2.3.4")
        self.assertEqual(th.locked("ip", "1.2.3.4"), 0)
        for _ in range(5):
            th.fail("user", "bob")
        self.assertGreater(th.locked("user", "bob"), 0)
        self.assertEqual(th.locked("user", "alice"), 0)
        self.assertEqual(th.locked("ip", "bob"), 0)


class DefaultAdminAndServiceAuth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-auth-")
        os.makedirs(os.path.join(self.tmp, "config", "p"))
        for rel, txt in (("main.yml", "default: {}\ndatasources: {prometheus: {G: ['127.0.0.1:1']}}\n"),):
            with open(os.path.join(self.tmp, "config", "p", rel), "w") as f:
                f.write(txt)
        self.ctx = Context(project="p", base=self.tmp, config_dir=os.path.join(self.tmp, "config"))
        auth.THROTTLE.reset()
        self._orig = auth.hash_password
        auth.hash_password = lambda pw, n=2 ** 4, r=1, p=1: self._orig(pw, n, r, p)     # fast hashes for tests

    def tearDown(self):
        auth.hash_password = self._orig
        auth.THROTTLE.reset()
        self.ctx.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_ensure_default_admin_once(self):
        db = self.ctx.db_rw()
        self.assertTrue(auth.ensure_default_admin(db))
        self.assertFalse(auth.ensure_default_admin(db))
        u = db.get_user("admin")
        self.assertEqual((u["role"], u["must_change"]), ("admin", 1))
        self.assertTrue(auth.verify_password("admin", u["pw_hash"]))

    def test_login_does_not_create_admin_on_empty_users_table(self):
        # an emptied table (default project switched, database restored) must not make admin/admin work for a stranger
        self.assertIsNone(service.authenticate(self.ctx, "admin", "admin", ip="1.1.1.1"))
        self.assertEqual(self.ctx.db_rw().users(), [])

    def test_login_returns_must_change_for_default_admin(self):
        service.ensure_admin(self.ctx)                                              # web start / `alm user` creates it, not the login
        u = service.authenticate(self.ctx, "admin", "admin", ip="1.1.1.1")
        self.assertTrue(u["must_change"])
        self.assertEqual(u["role"], "admin")
        self.assertNotIn("pw_hash", u)

    def test_bad_password_returns_none_and_unknown_user_too(self):
        service.ensure_admin(self.ctx)
        self.assertIsNone(service.authenticate(self.ctx, "admin", "nope"))
        self.assertIsNone(service.authenticate(self.ctx, "ghost", "nope"))

    def test_throttle_is_per_user_and_ip_pair(self):
        service.ensure_admin(self.ctx)
        for _ in range(5):
            self.assertIsNone(service.authenticate(self.ctx, "admin", "bad", ip="9.9.9.9"))
        with self.assertRaises(ServiceError) as cm:
            service.authenticate(self.ctx, "admin", "admin", ip="9.9.9.9")        # the attacking pair is locked
        self.assertEqual(cm.exception.code, "forbidden")
        self.assertGreater(cm.exception.details["retry_after"], 0)
        self.assertIsNotNone(service.authenticate(self.ctx, "admin", "admin", ip="8.8.8.8"))   # the real admin elsewhere still logs in
        with self.assertRaises(ServiceError):
            service.authenticate(self.ctx, "other", "x", ip="9.9.9.9")             # the ip itself is locked for any user

    def test_user_counter_never_locks_but_reports_spraying(self):
        service.ensure_admin(self.ctx)
        for i in range(55):
            service.authenticate(self.ctx, "admin", "bad", ip="10.0.%d.%d" % (i // 200, i % 200 + 1))   # 55 distinct ips, none locked
        self.assertIsNotNone(service.authenticate(self.ctx, "admin", "admin", ip="7.7.7.7"))       # the real admin is NOT locked out
        self.assertEqual(auth.THROTTLE.locked("user", "admin"), 0)
        self.assertEqual(auth.THROTTLE.pop_spray(), ["admin"])
        self.assertEqual(auth.THROTTLE.pop_spray(), [])

    def test_change_password_flow_and_revocation(self):
        service.ensure_admin(self.ctx)
        u = service.authenticate(self.ctx, "admin", "admin")
        self.assertIsNotNone(service.session_user(self.ctx, "admin", u["fp"]))
        with self.assertRaises(ServiceError) as cm:
            service.change_password(self.ctx, "admin", "admin", "short")
        self.assertEqual(cm.exception.code, "invalid")
        with self.assertRaises(ServiceError) as cm:
            service.change_password(self.ctx, "admin", "WRONG", "Abcdefghij12")
        self.assertEqual(cm.exception.code, "forbidden")
        res = service.change_password(self.ctx, "admin", "admin", "Abcdefghij12")
        self.assertFalse(res["must_change"])
        self.assertIsNone(service.session_user(self.ctx, "admin", u["fp"]))      # old session revoked
        self.assertIsNotNone(service.authenticate(self.ctx, "admin", "Abcdefghij12"))
        self.assertIsNone(service.authenticate(self.ctx, "admin", "admin"))

    def test_users_admin_functions(self):
        service.ensure_admin(self.ctx)
        service.user_add(self.ctx, "linh", "Abcdefghij12", "viewer")
        with self.assertRaises(ServiceError):
            service.user_add(self.ctx, "linh", "Abcdefghij12", "viewer")           # conflict
        with self.assertRaises(ServiceError):
            service.user_add(self.ctx, "bad name", "Abcdefghij12", "viewer")
        with self.assertRaises(ServiceError):
            service.user_add(self.ctx, "x1", "weak", "viewer")
        with self.assertRaises(ServiceError):
            service.user_add(self.ctx, "x1", "Abcdefghij12", "root")
        self.assertEqual({u["name"] for u in service.users(self.ctx)}, {"admin", "linh"})
        service.user_lock(self.ctx, "linh")
        self.assertIsNone(service.authenticate(self.ctx, "linh", "Abcdefghij12"))     # locked: same answer as a wrong password
        self.assertIsNone(service.session_user(self.ctx, "linh", "x"))
        service.user_unlock(self.ctx, "linh")
        self.assertIsNotNone(service.authenticate(self.ctx, "linh", "Abcdefghij12"))
        service.user_passwd(self.ctx, "linh", "Zyxwvutsrq99")
        self.assertIsNotNone(service.authenticate(self.ctx, "linh", "Zyxwvutsrq99"))
        with self.assertRaises(ServiceError):
            service.user_delete(self.ctx, "admin")                                 # last admin
        service.user_delete(self.ctx, "linh")
        with self.assertRaises(ServiceError) as cm:
            service.user_delete(self.ctx, "linh")
        self.assertEqual(cm.exception.code, "not_found")
        with self.assertRaises(ServiceError):
            service.user_lock(self.ctx, "admin")                                   # last active admin


if __name__ == "__main__":
    unittest.main()
