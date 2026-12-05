"""Generate a complete alm project directory for the benchmark.

  python bench/gen_project.py --out /tmp/p --groups 10 --replicas 3 --rules 60 --total-series 50000 --base-port 19100 --tg-port 19990

Writes <out>/main.yml, notify.yml, rules/*.yml and <out>/queries.json (the farm's query table).
Rule mix: 2 parent rules (node/daemon down), ~25% levels with 4 thresholds + hysteresis, ~35% states, ~15% single-threshold levels,
~25% children (depends_on + match_on hostname); every = 30s/60s/5m (60/30/10%), ~5% '<' rules, ~5% on_absent=resolve, ~10% rules limited to half the groups.
total_series = sum over (rule, matching group) of series per query, i.e. what one loop fetches when every rule is due.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys

PREFIX = "CEPH-BENCH"
ARCH = [("node", 1, 0.35), ("dev", 4, 0.20), ("osd", 8, 0.20), ("pool", None, 0.15), ("cluster", None, 0.10)]
SEV4 = {70: "info", 80: "warning", 90: "error", 95: "critical"}


def gname(prefix, gi):
    return "%s%02d" % (prefix, gi + 1)


def _dur(sec):
    return "%ds" % max(1, int(round(sec)))


def build_rules(rng, M, groups, nodes, prefix):
    """-> list of rule dicts (internal: carries _arch, _mode, _gm, _every)."""
    rules = []
    parents = [("node-down", "node", "node_up"), ("ceph-daemon-down", "ceph", "ceph_daemon_up")]
    for i, (rid, kind, metric) in enumerate(parents[:max(0, M)]):
        rules.append({"id": rid, "title": rid.replace("-", " ").title(), "query": "%s_r%03d{job=\"%s\"}" % (metric, i, kind),
                      "states": {0: "down", 1: "up"}, "bad": {0: "critical"}, "every_s": 30, "_arch": "parent", "_kind": kind,
                      "_mode": "parent", "_n": nodes, "_gm": list(range(groups)), "message": "{{ labels.hostname }} {{ state }}"})
    rest = M - len(rules)
    kinds = (["levels4"] * int(round(rest * 0.25)) + ["states"] * int(round(rest * 0.35)) + ["levels1"] * int(round(rest * 0.15)))
    kinds += ["child"] * (rest - len(kinds)) if rest > len(kinds) else []
    kinds = kinds[:rest]
    rng.shuffle(kinds)
    archs = [a for a in ARCH]
    for j, k in enumerate(kinds):
        idx = len(rules)
        if k == "child":
            arch = rng.choices([a for a in archs if a[0] in ("node", "dev", "osd")], weights=[a[2] for a in archs if a[0] in ("node", "dev", "osd")])[0]
        else:
            arch = rng.choices(archs, weights=[a[2] for a in archs])[0]
        kind = "ceph" if arch[0] in ("osd", "pool", "cluster") else "node"
        mode = "states" if (k == "states" or (k == "child" and j % 2 == 0)) else "levels"
        if mode == "levels" and rng.random() < 0.10:
            mode = "levels_lt"
        r = {"id": "r%03d-%s-%s" % (idx, arch[0], mode.replace("_", "")), "_arch": arch[0], "_kind": kind, "_mode": mode, "_k": k,
             "every_s": rng.choices([30, 60, 300], weights=[60, 30, 10])[0]}
        r["title"] = "Rule %03d %s" % (idx, arch[0])
        r["query"] = "%s_%s_r%03d" % ("ceph" if kind == "ceph" else "node", arch[0], idx)
        if mode == "states":
            r["states"] = {0: "down", 1: "up"}
            r["bad"] = {0: rng.choice(["warning", "error", "critical"])}
            r["message"] = "{{ labels.hostname }} {{ state }}"
        elif mode == "levels_lt":
            r["when"] = "<"
            r["levels"] = {30: "warning", 15: "critical"} if k != "levels4" else {30: "info", 25: "warning", 20: "error", 15: "critical"}
            r["hysteresis"] = 2 if k == "levels4" else 0
            r["unit"] = "%"
            r["message"] = "{{ labels.hostname }} free {{ value }}{{ unit }}"
        else:
            if k == "levels4":
                r["levels"] = dict(SEV4)
                r["hysteresis"] = 3
            else:
                r["levels"] = {80: rng.choice(["warning", "critical"])}
            r["unit"] = "%"
            r["message"] = "{{ labels.hostname }} at {{ value }}{{ unit }}"
        if k == "child":
            r["depends_on"] = ["node-down"] if kind == "node" or rng.random() < 0.5 else ["ceph-daemon-down", "node-down"]
            r["match_on"] = ["hostname"]
            if kind == "ceph" and "ceph-daemon-down" not in r["depends_on"]:
                r["depends_on"] = ["ceph-daemon-down"]
        if rng.random() < 0.05:
            r["on_absent"] = "resolve"
        gm = list(range(groups))
        if k != "child" and groups >= 2 and rng.random() < 0.10:
            gm = sorted(rng.sample(gm, max(1, groups // 2)))
            r["_limited"] = True
        r["_gm"] = gm
        rules.append(r)
    return rules


def assign_counts(rules, groups, nodes, total):
    """Series per query (per group) so that sum(n_i * matched_groups_i) ~= total."""
    fixed = 0
    free = []
    for r in rules:
        m = len(r["_gm"])
        if r["_arch"] == "parent":
            r["_n"] = nodes
            fixed += nodes * m
        elif r["_arch"] == "cluster":
            r["_n"] = rng_int(r["id"], 1, 3)
            fixed += r["_n"] * m
        elif r["_arch"] == "pool":
            r["_n"] = 20
            fixed += 20 * m
        else:
            free.append(r)
    mult = {"node": 1, "dev": 4, "osd": 8}
    wsum = sum(mult[r["_arch"]] * len(r["_gm"]) for r in free) or 1
    avail = max(0, total - fixed)
    for r in free:
        n = int(round(avail * mult[r["_arch"]] / float(wsum)))
        n = max(1, n)
        r["_n"] = n
    return sum(r["_n"] * len(r["_gm"]) for r in rules)


def rng_int(seed, lo, hi):
    return lo + (sum(map(ord, seed)) % (hi - lo + 1))


def render_rule(r, scale, every_cfg):
    d = {"id": r["id"], "title": r["title"], "query": r["query"], "every": _dur(r["every_s"] / scale)}
    for k in ("when", "levels", "hysteresis", "unit", "states", "bad", "depends_on", "match_on", "on_absent", "message"):
        if k in r and r[k] not in (None, 0, ""):
            d[k] = r[k]
    if r.get("_limited"):
        d["groups"] = "|".join(gname(PREFIX, g) for g in r["_gm"])
    return d


def dump_yaml(obj, indent=0):
    """Tiny YAML writer for the generated structures (dict/list/scalars); keeps this script dependency free."""
    pad = "  " * indent
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (dict, list)) and v:
                out.append("%s%s:" % (pad, _scalar(k)))
                out.append(dump_yaml(v, indent + 1))
            else:
                out.append("%s%s: %s" % (pad, _scalar(k), _scalar(v)))
    else:
        for v in obj:
            if isinstance(v, dict):
                first = True
                lines = dump_yaml(v, indent + 1).split("\n")
                lines[0] = pad + "- " + lines[0].lstrip()
                out.extend(lines)
            else:
                out.append("%s- %s" % (pad, _scalar(v)))
    return "\n".join(out)


def _scalar(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if v is None:
        return "null"
    if isinstance(v, dict):
        return "{}"
    if isinstance(v, list):
        return "[]"
    return json.dumps(str(v))


def generate(out, groups=10, replicas=3, rules=60, total_series=50000, nodes=40, base_port=19100, tg_port=19990, interval=30, time_scale=1.0,
             workers=16, canary=True, notify=True, seed=7, db_dir=None, prefix=PREFIX, timeout=10, for_s=60):
    rng = random.Random(seed)
    db_dir = db_dir or os.path.join(out, "_run")
    os.makedirs(os.path.join(out, "rules"), exist_ok=True)
    os.makedirs(db_dir, exist_ok=True)
    rl = build_rules(rng, rules, groups, nodes, prefix)
    actual = assign_counts(rl, groups, nodes, total_series)
    files = {"node": [], "ceph": [], "children": []}
    queries = {}
    for r in rl:
        queries[r["query"]] = {"n": r["_n"], "kind": r["_kind"], "mode": r["_mode"]}
        files["children" if r.get("_k") == "child" else r["_kind"]].append(render_rule(r, time_scale, None))
    # parents must be loaded before children only logically (engine sorts topologically); keep them in the node file
    for name, items in files.items():
        with open(os.path.join(out, "rules", name + ".yml"), "w") as f:
            f.write("rules:\n" + (dump_yaml(items, 1) if items else "  []") + "\n")
    if canary:
        queries["count(ceph_health_status)"] = {"n": 1, "kind": "ceph", "mode": "count"}
    with open(os.path.join(out, "queries.json"), "w") as f:
        json.dump({"queries": queries, "nodes": nodes, "groups": groups, "replicas": replicas}, f)
    ds = {gname(prefix, g): ["127.0.0.1:%d" % (base_port + g * replicas + r) for r in range(replicas)] for g in range(groups)}
    main = {"default": {
        "interval": int(interval),
        "startup": {"silence_existing": True},
        "msg": {"send_msg": bool(notify), "form_msg": "markdown", "queue_max_size": 500000, "queue_max_age_seconds": 3600,
                "telegram_workers": 8, "per_chat_rate": 1000000},
        "telegram_api_base": "http://127.0.0.1:%d" % tg_port,
        "datasource_policy": {"timeout_seconds": timeout, "max_workers": int(workers), "probe_interval": "5s", "promote_after": 2,
                              "promote_min_seconds": 5, "min_active_seconds": 5, "max_series": 200000},
        "datasource_notify": "ops1",
        "healthcheck": {"enable": False},
        "logging": {"dir": os.path.join(db_dir, "log"), "level": "warning", "console": False},
        "database": {"path": os.path.join(db_dir, "bench.sqlite")},
        "config_files": ["rules/node.yml", "rules/ceph.yml", "rules/children.yml"],
        "rule_defaults": {"for": _dur(for_s / time_scale), "every": _dur(30 / time_scale), "notify": {"default": "team-1", "critical": "escalate"},
                          "drop_labels": ["job", "instance", "prometheus", "prometheus_replica", "__replica__"],
                          "on_absent": {"mode": "nodata", "expire": "24h"}},
    }, "datasources": {"prometheus": ds}}
    if canary:
        main["datasources"]["canary"] = {g: ["count(ceph_health_status)"] for g in ds}
    with open(os.path.join(out, "main.yml"), "w") as f:
        f.write(dump_yaml(main) + "\n")
    chans = {"tg-main": {"type": "telegram", "bot_token": "123456:BENCHBENCHBENCHBENCHBENCHBENCHBENCH"}}
    recv = {"ops%d" % i: {"channel": "tg-main", "chat_id": -1001000000000 - i} for i in range(1, 11)}
    grp = {"team-%d" % i: ["ops%d" % i, "ops%d" % (i + 5)] for i in range(1, 6)}
    grp["escalate"] = ["ops1", "ops2", "ops10"]
    nt = {"channels": chans, "receivers": recv, "groups": grp, "contacts": {"bench": "@bench"}}
    with open(os.path.join(out, "notify.yml"), "w") as f:
        f.write(dump_yaml(nt) + "\n")
    return {"rules": len(rl), "groups": groups, "replicas": replicas, "series_per_loop_all_due": actual, "queries": len(queries),
            "unique_series_by_every": _by_every(rl), "dir": out, "db_dir": db_dir}


def _by_every(rl):
    out = {}
    for r in rl:
        k = "%ds" % r["every_s"]
        out[k] = out.get(k, 0) + r["_n"] * len(r["_gm"])
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--groups", type=int, default=10)
    ap.add_argument("--replicas", type=int, default=3)
    ap.add_argument("--rules", type=int, default=60)
    ap.add_argument("--total-series", type=int, default=50000)
    ap.add_argument("--nodes", type=int, default=40)
    ap.add_argument("--base-port", type=int, default=19100)
    ap.add_argument("--tg-port", type=int, default=19990)
    ap.add_argument("--interval", type=int, default=30)
    ap.add_argument("--time-scale", type=float, default=1.0, help="divide every/for by this (compress time for short runs)")
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--no-canary", action="store_true")
    ap.add_argument("--no-notify", action="store_true")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--db-dir", default=None)
    a = ap.parse_args(argv)
    info = generate(a.out, a.groups, a.replicas, a.rules, a.total_series, a.nodes, a.base_port, a.tg_port, a.interval, a.time_scale, a.workers,
                    not a.no_canary, not a.no_notify, a.seed, a.db_dir)
    print(json.dumps(info))


if __name__ == "__main__":
    main()
