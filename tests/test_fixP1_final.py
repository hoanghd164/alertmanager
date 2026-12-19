"""Final fixes: editor notify map round trip (P1), hashed db name on read error (P2), trailing comment + merge-key
override (P3/P7), repair path without a parsable main.yml (P4), bare user:pass@host masking (P5), DST live tail (P6)."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

from alm import config as C  # noqa: E402
from alm import paths, service  # noqa: E402
from alm.web import app as webapp  # noqa: E402

JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ASSETS = os.path.join(os.path.dirname(__file__), "..", "alm", "web", "static", "assets")

NOTIFY = ('channels: {tg: {type: telegram, bot_token: "1:abcdefghijklmnop"}}\n'
          'receivers: {ops: {channel: tg, chat_id: -100123}, pager: {channel: tg, chat_id: -100124}}\n'
          'groups: {team: [ops], oncall: [pager]}\n')


def mkproject(main, rules, name="a.yml"):
    d = tempfile.mkdtemp(prefix="alm-fp1-")
    os.makedirs(os.path.join(d, "rules"))
    with open(os.path.join(d, "main.yml"), "w") as f:
        f.write(main)
    with open(os.path.join(d, "notify.yml"), "w") as f:
        f.write(NOTIFY)
    with open(os.path.join(d, "rules", name), "w") as f:
        f.write(rules)
    return d


MAIN = 'default:\n  rule_defaults: {notify: team}\ndatasources:\n  prometheus:\n    G1: ["10.0.0.1:9090"]\n'
RULE = "rules:\n- id: a1\n  query: up\n  levels: {1: warning}\n"


class P1EditorNotify(unittest.TestCase):
    def js(self, expr, defmap):
        src = open(os.path.join(ASSETS, "p-rules.js")).read()
        i, j = src.index("  function blank("),src.index("  function openEditor(")
        code = ("var DEFMAP = %s, NOTIFY = {groups: {team: 1}}; var zero = function (v) { return v === 0 || v === '0' || v == null ? '' : String(v); };\n"
                "var clone = function (o) { return JSON.parse(JSON.stringify(o)); };\n%s\n%s" % ("true" if defmap else "false", src[i:j], expr))
        p = os.path.join(tempfile.mkdtemp(prefix="alm-fp1js-"), "t.js")
        with open(p, "w") as f:
            f.write(code)
        return json.loads(subprocess.run([JSC, p], capture_output=True, text=True).stdout.strip())

    @unittest.skipUnless(os.path.exists(JSC), "no jsc")
    def test_hide_and_show_labels_round_trip(self):
        r = self.js("var b = {id:'a', query:'up', levels:{'1':'warning'}, notify:'team', hide_labels:['job'], show_labels:['path','cn']};"
                    " var m = toModel(b); var d = toDict(m, b); print(JSON.stringify([m.hide, m.show, d.hide_labels, d.show_labels]));", False)
        self.assertEqual(r, ["job", "path, cn", ["job"], ["path", "cn"]])
        # edited like the chips do (comma list), and an emptied list stays an explicit empty list
        r = self.js("var b = {id:'a', query:'up', levels:{'1':'warning'}, notify:'team', show_labels:['path']};"
                    " var m = toModel(b); m.show = ''; m.hide = 'job, datasource_group'; var d = toDict(m, b); print(JSON.stringify([d.show_labels, d.hide_labels]));", False)
        self.assertEqual(r, [[], ["job", "datasource_group"]])

    @unittest.skipUnless(os.path.exists(JSC), "no jsc")
    def test_legacy_drop_labels_become_hide_labels_on_save(self):
        r = self.js("var b = {id:'a', query:'up', levels:{'1':'warning'}, notify:'team', drop_labels:['instance','job'], hide_labels:['job']};"
                    " var m = toModel(b); var d = toDict(m, b); print(JSON.stringify([m.hide, d.hide_labels, 'drop_labels' in d]));", False)
        self.assertEqual(r, ["job, instance", ["job", "instance"], False])

    def test_static_text(self):
        src = open(os.path.join(ASSETS, "p-rules.js")).read()
        self.assertIn("DEFMAP", src)
        self.assertIn("/api/settings", src)
        self.assertNotIn("http://", src)

    @unittest.skipUnless(os.path.exists(JSC), "no jsc")
    def test_map_default_stays_map_when_untouched(self):
        for dm in (True, False):
            r = self.js("var b = {id:'a', query:'up', levels:{'1':'warning'}, notify:{'default':'team'}}; print(JSON.stringify(toDict(toModel(b), b).notify));", dm)
            self.assertEqual(r, {"default": "team"})

    @unittest.skipUnless(os.path.exists(JSC), "no jsc")
    def test_map_default_changed_stays_map(self):
        r = self.js("var b = {id:'a', query:'up', levels:{'1':'warning'}, notify:{'default':'team'}}; var m = toModel(b); m.notify = 'oncall'; print(JSON.stringify(toDict(m, b).notify));", True)
        self.assertEqual(r, {"default": "oncall"})

    @unittest.skipUnless(os.path.exists(JSC), "no jsc")
    def test_string_stays_string_and_blank_seeds(self):
        r = self.js("var b = {id:'a', query:'up', levels:{'1':'warning'}, notify:'team'}; var m = toModel(b); m.notify = 'oncall'; print(JSON.stringify(toDict(m, b).notify));", True)
        self.assertEqual(r, "oncall")
        self.assertEqual(self.js("print(JSON.stringify(blank().notify));", True), {"default": "team"})
        self.assertEqual(self.js("print(JSON.stringify(blank().notify));", False), "team")

    @unittest.skipUnless(os.path.exists(JSC), "no jsc")
    def test_source_key_by_truthiness(self):
        r = self.js("var b = {id:'a', query:'up', levels:{'1':'warning'}, notify:{'default':'', warning:'team'}}; var m = toModel(b); m.notify = 'oncall'; print(JSON.stringify(toDict(m, b).notify));", True)
        self.assertEqual(r, {"default": "", "warning": "oncall"})

    def test_server_roundtrip_with_defaults_map(self):
        main = 'default:\n  rule_defaults: {notify: {critical: oncall}}\ndatasources:\n  prometheus:\n    G1: ["10.0.0.1:9090"]\n'
        d = mkproject(main, "rules:\n- id: a1\n  query: up\n  levels: {1: warning, 2: critical}\n  notify: {default: team}\n")
        self.addCleanup(shutil.rmtree, d, True)
        p = C.load_project(d)
        self.assertEqual(p.rule("a1").notify_for("critical") if hasattr(p.rule("a1"), "notify_for") else p.rule("a1").notify["critical"], "oncall")
        # what the editor now sends for an untouched notify: the map; the old behaviour sent the plain string
        rule, _e = C.parse_rule({"id": "a1", "query": "up", "levels": {"1": "warning", "2": "critical"}, "notify": {"default": "team"}}, {"notify": {"critical": "oncall"}})
        self.assertEqual(rule.notify, {"default": "team", "critical": "oncall"})
        rule, _e = C.parse_rule({"id": "a1", "query": "up", "levels": {"1": "warning", "2": "critical"}, "notify": "team"}, {"notify": {"critical": "oncall"}})
        self.assertEqual(rule.notify, {"default": "team"})


class P2HashedName(unittest.TestCase):
    def test_read_error_prefers_existing_hashed_db(self):
        tmp = tempfile.mkdtemp(prefix="alm-fp2-")
        self.addCleanup(shutil.rmtree, tmp, True)
        d = os.path.join(tmp, "y", "other", "prod")
        os.makedirs(d)
        os.makedirs(os.path.join(tmp, "db"))
        legacy = os.path.join(tmp, "db", "prod.sqlite")
        with open(legacy, "wb") as f:
            f.write(b"not a database at all" * 10)
        with mock.patch.object(paths, "db_path", lambda name, *a, **k: os.path.join(tmp, "db", "%s.sqlite" % name)), \
                mock.patch.object(paths, "config_dir", lambda *a, **k: os.path.join(tmp, "cfg")), \
                mock.patch.object(paths.time, "sleep", lambda s: None):
            self.assertEqual(paths.project_name(d), "prod")                      # fail open, no hashed db yet
            import hashlib
            hashed = "prod-" + hashlib.sha1(os.path.realpath(d).encode()).hexdigest()[:6]
            sqlite3.connect(os.path.join(tmp, "db", hashed + ".sqlite")).close()
            open(os.path.join(tmp, "db", hashed + ".sqlite"), "ab").close()
            self.assertEqual(paths.project_name(d), hashed)


class P3Comments(unittest.TestCase):
    def test_trailing_comment_stays_with_previous_rule_on_append(self):
        d = mkproject(MAIN, RULE + "  # tail\n")
        self.addCleanup(shutil.rmtree, d, True)
        C.write_rule(d, {"id": "n1", "query": "up", "levels": {1: "warning"}, "unit": ""}, file="rules/a.yml")
        t = open(os.path.join(d, "rules", "a.yml")).read()
        self.assertLess(t.index("# tail"), t.index("id: n1"))
        C.set_rule_enabled(d, "a1", False)
        t = open(os.path.join(d, "rules", "a.yml")).read()
        self.assertLess(t.index("enable: false"), t.index("# tail"))

    def test_trailing_comment_with_merge_key_rule(self):
        d = mkproject(MAIN, "x-base: &base\n  for: 2m\nrules:\n  - id: a0\n    <<: *base\n    query: up\n    levels: {1: warning}\n    # tail\n")
        self.addCleanup(shutil.rmtree, d, True)
        C.write_rule(d, {"id": "n1", "query": "up", "levels": {1: "warning"}, "unit": ""}, file="rules/a.yml")
        t = open(os.path.join(d, "rules", "a.yml")).read()
        self.assertLess(t.index("# tail"), t.index("id: n1"))

    def test_inherited_for_is_kept_by_a_write(self):
        d = mkproject(MAIN, "x-base: &base\n  for: 10m\nrules:\n- id: a1\n  <<: *base\n  query: up\n  levels: {1: warning}\n")
        self.addCleanup(shutil.rmtree, d, True)
        C.write_rule(d, {"id": "a1", "query": "up == 0", "levels": {1: "warning"}, "for": "10m"})
        self.assertEqual(C.load_project(d).rule("a1").for_s, 600)


class P7MergeRemoval(unittest.TestCase):
    def test_removed_inherited_key_is_nulled(self):
        d = mkproject(MAIN, "x-base: &base\n  for: 10m\n  repeat: 1h\nrules:\n- id: a1\n  <<: *base\n  query: up\n  levels: {1: warning}\n")
        self.addCleanup(shutil.rmtree, d, True)
        C.write_rule(d, {"id": "a1", "query": "up", "levels": {1: "warning"}, "unit": ""})
        self.assertEqual(C.last_write_warnings(), [])
        t = open(os.path.join(d, "rules", "a.yml")).read()
        self.assertIn("<<: *base", t)
        r = C.load_project(d).rule("a1")
        self.assertEqual(r.for_s, 120)                     # back to rule_defaults / built-in default
        self.assertEqual(r.repeat_s, 0)

    def test_required_key_inherited_gives_warning(self):
        d = mkproject(MAIN, "x-base: &base\n  unit: '%'\nrules:\n- id: a1\n  <<: *base\n  query: up\n  levels: {1: warning}\n")
        self.addCleanup(shutil.rmtree, d, True)
        C.write_rule(d, {"id": "a1", "query": "up", "levels": {1: "warning"}})     # `unit` only comes through <<
        self.assertIn("key unit is inherited through <<", C.last_write_warnings())
        self.assertEqual(C.load_project(d).rule("a1").unit, "%")


class P4RepairPath(unittest.TestCase):
    def test_enable_disable_with_broken_main(self):
        d = mkproject("default: [\n  bad: {\n", RULE)
        self.addCleanup(shutil.rmtree, d, True)
        self.assertEqual(C.set_rule_enabled(d, "a1", False), "rules/a.yml")
        self.assertIn("enable: false", open(os.path.join(d, "rules", "a.yml")).read())
        self.assertEqual(C.set_rule_enabled(d, "a1", True), "rules/a.yml")
        self.assertNotIn("enable:", open(os.path.join(d, "rules", "a.yml")).read())

    def test_refuses_duplicate_or_missing_id(self):
        d = mkproject("default: [\n  bad: {\n", RULE)
        self.addCleanup(shutil.rmtree, d, True)
        with self.assertRaises(C.ConfigError):
            C.set_rule_enabled(d, "nope", False)
        with open(os.path.join(d, "rules", "b.yml"), "w") as f:
            f.write(RULE)
        with self.assertRaises(C.ConfigError) as cm:
            C.set_rule_enabled(d, "a1", False)
        self.assertIn("2 files", "; ".join(cm.exception.problems))
        self.assertNotIn("enable:", open(os.path.join(d, "rules", "a.yml")).read())


class P5BareCreds(unittest.TestCase):
    def test_free_text_untouched_endpoint_key_masked(self):
        o = {"note": "job:node@host", "msg": "scrape job:node@host failed", "proxy": "bob:s3cretpw@1.2.3.4:1080",
             "x": {"telegram_proxies": ["bob:s3cretpw@5.6.7.8:1080"]}, "u": "socks5://bob:s3cretpw@h:1"}
        v = webapp._viewer_secrets(o)
        self.assertEqual(v["note"], "job:node@host")
        self.assertEqual(v["msg"], "scrape job:node@host failed")
        self.assertNotIn("s3cretpw", json.dumps({k: v[k] for k in ("proxy", "x", "u")}))
        a = webapp._mask_obj(o, bare=True)
        self.assertEqual(a["note"], "job:node@host")
        self.assertNotIn("s3cretpw", json.dumps(a["proxy"]))


class P6DstTail(unittest.TestCase):
    def test_fall_back_hour_not_skipped(self):
        old = os.environ.get("TZ")
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        try:
            lines = ["2026-11-01 00:59:00 INFO a l0", "2026-11-01 01:10:00 INFO a l1", "2026-11-01 01:50:00 INFO a l2",
                     "2026-11-01 01:05:00 INFO a l3", "2026-11-01 01:55:00 INFO a l4", "2026-11-01 02:10:00 INFO a l5"]
            r = service._parse_log(lines)
            ts = [x["ts"] for x in r]
            self.assertEqual(ts, sorted(ts))                 # the cursor never goes backwards
            self.assertGreater(ts[3], ts[2])                 # the repeated hour (01:05 EST) is after 01:50 EDT
            self.assertEqual(r[5]["ts"] - r[4]["ts"], 900)
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()


if __name__ == "__main__":
    unittest.main()
