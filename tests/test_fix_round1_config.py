"""Round-1 review fixes in config.py / projects.py / paths.py / util.py (deterministic, temp dirs only)."""
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from alm import config, paths, projects, util  # noqa: E402

MAIN = """default:
  interval: 30
  config_files: [rules/c.yml]
  rule_defaults: {for: 2m, every: 30s, notify: r1}
%s
datasources:
  prometheus:
    DEFAULT: [127.0.0.1:9090]
"""
NOTIFY = """channels:
  ch: {type: %s, bot_token: "123456:abcdefghijklmnop"}
receivers:
  r1: {channel: ch, chat_id: -100123}
groups: {}
contacts: {}
"""
RULES = """rules:
  - id: cpu-high
    query: up
    unit: '%%'
    levels: {80: warning}
%s
"""


def mkproject(root, name, extra_default="", ctype="telegram", rule_extra=""):
    d = os.path.join(root, name)
    os.makedirs(os.path.join(d, "rules"))
    with open(os.path.join(d, "main.yml"), "w") as f:
        f.write(MAIN % extra_default)
    with open(os.path.join(d, "notify.yml"), "w") as f:
        f.write(NOTIFY % ctype)
    with open(os.path.join(d, "rules", "c.yml"), "w") as f:
        f.write(RULES % rule_extra)
    return d


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = os.path.join(self.tmp, "config")
        os.makedirs(self.cfg)
        self.reg = os.path.join(self.cfg, "projects.yml")


class ChannelType(Base):
    def test_uppercase_type_normalised_for_send(self):
        d = mkproject(self.cfg, "p", ctype="Telegram ")
        proj = config.load_project(d)
        self.assertEqual(proj.notify.channels["ch"]["type"], "telegram")
        self.assertEqual(proj.notify.receiver_info("r1")["type"], "telegram")


class Registry(Base):
    def test_missing_main_yml_does_not_drop_or_disable(self):
        mkproject(self.cfg, "a")
        mkproject(self.cfg, "b")
        projects.load(self.reg, enable=["a", "b"])
        projects.set_enabled("a", True, self.reg)
        projects.set_enabled("b", True, self.reg)
        os.rename(os.path.join(self.cfg, "b", "main.yml"), os.path.join(self.cfg, "b", "main.yml.x"))
        self.assertNotIn("b", projects.load(self.reg)["projects"])           # reading hides it
        projects.set_web(title="T", path=self.reg)                          # an unrelated save
        os.rename(os.path.join(self.cfg, "b", "main.yml.x"), os.path.join(self.cfg, "b", "main.yml"))
        self.assertEqual(projects.enabled(self.reg), ["a", "b"])

    def test_zero_byte_registry_refused(self):
        mkproject(self.cfg, "a")
        projects.load(self.reg, enable=["a"])
        open(self.reg, "w").close()
        with self.assertRaises(ValueError):
            projects.set_enabled("a", True, self.reg)
        self.assertEqual(os.path.getsize(self.reg), 0)                      # not overwritten
        with self.assertRaises(ValueError):
            projects.enabled(self.reg)

    def test_name_re_rejects_trailing_newline(self):
        with self.assertRaises(ValueError):
            projects.check_name("abc\n")
        self.assertFalse(config.NAME_RE.match("abc\n"))
        self.assertFalse(config.ID_RE.match("ab-c\n"))
        self.assertTrue(config.NAME_RE.match("ok_name.1"))

    def test_discover_escapes_glob(self):
        weird = os.path.join(self.tmp, "c[on]fig")
        os.makedirs(weird)
        mkproject(weird, "a")
        self.assertEqual(projects.discover(os.path.join(weird, "projects.yml")), ["a"])

    def test_delete_symlink_moves_only_link(self):
        mkproject(self.cfg, "a")
        real = mkproject(self.tmp, "real")
        os.symlink(real, os.path.join(self.cfg, "b"))
        projects.load(self.reg)
        projects.delete("b", self.reg)
        self.assertTrue(os.path.isfile(os.path.join(real, "main.yml")))
        self.assertFalse(os.path.lexists(os.path.join(self.cfg, "b")))


class SharedDb(Base):
    def test_two_projects_same_database_path(self):
        a = mkproject(self.cfg, "a", "  database: {path: db/shared.sqlite}")
        mkproject(self.cfg, "b", "  database: {path: db/shared.sqlite}")
        errs, _ = config.lint(config.load_project(a))
        self.assertTrue(any("same database file as project 'b'" in e for e in errs), errs)

    def test_distinct_default_is_fine(self):
        a = mkproject(self.cfg, "a")
        mkproject(self.cfg, "b")
        errs, _ = config.lint(config.load_project(a))
        self.assertFalse(any("same database" in e for e in errs))


class Settings(Base):
    def test_restart_warning(self):
        d = mkproject(self.cfg, "a")
        config.write_settings(d, {"database": {"path": "db/x.sqlite"}, "logging": {"level": "debug"}})
        w = config.last_write_warnings()
        self.assertTrue(any("database.path" in x and "restart" in x for x in w), w)
        self.assertTrue(any("logging.level" in x for x in w), w)
        config.write_settings(d, {"interval": 31})
        self.assertEqual(config.last_write_warnings(), [])

    def test_override_hysteresis_validated(self):
        base = {"id": "x1", "query": "up", "unit": "%", "notify": "r1", "levels": {80: "warning", 90: "critical"}}
        for bad in (-1, 1e300, float("inf")):
            raw = dict(base, overrides=[{"match": {"a": "b"}, "hysteresis": bad}])
            _r, errs = config.parse_rule(raw, {})
            self.assertTrue(any("hysteresis" in e for e in errs), (bad, errs))
        _r, errs = config.parse_rule(dict(base, hysteresis=1e300), {})
        self.assertTrue(any("hysteresis" in e for e in errs), errs)

    def test_unknown_nested_keys_warn(self):
        d = mkproject(self.cfg, "a", "  flapping: {windw_seconds: 5}\n  datasource_policy: {bogus: 1}")
        proj = config.load_project(d)
        txt = "\n".join(proj.load_warnings)
        self.assertIn("default.flapping.windw_seconds", txt)
        self.assertIn("default.datasource_policy.bogus", txt)
        self.assertNotIn("default.flapping.window_seconds", txt)

    def test_proxy_enable_and_placeholder(self):
        d = mkproject(self.cfg, "a", "  datasource_policy: {proxies: {enable: 'yes'}}")
        with self.assertRaises(config.ConfigError) as cm:
            config.load_project(d)
        self.assertIn("proxies.enable", str(cm.exception))
        shutil.rmtree(d)
        d = mkproject(self.cfg, "a", "  telegram_proxies: {enable: true}")
        with self.assertRaises(config.ConfigError) as cm:
            config.load_project(d)
        self.assertIn("placeholder", str(cm.exception))

    def test_repeat_lint_warning(self):
        d = mkproject(self.cfg, "a", rule_extra="    repeat: 10s\n    every: 30s")
        _e, warns = config.lint(config.load_project(d))
        self.assertTrue(any("`repeat`" in w for w in warns), warns)
        d2 = mkproject(self.cfg, "b", rule_extra="    repeat: 10m")
        _e, warns = config.lint(config.load_project(d2))
        self.assertFalse(any("`repeat`" in w for w in warns))


class Paths(Base):
    def test_db_owner_special_chars(self):
        d = os.path.join(self.tmp, "we#ird %41 dir")
        os.makedirs(d)
        p = os.path.join(d, "x.sqlite")
        c = sqlite3.connect(p)
        c.execute("CREATE TABLE meta(key TEXT, value TEXT)")
        c.execute("INSERT INTO meta VALUES('project_dir','/some/dir')")
        c.commit()
        c.close()
        self.assertEqual(paths._db_owner(p), "/some/dir")


class Util(Base):
    def test_parse_duration_subsecond_and_inf(self):
        self.assertEqual(util.parse_duration("0.5s"), 1)
        self.assertEqual(util.parse_duration(0.5), 1)
        self.assertEqual(util.parse_duration("1.5s"), 1)
        self.assertEqual(util.parse_duration("0"), 0)
        for bad in (float("inf"), float("nan"), "1e999"):
            with self.assertRaises(ValueError):
                util.parse_duration(bad)

    def test_secret_by_original_name(self):
        real = os.path.join(self.tmp, "real.txt")
        link = os.path.join(self.tmp, "notify.yml")
        with open(real, "w") as f:
            f.write("a")
        os.chmod(real, 0o644)
        os.symlink(real, link)
        util.atomic_write(link, "b")
        self.assertEqual(os.stat(real).st_mode & 0o077, 0)

    def test_backup_pruning_survives_clock_going_back(self):
        p = os.path.join(self.tmp, "f.txt")
        bk = os.path.join(self.tmp, "bk")
        with open(p, "w") as f:
            f.write("0")
        os.makedirs(bk)
        for i in range(3):                                  # "future" backups already present
            with open(os.path.join(bk, "f.txt.29990101-00000%d" % i), "w") as f:
                f.write("old")
        util.atomic_write(p, "1", backup_dir=bk, keep=3)
        names = sorted(os.listdir(bk))
        self.assertEqual(len(names), 3)
        newest_content = [open(os.path.join(bk, n)).read() for n in names]
        self.assertIn("0", newest_content)                  # the fresh backup survived, the oldest "future" one went

    def test_config_backup_survives_clock_going_back(self):
        pd = os.path.join(self.tmp, "p")
        os.makedirs(os.path.join(pd, ".backup"))
        f = os.path.join(pd, "main.yml")
        with open(f, "w") as fh:
            fh.write("fresh")
        import hashlib
        h = hashlib.sha1(config._rel(pd, f).encode()).hexdigest()[:6]
        for i in range(2):
            with open(os.path.join(pd, ".backup", "main.yml.29990101-00000%d.%s" % (i, h)), "w") as fh:
                fh.write("old")
        config._backup_file(pd, f, keep=2)
        left = [open(os.path.join(pd, ".backup", n)).read() for n in os.listdir(os.path.join(pd, ".backup"))]
        self.assertIn("fresh", left)
        self.assertEqual(len(left), 2)


if __name__ == "__main__":
    unittest.main()
