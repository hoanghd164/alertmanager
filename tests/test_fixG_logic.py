"""Review 2026-12-07 fixes G1-G7 (coverage unknown, project identity, writer round-trip, group force, import codes, outbox parts)."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import yaml  # noqa: E402

from alm import config as cfgmod, paths, service as s  # noqa: E402
from alm.db import Db  # noqa: E402
from alm.notify import Notifier  # noqa: E402
from alm.service import Context, ServiceError  # noqa: E402
from alm.util import FakeClock  # noqa: E402
from helpers import Env, MAIN, NOTIFY, RULES  # noqa: E402
from helpers_web import Client, ADMIN_PW  # noqa: E402
import test_fixC_notify as C  # noqa: E402
import test_web  # noqa: E402
from test_cli import CliEnv  # noqa: E402


def code_of(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except ServiceError as e:
        return e.code
    return None


class ProjectIdentity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-fixG-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def mk(self, rel):
        d = os.path.join(self.tmp, rel)
        os.makedirs(d)
        with open(os.path.join(d, "main.yml"), "w") as f:
            f.write(MAIN)
        with open(os.path.join(d, "notify.yml"), "w") as f:
            f.write(NOTIFY)
        os.makedirs(os.path.join(d, "rules"))
        with open(os.path.join(d, "rules", "r.yml"), "w") as f:
            f.write(RULES)
        return d

    def test_same_basename_gets_different_db(self):
        a, b = self.mk("a/prod"), self.mk("b/prod")
        pa, pb = cfgmod.load_project(a), cfgmod.load_project(b)
        self.assertEqual((pa.name, pb.name), ("prod", "prod"))
        self.assertNotEqual(pa.ident, pb.ident)
        self.assertTrue(pa.ident.startswith("prod-") and len(pa.ident) == len("prod-") + 6)
        da, db_ = paths.db_path(pa.ident, pa.settings, self.tmp), paths.db_path(pb.ident, pb.settings, self.tmp)
        self.assertNotEqual(da, db_)
        ca, cb = Context(project_dir=a, base=self.tmp), Context(project_dir=b, base=self.tmp)
        self.assertEqual(ca.db_file, da)                              # service and engine agree
        self.assertEqual(cb.db_file, db_)
        self.assertNotEqual(ca.db_file, cb.db_file)

    def test_standard_layout_unchanged(self):
        d = self.mk("config/p")
        p = cfgmod.load_project(d)
        self.assertEqual(p.ident, "p")
        self.assertEqual(Context(project_dir=d, base=self.tmp).db_file, os.path.join(self.tmp, "db", "p.sqlite"))
        self.assertEqual(paths.project_name(d), "p")


class CoverageUnknown(Env):
    def test_three_states_in_service_results(self):
        c = self.ctx()
        s.rule_save(c, {"id": "scoped", "title": "x", "query": 'up{job="node"} == 0', "levels": {"1": "warning"}, "unit": ""})
        t = {"summary": [], "items": []}
        prom = [{"labels": {"job": "node", "instance": "10.1.1.1:9100", "hostname": "h1"}, "health": "up"},
                {"labels": {"job": "other", "instance": "10.1.1.2:9100", "hostname": "h2"}, "health": "up"}]
        self.ds.targets = lambda g: prom if g == "G1" else []
        self.db.put_targets("G1", prom)
        r = s.targets(c, group="G1")
        by = {x["job"]: x for x in r["coverage"]}
        self.assertIs(by["node"]["watched"], True)
        self.assertEqual(by["node"]["unscoped_rules"], [])
        self.assertIsNone(by["other"]["watched"])                      # disk/node-down/child have no job matcher
        self.assertEqual(sorted(by["other"]["unscoped_rules"]), ["child", "disk", "node-down"])
        self.assertEqual(sorted(r["unscoped_rules"]), ["child", "disk", "node-down"])
        sh = s.target_show(c, "h2", group="G1", refresh=False)
        self.assertIsNone(sh["watched"])
        self.assertTrue(sh["unscoped_rules"])
        # disable every unscoped rule: 'other' becomes definitely unwatched
        for rid in ("disk", "node-down", "child"):
            s.rule_set_enabled(c, rid, False)
        r = s.targets(c, group="G1")
        self.assertIs({x["job"]: x for x in r["coverage"]}["other"]["watched"], False)
        self.assertEqual(s.target_show(c, "h2", group="G1", refresh=False)["watched"], False)


class WriterQuoting(Env):
    def rfile(self):
        with open(os.path.join(self.pdir, "rules", "r.yml")) as f:
            return f.read()

    def test_yaml11_lookalikes_survive_a_write(self):
        c = self.ctx()
        vals = ["10:30", "0123", "1.10", "yes", "on", "~", "null", "No", "1e3", "0x1f"]
        for i, v in enumerate(vals):
            s.rule_save(c, {"id": "q%d" % i, "title": v, "query": "up", "levels": {"1": "warning"}, "unit": "", "message": v})
        doc = yaml.safe_load(self.rfile())
        got = {r["id"]: r for r in doc["rules"]}
        for i, v in enumerate(vals):
            self.assertEqual(got["q%d" % i]["title"], v)
            self.assertIsInstance(got["q%d" % i]["title"], str)
            self.assertEqual(got["q%d" % i]["message"], v)
        self.assertEqual(cfgmod.load_project(self.pdir).rule("q0").title, "10:30")

    def test_dump_rule_yaml_quotes_too(self):
        out = cfgmod.dump_rule_yaml({"id": "a", "title": "10:30", "query": "up"})
        self.assertEqual(yaml.safe_load(out)[0]["title"], "10:30")

    def test_unchanged_write_is_byte_identical_and_keeps_header(self):
        text = "\n# header comment\n\n# second\nrules:\n  - id: disk\n    title: Disk used   # inline\n    query: disk_used\n    levels: {70: warning, 90: critical}\n    unit: '%'\n"
        self.write("rules/r.yml", text)
        c = self.ctx()
        s.rule_set_enabled(c, "disk", True)                            # already enabled: nothing to change
        self.assertEqual(self.rfile(), text)
        s.rule_set_enabled(c, "disk", False)
        out = self.rfile()
        self.assertTrue(out.startswith("\n# header comment\n\n# second\n"), repr(out[:60]))
        self.assertIn("# inline", out)


class GroupForce(test_web.Base):
    def test_delete_and_rename_with_force(self):
        self.ok(self.admin.post("/api/rules", json={"id": "only-g2", "title": "x", "query": "q", "levels": {"1": "warning"}, "unit": "", "groups": "G2"}), 201)
        r = self.admin.delete("/api/endpoints/groups/G2", json={})
        self.assertEqual(r.status_code, 409)
        self.assertIn("only-g2", r.get_json()["error"]["details"])
        self.assertEqual(self.admin.delete("/api/endpoints/groups/G2", json={"force": "yes"}).status_code, 400)
        self.assertEqual(self.admin.delete("/api/endpoints/groups/G2", json={"dry": True}).get_json()["rules"], ["only-g2"])
        r = self.admin.put("/api/endpoints/groups/G2", json={"name": "G2b", "endpoints": ["10.0.1.1:9090"], "canary": []})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.admin.put("/api/endpoints/groups/G2", json={"name": "G2b", "endpoints": ["10.0.1.1:9090"], "force": 1}).status_code, 400)
        self.ok(self.admin.put("/api/endpoints/groups/G2", json={"name": "G2b", "endpoints": ["10.0.1.1:9090"], "canary": [], "force": True}))
        d = self.ok(self.admin.delete("/api/endpoints/groups/G2b", json={"force": True}))
        self.assertEqual(d["deleted"], "G2b")
        self.assertNotIn("rules", d)                                   # the rule's regex `G2` does not match `G2b`


class GroupRefsAgree(Env):
    def test_catch_all_never_counts_and_dry_run_equals_refusal(self):
        c = self.ctx()
        s.rule_save(c, {"id": "all", "title": "x", "query": "q1", "levels": {"1": "warning"}, "unit": "", "groups": ".*"})
        s.rule_save(c, {"id": "plus", "title": "x", "query": "q2", "levels": {"1": "warning"}, "unit": "", "groups": ".+"})
        s.rule_save(c, {"id": "narrow", "title": "x", "query": "q3", "levels": {"1": "warning"}, "unit": "", "groups": "G2|G3"})
        self.assertEqual(s.group_rule_refs(c, "G2"), ["narrow"])
        dry = s.group_delete(c, "G2", dry=True)["rules"]
        with self.assertRaises(ServiceError) as cm:
            s.group_delete(c, "G2")
        self.assertEqual(dry, cm.exception.details)
        self.assertEqual(dry, s.group_rule_refs(c, "G2"))


class ImportCodes(CliEnv):
    def test_codes_and_exit(self):
        c = self.ctx()
        bad = "rules:\n  - {id: bad-one, query: up, when: '!='}\n"
        r = s.rule_import(c, bad)
        self.assertEqual([e["code"] for e in r["errors"]], ["invalid"])
        rc, out, err = self.run_cli("rule", "import", "-", stdin=bad)
        self.assertEqual(rc, 3, out + err)
        for errs, want in (([{"id": "x", "error": "duplicate rule id", "code": "conflict"}], 2),
                           ([{"id": "x", "error": "dup", "code": "conflict"}, {"id": "y", "error": "bad", "code": "invalid"}], 3)):
            res = {"imported": [], "skipped": [], "errors": errs}
            with mock.patch.object(s, "rule_import", return_value=res):
                self.assertEqual(self.run_cli("rule", "import", "-", stdin="rules: []")[0], want)
        res = s.rule_import(c, "rules:\n  - {id: dup-a, title: d, query: dq, levels: {1: warning}, unit: ''}\n")
        self.assertEqual(res["errors"], [])
        self.assertEqual(self.run_cli("rule", "import", "-", stdin="rules:\n  - {id: dup-b, title: d, query: dq2, levels: {1: warning}, unit: ''}\n")[0], 0)


class OutboxParts(unittest.TestCase):
    def test_restart_resumes_at_first_undelivered_chunk(self):
        tmp = tempfile.mkdtemp(prefix="alm-ob-")
        self.addCleanup(shutil.rmtree, tmp, True)
        db = Db(os.path.join(tmp, "x.sqlite"))
        self.addCleanup(db.close)
        clock = FakeClock()
        C.StubChannel.script, C.StubChannel.sent = [C.SendResult(True), C.SendResult(True), C.SendResult(False, "HTTP 500", retryable=True)], []
        n1 = Notifier(C.stub_nc(), C.settings(), clock, store=db)
        n1.submit_text("p1|p2|p3", ["a"])
        n1.drain_once()
        self.assertEqual([t for t, _ in C.StubChannel.sent], ["p1", "p2", "p3"])
        row = db.q("SELECT sent_parts FROM outbox")[0]
        self.assertEqual(row["sent_parts"], 2)
        C.StubChannel.sent = []                                        # "restart": a fresh notifier over the same DB
        n2 = Notifier(C.stub_nc(), C.settings(), clock, store=db)
        self.assertEqual(n2.load_outbox(), 1)
        n2.drain_once()
        self.assertEqual([t for t, _ in C.StubChannel.sent], ["p3"])
        self.assertEqual(db.q("SELECT COUNT(*) AS n FROM outbox")[0]["n"], 0)

    def test_migration_adds_column(self):
        tmp = tempfile.mkdtemp(prefix="alm-ob-")
        self.addCleanup(shutil.rmtree, tmp, True)
        import sqlite3
        from alm import db as dbmod
        p = os.path.join(tmp, "old.sqlite")
        c = sqlite3.connect(p)
        c.executescript(dbmod.SCHEMA)
        c.execute("PRAGMA user_version=3")
        c.execute("INSERT INTO outbox(ts,receiver,text,kind) VALUES(1,'a','t','alert')")
        c.commit()
        c.close()
        db = Db(p)
        self.addCleanup(db.close)
        self.assertEqual(db.q("SELECT sent_parts FROM outbox")[0]["sent_parts"], 0)
        self.assertEqual(db.q("SELECT sent_sig FROM outbox")[0]["sent_sig"], None)
        self.assertEqual(db.q1("PRAGMA user_version")[0], dbmod.SCHEMA_VERSION)


if __name__ == "__main__":
    unittest.main()
