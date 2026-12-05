#!/usr/bin/env python3
"""
End-to-end test of run.py rules against demo/mock_prometheus.py.

- Imports run.py as-is (no code change), uses project config/demo (file DB, no Mongo).
- Starts the mock Prometheus on 127.0.0.1:<port> and drives metric values tick by tick.
- One tick == one loop of run.py (run_alertmanager), without the sleep.
- Telegram is intercepted: every message run.py would send is captured and checked.

Usage:
  python3 demo/test_rules.py                 # run all cases
  python3 demo/test_rules.py -k pool -v      # only cases whose name contains "pool", print messages
"""
import os
import sys
import copy
import json
import shutil
import argparse
import tempfile
import time as _time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import run                      # noqa: E402  (the real engine)
import rulefmt                  # noqa: E402
import mock_prometheus          # noqa: E402

PROJECT = "test"   # fixed config/test (config/demo is the playground)
GREEN, RED, YEL, DIM, RST = "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[0m"


# ---------------------------------------------------------------- setup run.py
def setup_engine(port):
    cfg_dir = os.path.join(ROOT, "config", PROJECT)
    config = run.load_config(os.path.join(cfg_dir, "main.yml"))
    rules = list(config.get("rules") or [])
    for f in config["default"]["config_files"]:
        rules += (run.load_config(os.path.join(cfg_dir, f)) or {}).get("rules", [])
    rules = rulefmt.normalize_rules(rules, config["default"].get("rule_defaults"))

    datasources = {"prometheus": {"DEMO": [f"127.0.0.1:{port}"]}}

    # Globals that run.py normally sets in its __main__ block
    run.config = config
    run.debug = False
    run.database_type = "file"
    tmp = tempfile.mkdtemp(prefix="alertmanager-demo-")
    run.DB_FILE_PATH = os.path.join(tmp, f"db.{PROJECT}.json")
    run.default_send_msg = True          # sending is intercepted below, nothing leaves the Mac
    run.form_send_msg = "text"
    run.count = 0
    run.CONFIG_FILENAME = os.path.join(cfg_dir, "main.yml")
    run.LOG_CFG = {"dir": tmp, "console": False}
    run.logger = run.Logger()
    run.apply_antispam_config(config["default"])
    return rules, datasources


SENT = []   # messages captured in the current tick


def fake_send(url, proxies=None, **kw):
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
    SENT.append({"chat_id": q.get("chat_id"), "topic": q.get("message_thread_id"), "text": q.get("text", "")})


run.send_request_with_retry = fake_send


class FakeClock:
    """Stands in for the `time` module inside run.py: each tick advances `step` seconds."""
    def __init__(self, step):
        self.now, self.step = _time.time(), step

    def time(self):
        return self.now

    def __getattr__(self, name):
        return getattr(_time, name)


# Pairing rule check: every message run.py sends is recorded with its alert id.
EVENTS = []
_orig_record = run.record_event


def _spy_record(kind, entry, text):
    EVENTS.append((kind, (entry or {}).get("id")))
    return _orig_record(kind, entry, text)


run.record_event = _spy_record
OPENERS = ("alert", "flapping", "flap-muted")
FOLLOWERS = ("band-change", "improving", "resend", "reminder")


def pairing_violations(events):
    """Warning/Resolved must alternate per alert: no 2nd opening message while open, no RESOLVED
    (or band change / reminder) for something not open."""
    state, bad = {}, []
    for kind, eid in events:
        if kind in OPENERS:
            if state.get(eid) == "open":
                bad.append(f"second '{kind}' while already open")
            state[eid] = "open"
        elif kind in FOLLOWERS:
            if state.get(eid) != "open":
                bad.append(f"'{kind}' for an alert that is not open")
        elif kind == "RESOLVED":
            if state.get(eid) != "open":
                bad.append("RESOLVED without an open alert")
            state[eid] = "closed"
    return bad


def admin(port, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else b""
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=2).read()


# ---------------------------------------------------------------- case model
class Case:
    """
    series     : list of {"labels": {...}, "values": [v_tick1, v_tick2, ...]}  (None = series absent)
    expect     : exact list of messages, in order: (tick, severity_prefix, text_that_must_appear)
    match      : picks between internal rules sharing a title: substring of "<title>#<n>" or query
    down       : ticks (1-based) where the datasource answers HTTP 503
    restart_at : tick before which run.py is "restarted" (state kept on disk, like prod)
    override   : rule.msg keys to override for this case (e.g. {"silence_existing": False})
    topic      : every message must carry this Telegram message_thread_id
    known      : reason why run.py currently does NOT match `expect` (xfail); FIXED once it matches
    """
    def __init__(self, name, title, series, expect, match=None, down=(), restart_at=None, known=None,
                 override=None, topic=None, config=None, endpoints=None, tick_seconds=None, config_at=None):
        self.name, self.title, self.match = name, title, match
        self.series, self.expect, self.down = series, expect, set(down)
        self.restart_at, self.known, self.override, self.topic = restart_at, known, override or {}, topic
        self.config = config or {}     # keys merged into config['default'] for this case (digest, flapping, silences)
        self.endpoints = endpoints     # datasource group DEMO for this case; "MOCK" = the mock Prometheus
        self.tick_seconds = tick_seconds   # simulated seconds per tick (time-based features)
        self.config_at = config_at or {}   # {tick: {default keys}} applied from that tick on

    @property
    def ticks(self):
        return max([len(s["values"]) for s in self.series] + [max(self.down or {0})])

    def value_at(self, s, tick):
        return s["values"][tick - 1] if tick - 1 < len(s["values"]) else None


def find_rule(rules, title, match=None):
    hits = [r for r in rules if r["title"] == title
            and (match is None or match in (r.get("_key") or "") or match in r["query"])]
    if len(hits) != 1:
        raise SystemExit(f"rule not found / ambiguous: {title!r} match={match!r} -> {len(hits)}")
    return hits[0]


def severity_of(text):
    for line in text.splitlines():
        if line.startswith("Severity: "):
            return line[len("Severity: "):].strip()
    return "?"


def message_of(text):
    for line in text.splitlines():
        if line.startswith("Message: "):
            return line[len("Message: "):]
    return text.splitlines()[-1]


def run_case(case, rules, datasources, port, verbose=False):
    rule = copy.deepcopy(find_rule(rules, case.title, case.match))
    rule["msg"].update(case.override)
    d = copy.deepcopy(run.config["default"]); d.update(case.config)
    run.apply_antispam_config(d)
    EVENTS.clear()
    real_time = run.time
    if case.tick_seconds:
        run.time = FakeClock(case.tick_seconds)
    with open(run.DB_FILE_PATH, "w") as f:
        json.dump([], f)
    try:
        os.remove(run._health_file(run.DB_FILE_PATH))     # endpoint cooldowns start clean
    except OSError:
        pass
    if case.endpoints is not None:
        mock = datasources["prometheus"]["DEMO"][0]
        def sub(ep):
            if isinstance(ep, dict):
                return {**ep, "endpoint": mock if ep.get("endpoint") == "MOCK" else ep.get("endpoint")}
            return mock if ep == "MOCK" else ep
        datasources = {"prometheus": {"DEMO": [sub(e) for e in case.endpoints]}}
    admin(port, "/admin/clear")
    run.BASELINE_DONE.clear()          # every case starts like a fresh process

    got, timeline, bad_topic = [], [], []
    try:
        _run_ticks(case, rule, datasources, port, d, got, timeline, bad_topic)
    finally:
        run.time = real_time
    violations = pairing_violations(EVENTS)
    return _report(case, rule, got, timeline, bad_topic, violations, verbose)


def _run_ticks(case, rule, datasources, port, d, got, timeline, bad_topic):
    for tick in range(1, case.ticks + 1):
        if case.tick_seconds and tick > 1:
            run.time.now += case.tick_seconds
        if tick in case.config_at:
            d2 = copy.deepcopy(d)
            d2.update(case.config_at[tick])
            run.apply_antispam_config(d2)
        if case.restart_at == tick:
            # What run.py does at startup with reset_on_start=false: keep the DB, prune stale
            run.prune_stale_entries([rule], datasources)
            run.BASELINE_DONE.clear()
            run.count = 0
        admin(port, "/admin/down" if tick in case.down else "/admin/up")
        series = [{"labels": s["labels"], "value": case.value_at(s, tick)}
                  for s in case.series if case.value_at(s, tick) is not None]
        admin(port, "/admin/set", {"query": rule["query"], "series": series})

        SENT.clear()
        run.run_alertmanager(datasources, [rule], True)
        run.count += 1

        vals = "DOWN" if tick in case.down else ",".join(
            "-" if case.value_at(s, tick) is None else str(case.value_at(s, tick)) for s in case.series)
        if case.restart_at == tick:
            vals = "RESTART " + vals
        msgs = [(tick, severity_of(m["text"]), m["text"]) for m in SENT]
        if case.topic is not None:
            bad_topic += [m["topic"] for m in SENT if m["topic"] != str(case.topic)]
        got += msgs
        timeline.append((tick, vals, msgs))


def _report(case, rule, got, timeline, bad_topic, violations, verbose):
    ok = len(got) == len(case.expect) and not bad_topic and not violations and all(
        g[0] == e[0] and g[1].startswith(e[1]) and e[2] in g[2] for g, e in zip(got, case.expect))

    if ok and not case.known:
        status, color = "PASS", GREEN
    elif ok and case.known:
        status, color = "FIXED", GREEN
    elif case.known:
        status, color = "KNOWN", YEL
    else:
        status, color = "FAIL", RED

    print(f"[{color}{status:<5}{RST}] {case.name}  {DIM}({rule['compare']} verify={rule['msg']['verify']}){RST}")
    if status == "KNOWN":
        print(f"        {YEL}why:{RST} {case.known}")
    if verbose or status in ("FAIL", "KNOWN"):
        for tick, vals, msgs in timeline:
            line = f"        t{tick:<3} value={vals:<14}"
            if msgs:
                line += "  -> " + " | ".join(f"{m[1]}: {message_of(m[2])}" for m in msgs)
            print(line)
        if status != "PASS":
            print(f"        expected: {[(e[0], e[1], e[2]) for e in case.expect]}")
            print(f"        got     : {[(g[0], g[1], message_of(g[2])) for g in got]}")
            if bad_topic:
                print(f"        wrong message_thread_id: {bad_topic} (want {case.topic})")
            if violations:
                print(f"        PAIRING RULE BROKEN: {violations}")
    if verbose:
        for _, _, text in got:
            print("        " + DIM + text.replace("\n", "\n        ") + RST)
    return status


# ---------------------------------------------------------------- cases
def S(labels, values):
    return {"labels": labels, "values": values}


NODE = {"instance": "node1:9100", "job": "node"}
LAT = "Ceph OSD write latency high"

CASES = [
    # ---------------- common.yml
    Case("common/service_status: inactive -> active (verify=1)", "Service Status",
         [S({**NODE, "service": "nginx"}, [1, 0, 0, 0, 1, 1, 1])],
         [(2, "Warning", "Service is inactive"), (5, "Resolved", "Service is active")]),

    Case("common/nf_conntrack: >=90, verify=2", "NF Conntrack",
         [S(NODE, [50, 91, 95, 95, 60, 60, 60])],
         [(3, "Warning", "NF Conntrack is 95%"), (6, "Resolved", "NF Conntrack is 60%")]),

    Case("common/nf_conntrack: spike shorter than verify -> no alert", "NF Conntrack",
         [S(NODE, [50, 95, 50, 95, 50])],
         []),

    Case("common/root usage: > 80/85/90 bands, verify=15", "Root Usage High",
         [S({**NODE, "mountpoint": "/"}, [70] + [82] * 15 + [87] * 15 + [70] * 15)],
         [(16, "Warning", "usage is 82%"), (31, "Warning", "usage is 87%"),
          (46, "Resolved", "usage is 70%")]),

    Case("common/up: 1 of 2 targets down, verify=5", "Monitoring Endpoint",
         [S({"instance": "a:9100", "job": "node"}, [1] * 12),
          S({"instance": "b:9100", "job": "node"}, [1, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1])],
         [(6, "Warning", "Endpoint is down"), (11, "Resolved", "Endpoint is up")]),

    # ---------------- ceph.yml
    Case("ceph/podman_container_status", "Podman CT Status",
         [S({"instance": "ceph1", "name": "ceph-mon"}, [1, 0, 0, 1, 1])],
         [(2, "Warning", "CT status is not running"), (4, "Resolved", "CT status is running")]),

    Case("ceph/health_detail: warning -> error, verify=3, has `severity` label", "Ceph Health Detail",
         [S({"name": "OSD_DOWN", "severity": "HEALTH_WARN"}, [0, 1, 1, 1, 2, 2, 2, 0, 0, 0])],
         [(4, "Warning", "Status is warning"), (7, "Error", "Status is error"),
          (10, "Resolved", "Status is ok")]),

    Case("ceph/osd_up: osd.3 down then up", "Ceph OSD",
         [S({"ceph_daemon": "osd.3", "hostname": "ceph2", "device_class": "ssd"}, [1, 0, 0, 1, 1])],
         [(2, "Warning", "Status is down"), (4, "Resolved", "Status is up")]),

    Case("ceph/mon_quorum", "Ceph Monitor Quorum",
         [S({"ceph_daemon": "mon.ceph1"}, [1, 0, 1, 1])],
         [(2, "Warning", "Status is down"), (3, "Resolved", "Status is up")]),

    Case("ceph/mgr_metadata", "Ceph MGR Status",
         [S({"ceph_daemon": "mgr.ceph1"}, [1, 0, 1, 1])],
         [(2, "Warning", "Status is down"), (3, "Resolved", "Status is up")]),

    Case("ceph/pool used: >= 75/80/85/90, up_only: 77 -> 91 -> 81 -> 40", "Ceph Pool Percent Used",
         [S({"name": "rbd", "pool_id": "2"}, [50] + [77] * 5 + [91] * 5 + [81] * 5 + [40] * 5)],
         [(6, "Warning", "Pool used is 77%"), (11, "Critical", "Pool used is 91%"),
          (21, "Resolved", "Pool used is 40%")]),

    Case("ceph/pool used: same with notify_band_change=both -> 81% also messaged", "Ceph Pool Percent Used",
         [S({"name": "rbd", "pool_id": "2"}, [50] + [77] * 5 + [91] * 5 + [81] * 5 + [40] * 5)],
         [(6, "Warning", "Pool used is 77%"), (11, "Critical", "Pool used is 91%"),
          (16, "Warning", "Pool used is 81%"), (21, "Resolved", "Pool used is 40%")],
         override={"notify_band_change": "both"}),

    Case("bands/76 -> 77 -> 81 -> 86 -> 76 -> 60 on 75/80/85/90 (verify=5)", "Ceph Pool Percent Used",
         [S({"name": "rbd", "pool_id": "2"},
            [50] + [76] * 5 + [77] * 5 + [81] * 5 + [86] * 5 + [76] * 5 + [60] * 5)],
         [(6, "Warning", "Pool used is 76%"), (16, "Warning", "Pool used is 81%"),
          (21, "Warning", "Pool used is 86%"), (31, "Resolved", "Pool used is 60%")]),

    Case("bands/improving mode: de-escalation is sent as 'Improving', not Warning", "Ceph Pool Percent Used",
         [S({"name": "rbd", "pool_id": "2"}, [50] + [86] * 5 + [76] * 5 + [50] * 5)],
         [(6, "Warning", "Pool used is 86%"), (11, "Improving", "Pool used is 76%"),
          (16, "Resolved", "Pool used is 50%")],
         override={"notify_band_change": "improving"}),

    Case("bands/silent de-escalation then re-escalation -> Warning again", "Ceph Pool Percent Used",
         [S({"name": "rbd", "pool_id": "2"}, [50] + [86] * 5 + [76] * 5 + [86] * 5 + [50] * 5)],
         [(6, "Warning", "Pool used is 86%"), (16, "Warning", "Pool used is 86%"),
          (21, "Resolved", "Pool used is 50%")]),

    # one v2 rule + overrides => 3 internal rules "<title>#0/#1/#2", one shared query
    Case("ceph/write latency, override MBF9 (>4000ms)", LAT,
         [S({"cluster": "MBF9-HCM04", "ceph_daemon": "osd.1"}, [100] + [4500] * 5 + [100] * 5)],
         [(6, "Warning", "Write latency: 4500 ms"), (11, "Resolved", "Write latency: 100 ms")],
         match="#1"),

    Case("ceph/write latency, base rule 150/200 (PUBC07)", LAT,
         [S({"cluster": "PUBC07", "ceph_daemon": "osd.7"}, [100] + [160] * 5 + [250] * 5 + [100] * 5)],
         [(6, "Warning", "Write latency: 160 ms"), (11, "Critical", "Write latency: 250 ms"),
          (16, "Resolved", "Write latency: 100 ms")],
         match="#0"),

    Case("ceph/write latency, override PUBC06 (>100ms)", LAT,
         [S({"cluster": "PUBC06", "ceph_daemon": "osd.9"}, [50] + [120] * 5 + [50] * 5)],
         [(6, "Warning", "Write latency: 120 ms"), (11, "Resolved", "Write latency: 50 ms")],
         match="#2"),

    Case("ceph/write latency, base rule ignores series owned by an override", LAT,
         [S({"cluster": "PUBC06", "ceph_daemon": "osd.9"}, [50] + [120] * 5 + [50] * 5)],
         [],
         match="#0"),

    Case("ceph/write latency, override ignores other clusters", LAT,
         [S({"cluster": "PUBC07", "ceph_daemon": "osd.7"}, [100] + [9000] * 5 + [100] * 5)],
         [],
         match="#1"),

    Case("ceph/osd usage: >= 75/85/90/95", "Ceph OSD usage high",
         [S({"ceph_daemon": "osd.2", "hostname": "ceph3"}, [50] + [86] * 5 + [50] * 5)],
         [(6, "Warning", "OSD usage: 86%"), (11, "Resolved", "OSD usage: 50%")]),

    # ---------------- main.yml
    Case("main/datasource_status: Prometheus unreachable", "Check Datasource Status",
         [S({}, [None] * 5)],
         [(2, "Error", "Datasource is unreachable"), (4, "Resolved", "Datasource is reachable")],
         down={2, 3}),

    # ---------------- compare.yml
    Case("compare/old format '!=': HEALTH_WARN -> HEALTH_ERR -> OK, verify=2", "Ceph Health Status",
         [S({"cluster": "PUBC07"}, [0, 1, 1, 2, 2, 0, 0])],
         [(3, "Warning", "Cluster is HEALTH_WARN ⚠️"), (5, "Warning", "Cluster is HEALTH_ERR ❌"),
          (7, "Resolved", "Cluster is HEALTH_OK ✅")]),

    Case("compare/<: memory 20/10/5 bands, verify=2", "Memory Available Low",
         [S(NODE, [50, 15, 15, 8, 8, 3, 3, 60, 60])],
         [(3, "Warning", "Memory available is 15%"), (5, "Error", "Memory available is 8%"),
          (7, "Critical", "Memory available is 3%"), (9, "Resolved", "Memory available is 60%")]),

    Case("compare/<=: cert expiry 30/7 days, verify=1, Telegram topic 42, resolved_message", "SSL Cert Expiry",
         [S({"instance": "https://portal.example"}, [90, 30, 7, 365])],
         [(2, "Warning", "Cert expires in 30 days"), (3, "Critical", "Cert expires in 7 days"),
          (4, "Resolved", "Cert renewed, expires in 365 days")],
         topic=42),

    # ---------------- anti-spam: digest / flapping / silences
    Case("digest/8 ports down at once -> ONE message (threshold 5), one RESOLVED digest", "Monitoring Endpoint",
         [S({"instance": f"sw1:Gi1/0/{i}", "job": "snmp"}, [1] + [0] * 6 + [1] * 5) for i in range(1, 9)],
         [(6, "Warning", "8 series alerting"), (12, "Resolved", "8 series resolved")]),

    Case("digest/4 ports down (below threshold 5) -> 4 separate messages", "Monitoring Endpoint",
         [S({"instance": f"sw1:Gi1/0/{i}", "job": "snmp"}, [1] + [0] * 6) for i in range(1, 5)],
         [(6, "Warning", f"Instance: sw1:Gi1/0/{i}") for i in range(1, 5)]),

    Case("digest/threshold 0 (off) -> 8 separate messages", "Monitoring Endpoint",
         [S({"instance": f"sw1:Gi1/0/{i}", "job": "snmp"}, [1] + [0] * 6) for i in range(1, 9)],
         [(6, "Warning", "Endpoint is down")] * 8,
         config={"digest": {"threshold": 0}}),

    Case("flapping/down-up-down-up...: Warning, Resolved, Flapping x2, then muted (max_reopens 3)", "Service Status",
         [S({**NODE, "service": "nginx"}, [1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1])],
         [(2, "Warning", "Service is inactive"), (3, "Resolved", "Service is active"),
          (4, "Flapping 🔁 (1 reopens", "Service is inactive"), (5, "Resolved", "Service is active"),
          (6, "Flapping 🔁 (2 reopens", "Service is inactive"), (7, "Resolved", "Service is active"),
          (8, "Flapping ⏸ muted", "Service is inactive")],
         config={"flapping": {"window_seconds": 600, "max_reopens": 3, "mute_seconds": 1800}}),

    Case("flapping/window 0 (off) -> every episode is a plain Warning/Resolved", "Service Status",
         [S({**NODE, "service": "nginx"}, [1, 0, 1, 0, 1])],
         [(2, "Warning", "Service is inactive"), (3, "Resolved", "Service is active"),
          (4, "Warning", "Service is inactive"), (5, "Resolved", "Service is active")],
         config={"flapping": {"window_seconds": 0}}),

    Case("silence/label match -> alert tracked, nothing sent (not even RESOLVED)", "Service Status",
         [S({**NODE, "service": "nginx"}, [1, 0, 0, 1, 1])],
         [],
         config={"silences": [{"id": "maint-node1", "match": {"instance": "node1:9100"}, "until": 4102444800, "reason": "maintenance"}]}),

    Case("silence/other label -> not affected", "Service Status",
         [S({**NODE, "service": "nginx"}, [1, 0, 0, 1, 1])],
         [(2, "Warning", "Service is inactive"), (4, "Resolved", "Service is active")],
         config={"silences": [{"id": "x", "match": {"instance": "node9:9100"}, "until": 4102444800}]}),

    Case("silence/expired -> not affected", "Service Status",
         [S({**NODE, "service": "nginx"}, [1, 0, 0, 1, 1])],
         [(2, "Warning", "Service is inactive"), (4, "Resolved", "Service is active")],
         config={"silences": [{"id": "old", "match": {"instance": "node1:9100"}, "until": 1000}]}),

    Case("silence/by rule title regex, no label match -> muted", "Service Status",
         [S({**NODE, "service": "nginx"}, [1, 0, 0, 1, 1])],
         [],
         config={"silences": [{"id": "svc", "rule": "^Service", "until": "2099-01-01T00:00:00"}]}),

    # ---------------- datasource endpoints: priority / failover / maintenance  (127.0.0.1:9 = dead)
    Case("endpoints/priority: preferred endpoint is used, the dead one is never queried", "Check Datasource Status",
         [S({}, [None] * 4)],
         [],
         endpoints=["127.0.0.1:9", {"endpoint": "MOCK", "priority": 10}]),

    Case("endpoints/no priority: config order, the dead first endpoint raises its alert", "Check Datasource Status",
         [S({}, [None] * 3)],
         [(1, "Error", "Datasource is unreachable")],
         endpoints=["127.0.0.1:9", "MOCK"]),

    Case("endpoints/failover in the same loop: preferred is dead, data still evaluated", "Service Status",
         [S({**NODE, "service": "nginx"}, [1, 0, 0, 1, 1])],
         [(2, "Warning", "Service is inactive"), (4, "Resolved", "Service is active")],
         endpoints=[{"endpoint": "127.0.0.1:9", "priority": 10}, "MOCK"]),

    Case("endpoints/maintenance: endpoint skipped, no availability alert", "Check Datasource Status",
         [S({}, [None] * 3)],
         [],
         endpoints=[{"endpoint": "127.0.0.1:9", "maintenance": True}, "MOCK"]),

    Case("endpoints/maintenance_until in the past = back in service", "Check Datasource Status",
         [S({}, [None] * 3)],
         [(1, "Error", "Datasource is unreachable")],
         endpoints=[{"endpoint": "127.0.0.1:9", "maintenance_until": "2020-01-01T00:00:00", "priority": 5}, "MOCK"]),

    # ---------------- pairing rule: one Warning <-> one Resolved per episode
    Case("pairing/restart while still counting verify, then recovered -> nothing sent", "Monitoring Endpoint",
         [S({"instance": "b:9100", "job": "node"}, [1, 0, 0, 1, 1, 1, 1, 1, 1])],
         [],
         restart_at=3),

    Case("pairing/restart while counting verify, still bad -> count continues, one Warning", "Monitoring Endpoint",
         [S({"instance": "b:9100", "job": "node"}, [1, 0, 0, 0, 0, 0] + [1] * 5)],
         [(6, "Warning", "Endpoint is down"), (11, "Resolved", "Endpoint is up")],
         restart_at=4),

    Case("pairing/silence set AFTER the alert: band change muted, RESOLVED still sent", "Ceph Pool Percent Used",
         [S({"name": "rbd", "pool_id": "2"}, [50] + [77] * 5 + [91] * 5 + [40] * 5)],
         [(6, "Warning", "Pool used is 77%"), (16, "Resolved", "Pool used is 40%")],
         config_at={8: {"silences": [{"id": "late", "match": {"name": "rbd"}, "until": 4102444800}]}}),

    Case("pairing/flap-muted then recovers: RESOLVED deferred to the end of the mute, next failure = normal Warning",
         "Service Status",
         [S({**NODE, "service": "nginx"}, [1, 0, 1, 0, 1, 0, 1, 0] + [1] * 31 + [0, 1])],
         [(2, "Warning", "inactive"), (3, "Resolved", "active"),
          (4, "Flapping 🔁 (1", "inactive"), (5, "Resolved", "active"),
          (6, "Flapping 🔁 (2", "inactive"), (7, "Resolved", "active"),
          (8, "Flapping ⏸ muted", "inactive"),
          (38, "Resolved", "active"),
          (40, "Warning", "inactive"), (41, "Resolved", "active")],
         tick_seconds=60,
         config={"flapping": {"window_seconds": 600, "max_reopens": 3, "mute_seconds": 1800}}),

    Case("pairing/alert muted by a silence that ends, then escalates -> escalation is the (first) alert", "Ceph Pool Percent Used",
         [S({"name": "rbd", "pool_id": "2"}, [50] + [77] * 6 + [91] * 5 + [40] * 5)],
         [(12, "Critical", "Pool used is 91%"), (17, "Resolved", "Pool used is 40%")],
         config={"silences": [{"id": "s", "match": {"name": "rbd"}, "until": 4102444800}]},
         config_at={8: {"silences": []}}),

    Case("pairing/alert muted by a silence that ends, then recovers -> no Resolved (never announced)", "Ceph Pool Percent Used",
         [S({"name": "rbd", "pool_id": "2"}, [50] + [77] * 6 + [40] * 6)],
         [],
         config={"silences": [{"id": "s", "match": {"name": "rbd"}, "until": 4102444800}]},
         config_at={8: {"silences": []}}),

    # ---------------- reminders (repeat)
    Case("repeat/2h: still alerting -> Reminder every 2 h, one Resolved", "Service Status",
         [S({**NODE, "service": "nginx"}, [1] + [0] * 6 + [1])],
         [(2, "Warning", "inactive"), (4, "Reminder 🔔", "inactive"), (6, "Reminder 🔔", "inactive"),
          (8, "Resolved", "active")],
         tick_seconds=3600, override={"repeat": "2h"}),

    Case("repeat/off (default): one Warning, no reminders, one Resolved", "Service Status",
         [S({**NODE, "service": "nginx"}, [1] + [0] * 6 + [1])],
         [(2, "Warning", "inactive"), (8, "Resolved", "active")],
         tick_seconds=3600),

    Case("repeat/no reminder while silenced", "Service Status",
         [S({**NODE, "service": "nginx"}, [1] + [0] * 6 + [1])],
         [(2, "Warning", "inactive"), (8, "Resolved", "active")],
         tick_seconds=3600, override={"repeat": "1h"},
         config_at={3: {"silences": [{"id": "s", "match": {"service": "nginx"}, "until": 4102444800}]}}),

    # ---------------- state rules with names (HTTP)
    Case("http/standard names, 4xx warning, 5xx critical, resolved with the name of the new code", "HTTP Status",
         [S({"instance": "https://portal"}, [200, 404, 502, 301])],
         [(2, "Warning", "HTTP 404 Not Found"), (3, "Critical", "HTTP 502 Bad Gateway"),
          (4, "Resolved", "HTTP 301 Moved Permanently")],
         config={"flapping": {"window_seconds": 0}}),

    Case("http/code without a standard name is shown as the number", "HTTP Status",
         [S({"instance": "https://portal"}, [200, 599, 299])],
         [(2, "Critical", "HTTP 599 599"), (3, "Resolved", "HTTP 299 299")],
         config={"flapping": {"window_seconds": 0}}),

    # ---------------- engine behaviour
    Case("engine/flapping inside verify window resets the counter", "Ceph Health Detail",
         [S({"name": "SLOW_OPS"}, [1, 1, 0, 1, 1, 0, 1, 1, 1])],
         [(9, "Warning", "Status is warning")]),

    Case("startup/already bad at start -> silenced: no Warning, no Resolved", "Service Status",
         [S({**NODE, "service": "nginx"}, [0, 0, 0, 0, 1, 1, 1])],
         []),

    Case("startup/already bad at start, silence_existing=false -> Warning on 1st loop", "Service Status",
         [S({**NODE, "service": "nginx"}, [0, 0, 0, 0, 1, 1, 1])],
         [(1, "Warning", "Service is inactive"), (5, "Resolved", "Service is active")],
         override={"silence_existing": False}),

    Case("startup/silenced then recovers then fails AGAIN -> normal Warning", "Service Status",
         [S({**NODE, "service": "nginx"}, [0, 0, 1, 1, 0, 0, 1])],
         [(5, "Warning", "Service is inactive"), (7, "Resolved", "Service is active")]),

    Case("startup/switch: 46 ports down at start stay silent, new port down alerts (verify=5)", "Monitoring Endpoint",
         [S({"instance": "sw1:Gi1/0/1", "job": "snmp"}, [1] * 7 + [0] * 17),   # goes down at t8
          S({"instance": "sw1:Gi1/0/2", "job": "snmp"}, [1] * 24),             # always up
          S({"instance": "sw1:Gi1/0/3", "job": "snmp"}, [0] * 14 + [1] * 5 + [0] * 5),  # unused, flaps
          S({"instance": "sw1:Gi1/0/4", "job": "snmp"}, [0] * 24)],            # unused, down forever
         [(12, "Warning", "Instance: sw1:Gi1/0/1"), (24, "Warning", "Instance: sw1:Gi1/0/3")]),

    Case("startup/silenced band escalates -> Critical, later Resolved", "Ceph Pool Percent Used",
         [S({"name": "rbd", "pool_id": "2"}, [77] * 5 + [91] * 5 + [40] * 5)],
         [(10, "Critical", "Pool used is 91%"), (15, "Resolved", "Pool used is 40%")]),

    Case("startup/silenced band de-escalates -> stays silent", "Ceph Pool Percent Used",
         [S({"name": "rbd", "pool_id": "2"}, [91] * 5 + [77] * 5 + [40] * 5)],
         []),

    Case("startup/restart keeps state -> alert NOT re-sent, NOT re-silenced", "Service Status",
         [S({**NODE, "service": "nginx"}, [1, 0, 0, 0, 0, 0, 1, 1])],
         [(2, "Warning", "Service is inactive"), (7, "Resolved", "Service is active")],
         restart_at=4),

    Case("verify/state changes while counting -> count restarts (< bands)", "Memory Available Low",
         [S(NODE, [50, 15, 8, 8, 60, 60])],
         [(4, "Error", "Memory available is 8%"), (6, "Resolved", "Memory available is 60%")]),

    Case("verify/state changes while counting -> count restarts (== states)", "Ceph Health Detail",
         [S({"name": "SLOW_OPS"}, [0, 1, 1, 2, 2, 2, 0, 0, 0])],
         [(6, "Error", "Status is error"), (9, "Resolved", "Status is ok")]),

    Case("engine/series disappears after alert -> Resolved after verify loops", "NF Conntrack",
         [S(NODE, [50, 95, 95, None, None, None])],
         [(3, "Warning", "NF Conntrack is 95%"), (5, "Resolved", "no longer returned by the datasource")]),

    Case("engine/series disappears before verify -> dropped silently", "NF Conntrack",
         [S(NODE, [50, 95, None, 95, None, 95, None])],
         []),

    Case("engine/datasource down while alerting -> no false Resolved", "Ceph OSD",
         [S({"ceph_daemon": "osd.3", "hostname": "ceph2"}, [1, 0, 0, None, None, None, 0, 0, 1, 1])],
         [(2, "Warning", "Status is down"), (9, "Resolved", "Status is up")],
         down={4, 5, 6}),
]


def check_query_error(port):
    """A query Prometheus rejects (HTTP 400) must not count as 'datasource down'."""
    admin(port, "/admin/clear")
    admin(port, "/admin/error", {"query": "bad{query", "code": 400})
    ok, *_rest, results = run._fetch_prometheus_once("DEMO", f"127.0.0.1:{port}", "bad{query")
    passed = ok is None and "400" in str(results)
    print(f"[{GREEN if passed else RED}{'PASS' if passed else 'FAIL':<5}{RST}] engine/query rejected (HTTP 400) "
          f"-> ok=None, not datasource down  {DIM}({results}){RST}")
    return "PASS" if passed else "FAIL"


def check_rulefmt():
    """rulefmt must reject the mistakes that bit the old format."""
    bad = [
        ("numeric without unit", {"title": "x", "query": "m", "when": ">=", "levels": {80: "warning"},
                                  "message": "m"}),
        ("bad value not in states", {"title": "x", "query": "m", "states": {0: "down", 1: "up"},
                                     "bad": [2], "message": "m"}),
        ("all states bad", {"title": "x", "query": "m", "states": {0: "down"}, "bad": [0], "message": "m"}),
        ("unknown severity", {"title": "x", "query": "m", "when": ">", "levels": {1: "fatal"}, "unit": "x",
                              "message": "m"}),
        ("missing message", {"title": "x", "query": "m", "when": ">", "levels": {1: "warning"}, "unit": "x"}),
    ]
    failed = []
    for name, rule in bad:
        try:
            rulefmt.normalize_rule(rule, {})
            failed.append(name)
        except rulefmt.RuleError:
            pass
    warn = rulefmt.lint([{"title": "x", "query": "(a / b) > 99", "when": ">", "levels": {100: "warning"},
                          "unit": "ms", "message": "m"}])[1]
    if not any("ends with a comparison" in w for w in warn):
        failed.append("trailing comparison warning")
    ok = not failed
    print(f"[{GREEN if ok else RED}{'PASS' if ok else 'FAIL':<5}{RST}] rulefmt/lint rejects broken v2 rules"
          + (f"  {RED}not rejected: {failed}{RST}" if failed else ""))
    return "PASS" if ok else "FAIL"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-k", help="only run cases whose name contains this text")
    ap.add_argument("-v", action="store_true", help="print timeline + full messages")
    ap.add_argument("--port", type=int, default=9090)
    a = ap.parse_args()

    srv = mock_prometheus.start_server(port=a.port, quiet=True)
    rules, datasources = setup_engine(a.port)
    cases = [c for c in CASES if not a.k or a.k.lower() in c.name.lower()]
    print(f"mock Prometheus on 127.0.0.1:{a.port} | {len(rules)} internal rules loaded | {len(cases)} cases\n")

    results = [run_case(c, rules, datasources, a.port, a.v) for c in cases]
    if not a.k or "query" in a.k.lower():
        results.append(check_query_error(a.port))
    if not a.k or "rulefmt" in a.k.lower():
        results.append(check_rulefmt())
    srv.shutdown()
    shutil.rmtree(os.path.dirname(run.DB_FILE_PATH), ignore_errors=True)

    n = {k: results.count(k) for k in ("PASS", "FIXED", "KNOWN", "FAIL")}
    color = RED if n["FAIL"] else (YEL if n["KNOWN"] else GREEN)
    print(f"\n{color}{n['PASS']} passed, {n['KNOWN']} known issues, {n['FIXED']} fixed, "
          f"{n['FAIL']} failed{RST}")
    sys.exit(1 if n["FAIL"] else 0)


if __name__ == "__main__":
    main()
