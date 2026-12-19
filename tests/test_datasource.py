"""Tests for alm.datasource: pure election table + manager against fake Prometheus servers."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from alm.datasource import (DatasourceManager, Decision, EpObs, FetchResult, GroupState, MemoryStore,  # noqa: E402
                            Policy, ProbeResult, elect, update_slow)
from alm.util import FakeClock  # noqa: E402
from fake_prometheus import FakePrometheus, vec  # noqa: E402

NOW = 1_000_000.0
P = Policy()


def E(name, **kw):
    """A healthy, long-standing endpoint unless overridden."""
    d = dict(state="up", fails=0, ok_streak=20, good_since=NOW - 1000, canary_ok=1, canary_total=1,
             ewma_ms=50.0, recent=[True] * 20)
    d.update(kw)
    return EpObs(name, **d)


def G(leader, since_ago, *eps):
    gs = GroupState(eps={o.name: o for o in eps}, leader=leader,
                    leader_since=(NOW - since_ago) if leader else None)
    return gs


OLD = 10000  # leader has been leader for long


class ElectTable(unittest.TestCase):
    def check(self, name, gs, leader, reason, switch, policy=P, detail=None):
        d = elect(gs, NOW, policy)
        self.assertIsInstance(d, Decision)
        self.assertEqual((d.leader, d.reason, d.switch), (leader, reason, switch), "%s -> %r" % (name, d))
        if detail:
            self.assertIn(detail, d.detail, name)

    def test_table(self):
        flappy = [True, False] * 8
        cases = [
            # ---- first election
            ("first all good", G(None, 0, E("a"), E("b"), E("c")), "a", "elected", True),
            ("first priority wins", G(None, 0, E("a"), E("b", priority=5), E("c")), "b", "elected", True),
            ("first skips down", G(None, 0, E("a", state="down", fails=3), E("b")), "b", "elected", True),
            ("first skips nodata", G(None, 0, E("a", canary_ok=0), E("b")), "b", "elected", True),
            ("first skips maintenance", G(None, 0, E("a", maintenance=True), E("b")), "b", "elected", True),
            ("first no promote needed", G(None, 0, E("a", ok_streak=1, good_since=NOW)), "a", "elected", True),
            ("first much faster wins", G(None, 0, E("a", ewma_ms=500), E("b", ewma_ms=50)), "b", "elected", True),
            ("first similar latency keeps order", G(None, 0, E("a", ewma_ms=100), E("b", ewma_ms=80)), "a", "elected", True),
            ("first ratio but small diff keeps order", G(None, 0, E("a", ewma_ms=100), E("b", ewma_ms=10)), "a", "elected", True),
            ("first all down", G(None, 0, E("a", state="down"), E("b", state="down")), None, "group_down", False),
            ("first all maintenance", G(None, 0, E("a", maintenance=True), E("b", maintenance=True)), None, "group_down", False),
            ("first unprobed", G(None, 0, E("a", state="unknown")), None, "group_down", False),
            ("first nobody canary -> most canaries", G(None, 0, E("a", canary_ok=0, canary_total=2), E("b", canary_ok=1, canary_total=2)),
             "b", "data_missing", True),
            ("canary_total 0 qualifies", G(None, 0, E("a", canary_ok=0, canary_total=0)), "a", "elected", True),
            ("unknown leader name treated as none", G("zzz", OLD, E("a")), "a", "elected", True),
            # ---- sticky
            ("sticky healthy", G("b", OLD, E("a"), E("b"), E("c")), "b", "sticky", False),
            ("sticky one failed probe", G("a", OLD, E("a", fails=1), E("b")), "a", "sticky", False),
            ("sticky one nodata probe", G("a", OLD, E("a", canary_ok=0, nodata_n=1), E("b")), "a", "sticky", False),
            ("sticky despite faster candidate (time not elapsed)",
             G("a", OLD, E("a", ewma_ms=1000, slow_since=NOW - 100), E("b", ewma_ms=100)), "a", "sticky", False),
            # ---- down
            ("down -> promoted candidate", G("a", OLD, E("a", state="down", fails=2), E("b")), "b", "down", True),
            ("down ignores min_active", G("a", 5, E("a", state="down", fails=2), E("b")), "b", "down", True),
            ("down fails>=unhealthy even if state up", G("a", OLD, E("a", fails=2), E("b")), "b", "down", True),
            ("down -> unproven candidate", G("a", OLD, E("a", state="down", fails=2), E("b", ok_streak=1, good_since=NOW)),
             "b", "down", True, P, "not yet promoted"),
            ("down prefers promoted over unproven",
             G("a", OLD, E("a", state="down", fails=2), E("b", ok_streak=1, good_since=NOW), E("c")), "c", "down", True),
            ("down highest priority among promoted",
             G("a", OLD, E("a", state="down", fails=2), E("b"), E("c", priority=5)), "c", "down", True),
            ("down faster among equal priority",
             G("a", OLD, E("a", state="down", fails=2), E("b", ewma_ms=300), E("c", ewma_ms=50)), "c", "down", True),
            ("down flapping candidate only as unproven",
             G("a", OLD, E("a", state="down", fails=2), E("b", recent=flappy)), "b", "down", True, P, "not yet promoted"),
            ("down -> degraded fallback", G("a", OLD, E("a", state="down", fails=2), E("b", fails=1), E("c", state="down")),
             "b", "data_missing", True),
            ("down all down -> none", G("a", OLD, E("a", state="down", fails=2), E("b", state="down")), None, "group_down", True),
            ("unhealthy_after=1", G("a", OLD, E("a", fails=1), E("b")), "b", "down", True, Policy(unhealthy_after=1)),
            ("leader state down", G("a", OLD, E("a", state="down"), E("b")), "b", "down", True),
            # ---- maintenance
            ("maintenance moves leader", G("a", 5, E("a", maintenance=True), E("b")), "b", "maintenance", True),
            ("maintenance everywhere -> none", G("a", OLD, E("a", maintenance=True), E("b", maintenance=True)), None, "group_down", True),
            ("maintenance candidate never chosen", G("a", OLD, E("a", state="down", fails=3), E("b", maintenance=True), E("c")),
             "c", "down", True),
            # ---- no-data (cephadm)
            ("nodata leader moves", G("a", OLD, E("a", canary_ok=0, nodata_n=2), E("b")), "b", "nodata", True),
            ("nodata ignores min_active", G("a", 5, E("a", canary_ok=0, nodata_n=2), E("b")), "b", "nodata", True),
            ("nodata everywhere: more canaries wins",
             G("a", OLD, E("a", canary_ok=0, canary_total=2, nodata_n=3), E("b", canary_ok=1, canary_total=2)),
             "b", "data_missing", True),
            ("nodata everywhere equal: stay", G("a", OLD, E("a", canary_ok=0, nodata_n=3), E("b", canary_ok=0)),
             "a", "data_missing", False),
            ("nodata leader, others down: stay", G("a", OLD, E("a", canary_ok=0, nodata_n=3), E("b", state="down")),
             "a", "data_missing", False),
            ("nodata_after=3 needs 3", G("a", OLD, E("a", canary_ok=0, nodata_n=2), E("b")), "a", "sticky", False, Policy(nodata_after=3)),
            ("recover from group down", G(None, 0, E("a", ok_streak=1, good_since=NOW)), "a", "elected", True),
            # ---- latency
            ("latency switch after time", G("a", OLD, E("a", ewma_ms=1000, slow_since=NOW - 400), E("b", ewma_ms=100)),
             "b", "latency", True),
            ("latency not long enough", G("a", OLD, E("a", ewma_ms=1000, slow_since=NOW - 100), E("b", ewma_ms=100)),
             "a", "sticky", False),
            ("latency held by min_active", G("a", 100, E("a", ewma_ms=1000, slow_since=NOW - 400), E("b", ewma_ms=100)),
             "a", "sticky", False, P, "min_active"),
            ("latency candidate not promoted", G("a", OLD, E("a", ewma_ms=1000, slow_since=NOW - 400),
                                                 E("b", ewma_ms=100, ok_streak=1, good_since=NOW)), "a", "sticky", False),
            ("latency candidate promote_min not elapsed",
             G("a", OLD, E("a", ewma_ms=1000, slow_since=NOW - 400), E("b", ewma_ms=100, good_since=NOW - 60)), "a", "sticky", False),
            ("latency ratio not met", G("a", OLD, E("a", ewma_ms=300, slow_since=NOW - 400), E("b", ewma_ms=200)), "a", "sticky", False),
            ("latency diff not met", G("a", OLD, E("a", ewma_ms=100, slow_since=NOW - 400), E("b", ewma_ms=10)), "a", "sticky", False),
            ("latency never to lower priority",
             G("a", OLD, E("a", priority=10, ewma_ms=1000, slow_since=NOW - 400), E("b", ewma_ms=100)), "a", "sticky", False),
            # ---- priority
            ("priority fail-back", G("a", OLD, E("a"), E("b", priority=10)), "b", "priority", True),
            ("priority held by min_active", G("a", 100, E("a"), E("b", priority=10)), "a", "sticky", False),
            ("priority candidate not promoted", G("a", OLD, E("a"), E("b", priority=10, ok_streak=1, good_since=NOW)),
             "a", "sticky", False),
            ("priority flapping candidate excluded", G("a", OLD, E("a"), E("b", priority=10, recent=flappy)), "a", "sticky", False),
            ("priority leader highest stays", G("a", OLD, E("a", priority=10), E("b")), "a", "sticky", False),
            # ---- flapping leader
            ("flapping leader moves", G("a", OLD, E("a", recent=flappy), E("b")), "b", "flapping", True),
            ("flapping leader held by min_active", G("a", 100, E("a", recent=flappy), E("b")), "a", "sticky", False),
            ("flapping leader no candidate", G("a", OLD, E("a", recent=flappy), E("b", state="down")), "a", "sticky", False),
            ("short window not flapping", G("a", OLD, E("a", recent=[False] * 5), E("b")), "a", "sticky", False),
        ]
        self.assertGreaterEqual(len(cases), 40)
        for c in cases:
            name, gs, leader, reason, switch = c[:5]
            pol = c[5] if len(c) > 5 else P
            detail = c[6] if len(c) > 6 else None
            self.check(name, gs, leader, reason, switch, pol, detail)

    def test_update_slow(self):
        gs = G("a", OLD, E("a", ewma_ms=1000), E("b", ewma_ms=100))
        update_slow(gs, NOW, P)
        self.assertEqual(gs.eps["a"].slow_since, NOW)
        update_slow(gs, NOW + 50, P)
        self.assertEqual(gs.eps["a"].slow_since, NOW)         # continuous: kept
        gs.eps["b"].ewma_ms = 900
        update_slow(gs, NOW + 60, P)
        self.assertIsNone(gs.eps["a"].slow_since)             # condition lost: reset
        gs.eps["b"].ewma_ms = 100
        gs.eps["b"].state = "down"
        update_slow(gs, NOW + 70, P)
        self.assertIsNone(gs.eps["a"].slow_since)             # no qualified candidate

    def test_policy_from_settings(self):
        p = Policy.from_settings({"timeout_seconds": 7, "probe_interval": "30s", "latency_for": "5m", "promote_min_seconds": 90,
                                  "min_active_seconds": 600, "proxies": {"enable": True, "ipaddr": "1.2.3.4", "port": 3128}},
                                 {"promote_after": 5, "latency_for": "1m"})
        self.assertEqual((p.timeout_s, p.probe_interval_s, p.latency_for_s, p.promote_min_s, p.promote_after),
                         (7, 30, 60, 90, 5))
        self.assertEqual(p.proxies["http"], "http://1.2.3.4:3128")
        self.assertIsNone(Policy.from_settings({"proxies": {"enable": False}}).proxies)
        self.assertEqual(p.with_override({"promote_after": 9}).promote_after, 9)
        self.assertEqual(p.with_override({"promote_after": 9}).timeout_s, 7)


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.store = MemoryStore()
        self.servers = []
        self.mgr = None

    def tearDown(self):
        if self.mgr:
            self.mgr.close()
        for s in self.servers:
            s.stop()

    def servers_n(self, n=3):
        self.servers = [FakePrometheus().start() for _ in range(n)]
        for s in self.servers:
            s.set_result("cq", vec(({"x": "1"}, 1)))
        return self.servers

    def make(self, n=3, canary=("cq",), group="G", **pol):
        srv = self.servers_n(n)
        kw = dict(promote_after=2, promote_min_s=30, min_active_s=60, probe_interval_s=15, timeout_s=2)
        kw.update(pol)
        self.policy = Policy(**kw)
        self.mgr = DatasourceManager({group: [s.addr for s in srv]}, {group: list(canary)} if canary else {},
                                     self.policy, self.store, self.clock)
        return self.mgr

    def round(self, k=1):
        for _ in range(k):
            self.clock.advance(15)
            self.mgr.probe_all(self.clock.now())

    def kinds(self, evs):
        return [e.kind for e in evs]


class ManagerElection(Base):
    def test_first_election_and_persistence_of_history(self):
        m = self.make()
        self.round()
        self.assertEqual(m.leader("G"), self.servers[0].addr)
        self.assertEqual(m.drain_events(), [])                    # startup election is not notified
        self.assertEqual(len(self.store.events), 1)
        self.assertEqual(self.store.events[0][5], "elected")
        self.assertEqual(m.leaders(), {"G": self.servers[0].addr})
        st = self.store.stats
        self.assertEqual(sum(v["probes"] for v in st.values()), 3)
        self.assertFalse(m.in_grace("G"))

    def test_probe_interval_respected(self):
        m = self.make()
        self.round()
        n = len(self.servers[0].log)
        m.probe_all(self.clock.now() + 5)
        self.assertEqual(len(self.servers[0].log), n)             # not due yet
        m.probe_all(self.clock.now() + 15)
        self.assertGreater(len(self.servers[0].log), n)

    def test_sticky_leader(self):
        m = self.make()
        self.round(10)
        self.assertEqual(m.leader("G"), self.servers[0].addr)
        self.assertEqual(self.kinds(m.drain_events()), [])
        self.assertEqual(len(self.store.events), 1)

    def test_failover_on_down_and_grace(self):
        m = self.make()
        self.round(4)
        a, b = self.servers[0], self.servers[1]
        a.stop()
        self.round()                                              # fails=1: still sticky
        self.assertEqual(m.leader("G"), a.addr)
        self.round()                                              # fails=2: down
        self.assertEqual(m.leader("G"), b.addr)
        ev = m.drain_events()
        self.assertEqual(self.kinds(ev), ["switch"])
        self.assertEqual((ev[0].from_ep, ev[0].to_ep, ev[0].reason), (a.addr, b.addr, "down"))
        self.assertTrue(m.in_grace("G"))
        m.end_loop()
        self.assertTrue(m.in_grace("G"))
        m.end_loop()
        self.assertFalse(m.in_grace("G"))
        self.assertEqual(self.store.events[-1][5], "down")        # persisted
        self.assertEqual(self.store.stats[("G", b.addr, "2027-01-15")]["switches"] if ("G", b.addr, "2027-01-15") in self.store.stats
                         else sum(v["switches"] for k, v in self.store.stats.items() if k[1] == b.addr), 1)

    def test_nodata_cephadm_leader_moves_with_metrics(self):
        m = self.make()
        a, b, c = self.servers
        b.results["cq"] = []
        c.results["cq"] = []
        self.round()
        self.assertEqual(m.leader("G"), a.addr)
        self.round(3)
        self.assertEqual(m.leader("G"), a.addr)
        # ceph mgr fails over: metrics now only on b
        a.results["cq"] = []
        b.results["cq"] = vec(({"x": "1"}, 1))
        self.round()
        self.assertEqual(m.leader("G"), a.addr)                   # one empty probe is not enough
        self.round()
        self.assertEqual(m.leader("G"), b.addr)
        ev = m.drain_events()
        self.assertEqual(self.kinds(ev), ["switch"])
        self.assertEqual(ev[0].reason, "nodata")

    def test_start_only_replica_with_data_is_chosen(self):
        m = self.make()
        a, b, c = self.servers
        a.results["cq"] = []
        b.results["cq"] = []
        self.round()
        self.assertEqual(m.leader("G"), c.addr)

    def test_data_missing_everywhere(self):
        m = self.make(canary=("cq", "cq2"))
        for s in self.servers:
            s.results["cq"] = []
        self.servers[1].results["cq"] = vec(({}, 1))              # b passes 1/2, others 0/2
        self.round()
        self.assertEqual(m.leader("G"), self.servers[1].addr)
        self.assertEqual(self.kinds(m.drain_events()), ["nodata"])
        self.round(3)
        self.assertEqual(self.kinds(m.drain_events()), [])        # reported once

    def test_flapping_endpoint_not_promoted(self):
        m = self.make(promote_min_s=0)
        a, b, c = self.servers
        for i in range(14):                                       # b alternates ready/not ready
            b.ready_status = 200 if i % 2 else 503
            self.round()
        self.assertEqual(m.leader("G"), a.addr)
        a.stop()
        self.round(2)
        self.assertEqual(m.leader("G"), c.addr)                   # stable c beats flapping b

    def test_maintenance(self):
        m = self.make()
        a, b, c = self.servers
        self.round(4)
        until = self.clock.now() + 3600
        m.set_maintenance("G", a.addr, until)
        self.round()
        self.assertEqual(m.leader("G"), b.addr)
        ev = m.drain_events()
        self.assertEqual(ev[0].reason, "maintenance")
        self.assertEqual(self.store.states[("G", a.addr)]["disabled_until"], until)
        m.set_maintenance("G", a.addr, None)
        self.round(10)
        self.assertEqual(m.leader("G"), b.addr)                   # no fail-back without priority
        with self.assertRaises(KeyError):
            m.set_maintenance("G", "nope:1", None)

    def test_maintenance_expires(self):
        m = self.make()
        self.round(4)
        a = self.servers[0]
        m.set_maintenance("G", a.addr, self.clock.now() + 20)
        self.round()
        self.assertNotEqual(m.leader("G"), a.addr)
        self.round(2)
        self.assertFalse(m._gs["G"].eps[a.addr].maintenance)

    def test_group_down_and_up(self):
        m = self.make()
        self.round(4)
        for s in self.servers:
            s.stop()
        self.round(2)
        self.assertIsNone(m.leader("G"))
        ev = m.drain_events()
        self.assertEqual(self.kinds(ev).count("group_down"), 1)
        self.round(3)
        self.assertEqual(self.kinds(m.drain_events()).count("group_down"), 0)
        res = m.fetch_all([("G", "cq")])
        self.assertIs(res[("G", "cq")].ok, False)
        self.assertIsNone(res[("G", "cq")].endpoint)
        b = self.servers[1]
        b.start()
        b.set_result("cq", vec(({}, 1)))
        self.round()
        self.assertEqual(m.leader("G"), b.addr)
        ev = m.drain_events()
        self.assertEqual(self.kinds(ev), ["group_up"])
        self.assertTrue(m.in_grace("G"))

    def test_priority_failback_after_promote_rules(self):
        m = self.make(promote_min_s=30, min_active_s=60)
        srv = self.servers
        m.update_groups({"G": [srv[0].addr, {"endpoint": srv[1].addr, "priority": 10}]}, {"G": ["cq"]})
        srv[1].stop()
        self.round(2)
        self.assertEqual(m.leader("G"), srv[0].addr)
        srv[1].start()
        srv[1].set_result("cq", vec(({}, 1)))
        self.round(2)
        self.assertEqual(m.leader("G"), srv[0].addr)              # not promoted yet / min_active
        self.round(8)
        self.assertEqual(m.leader("G"), srv[1].addr)
        self.assertEqual(self.kinds(m.drain_events()), ["down", "switch"])   # standby down, then fail-back

    def test_standby_down_event(self):
        m = self.make()
        self.round(2)
        self.servers[2].stop()
        self.round(2)
        ev = m.drain_events()
        self.assertEqual(self.kinds(ev), ["down"])
        self.assertEqual(m.leader("G"), self.servers[0].addr)


class ManagerSynthetic(Base):
    """Drive observations directly (no network) for time-based rules."""

    def setUp(self):
        Base.setUp(self)
        self.policy = Policy(promote_after=2, promote_min_s=30, min_active_s=120, latency_for_s=60,
                             ewma_alpha=1.0, probe_interval_s=15)
        self.addrs = ["a:1", "b:1", "c:1"]
        self.mgr = DatasourceManager({"G": self.addrs}, {}, self.policy, self.store, self.clock)

    def step(self, lat):
        self.clock.advance(15)
        now = self.clock.now()
        for ad, l in zip(self.addrs, lat):
            self.mgr._apply_probe("G", ad, ProbeResult(True, "", l, 0, 0), now)
        with self.mgr._lock:
            self.mgr._elect("G", now)
        return self.mgr.leader("G")

    def test_latency_rule_with_time_hysteresis_and_min_active(self):
        self.assertEqual(self.step([50, 50, 50]), "a:1")
        for _ in range(3):
            self.step([1000, 100, 100])
        self.assertEqual(self.mgr.leader("G"), "a:1")             # slow < latency_for (60s) so far
        self.step([100, 100, 100])                                # blip: condition lost, timer resets
        for _ in range(3):
            self.step([1000, 100, 100])
        self.assertEqual(self.mgr.leader("G"), "a:1")             # 45s since reset
        self.step([1000, 100, 100])
        self.step([1000, 100, 100])                               # >= 60s slow, but min_active (120s) may hold
        # leader_since was ~ 165s ago -> min_active elapsed
        self.assertEqual(self.mgr.leader("G"), "b:1")
        ev = self.mgr.drain_events()
        self.assertEqual((ev[0].kind, ev[0].reason), ("switch", "latency"))

    def test_min_active_hold(self):
        mgr = DatasourceManager({"G": self.addrs}, {}, Policy(promote_after=2, promote_min_s=30, min_active_s=1000,
                                                               latency_for_s=30, ewma_alpha=1.0), MemoryStore(), self.clock)
        self.mgr = mgr
        self.step([50, 50, 50])
        for _ in range(10):
            self.step([1000, 100, 100])
        self.assertEqual(mgr.leader("G"), "a:1")                  # slow for 150s but held
        for _ in range(60):
            self.step([1000, 100, 100])
        self.assertEqual(mgr.leader("G"), "b:1")

    def test_persistence_round_trip(self):
        for _ in range(4):
            self.step([50, 60, 70])
        lead = self.mgr.leader("G")
        m2 = DatasourceManager({"G": self.addrs}, {}, self.policy, self.store, self.clock)
        self.assertEqual(m2.leader("G"), lead)                    # known before any probe
        o = m2._gs["G"].eps["b:1"]
        self.assertEqual((o.state, o.ok_streak), ("up", 4))
        self.assertAlmostEqual(o.ewma_ms, 60.0)
        self.assertEqual(m2._gs["G"].leader_since, self.mgr._gs["G"].leader_since)
        m2.close()

    def test_hot_reload_keeps_unchanged_forgets_removed(self):
        for _ in range(3):
            self.step([50, 60, 70])
        self.mgr.update_groups({"G": ["a:1", "b:1", "d:1"], "H": ["h:1"]}, {})
        gs = self.mgr._gs["G"]
        self.assertEqual(list(gs.eps), ["a:1", "b:1", "d:1"])
        self.assertEqual(gs.eps["b:1"].ok_streak, 3)
        self.assertEqual(gs.eps["d:1"].state, "unknown")
        self.assertEqual(self.mgr.leader("G"), "a:1")
        self.assertIsNone(self.mgr.leader("H"))
        self.mgr.update_groups({"G": ["b:1", "d:1"]}, {})         # leader removed, group H gone
        self.assertIsNone(self.mgr.leader("G"))
        self.assertNotIn("H", self.mgr.leaders())
        self.assertEqual(self.mgr._gs["G"].eps["b:1"].ok_streak, 3)

    def test_note_failure_counts_and_reelects(self):
        for _ in range(4):
            self.step([50, 60, 70])
        self.mgr.note_failure("G", "a:1", "boom")
        self.assertEqual(self.mgr.leader("G"), "a:1")
        self.mgr.note_failure("G", "a:1", "boom")
        self.assertEqual(self.mgr.leader("G"), "b:1")
        self.assertEqual(self.kinds(self.mgr.drain_events()), ["switch"])
        self.assertEqual(self.mgr.snapshot()["G"]["endpoints"][0]["last_err"], "boom")


class ManagerFetch(Base):
    def test_fetch_dedupe_only_leader(self):
        m = self.make()
        self.round()
        for s in self.servers:
            s.log.clear()
            s.set_result("q", vec(({"__name__": "m", "i": "1"}, 3.5)))
        res = m.fetch_all([("G", "q"), ("G", "q"), ("G", "r")])
        self.assertEqual(set(res), {("G", "q"), ("G", "r")})
        self.assertEqual(self.servers[0].queries().count("q"), 1)
        self.assertEqual(sum(len(s.queries()) for s in self.servers[1:]), 0)
        r = res[("G", "q")]
        self.assertIs(r.ok, True)
        self.assertEqual(r.series, [({"i": "1"}, 3.5)])           # __name__ dropped
        self.assertEqual(r.endpoint, self.servers[0].addr)
        self.assertEqual(res[("G", "r")].series, [])
        self.assertIs(res[("G", "r")].ok, True)

    def test_nan_inf_kept_and_scalar(self):
        m = self.make()
        self.round()
        s = self.servers[0]
        s.set_result("q", [{"metric": {"a": "1"}, "value": [1, "NaN"]}, {"metric": {"a": "2"}, "value": [1, "+Inf"]},
                           {"metric": {"a": "3"}, "value": [1, "2"]}])
        s.raw["sc"] = b'{"status":"success","data":{"resultType":"scalar","result":[1,"5"]}}'
        res = m.fetch_all([("G", "q"), ("G", "sc")])
        got = res[("G", "q")].series
        self.assertEqual([l for l, _ in got], [{"a": "1"}, {"a": "2"}, {"a": "3"}])
        self.assertTrue(got[0][1] != got[0][1] and got[1][1] == float("inf") and got[2][1] == 2.0)
        self.assertEqual(res[("G", "sc")].series, [({}, 5.0)])

    def test_max_series_truncation(self):
        m = self.make()
        self.round()
        self.servers[0].set_result("q", vec(*[({"i": str(i)}, i) for i in range(10)]))
        r = m.fetch_all([("G", "q")], max_series=3)[("G", "q")]
        self.assertEqual(len(r.series), 3)
        self.assertTrue(r.truncated)
        r = m.fetch_all([("G", "q")], max_series=10)[("G", "q")]
        self.assertFalse(r.truncated)
        self.assertEqual(len(r.series), 10)

    def test_4xx_is_rejected_not_failure(self):
        m = self.make()
        self.round()
        self.servers[0].errors["bad("] = (400, {"status": "error", "errorType": "bad_data", "error": "parse error"})
        r = m.fetch_all([("G", "bad(")])[("G", "bad(")]
        self.assertIsNone(r.ok)
        self.assertIn("HTTP 400", r.err)
        self.assertEqual(m._gs["G"].eps[self.servers[0].addr].fails, 0)
        self.assertEqual(m.leader("G"), self.servers[0].addr)

    def test_5xx_is_failure(self):
        m = self.make()
        self.round(4)
        self.servers[0].fail_status = 500
        self.servers[1].results["q"] = vec(({}, 1))
        r = m.fetch_all([("G", "q")])[("G", "q")]
        # leader a answers 500 for query AND the confirming probe -> down -> retried on b in the same call
        self.assertIs(r.ok, True)
        self.assertEqual(r.endpoint, self.servers[1].addr)

    def test_same_call_retry_on_new_leader(self):
        m = self.make()
        self.round(4)
        a, b = self.servers[0], self.servers[1]
        b.set_result("q1", vec(({"n": "1"}, 1)))
        b.set_result("q2", vec(({"n": "2"}, 2)))
        a.stop()
        res = m.fetch_all([("G", "q1"), ("G", "q2")])
        self.assertEqual(m.leader("G"), b.addr)
        for q in ("q1", "q2"):
            self.assertIs(res[(("G", q))].ok, True)
            self.assertEqual(res[("G", q)].endpoint, b.addr)
        self.assertEqual(self.kinds(m.drain_events()), ["switch"])
        self.assertTrue(m.in_grace("G"))

    def test_single_failure_without_replacement(self):
        m = self.make(n=1)
        self.round()
        s = self.servers[0]
        s.stop()
        r = m.fetch_all([("G", "q")])[("G", "q")]
        self.assertIs(r.ok, False)
        self.assertTrue(r.err)
        self.assertIsNone(m.leader("G"))
        self.assertEqual(self.kinds(m.drain_events()), ["group_down"])

    def test_no_leader_result(self):
        m = self.make()
        r = m.fetch_all([("G", "q"), ("NOPE", "q")])
        self.assertIs(r[("G", "q")].ok, False)                    # not probed yet -> no leader
        self.assertIs(r[("NOPE", "q")].ok, False)

    def test_targets_cached(self):
        m = self.make()
        self.round()
        s = self.servers[0]
        s.log.clear()
        t1 = m.targets("G")
        t2 = m.targets("G")
        self.assertEqual(t1, s.targets)
        self.assertEqual(t2, t1)
        self.assertEqual([p for p, _ in s.log].count("/api/v1/targets"), 1)
        self.clock.advance(120)
        m.targets("G")
        self.assertEqual([p for p, _ in s.log].count("/api/v1/targets"), 2)

    def test_group_policy_override(self):
        srv = self.servers_n(2)
        m = DatasourceManager({"G": [s.addr for s in srv], "H": []}, {}, Policy(unhealthy_after=2), self.store, self.clock,
                              group_policy={"G": {"unhealthy_after": 1}})
        self.mgr = m
        self.assertEqual(m._pol["G"].unhealthy_after, 1)
        self.assertEqual(m._pol["H"].unhealthy_after, 2)


class SlowBody(unittest.TestCase):
    def test_a_dripping_peer_is_cut_off_by_a_total_deadline(self):
        import http.server
        import threading
        import time as _t
        import requests
        from alm import datasource as ds

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "400")
                self.end_headers()
                for _ in range(400):
                    try:
                        self.wfile.write(b"x")
                        self.wfile.flush()
                    except OSError:
                        return
                    _t.sleep(0.05)

            def log_message(self, *a):
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        old = ds.BODY_MIN_S
        ds.BODY_MIN_S = 0.5
        try:
            t0 = _t.time()
            st, obj, err = ds._http_json(requests.Session(), "http://127.0.0.1:%d/x" % srv.server_address[1], {}, (1, 0.4))
            self.assertLess(_t.time() - t0, 5)                 # the body alone would take 20 s
            self.assertIsNone(st)
            self.assertIn("too slow", err)
        finally:
            ds.BODY_MIN_S = old
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
