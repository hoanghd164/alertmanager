"""Multi-process fake Prometheus farm for the alm benchmark.

  python bench/fake_prom_scale.py --groups 10 --replicas 3 --base-port 19100 --queries-file q.json

Port of group g, replica r = base_port + g*replicas + r. One worker process per group by default
(--procs packs several groups per process). Responses are pre-serialised once per (query, variant) and
rotated by wall clock (--rotate-seconds), so a request costs a dict lookup and one sendall().

queries file (written by gen_project.py):
  {"queries": {"<promql>": {"n": 120, "kind": "node|ceph", "mode": "levels|levels_lt|states|parent|count"}}, "nodes": 40}
Queries not in the file return an empty vector (counted in /__stats as "unknown").

Per-series script (deterministic hash, 6 phases advancing with the variant index):
  normal series: slowly changing value below every threshold
  "crossers" (event_frac of series): levels 72 -> 83 -> 93 -> 85 -> normal (states: 0 for 3 phases) so alerts fire and resolve
  "disappearing" series: absent in phases 2 and 3 (nodata / resolve path)
--ceph-only-leader: only the first live replica of a group serves ceph_* queries (cephadm active mgr), the others return empty vectors.
--flap-replica: replica 0 of every group answers 503 for --flap-down s out of every --flap-period s (staggered per group).

GET /__stats on any port returns process-wide counters + CPU seconds of that worker process (pid included for dedupe).
Prints "READY {json}" once every port is bound. Workers exit when the parent dies.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
import zlib
from urllib.parse import parse_qs, urlparse

import leanhttp

PHASES = 6
CROSS = (None, 72.0, 83.0, 93.0, 85.0, None)         # None -> the series' normal value


def group_name(prefix, gi):
    return "%s%02d" % (prefix, gi + 1)


def _fmt(v):
    return ("%d" % v) if float(v).is_integer() else ("%.3f" % v)


def series_labels(gname, kind, mode, n, nodes, i):
    host = "node-%03d" % (i % nodes)
    ip = "10.%d.%d.%d" % (zlib.crc32(gname.encode()) % 200 + 1, (i % nodes) // 250, (i % nodes) % 250 + 1)
    lab = {"cluster": gname, "hostname": host}
    if kind == "ceph":
        lab.update(job="ceph", instance=ip + ":9283")
        if n > nodes:
            lab["osd"] = "osd.%d" % i
        elif n == 1:
            lab.pop("hostname")
    else:
        lab.update(job="node", instance=ip + ":9100")
        if n > nodes:
            lab["device"] = "sd%s" % chr(97 + (i // nodes) % 26)
    return lab


def build_variants(gname, query, spec, nodes, nvar, event_frac, disappear_frac):
    """-> list (len nvar) of response bodies (bytes) for one (group, query)."""
    n, kind, mode = int(spec["n"]), spec.get("kind", "node"), spec.get("mode", "levels")
    head = b'{"status":"success","data":{"resultType":"vector","result":['
    tail = b"]}}"
    if mode == "count":
        one = b'{"metric":{},"value":[1.0,"%d"]}' % nodes
        return [head + one + tail] * nvar
    qh = zlib.crc32(query.encode())
    ev = int(event_frac * 1000)
    dis = int(disappear_frac * 1000)
    pre, hs = [], []
    for i in range(n):
        lab = series_labels(gname, kind, mode, n, nodes, i)
        pre.append(('{"metric":%s,"value":[1.0,"' % json.dumps(lab, separators=(",", ":"))).encode())
        hs.append(((i * 2654435761 + qh) & 0xFFFFFFFF) % 1000)
    out = []
    for v in range(nvar):
        parts = []
        for i in range(n):
            h = hs[i]
            shift = 0 if h < ev else (PHASES // 2 if h < 2 * ev else None)
            ph = (v + shift) % PHASES if shift is not None else -1
            if mode != "parent" and 2 * ev <= h < 2 * ev + dis and (v % PHASES) in (2, 3):
                continue                                   # series vanishes
            if mode in ("states", "parent"):
                val = 0.0 if (ph in (1, 2, 3)) else 1.0
            else:
                base = 20.0 + (h % 40) + (v % 2)
                x = base if ph < 0 or CROSS[ph] is None else CROSS[ph]
                val = (100.0 - x) if mode == "levels_lt" else x
            parts.append(pre[i] + _fmt(val).encode() + b'"]}')
        out.append(head + b",".join(parts) + tail)
    return out


class GroupData(object):
    def __init__(self, gname, queries, nodes, nvar, event_frac, disappear_frac):
        self.name = gname
        self.bodies = {}        # query -> [leanhttp.response bytes per variant]
        self.kind = {}
        for q, spec in queries.items():
            self.bodies[q] = [leanhttp.response(200, b) for b in build_variants(gname, q, spec, nodes, nvar, event_frac, disappear_frac)]
            self.kind[q] = spec.get("kind", "node")
        tg = []
        for i in range(nodes * 2):
            tg.append({"labels": {"job": "node" if i % 2 == 0 else "ceph", "instance": "node-%03d:%d" % (i // 2, 9100 if i % 2 == 0 else 9283)},
                       "scrapeUrl": "http://x", "health": "up"})
        self.targets = leanhttp.response(200, json.dumps({"status": "success", "data": {"activeTargets": tg}}).encode())


def make_app(args, gi, ri, gd, stats):
    R = args.replicas
    empty = leanhttp.response(200, b'{"status":"success","data":{"resultType":"vector","result":[]}}')
    one = leanhttp.response(200, b'{"status":"success","data":{"resultType":"vector","result":[{"metric":{},"value":[1.0,"1"]}]}}')
    ready = leanhttp.response(200, b"Prometheus is Ready.\n", b"text/plain")
    build = leanhttp.response(200, b'{"status":"success","data":{"version":"2.45.0"}}')
    down = leanhttp.response(503, b'{"status":"error","error":"flapping"}')
    nf = leanhttp.response(404, b'{"status":"error","error":"not found"}')
    routes = {}
    nvar, rot = args.variants, args.rotate_seconds
    t_start = time.time()

    def is_down(r, now):
        if not args.flap_replica or r != 0:
            return False
        return ((now - t_start) + gi * 3.0) % args.flap_period < args.flap_down

    def ceph_owner(now):
        if not args.ceph_only_leader:
            return None
        for r in range(R):
            if not is_down(r, now):
                return r
        return -1

    def app(method, path, body):
        stats["requests"] += 1
        if path == "/__stats":
            u, s = leanhttp.cpu_seconds()
            return leanhttp.response(200, json.dumps(dict(stats, pid=os.getpid(), cpu_user=u, cpu_sys=s, group=gd.name)).encode())
        now = time.time()
        if is_down(ri, now):
            stats["down_replies"] += 1
            return down
        if path.startswith("/api/v1/query"):
            q = routes.get(path)
            if q is None:
                u = urlparse(path)
                q = (parse_qs(u.query).get("query") or [""])[0]
                if not q and body:
                    q = (parse_qs(body.decode("utf-8", "replace")).get("query") or [""])[0]
                if len(routes) < 100000:
                    routes[path] = q
            if q == "1":
                return one
            bodies = gd.bodies.get(q)
            if bodies is None:
                stats["unknown"] += 1
                return empty
            if gd.kind[q] == "ceph" and args.ceph_only_leader and ceph_owner(now) != ri:
                return empty
            return bodies[int(now / rot) % nvar]
        if path == "/-/ready":
            return ready
        if path.startswith("/api/v1/status/buildinfo"):
            return build
        if path.startswith("/api/v1/targets"):
            return gd.targets
        return nf
    return app


def worker(args, gis):
    with open(args.queries_file) as f:
        qf = json.load(f)
    queries, nodes = qf["queries"], int(qf.get("nodes", 40))
    stats = {"requests": 0, "down_replies": 0, "unknown": 0}
    servers = []
    t0 = time.time()
    for gi in gis:
        gd = GroupData(group_name(args.group_prefix, gi), queries, nodes, args.variants, args.event_frac, args.disappear_frac)
        for ri in range(args.replicas):
            port = args.base_port + gi * args.replicas + ri
            srv = leanhttp.Server(("127.0.0.1", port), make_app(args, gi, ri, gd, stats))
            srv.serve_background()
            servers.append(srv)
    leanhttp.watch_parent()
    signal.signal(signal.SIGTERM, lambda *x: os._exit(0))
    print("READY %d %.2f" % (os.getpid(), time.time() - t0), flush=True)
    while True:
        time.sleep(3600)


def parser():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--groups", type=int, default=10)
    ap.add_argument("--replicas", type=int, default=3)
    ap.add_argument("--base-port", type=int, default=19100)
    ap.add_argument("--queries-file", required=True)
    ap.add_argument("--series-per-query", type=int, default=0, help="reserved: queries not in the file are empty")
    ap.add_argument("--group-prefix", default="CEPH-BENCH")
    ap.add_argument("--variants", type=int, default=PHASES)
    ap.add_argument("--rotate-seconds", type=float, default=20.0)
    ap.add_argument("--event-frac", type=float, default=0.01, help="fraction of series that cross levels (x2 classes)")
    ap.add_argument("--disappear-frac", type=float, default=0.005)
    ap.add_argument("--ceph-only-leader", action="store_true")
    ap.add_argument("--flap-replica", action="store_true")
    ap.add_argument("--flap-period", type=float, default=60.0)
    ap.add_argument("--flap-down", type=float, default=15.0)
    ap.add_argument("--procs", type=int, default=0, help="worker processes (default: one per group)")
    ap.add_argument("--worker", default="", help=argparse.SUPPRESS)
    return ap


def main(argv=None):
    args = parser().parse_args(argv)
    if args.worker:
        return worker(args, [int(x) for x in args.worker.split(",")])
    procs_n = max(1, min(args.procs or args.groups, args.groups))
    chunks = [list(range(i, args.groups, procs_n)) for i in range(procs_n)]
    base_cmd = [sys.executable, os.path.abspath(__file__)] + [a for a in (argv if argv is not None else sys.argv[1:])]
    kids = []

    def kill_all(*_):
        for k in kids:
            try:
                k.terminate()
            except OSError:
                pass
        for k in kids:
            try:
                k.wait(timeout=5)
            except Exception:
                try:
                    k.kill()
                except OSError:
                    pass
        os._exit(0)

    signal.signal(signal.SIGTERM, kill_all)
    signal.signal(signal.SIGINT, kill_all)
    leanhttp.watch_parent()
    for ch in chunks:
        kids.append(subprocess.Popen(base_cmd + ["--worker", ",".join(map(str, ch))], stdout=subprocess.PIPE, universal_newlines=True))
    pids, ports = [], []
    for k in kids:
        line = k.stdout.readline()
        if not line.startswith("READY"):
            sys.stderr.write("worker failed to start\n")
            kill_all()
        pids.append(k.pid)
    for gi in range(args.groups):
        ports.append([args.base_port + gi * args.replicas + r for r in range(args.replicas)])
    print("READY " + json.dumps({"pids": pids, "ports": ports}), flush=True)
    while True:
        time.sleep(1)
        for k in kids:
            if k.poll() is not None:
                sys.stderr.write("worker exited\n")
                kill_all()


if __name__ == "__main__":
    main()
