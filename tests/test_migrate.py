"""alm config migrate: legacy layout -> new layout. config/vng and config/demo are only READ."""
from __future__ import annotations

import os
import shutil
import stat
import tempfile
import unittest

import yaml

from alm import config as cfgmod
from alm import migrate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOKEN = "123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"

LEGACY_MAIN = """
default:
  interval: 10
  startup: {silence_existing: true}
  notify_band_change: both
  rule_defaults:
    notify: {bot_id: '%s', chat_id: -100123, topic_id: 5}
    contacts: [alice]
    verify: 3
    resend: 6
    drop_labels: [job]
  healthcheck:
    enable: true
    schedules: ["08:00", {type: weekly, weekday: Mon, at: "08:00"}]
    telegram: {bot_id: '%s', chat_id: -100999}
  silences: [{id: s1, rule: x}]
  datasource_policy: {active_per_group: 2, cooldown_seconds: 60, timeout_seconds: 3}
  config_files: [a.yml]
  datasources:
    prometheus:
      G: ['127.0.0.1:9090']
rules:
  - title: Inline Rule
    query: up
    states: {0: down, 1: up}
    bad: [0]
""" % (TOKEN, TOKEN)
LEGACY_A = """
rules:
  - title: Disk Full
    query: disk
    levels: {80: warning, 90: critical}
    verify: 5
    resend: 2
    every: 1m
  - title: Disk Full
    query: disk2
    levels: {1: warning}
    unit: x
    notify: {bot_id: '%s', chat_id: -100555}
    silence_existing: false
  - title: Old Format
    query: ceph_health_status
    compare: '!='
    values: {threshold_warn: [{1: WARN}]}
  - title: No query
  - title: Contacts
    query: q
    states: {0: bad}
    bad: {0: critical}
    contacts: ['@bob']
    notify_band_change: improving
""" % TOKEN


class Legacy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-mig-")
        self.src = os.path.join(self.tmp, "old")
        os.makedirs(self.src)
        with open(os.path.join(self.src, "main.yml"), "w") as f:
            f.write(LEGACY_MAIN)
        with open(os.path.join(self.src, "a.yml"), "w") as f:
            f.write(LEGACY_A)
        self.dst = os.path.join(self.tmp, "new", "proj")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_conversion_details(self):
        rep = migrate.convert(self.src, self.dst)
        self.assertEqual((rep.rules_converted, rep.rules_skipped), (4, 2))
        proj = cfgmod.load_project(self.dst)
        errs, warns = cfgmod.lint(proj)
        self.assertEqual(errs, [])
        by = {r.id: r for r in proj.rules}
        self.assertEqual(set(by), {"inline-rule", "disk-full", "disk-full-2", "contacts"})        # ids from titles, unique
        self.assertEqual(by["inline-rule"].for_s, 30)                                            # verify 3 x interval 10s
        self.assertEqual(by["inline-rule"].every_s, 10)
        self.assertEqual(by["disk-full"].for_s, 300)                                             # verify 5 x every 1m
        self.assertEqual(by["disk-full"].repeat_s, 120)                                          # resend 2 x 1m
        self.assertEqual(by["contacts"].band_change, "improving")
        self.assertEqual(by["contacts"].contacts, ["bob"])
        self.assertEqual(by["inline-rule"].repeat_s, 60)                                         # default resend 6 x 10s
        self.assertEqual(by["disk-full"].unit, "")                                               # explicit unit is required by the new format
        self.assertEqual(proj.settings["interval"], 10)
        self.assertEqual(proj.settings["notify_band_change"], "both")
        self.assertEqual(proj.settings["datasource_policy"]["timeout_seconds"], 3)
        self.assertEqual(list(proj.datasources), ["G"])
        self.assertEqual(proj.settings["rule_defaults"]["notify"], "default")
        self.assertEqual(proj.notify.resolve("default"), ["default-chat"])
        self.assertEqual(proj.notify.receivers["default-chat"]["topic_id"], 5)
        self.assertEqual(proj.notify.receivers[by["disk-full-2"].notify["default"]]["chat_id"], -100555)     # other chat -> own receiver
        self.assertEqual(proj.settings["healthcheck"]["notify"], "healthcheck")
        self.assertEqual(proj.settings["healthcheck"]["schedules"], ["08:00"])
        self.assertEqual(list(proj.notify.channels), ["tg-main"])                                # one bot token -> one channel

    def test_reports_everything_unconverted(self):
        rep = migrate.convert(self.src, self.dst)
        text = "\n".join(rep.messages)
        self.assertIn("old compare/values/alerts format", text)
        self.assertIn("'Old Format'", text)
        self.assertIn("'No query'", text)
        self.assertIn("silence(s)", text)
        self.assertIn("weekly/monthly", text)
        self.assertIn("active_per_group=2", text)
        self.assertIn("cooldown_seconds", text)
        self.assertIn("silence_existing=false", text)

    def test_tokens_never_in_messages_and_file_is_private(self):
        rep = migrate.convert(self.src, self.dst)
        self.assertNotIn("AAAAAAAAAA", "\n".join(rep.messages))
        mode = stat.S_IMODE(os.stat(os.path.join(self.dst, "notify.yml")).st_mode)
        self.assertEqual(mode, 0o600)
        with open(os.path.join(self.dst, "notify.yml")) as f:
            self.assertIn(TOKEN, f.read())

    def test_refuses_overwrite_and_bad_input(self):
        migrate.convert(self.src, self.dst)
        with self.assertRaises(migrate.MigrateError):
            migrate.convert(self.src, self.dst)
        migrate.convert(self.src, self.dst, overwrite=True)
        with self.assertRaises(migrate.MigrateError):
            migrate.convert(os.path.join(self.tmp, "nope"), self.dst + "x")
        with self.assertRaises(migrate.MigrateError):
            migrate.convert(self.src, self.src, overwrite=True)

    def test_missing_config_file_and_datasources_reported(self):
        with open(os.path.join(self.src, "main.yml"), "w") as f:
            f.write("default:\n  config_files: [missing.yml]\nrules: []\n")
        rep = migrate.convert(self.src, self.dst)
        text = "\n".join(rep.messages)
        self.assertIn("missing.yml not found", text)
        self.assertIn("no datasources.prometheus", text)

    def test_slug(self):
        self.assertEqual(migrate.slug("Ceph OSD write latency!"), "ceph-osd-write-latency")
        self.assertEqual(len(migrate.slug("x" * 100)), 41)
        self.assertGreaterEqual(len(migrate.slug("!")), 2)
        self.assertTrue(cfgmod.ID_RE.match(migrate.slug("!")))


class RealProjects(unittest.TestCase):
    """Convert the shipped legacy projects (read only) and load the result with the real loader."""

    def convert(self, name):
        src = os.path.join(ROOT, "config", name)
        if not os.path.exists(os.path.join(src, "main.yml")):
            src = os.path.join(ROOT, "legacy-sample", name)            # review copies carry sanitised samples instead of the real configs
        if not os.path.exists(os.path.join(src, "main.yml")):
            self.skipTest("no legacy project %s in this checkout" % name)
        tmp = tempfile.mkdtemp(prefix="alm-mig-real-")
        self.addCleanup(shutil.rmtree, tmp, True)
        dst = os.path.join(tmp, name)
        rep = migrate.convert(src, dst)
        proj = cfgmod.load_project(dst)
        errs, warns = cfgmod.lint(proj)
        self.assertEqual(errs, [], errs)
        return rep, proj, dst

    def test_vng(self):
        rep, proj, dst = self.convert("vng")
        self.assertEqual(rep.rules_converted, 13)
        self.assertEqual(rep.rules_skipped, 0)
        self.assertEqual(len(proj.rules), 13)
        self.assertEqual(len({r.id for r in proj.rules}), 13)
        with open(os.path.join(dst, "notify.yml")) as f:
            n = yaml.safe_load(f)
        self.assertEqual(n["groups"]["default"], ["default-chat"])
        self.assertNotIn("bot_token", "\n".join(rep.messages))

    def test_demo(self):
        rep, proj, dst = self.convert("demo")
        self.assertEqual(rep.rules_skipped, 1)
        self.assertTrue(any("compare/values/alerts" in p and "Ceph Health Status" in p for p in rep.problems))
        self.assertTrue(any("default_bot" in p for p in rep.problems))
        self.assertTrue(any("ssl-cert-expiry" in p for p in rep.problems))        # notify chat_id 'demo' is not numeric
        self.assertEqual(len(proj.rules), 15)
        self.assertEqual(proj.settings["interval"], 5)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(dst, "notify.yml")).st_mode), 0o600)
        for p in rep.messages:
            self.assertNotRegex(p, r"\d{6,}:[A-Za-z0-9_-]{20,}")


if __name__ == "__main__":
    unittest.main()
