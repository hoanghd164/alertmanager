"""Shared test scaffolding for service/CLI tests: a temp installation with a real Engine writing a real SQLite."""
from __future__ import annotations

import os
import shutil
import tempfile
import textwrap
import unittest

from alm import config as cfgmod
from alm.datasource import FetchResult
from alm.db import Db
from alm.engine import Engine
from alm.notify import Notifier
from alm.service import Context
from alm.util import FakeClock

MAIN = """
default:
  interval: 30
  notify_band_change: up_only
  msg: {send_msg: false}
  datasource_notify: ops
  config_files: [rules/r.yml]
  rule_defaults: {for: 2m, every: 30s, notify: team, drop_labels: [job, instance]}
datasources:
  prometheus:
    G1: ["10.0.0.1:9090", {endpoint: "10.0.0.2:9090", priority: 5, note: backup}]
    G2: ["10.0.1.1:9090"]
"""
NOTIFY = """
channels: {tg: {type: telegram, bot_token: "123456:ABCDEFGHIJKLMNOPQRSTUVWX"}}
receivers: {ops: {channel: tg, chat_id: -1001}, boss: {channel: tg, chat_id: -1002}}
groups: {team: [ops], escalate: [ops, boss]}
contacts: {}
"""
RULES = """
rules:
  - id: disk
    title: Disk used
    query: disk_used
    levels: {70: warning, 90: critical}
    unit: '%'
    notify: {default: team, critical: escalate}
    message: "Disk {{ value }}{{ unit }} on {{ labels.host }}"
  - id: node-down
    title: Node down
    query: node_up
    states: {0: down, 1: up}
    bad: {0: critical}
    for: 1m
  - id: child
    title: Child
    query: child_q
    levels: {10: warning}
    unit: x
    depends_on: [node-down]
    match_on: [host]
"""


class FakeDS(object):
    def __init__(self, groups):
        self.addrs = {g: [getattr(e, "addr", e) for e in eps] for g, eps in dict(groups).items()}
        self.groups = list(self.addrs)
        self.data = {}
        self.events = []
        self.leader_of = {g: (a[0] if a else None) for g, a in self.addrs.items()}
        self.grace = set()

    def update_groups(self, groups, canary, settings=None):
        self.groups = list(groups)

    def probe_all(self, now, force=False):
        pass

    def leader(self, g):
        return self.leader_of.get(g)

    def leaders(self):
        return dict(self.leader_of)

    def in_grace(self, g):
        return g in self.grace

    def end_loop(self):
        pass

    def drain_events(self):
        e, self.events = self.events, []
        return e

    def set_maintenance(self, g, ep, until):
        pass

    def snapshot(self):
        return {g: {"leader": self.leader_of.get(g), "leader_since": 1.0,
                    "endpoints": [{"name": a, "state": "up", "last_ok": 1.0, "fails": 0, "latency_ms": 10.0, "ewma_ms": 10.0,
                                   "canary_ok": 0, "canary_total": 0, "ok_streak": 3, "priority": 0, "maintenance": False,
                                   "nodata_n": 0, "last_err": ""} for a in self.addrs.get(g, [])]} for g in self.groups}

    def fetch_all(self, tasks, timeout=None, workers=None, max_series=None):
        out = {}
        for g, q in tasks:
            d = self.data.get((g, q), [])
            if d == "reject":
                out[(g, q)] = FetchResult(None, [], self.leader_of.get(g), "HTTP 400: parse error")
            elif d == "down":
                out[(g, q)] = FetchResult(False, [], self.leader_of.get(g), "timeout")
            else:
                out[(g, q)] = FetchResult(True, [(dict(l), float(v)) for l, v in d], self.leader_of.get(g))
        return out


def disk(host, v):
    return ({"host": host, "job": "n", "instance": "x"}, v)


class Env(unittest.TestCase):
    """tmp/config/p (project), tmp/config/projects.yml, tmp/db/p.sqlite written by a real Engine under a FakeClock."""
    PROJECT = "p"
    WARM = True

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-svc-")
        self.cdir = os.path.join(self.tmp, "config")
        self.pdir = os.path.join(self.cdir, self.PROJECT)
        os.makedirs(os.path.join(self.pdir, "rules"))
        self.write("main.yml", MAIN)
        self.write("notify.yml", NOTIFY)
        self.write("rules/r.yml", RULES)
        with open(os.path.join(self.cdir, "projects.yml"), "w") as f:
            f.write("default: %s\nprojects:\n  %s: {enabled: true}\n" % (self.PROJECT, self.PROJECT))
        self.clock = FakeClock()
        self.db = Db(os.path.join(self.tmp, "db", "%s.sqlite" % self.PROJECT))
        self.sent = []
        self.build()
        if self.WARM:
            self.tick(1)
            self.sent.clear()
        self._ctxs = []

    def tearDown(self):
        for c in self._ctxs:
            c.close()
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        with open(os.path.join(self.pdir, rel), "w") as f:
            f.write(textwrap.dedent(text))

    def build(self):
        project = cfgmod.load_project(self.pdir)
        self.ds = FakeDS(project.datasources)
        n = Notifier(project.notify, project.settings, self.clock, sink=lambda it: self.sent.append(it))
        self.eng = Engine(self.pdir, self.db, self.clock, ds=self.ds, notifier=n, project=project)
        self.eng.async_probe = False
        return self.eng

    def tick(self, n=1, step=30):
        for _ in range(n):
            self.eng.tick()
            self.clock.advance(step)

    def set(self, g, q, rows):
        self.ds.data[(g, q)] = rows

    def ctx(self, **kw):
        c = Context(project=self.PROJECT, base=self.tmp, config_dir=self.cdir, clock=self.clock, **kw)
        self._ctxs.append(c)
        return c

    def make_alerts(self):
        """disk firing critical on a, pending on b; node-down firing on n1, child held on n1."""
        self.set("G1", "disk_used", [disk("a", 95), disk("b", 75)])
        self.set("G1", "node_up", [({"host": "n1"}, 0)])
        self.set("G1", "child_q", [({"host": "n1"}, 20)])
        self.tick(5)
