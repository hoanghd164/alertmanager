"""Review round 3 fixes K19-K24: broken main.yml, unknown -p, diff secret masking, job coverage, login throttle, CLI crashes."""
import os
import stat
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from alm import auth, cli, cli_write, service  # noqa: E402
from alm.service import Context, ServiceError  # noqa: E402
from test_cli import CliEnv  # noqa: E402


def code_of(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except ServiceError as e:
        return e.code
    return None


class BrokenMain(CliEnv):
    def test_rule_enable_with_unparsable_main_is_a_clean_error(self):
        with open(os.path.join(self.pdir, "main.yml"), "w") as f:
            f.write("default: {a: [unclosed\n  x: : :\n")
        # repair path: the rule files are scanned directly, so enable/disable/set work while main.yml is unparsable
        self.assertIsNone(code_of(service._raw_rule_exists, self.ctx(), "disk"))
        for args in (("rule", "disable", "disk"), ("rule", "set", "disk", "for=5m"), ("rule", "enable", "disk")):
            rc, out, err = self.run_cli(*args)
            self.assertEqual(rc, 0, err)
        rc, out, err = self.run_cli("rule", "disable", "nosuchrule")
        self.assertNotEqual(rc, 0)
        self.assertNotIn("Traceback", err)


class UnknownProject(CliEnv):
    def test_unknown_project_writes_nothing(self):
        c = Context(project="nosuch", base=self.tmp, config_dir=self.cdir, clock=self.clock)
        self._ctxs.append(c)
        for fn in (lambda: service.silence_save(c, rule="disk", until="1h", reason="x", by="t"),
                   lambda: service.state_reset(c, wait=False), lambda: service.engine_control(c, "pause", wait=False),
                   lambda: service.db_vacuum(c)):
            self.assertEqual(code_of(fn), "not_found")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "db", "nosuch.sqlite")))

    def test_broken_project_uses_custom_database_path(self):
        main = open(os.path.join(self.pdir, "main.yml")).read()
        custom = os.path.join(self.tmp, "custom.sqlite")
        self.write("main.yml", main + "\ndefault:\n  database: {path: %s}\n" % custom if "default:" not in main else
                   main.replace("default:", "default:\n  database: {path: %s}" % custom, 1))
        self.write("notify.yml", open(os.path.join(self.pdir, "notify.yml")).read().replace("channel: tg", "channel: gone"))
        c = self.ctx()
        self.assertIsNone(c.project_or_none())
        self.assertEqual(c.db_file, custom)


class MaskDiff(unittest.TestCase):
    def mask(self, text, other=None):
        return "".join(cli._mask_diff_lines(text.splitlines(True), other)[0])

    def test_leaks(self):
        cases = {
            "password: ab#cd\n": "cd",
            "password: ab cd, ef}\n": "ef",
            'password: "a\\"bSECRET"\n': "SECRET",
            "- password=abcSECRET\n": "SECRET",
            "bot_token=1:SECRETTOK\n": "SECRET",
            "x: {bot_token: 'q''SECRET', chat: 1}\n": "SECRET",
            "bot_token: >-\n  123:SECRETABC\n  more\nchat: 1\n": "SECRET",
            "proxy: http://u:SECRETPW@h:1/\n": "SECRET",
            "api_key: 'SECRETKEY' # c\n": "SECRET",
        }
        for src, leak in cases.items():
            out = self.mask(src)
            self.assertNotIn(leak, out, src)
        self.assertIn("chat: 1", self.mask("bot_token: >-\n  123:ABC\nchat: 1\n"))
        self.assertIn("# c", self.mask("password: x # c\n"))

    def test_no_false_positive_on_monkey(self):
        self.assertEqual(self.mask("monkey: banana\nkeyboard: x\n"), "monkey: banana\nkeyboard: x\n")

    def test_rotation_is_visible(self):
        _, old = cli._mask_diff_lines(["bot_token: 111:AAA\n"])
        new = "".join(cli._mask_diff_lines(["bot_token: 222:BBB\n"], old)[0])
        self.assertIn("<hidden (changed)>", new)
        same = "".join(cli._mask_diff_lines(["bot_token: 111:AAA\n"], old)[0])
        self.assertNotIn("changed", same)
        self.assertNotIn("BBB", new)


class JobCoverage(unittest.TestCase):
    def test_or_of_two_jobs(self):
        q = 'up{job="a"}==0 or up{job="b"}==0'
        self.assertTrue(service._job_coverage(q, "a"))
        self.assertTrue(service._job_coverage(q, "b"))
        self.assertFalse(service._job_coverage(q, "c"))
        self.assertIsNone(service._job_coverage('label_replace(up{job="a"}, "job", "x", "", "")', "a"))


class Throttle(unittest.TestCase):
    def setUp(self):
        import shutil
        import tempfile
        auth.THROTTLE.reset()
        self.tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.tmp, "config", "p"))
        open(os.path.join(self.tmp, "config", "p", "main.yml"), "w").write("datasources: {}\n")
        self.ctx = Context(project="p", base=self.tmp, config_dir=os.path.join(self.tmp, "config"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(auth.THROTTLE.reset)
        self.addCleanup(self.ctx.close)

    def test_valid_login_does_not_reset_ip_counter(self):
        service.ensure_admin(self.ctx)
        for _ in range(4):
            service.authenticate(self.ctx, "other", "bad", ip="5.5.5.5")
        self.assertIsNotNone(service.authenticate(self.ctx, "admin", "admin", ip="5.5.5.5"))
        service.authenticate(self.ctx, "other2", "bad", ip="5.5.5.5")
        self.assertEqual(code_of(service.authenticate, self.ctx, "other3", "bad", ip="5.5.5.5"), "forbidden")


class CliCrash(CliEnv):
    def test_unexpected_exception_exit_2_one_line(self):
        with mock.patch.dict(cli.COMMANDS, {"version": lambda a, c, o: 1 / 0}):
            rc, out, err = self.run_cli("version")
            self.assertEqual(rc, 2)
            self.assertEqual(len(err.strip().splitlines()), 1)
            rc, out, err = self.run_cli("-v", "version")
            self.assertEqual(rc, 2)
            self.assertIn("Traceback", err)

    def test_describe_hides_secrets(self):
        self.assertNotIn("SECRET", cli_write._describe("bot_token", "SECRET"))
        self.assertNotIn("1234567", cli_write._describe("database.password", 1234567))
        self.assertIn("for=3m", cli_write._describe("for", "3m"))

    def test_mask_settings_masks_int_secret(self):
        self.assertNotEqual(service.mask_settings({"password": 12345678901234567})["password"], 12345678901234567)

    def test_db_backup_is_private(self):
        self.make_alerts()
        r = service.db_backup(self.ctx())
        self.assertEqual(stat.S_IMODE(os.stat(r["path"]).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(r["path"])).st_mode), 0o700)


class LogsFollow(CliEnv):
    def test_follow_keeps_records_whole(self):
        path = os.path.join(self.tmp, "x.log")
        open(path, "w").write("")
        parts = ["2026-12-07 10:00:00 ERROR a boom\nTraceback (most recent call last):\n  File SECRETLINE", "\n2026-12-07 10:00:01 INFO a fine\n"]
        calls = {"n": 0}
        real_sleep = cli.time.sleep

        def fake_sleep(_):
            if calls["n"] < len(parts):
                with open(path, "a") as f:
                    f.write(parts[calls["n"]])
            calls["n"] += 1
        with mock.patch.object(service, "log_file", lambda c, s: path), mock.patch.object(cli.time, "sleep", fake_sleep):
            rc, out, err = self.run_cli("logs", "-f", "--timeout", "1", "--level", "error")
        self.assertEqual(rc, 0, err)
        self.assertIn("boom", out)
        self.assertIn("SECRETLINE", out)       # continuation line stays with its ERROR record
        self.assertNotIn("fine", out)
        del real_sleep


if __name__ == "__main__":
    unittest.main()
