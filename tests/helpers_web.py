"""Fixtures for the web tests: a temp installation (base/config/<p>, base/db) populated through the real Engine."""
from __future__ import annotations

import os
import shutil
import tempfile
import textwrap

from alm import auth
from alm import config as cfgmod
from alm.datasource import FetchResult
from alm.db import Db
from alm.engine import Engine
from alm.notify import Notifier
from alm.util import FakeClock

PROJECT = "p"
TOKEN = "123456:ABCDEFGHIJKLMNOPQRSTUVWX-secret"
ADMIN_PW = "Admin-Passw0rd-123"
VIEWER_PW = "Viewer-Passw0rd-123"
NEW_PW = "Brand-New-Passw0rd-9"

MAIN = """
default:
  interval: 30
  notify_band_change: up_only
  msg: {send_msg: false}
  config_files: [rules/r.yml]
  rule_defaults: {for: 2m, every: 30s, notify: team, drop_labels: [job, instance]}
datasources:
  prometheus:
    G1: ["10.0.0.1:9090", "10.0.0.2:9090"]
    G2: ["10.0.1.1:9090"]
"""
NOTIFY = """
channels: {tg: {type: telegram, bot_token: "%s"}}
receivers: {ops: {channel: tg, chat_id: -1001}, boss: {channel: tg, chat_id: -1002}}
groups: {team: [ops], escalate: [ops, boss]}
contacts: {}
""" % TOKEN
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
"""
PROJECTS = """
default: p
projects:
  p: {enabled: true}
web: {title: Alertmanager, language: en, theme: auto}
"""


class FakeDS(object):
    """Minimal datasource double (same contract as tests/test_engine.py FakeDS)."""

    def __init__(self, groups):
        self.groups = list(groups)
        self.data = {}
        self.leader_of = {g: "ep" for g in groups}

    def update_groups(self, groups, canary, settings=None):
        self.groups = list(groups)

    def probe_all(self, now, force=False):
        pass

    def leader(self, g):
        return self.leader_of.get(g)

    def leaders(self):
        return dict(self.leader_of)

    def in_grace(self, g):
        return False

    def end_loop(self):
        pass

    def drain_events(self):
        return []

    def set_maintenance(self, g, ep, until):
        pass

    def targets(self, g):
        return []

    def fetch_all(self, tasks, timeout=None, workers=None, max_series=None):
        out = {}
        for g, q in tasks:
            out[(g, q)] = FetchResult(True, [(dict(l), float(v)) for l, v in self.data.get((g, q), [])], "ep")
        return out


class Env(object):
    """A populated installation. `base` is what create_app(base=...) wants."""

    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-web-")
        self.base = os.path.join(self.tmp, "inst")
        self.pdir = os.path.join(self.base, "config", PROJECT)
        os.makedirs(os.path.join(self.pdir, "rules"))
        os.makedirs(os.path.join(self.base, "db"))
        os.makedirs(os.path.join(self.base, "log"))
        self.write("main.yml", MAIN)
        self.write("notify.yml", NOTIFY)
        self.write("rules/r.yml", RULES)
        with open(os.path.join(self.base, "config", "projects.yml"), "w") as f:
            f.write(textwrap.dedent(PROJECTS))
        self.clock = FakeClock()
        self.db = Db(os.path.join(self.base, "db", PROJECT + ".sqlite"))
        for name, pw, role, mc in (("admin", ADMIN_PW, "admin", 0), ("viewer", VIEWER_PW, "viewer", 0), ("newbie", "Initial-Passw0rd-1", "admin", 1)):
            self.db.put_user(name, auth.hash_password(pw, n=2 ** 4), role, mc)
        project = cfgmod.load_project(self.pdir)
        self.ds = FakeDS(project.datasources.keys())
        self.sent = []
        n = Notifier(project.notify, project.settings, self.clock, sink=lambda it: self.sent.append(it))
        self.eng = Engine(self.pdir, self.db, self.clock, ds=self.ds, notifier=n, project=project)
        self.eng.async_probe = False
        self.tick(1)
        self.ds.data[("G1", "disk_used")] = [({"host": "<img src=x onerror=alert(1)>", "job": "n"}, 95.0)]
        self.tick(5)

    def write(self, rel, text):
        with open(os.path.join(self.pdir, rel), "w") as f:
            f.write(textwrap.dedent(text))

    def tick(self, n=1, step=30):
        for _ in range(n):
            self.eng.tick()
            self.clock.advance(step)

    def close(self):
        try:
            self.db.close()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)


class Client(object):
    """Flask test client that logs in and sends the CSRF header + same-origin Origin on mutations."""

    def __init__(self, app, user=None, password=None):
        self.app = app
        self.c = app.test_client()
        self.csrf = None
        self.me = None
        if user:
            self.login(user, password)

    def login(self, user, password, **kw):
        r = self.c.post("/api/login", json={"username": user, "password": password}, headers={"Origin": "http://localhost"}, **kw)
        if r.status_code == 200:
            self.me = r.get_json()
            self.csrf = self.me["csrf"]
        return r

    def req(self, method, path, json=None, csrf=True, origin="http://localhost", headers=None, **kw):
        h = dict(headers or {})
        if method != "GET":
            if csrf and self.csrf:
                h.setdefault("X-ALM-CSRF", self.csrf)
            if origin:
                h.setdefault("Origin", origin)
        if method == "GET":
            return self.c.get(path, headers=h, **kw)
        return self.c.open(path, method=method, json={} if json is None else json, headers=h, **kw)

    def get(self, path, **kw):
        return self.req("GET", path, **kw)

    def post(self, path, json=None, **kw):
        return self.req("POST", path, json=json, **kw)

    def put(self, path, json=None, **kw):
        return self.req("PUT", path, json=json, **kw)

    def delete(self, path, **kw):
        return self.req("DELETE", path, **kw)
