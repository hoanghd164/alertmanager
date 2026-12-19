"""Round-2 review fixes in config.py / projects.py / service.py (deterministic, temp dirs only)."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import yaml  # noqa: E402

from alm import config, projects, service as s  # noqa: E402
from helpers import Env  # noqa: E402
from test_fix_round1_config import Base, mkproject  # noqa: E402


class UnknownKeys(Base):
    def test_every_documented_key_loads_without_warning(self):
        dflt = config.default_settings()
        dflt["datasource_policy"].update({
            "flap_window": 20, "flap_min_samples": 10, "flap_error_rate": 0.3, "ewma_alpha": 0.3, "targets_ttl": "60s",
            "targets_refresh": 300, "probe_interval_s": 15, "promote_min_s": 120, "latency_for_s": 300,
            "min_active_s": 600, "timeout_s": 5})
        dflt["config_files"] = ["rules/c.yml"]
        dflt["rule_defaults"]["notify"] = "r1"
        d = mkproject(self.cfg, "p")
        with open(os.path.join(d, "main.yml"), "w") as f:
            f.write(yaml.safe_dump({"default": dflt, "datasources": {"prometheus": {"DEFAULT": ["127.0.0.1:9090"]}}}))
        proj = config.load_project(d)
        errs, warns = config.lint(proj)
        self.assertEqual([w for w in proj.load_warnings if "unknown setting" in w], [])
        self.assertEqual([w for w in warns if "unknown setting" in w], [])

    def test_real_typo_still_warns(self):
        d = mkproject(self.cfg, "p", extra_default="  datasource_policy: {flap_windwo: 3}")
        proj = config.load_project(d)
        self.assertTrue([w for w in proj.load_warnings if "flap_windwo" in w])


class SharedDb(Base):
    def _two(self, enabled_b):
        a = mkproject(self.cfg, "a", extra_default="  database: {path: 'db/<project>.sqlite'}")
        mkproject(self.cfg, "b", extra_default="  database: {path: 'db/<project>.sqlite'}")
        with open(self.reg, "w") as f:
            f.write("default: a\nprojects:\n  a: {enabled: true}\n  b: {enabled: %s}\n" % ("true" if enabled_b else "false"))
        return a

    def test_distinct_project_templates_not_flagged(self):
        a = self._two(True)
        self.assertEqual(config.shared_database_problems(config.load_project(a)), [])

    def _same(self, enabled_b):
        a = mkproject(self.cfg, "a", extra_default="  database: {path: db/shared.sqlite}")
        mkproject(self.cfg, "b", extra_default="  database: {path: db/shared.sqlite}")
        with open(self.reg, "w") as f:
            f.write("default: a\nprojects:\n  a: {enabled: true}\n  b: {enabled: %s}\n" % ("true" if enabled_b else "false"))
        return a

    def test_enabled_sibling_is_an_error(self):
        a = self._same(True)
        errs, _w = config.lint(config.load_project(a))
        self.assertTrue([e for e in errs if "same database file" in e])

    def test_disabled_sibling_is_only_a_warning(self):
        a = self._same(False)
        errs, warns = config.lint(config.load_project(a))
        self.assertEqual([e for e in errs if "same database file" in e], [])
        self.assertTrue([w for w in warns if "disabled project 'b'" in w])


class Ghosts(Base):
    def _ghost(self):
        mkproject(self.cfg, "a")
        mkproject(self.cfg, "g")
        with open(self.reg, "w") as f:
            f.write("default: a\nprojects:\n  a: {enabled: true}\n  g: {enabled: true}\n")
        shutil.rmtree(os.path.join(self.cfg, "g"))

    def test_delete_enabled_ghost(self):
        self._ghost()
        projects.delete("g", self.reg)
        with open(self.reg) as f:
            self.assertNotIn("g:", f.read())

    def test_disable_ghost(self):
        self._ghost()
        projects.set_enabled("g", False, self.reg)
        with open(self.reg) as f:
            self.assertIn("g: {enabled: false}", f.read())
        with self.assertRaises(KeyError):
            projects.set_enabled("g", True, self.reg)

    def test_last_real_project_guard_ignores_ghosts(self):
        self._ghost()
        projects.set_enabled("a", False, self.reg)
        with self.assertRaises(ValueError):
            projects.delete("a", self.reg)


class ServiceRound2(Env):
    def setUp(self):
        Env.setUp(self)
        s._TG_HIST.clear()

    def test_settings_save_returns_restart_warning(self):
        res = s.settings_save(self.ctx(), {"logging": {"max_mb": 77}})
        self.assertTrue([w for w in res["warnings"] if "restart required" in w], res)

    def test_engine_degraded_check(self):
        c = self.ctx()
        st = c.engine_status()
        st["tick_errors"] = 3
        self.db.set_meta("status", json.dumps(st))
        codes = [x["code"] for x in s.health(c)["checks"]]
        self.assertIn("ENGINE_DEGRADED", codes)
        st["tick_errors"] = 0
        self.db.set_meta("status", json.dumps(st))
        self.assertNotIn("ENGINE_DEGRADED", [x["code"] for x in s.health(c)["checks"]])

    def test_tg_window_resets_after_restart(self):
        c = self.ctx()
        ns = {"failed": 910, "sent": 5, "rate_limited": 0}
        old = self.clock.now() - 100000
        s._tg_window(c, ns, self.clock.now(), old)
        self.clock.advance(60)
        ns2 = {"failed": 3, "sent": 1, "rate_limited": 0}
        r = s._tg_window(c, ns2, self.clock.now(), self.clock.now() - 10)
        self.assertTrue(all(v >= 0 for v in r), r)
        self.assertEqual(r, (3, 1, 0))                      # young engine: lifetime counters are the window

    def test_logs_filter_ignores_common_word_project_names(self):
        for n in ("web", "secretproj"):
            os.makedirs(os.path.join(self.cdir, n))
            with open(os.path.join(self.cdir, n, "main.yml"), "w") as f:
                f.write("{}\n")
        with open(os.path.join(self.cdir, "projects.yml"), "w") as f:
            f.write("default: p\nprojects:\n  p: {enabled: true}\n  web: {enabled: true}\n  secretproj: {enabled: true}\n")
        c = self.ctx()
        lp = s.log_file(c, "supervisor")
        os.makedirs(os.path.dirname(lp), exist_ok=True)
        with open(lp, "w") as f:
            f.write("2026-01-01 10:00:00,000 INFO sup web server started\n"
                    "2026-01-01 10:00:01,000 INFO sup engine secretproj started\n")
        msgs = [i["msg"] for i in s.logs(c, source="supervisor")]
        self.assertEqual(len(msgs), 1)
        self.assertIn("web server", msgs[0])


class EnableSharedDb(Base):
    def _pair(self, a_on, b_on):
        mkproject(self.cfg, "a", extra_default="  database: {path: db/shared.sqlite}")
        mkproject(self.cfg, "b", extra_default="  database: {path: db/shared.sqlite}")
        with open(self.reg, "w") as f:
            f.write("default: a\nprojects:\n  a: {enabled: %s}\n  b: {enabled: %s}\n" % (str(a_on).lower(), str(b_on).lower()))

    def test_enable_refused_when_enabled_sibling_shares_db(self):
        self._pair(True, False)
        with self.assertRaises(ValueError) as cm:
            projects.set_enabled("b", True, self.reg)
        self.assertIn("same database file", str(cm.exception))
        self.assertFalse(projects.load(self.reg)["projects"]["b"]["enabled"])

    def test_enable_allowed_when_sibling_disabled_or_disable_always_ok(self):
        self._pair(False, False)
        projects.set_enabled("b", True, self.reg)
        self.assertTrue(projects.load(self.reg)["projects"]["b"]["enabled"])
        projects.set_enabled("b", False, self.reg)
        self.assertFalse(projects.load(self.reg)["projects"]["b"]["enabled"])


if __name__ == "__main__":
    unittest.main()
