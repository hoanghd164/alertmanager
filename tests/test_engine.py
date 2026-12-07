"""Engine integration: real config + SQLite + Notifier (sink capture), fake datasource and fake clock."""
from __future__ import annotations

import os
import shutil
import tempfile
import textwrap
import unittest

from alm import config as cfgmod
from alm.datasource import FetchResult, SwitchEvent
from alm.db import Db
from alm.engine import Engine
from alm.notify import Notifier
from alm.util import FakeClock

MAIN = """
default:
  interval: 30
  notify_band_change: up_only
  flapping: {window_seconds: 600, max_reopens: 3, mute_seconds: 1800}
  digest: {threshold: 5, max_items: 20}
  msg: {send_msg: false}
  datasource_notify: ops
  config_files: [rules/r.yml]
  rule_defaults: {for: 2m, every: 30s, notify: team, drop_labels: [job, instance]}
datasources:
  prometheus:
    G1: ["10.0.0.1:9090"]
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
        self.groups = list(groups)
        self.data = {}          # (grp, query) -> list[(labels, value)] | None (series gone) | 'reject' | 'down'
        self.events = []
        self.leader_of = {g: "ep" for g in groups}
        self.grace = set()
        self.maint = []
        self.truncated = set()
        self.grace_on_fetch = set()       # groups that switch leader INSIDE fetch_all (they are in grace afterwards)
        self.incomplete = set()           # groups whose leader fails some canary (cephadm: replica without ceph metrics)

    def update_groups(self, groups, canary, settings=None):
        self.last_settings = settings
        self.groups = list(groups)

    def probe_all(self, now, force=False):
        pass

    def leader(self, g):
        return self.leader_of.get(g)

    def leaders(self):
        return dict(self.leader_of)

    def in_grace(self, g):
        return g in self.grace

    def data_ok(self, g):
        return g not in self.incomplete

    def end_loop(self):
        pass

    def drain_events(self):
        e, self.events = self.events, []
        return e

    def set_maintenance(self, g, ep, until):
        self.maint.append((g, ep, until))

    def targets(self, g):
        return [{"scrapePool": "node", "scrapeUrl": "http://h:9100/metrics", "health": "up", "labels": {"hostname": "h1"}, "lastError": ""}]

    def fetch_all(self, tasks, timeout=None, workers=None, max_series=None):
        out = {}
        for g, q in tasks:
            d = self.data.get((g, q), [])
            if d == "reject":
                out[(g, q)] = FetchResult(None, [], "ep", "HTTP 400: parse error")
            elif d == "down":
                out[(g, q)] = FetchResult(False, [], "ep", "timeout")
            else:
                out[(g, q)] = FetchResult(True, [(dict(l), float(v)) for l, v in d], "ep", None, (g, q) in self.truncated)
        self.grace |= self.grace_on_fetch
        return out


class Base(unittest.TestCase):
    WARM = True           # one evaluation with no data first: establishes the per-(rule, group) baseline like a running engine

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alm-eng-")
        self.pdir = os.path.join(self.tmp, "config", "p")
        os.makedirs(os.path.join(self.pdir, "rules"))
        self.write("main.yml", MAIN)
        self.write("notify.yml", NOTIFY)
        self.write("rules/r.yml", RULES)
        self.clock = FakeClock()
        self.db = Db(os.path.join(self.tmp, "db", "p.sqlite"))
        self.sent = []
        self.build()
        if self.WARM:
            self.tick(1)
            self.sent.clear()

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        with open(os.path.join(self.pdir, rel), "w") as f:
            f.write(textwrap.dedent(text))

    def build(self, keep_ds=False):
        project = cfgmod.load_project(self.pdir)
        if not keep_ds:
            self.ds = FakeDS(project.datasources.keys())
        n = Notifier(project.notify, project.settings, self.clock, sink=lambda it: self.sent.append(it))
        self.eng = Engine(self.pdir, self.db, self.clock, ds=self.ds, notifier=n, project=project)
        self.eng.async_probe = False
        return self.eng

    def tick(self, n=1, step=30):
        for _ in range(n):
            self.eng.tick()
            self.clock.advance(step)

    def texts(self):
        return [it.text for it in self.sent]

    def set(self, g, q, rows):
        self.ds.data[(g, q)] = rows


def disk(host, v):
    return ({"host": host, "job": "n", "instance": "x"}, v)


class Basics(Base):
    def test_alert_resolved_and_receivers(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)                                   # for=2m / 30s = 4 loops
        self.assertEqual(len(self.sent), 2)            # critical -> escalate = ops + boss
        self.assertEqual({it.receiver for it in self.sent}, {"ops", "boss"})
        self.assertIn("Disk 95% on a", self.texts()[0])
        self.assertNotIn("instance", self.texts()[0].lower().replace("instance:", "x"))
        self.set("G1", "disk_used", [disk("a", 10)])
        self.sent.clear()
        self.tick(4)
        self.assertEqual(len(self.sent), 2)            # resolved goes to the SAME receivers
        self.assertIn("Resolved", self.texts()[0])

    def test_persistence_across_restart_no_duplicate(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        n = len(self.sent)
        self.build(keep_ds=True)                       # new Engine, same DB
        self.tick(3)
        self.assertEqual(len(self.sent), n)            # no re-alert
        self.set("G1", "disk_used", [disk("a", 10)])
        self.tick(4)
        self.assertEqual(sum("Resolved" in t for t in self.texts()), 2)

    def test_state_reset_makes_first_run_again(self):
        self.set("G1", "disk_used", [disk("old", 95)])
        self.tick(4)
        self.assertEqual(len(self.sent), 2)
        self.sent.clear()
        self.db.control_post("state_reset", {"rule": "disk"})
        self.tick(8)
        self.assertEqual(self.sent, [])                # after a reset the still-bad series is recorded again, not re-announced

    def test_group_without_leader_or_in_grace_is_not_evaluated(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.sent.clear()
        self.set("G1", "disk_used", [])                # series gone ...
        self.ds.leader_of["G1"] = None                 # ... but the group has no usable endpoint
        self.tick(10)
        self.assertEqual(self.sent, [])                # no nodata/resolved
        self.ds.leader_of["G1"] = "ep"
        self.ds.grace.add("G1")
        self.tick(10)
        self.assertEqual(self.sent, [])
        self.ds.grace.clear()
        self.tick(4)
        self.assertTrue(any("No data" in t or "no data" in t.lower() for t in self.texts()))

    def test_query_down_or_rejected_changes_nothing(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.sent.clear()
        self.set("G1", "disk_used", "down")
        self.tick(8)
        self.set("G1", "disk_used", "reject")
        self.tick(3)
        self.assertEqual(self.sent, [])
        ev = self.db.recent_events(kind="rule_error")
        self.assertTrue(ev and "parse error" in ev[0]["message"])

    def test_groups_regex_and_scheduling(self):
        self.write("rules/r.yml", RULES + "\n  - {id: g2only, title: G2, query: g2q, groups: 'G2', states: {0: down, 1: up}, bad: {0: warning}, for: 30s, every: 60s}\n")
        self.build()
        os.utime(os.path.join(self.pdir, "rules", "r.yml"), (self.clock.now() + 5, self.clock.now() + 5))
        self.tick(2, step=30)                          # new rule: baseline evaluation (OK data), then the next due one
        self.set("G1", "g2q", [({"x": "1"}, 0)])
        self.set("G2", "g2q", [({"x": "1"}, 0)])
        self.tick(2, step=30)
        self.assertEqual(len(self.sent), 1)            # only G2, one evaluation (for=30s, every=60s -> N=1)
        self.assertEqual(self.sent[0].receiver, "ops")
        self.assertTrue(self.eng.next_due["g2only"] - self.clock.now() <= 60)   # every=60s: due at most one minute ahead

    def test_digest_when_many_series(self):
        self.set("G1", "disk_used", [disk("h%d" % i, 95) for i in range(8)])
        self.tick(4)
        crit = [it for it in self.sent if it.receiver == "ops"]
        self.assertEqual(len(crit), 1)                 # 8 > threshold 5 -> one digest per receiver
        self.assertIn("8", crit[0].text)

    def test_collapsed_series_keep_worst(self):
        """HA replica labels are not part of the identity: the same series from two replicas is one alert (the worst wins)."""
        rows = [({"host": "a", "prometheus_replica": "r0"}, 80), ({"host": "a", "prometheus_replica": "r1"}, 95)]
        self.set("G1", "disk_used", rows)
        self.tick(4)
        self.assertEqual(len([e for e in self.eng.entries[("disk", "G1")].values()]), 1)
        self.assertEqual(list(self.eng.entries[("disk", "G1")].values())[0].sev, "critical")

    def test_job_and_instance_are_part_of_the_identity(self):
        rows = [({"host": "a", "job": "x", "instance": "1"}, 95), ({"host": "a", "job": "y", "instance": "2"}, 95)]
        self.set("G1", "disk_used", rows)
        self.tick(4)
        self.assertEqual(len(self.eng.entries[("disk", "G1")]), 2)


class Cold(Base):
    WARM = False

    def test_baseline_first_run_silent_then_new_alerts(self):
        self.set("G1", "disk_used", [disk("old", 95)])
        self.tick(6)
        self.assertEqual(self.sent, [])                # already bad at the first evaluation: recorded, not announced
        self.build(keep_ds=True)                       # restart: baseline row persists
        self.set("G1", "disk_used", [disk("old", 95), disk("new", 95)])
        self.tick(4)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("on new", self.texts()[0])


class Inhibit(Base):
    def test_parent_firing_holds_child(self):
        self.set("G1", "child_q", [({"host": "a"}, 20)])
        self.set("G1", "node_up", [({"host": "a"}, 0)])
        self.tick(5)
        texts = self.texts()
        self.assertTrue(any("Node down" in t for t in texts))
        self.assertFalse(any("Child" in t for t in texts))       # child pending was held by the parent
        self.set("G1", "node_up", [({"host": "a"}, 1)])
        self.sent.clear()
        self.tick(8)
        self.assertTrue(any("Resolved" in t and "Node down" in t for t in self.texts()))
        self.assertTrue(any("Child" in t and "Warning" in t for t in self.texts()))   # evaluated normally afterwards

    def test_unrelated_host_not_held(self):
        self.set("G1", "child_q", [({"host": "b"}, 20)])
        self.set("G1", "node_up", [({"host": "a"}, 0)])
        self.tick(5)
        self.assertTrue(any("Child" in t for t in self.texts()))


class Silence(Base):
    def test_silenced_alert_not_sent_and_no_resolved(self):
        self.db.add_silence("s-1", "disk", {"host": "a"}, self.clock.now() + 3600, "maint", "t")
        self.set("G1", "disk_used", [disk("a", 95), disk("b", 95)])
        self.tick(4)
        self.assertTrue(all("on b" in t for t in self.texts()))
        self.assertTrue(self.db.recent_events(kind="silenced"))
        self.sent.clear()
        self.set("G1", "disk_used", [disk("a", 10), disk("b", 10)])
        self.tick(4)
        self.assertEqual([t for t in self.texts() if "on a" in t], [])
        self.assertEqual(self.db.silences()[0]["hits"] >= 1, True)

    def test_pause_mutes_everything(self):
        self.db.control_post("pause")
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.assertEqual(self.sent, [])


class NoData(Base):
    def test_nodata_expiry_and_prune(self):
        self.write("rules/r.yml", RULES.replace("levels: {70: warning, 90: critical}", "levels: {70: warning, 90: critical}\n    on_absent: {mode: nodata, expire: 10m}"))
        self.build()
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.sent.clear()
        self.set("G1", "disk_used", [])
        self.tick(5)
        self.assertTrue(any("No data" in t or "no data" in t.lower() for t in self.texts()))
        self.assertEqual(self.eng.entries[("disk", "G1")] and list(self.eng.entries[("disk", "G1")].values())[0].state, "nodata")
        self.sent.clear()
        self.tick(30)                                  # > 10 min: closes silently
        self.assertEqual(self.sent, [])
        self.assertFalse(self.eng.entries[("disk", "G1")])

    def test_state_prune_via_control(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.set("G1", "disk_used", [])
        self.tick(8)
        cid = self.db.control_post("state_prune", {"older_s": 0, "dry": True, "state": "nodata"})
        self.tick(1)
        r = self.db.control_get(cid)
        self.assertEqual(r["status"], "done")
        self.assertEqual(r["result"]["count"], 1)
        self.assertTrue(self.eng.entries[("disk", "G1")])        # dry run changed nothing
        cid = self.db.control_post("state_prune", {"older_s": 0, "dry": False, "state": "nodata"})
        self.tick(1)
        self.assertFalse(self.eng.entries[("disk", "G1")])


class Reload(Base):
    def test_hot_reload_new_rule_and_bad_config_kept(self):
        self.set("G1", "extra_q", [({"x": "1"}, 1)])
        self.write("rules/r.yml", RULES + "\n  - {id: extra, title: Extra, query: extra_q, states: {0: down, 1: up}, bad: {0: warning}, for: 30s}\n")
        os.utime(os.path.join(self.pdir, "rules", "r.yml"), (self.clock.now() + 10, self.clock.now() + 10))
        self.tick(1)                                   # the new rule's first evaluation (baseline) with OK data
        self.set("G1", "extra_q", [({"x": "1"}, 0)])
        self.tick(1)
        self.assertTrue(any("Extra" in t for t in self.texts()))
        n = len(self.eng.rules)
        self.write("rules/r.yml", "rules:\n  - {id: broken, title: x, query: y, levels: {}}\n")
        os.utime(os.path.join(self.pdir, "rules", "r.yml"), (self.clock.now() + 20, self.clock.now() + 20))
        self.tick(1)
        self.assertEqual(len(self.eng.rules), n)                 # previous config kept
        self.assertTrue(self.db.recent_events(kind="config_error"))

    def test_removed_rule_drops_state_and_baseline(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.assertTrue(("disk", "G1") in self.db.baselines())
        self.write("rules/r.yml", RULES.replace("  - id: disk", "  - id: disk2"))
        os.utime(os.path.join(self.pdir, "rules", "r.yml"), (self.clock.now() + 10, self.clock.now() + 10))
        self.tick(1)
        self.assertFalse(self.eng.entries.get(("disk", "G1")))
        self.assertNotIn(("disk", "G1"), self.db.baselines())
        self.assertFalse([k for k in self.db.load_series() if k[0] == "disk"])


class DatasourceNotices(Base):
    def test_switch_event_notifies_ops_group(self):
        self.ds.events.append(SwitchEvent("switch", "G1", "10.0.0.1:9090", "10.0.0.2:9090", "no_data", "canary 0/1", self.clock.now()))
        self.tick(1)
        self.assertTrue(any("G1" in it.text and "10.0.0.2" in it.text for it in self.sent))
        self.assertEqual(self.sent[0].receiver, "ops")
        self.assertTrue(self.db.recent_events(kind="ds_switch"))

    def test_healthcheck_once_per_occurrence(self):
        self.write("main.yml", MAIN.replace("datasource_notify: ops", 'datasource_notify: ops\n  healthcheck: {enable: true, schedules: ["00:00"], notify: ops}'))
        self.build()
        import time as _t
        lt = _t.localtime(self.clock.now())
        self.clock.advance(((23 - lt.tm_hour) * 3600 + (59 - lt.tm_min) * 60 + (60 - lt.tm_sec)))
        self.tick(1, step=5)
        self.tick(2, step=5)
        self.assertEqual(sum("Health Check" in it.text for it in self.sent), 1)


class Regressions(Base):
    def test_states_collapse_keeps_the_worst_series(self):
        # node-down drops `instance`: instance a=0 (down) and instance b=1 (up) collapse into one series; down must win
        self.set("G1", "node_up", [({"host": "h", "instance": "a"}, 0), ({"host": "h", "instance": "b"}, 1)])
        self.tick(3)
        self.assertTrue(any("Node down" in t for t in self.texts()))

    def test_rule_max_series_truncates_and_flags(self):
        import json
        self.write("rules/r.yml", RULES.replace("    unit: '%'\n    notify: {default: team, critical: escalate}", "    unit: '%'\n    max_series: 2\n    notify: {default: team, critical: escalate}"))
        self.build()
        self.tick(1)
        self.set("G1", "disk_used", [disk("h%d" % i, 95) for i in range(5)])
        self.tick(5)
        self.assertEqual(len(self.eng.entries[("disk", "G1")]), 2)
        self.assertIn("disk", json.loads(self.db.get_meta("status"))["rule_capped"])

    def test_every_below_interval_uses_engine_tick_for_for(self):
        self.write("rules/r.yml", RULES + "\n  - {id: fast, title: Fast, query: fq, states: {0: down, 1: up}, bad: {0: warning}, for: 60s, every: 10s}\n")
        self.build()
        self.tick(1)
        self.set("G1", "fq", [({"x": "1"}, 0)])
        self.tick(1)
        self.assertEqual(self.sent, [])                  # 60 s / 30 s tick = 2 samples, not 6
        self.tick(1)
        self.assertTrue(any("Fast" in t for t in self.texts()))


class OpusRegressions(Base):
    """Findings of the independent Opus verification (review/OPUS_REPORT_1.md)."""

    def _firing_disk(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        self.sent.clear()

    def test_v1_failover_inside_fetch_means_grace_no_false_nodata(self):
        self._firing_disk()
        self.set("G1", "disk_used", [])                 # the new leader has no data yet
        self.ds.grace_on_fetch = {"G1"}                 # ... and the switch happened during this very fetch
        self.tick(8)
        self.assertEqual(self.sent, [])
        e = list(self.eng.entries[("disk", "G1")].values())[0]
        self.assertEqual((e.state, e.abs_n), ("firing", 0))

    def test_v5_clock_going_backwards_does_not_freeze_evaluation(self):
        self._firing_disk()
        self.clock.advance(-3600)
        n0 = self.db.recent_loops(1)[0]["rules"]
        self.tick(1)
        self.assertGreaterEqual(self.db.recent_loops(1)[0]["rules"], 2)          # rules ran in the first tick after the jump
        self.set("G1", "disk_used", [disk("a", 10)])
        self.tick(5)
        self.assertTrue(any("Resolved" in t for t in self.texts()))

    def test_v6_truncated_answer_is_not_absence(self):
        self.set("G1", "disk_used", [disk("a", 95), disk("b", 95), disk("c", 95)])
        self.tick(4)
        self.sent.clear()
        self.set("G1", "disk_used", [disk("a", 95), disk("b", 95)])      # "c" cut off by max_series, not gone
        self.ds.truncated.add(("G1", "disk_used"))
        self.tick(10)
        self.assertEqual(self.sent, [])
        self.assertTrue(all(e.abs_n == 0 and e.state == "firing" for e in self.eng.entries[("disk", "G1")].values()))

    def test_v7_leader_missing_metrics_does_not_count_absence(self):
        self._firing_disk()
        self.set("G1", "disk_used", [])
        self.ds.incomplete.add("G1")                    # canary fails on the current leader: the data lives on another replica
        self.tick(10)
        self.assertEqual(self.sent, [])
        self.ds.incomplete.clear()                      # once the complete leader answers, genuine absence counts again
        self.tick(6)
        self.assertTrue(any("No data" in t for t in self.texts()))

    def test_v10_disabled_rule_drops_its_state_silently(self):
        self._firing_disk()
        self.write("rules/r.yml", RULES.replace("  - id: disk\n", "  - id: disk\n    enable: false\n"))
        os.utime(os.path.join(self.pdir, "rules", "r.yml"), (self.clock.now() + 10, self.clock.now() + 10))
        self.tick(2)
        self.assertEqual(self.sent, [])
        self.assertFalse(self.eng.entries.get(("disk", "G1")))
        self.assertFalse([k for k in self.db.load_series() if k[0] == "disk"])

    def test_v10_groups_regex_change_drops_state_of_unmatched_groups(self):
        self._firing_disk()
        self.write("rules/r.yml", RULES.replace("  - id: disk\n", "  - id: disk\n    groups: 'G2'\n"))
        os.utime(os.path.join(self.pdir, "rules", "r.yml"), (self.clock.now() + 10, self.clock.now() + 10))
        self.tick(2)
        self.assertFalse(self.eng.entries.get(("disk", "G1")))

    def test_v11_locked_database_does_not_abort_the_tick(self):
        import sqlite3
        self._firing_disk()
        orig = self.db.control_poll
        self.db.control_poll = lambda: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked"))
        try:
            st = self.eng.tick()
        finally:
            self.db.control_poll = orig
        self.assertGreaterEqual(st["rules"], 1)

    def test_vacuum_is_done_by_the_engine_through_the_control_queue(self):
        cid = self.db.control_post("db_vacuum")
        self.tick(1)
        r = self.db.control_get(cid)
        self.assertEqual(r["status"], "done")
        self.assertIn("before", r["result"])

    def test_v12_healthcheck_is_sent_even_when_ticks_skip_the_minute(self):
        import time as _t
        self.write("main.yml", MAIN.replace("datasource_notify: ops", 'datasource_notify: ops\n  healthcheck: {enable: true, schedules: ["00:00"], notify: ops}'))
        self.build()
        lt = _t.localtime(self.clock.now())
        self.clock.advance((23 - lt.tm_hour) * 3600 + (58 - lt.tm_min) * 60 + (60 - lt.tm_sec))     # 23:58:xx
        self.tick(1, step=90)                           # tick at ~23:58, next at ~00:00 and ~00:01:30 (interval 90s may skip 00:00)
        self.tick(4, step=90)
        self.assertEqual(sum("Health Check" in it.text for it in self.sent), 1)


class CrashBetweenFlushAndPersist(Base):
    """kill -9 after the messages were queued (outbox) but before the state was saved: the alert is NOT lost (at-least-once).
    No sender threads are started, so nothing leaves the process: the queue/outbox content is what we inspect."""

    def _notifier(self, **kw):
        st = dict(self.eng.project.settings)
        st["msg"] = dict(st.get("msg") or {}, send_msg=True)
        return Notifier(self.eng.project.notify, st, self.clock, store=self.db, **kw)

    def test_message_survives_and_state_is_consistent(self):
        self.eng.notifier = self._notifier()
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(3)                                      # pending, nothing queued yet
        self.assertEqual(self.db.q("SELECT * FROM outbox"), [])

        def crash():
            raise KeyboardInterrupt("simulated kill -9")
        self.eng._persist = crash
        with self.assertRaises(KeyboardInterrupt):
            self.eng.tick()                               # 4th loop: the alert fires, flush wrote the outbox, then the 'process dies'
        rows = self.db.q("SELECT receiver, text FROM outbox")
        self.assertEqual(sorted(r["receiver"] for r in rows), ["boss", "ops"])      # critical -> escalate group
        self.assertIn("Disk 95%", rows[0]["text"])
        self.assertFalse([e for e in self.db.load_series().values() if e.rule_id == "disk" and e.state == "firing"])   # state was not saved
        # "restart": new notifier + engine on the same database
        n2 = self._notifier()
        self.assertEqual(n2.load_outbox(), 2)
        self.assertTrue(all("Disk 95%" in i.text for i in n2._queue))               # the lost-in-crash messages are queued again
        eng2 = Engine(self.pdir, self.db, self.clock, ds=self.ds, notifier=n2, project=self.eng.project)
        eng2.async_probe = False
        for _ in range(5):
            self.clock.advance(30)
            eng2.tick()
        firing = [e for e in eng2.entries[("disk", "G1")].values() if e.state == "firing"]
        self.assertEqual(len(firing), 1)                                            # state converged: exactly one firing entry


class Published(Base):
    def test_status_blob_targets_cache_timing_and_capped(self):
        import json
        self.set("G1", "disk_used", [disk("a", 10)])
        self.ds.truncated.add(("G1", "disk_used"))
        self.tick(2)
        st = json.loads(self.db.get_meta("status"))
        self.assertEqual(st["project"], "p")
        self.assertIn("disk", st["rule_capped"])
        self.assertIn("disk", st["rule_times"])
        self.assertEqual(st["loop"]["rules"] >= 1, True)
        self.assertEqual(sorted(self.db.get_targets()), ["G1", "G2"])
        self.assertEqual(self.db.get_targets()["G1"]["data"][0]["health"], "up")
        self.ds.truncated.clear()
        self.tick(2)
        self.assertNotIn("disk", json.loads(self.db.get_meta("status"))["rule_capped"])


class WriteVolume(Base):
    def test_steady_alert_is_not_rewritten_every_loop(self):
        self.set("G1", "disk_used", [disk("a", 95), disk("b", 10)])
        self.tick(4)
        calls = []
        orig = self.db.flush_series
        def spy(ups, dels):
            ups = list(ups)
            calls.append(len(ups))
            return orig(ups, dels)
        self.db.flush_series = spy
        self.tick(5)                                   # steady: nothing changes
        self.assertEqual(sum(calls), 0)
        self.tick(12)                                  # > value_refresh_s (300 s): value/last_seen refreshed once
        self.assertGreaterEqual(sum(calls), 1)
        self.db.flush_series = orig


class Persistence(Base):
    def test_db_roundtrip_and_ro_access(self):
        self.set("G1", "disk_used", [disk("a", 95)])
        self.tick(4)
        ro = Db(self.db.path, readonly=True)
        rows = ro.load_series()
        self.assertEqual(len(rows), 1)
        self.assertEqual(list(rows.values())[0].state, "firing")
        self.assertEqual(ro.integrity(), "ok")
        self.assertTrue(ro.recent_loops(1))
        with self.assertRaises(Exception):
            ro.x("DELETE FROM series")
        ro.close()


if __name__ == "__main__":
    unittest.main()
