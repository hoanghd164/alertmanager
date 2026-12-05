"""Run the REAL alm engine against a fake Prometheus farm and report timings.

  python bench/run_bench.py --groups 10 --rules 60 --total-series 50000 --duration 60 --interval 10 --profile
  python bench/run_bench.py --sweep workers=4,8,16,32 --duration 60

The farm and the fake Telegram run in separate processes (their CPU is reported separately). The engine runs in this
process with the real Clock, real threads and a real SQLite file in a temp dir. Phase timing is done by wrapping
engine/db/notifier methods from here; no engine file is modified.
"""
from __future__ import annotations

import argparse
import atexit
import cProfile
import gc
import io
import json
import os
import pstats
import random
import resource
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

PERF = time.perf_counter


# --------------------------------------------------------------------------- processes
def port_free(p):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)     # TIME_WAIT leftovers are not "in use" (the fakes set it too)
    try:
        s.bind(("127.0.0.1", p))
        return True
    except OSError:
        return False
    finally:
        s.close()


def find_free_base(n, lo=19100, hi=19900, tries=200):
    for _ in range(tries):
        b = random.randint(lo, max(lo, hi - n))
        if all(port_free(b + i) for i in range(n)):
            return b
    raise RuntimeError("no free port range of %d in %d-%d" % (n, lo, hi))


class Procs(object):
    def __init__(self):
        self.list = []
        atexit.register(self.stop)

    def spawn(self, cmd, timeout=300):
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, universal_newlines=True, start_new_session=True)
        self.list.append(p)
        end = time.time() + timeout
        while time.time() < end:
            r, _, _ = select.select([p.stdout], [], [], 0.5)
            if r:
                line = p.stdout.readline()
                if line.startswith("READY"):
                    return p, line.strip()
                if not line:
                    break
            if p.poll() is not None:
                break
        raise RuntimeError("process did not become ready: %s" % " ".join(cmd[:3]))

    def stop(self):
        for p in self.list:
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except OSError:
                    pass
        end = time.time() + 5
        for p in self.list:
            try:
                p.wait(timeout=max(0.1, end - time.time()))
            except Exception:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except OSError:
                    pass
        self.list = []


def http_json(port, path="/__stats"):
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=5) as r:
        return json.loads(r.read())


def farm_stats(ports):
    """One /__stats per worker process (dedupe by pid)."""
    seen = {}
    for plist in ports:
        try:
            d = http_json(plist[-1])        # last replica: a flapped replica 0 still answers /__stats
        except Exception:
            continue
        seen[d["pid"]] = d
    return seen


# --------------------------------------------------------------------------- metrics helpers
def pct(vals, q):
    if not vals:
        return 0.0
    s = sorted(vals)
    k = (len(s) - 1) * q
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def stat(vals):
    return {"mean": (sum(vals) / len(vals)) if vals else 0.0, "p50": pct(vals, .5), "p95": pct(vals, .95), "max": max(vals) if vals else 0.0}


def rss_mb():
    cur = peak = None
    try:
        with open("/proc/self/status") as f:
            for ln in f:
                if ln.startswith("VmRSS:"):
                    cur = int(ln.split()[1]) / 1024.0
                elif ln.startswith("VmHWM:"):
                    peak = int(ln.split()[1]) / 1024.0
    except OSError:
        pass
    mr = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    mr = mr / (1024.0 * 1024.0) if sys.platform == "darwin" else mr / 1024.0
    return (cur if cur is not None else mr), (peak if peak is not None else mr)


class Collector(object):
    """Per-tick accumulators filled by the wrappers."""

    def __init__(self):
        self.cur = defaultdict(float)
        self.cnt = defaultdict(int)
        self.lock = threading.Lock()
        self.gc_t0 = None
        self.gc_pause = 0.0
        self.gc_n = [0, 0, 0]

    def add(self, name, dt, locked=False):
        if locked:
            with self.lock:
                self.cur[name] += dt
                self.cnt[name] += 1
        else:
            self.cur[name] += dt
            self.cnt[name] += 1

    def take(self):
        with self.lock:
            c, n = dict(self.cur), dict(self.cnt)
            self.cur.clear()
            self.cnt.clear()
        return c, n

    def gc_cb(self, phase, info):
        if phase == "start":
            self.gc_t0 = PERF()
        elif self.gc_t0 is not None:
            self.gc_pause += PERF() - self.gc_t0
            self.gc_n[info["generation"]] += 1
            self.gc_t0 = None


def wrap(col, obj, attr, name, locked=False):
    f = getattr(obj, attr)

    def w(*a, **k):
        t = PERF()
        try:
            return f(*a, **k)
        finally:
            col.add(name, PERF() - t, locked)
    w.__name__ = getattr(f, "__name__", attr)
    setattr(obj, attr, w)


def install_wrappers(eng, col, fine):
    from alm import datasource as dsm, engine as engm
    db = eng.db
    wrap(col, eng, "handle_control", "control")
    wrap(col, eng, "reload_if_changed", "reload")
    wrap(col, eng.ds, "fetch_all", "fetch")
    wrap(col, eng, "_evaluate", "evaluate")
    wrap(col, eng, "_ds_events", "ds_events")
    wrap(col, eng, "_persist", "persist")
    wrap(col, eng, "_publish_status", "publish")
    wrap(col, eng.ds, "probe_all", "probe_thread", locked=True)       # runs in the probe thread, not part of tick time
    for m, n in (("flush_series", "sql_flush"), ("add_events", "sql_events"), ("add_loop", "sql_loop"), ("set_meta", "sql_meta"),
                 ("set_baseline", "sql_baseline"), ("bump_silence", "sql_silence")):
        wrap(col, db, m, n)
    if eng.notifier is not None:
        wrap(col, eng.notifier, "submit", "notify_submit")
        wrap(col, eng.notifier, "flush", "notify_flush")
    if fine:
        wrap(col, engm, "step", "fine_statemachine_step")
        wrap(col, eng, "_skey", "fine_skey")
        wrap(col, eng, "_parents_hold", "fine_parents_hold")
        wrap(col, eng, "_silence_for", "fine_silence_for")
        wrap(col, dsm, "_parse_series", "fine_parse_series_threads", locked=True)
        wrap(col, dsm, "_loads", "fine_json_loads_threads", locked=True)
        wrap(col, dsm, "_http_json", "fine_http_json_threads", locked=True)


TOP = ("control", "reload", "fetch", "evaluate", "ds_events", "persist", "notify_flush", "publish", "sql_loop")


# --------------------------------------------------------------------------- one run
def run_one(a):
    import gen_project
    procs = Procs()
    tmp = tempfile.mkdtemp(prefix="alm-bench-")
    res = {"config": {k: v for k, v in vars(a).items() if k not in ("sweep",)}}
    try:
        nports = a.groups * a.replicas
        base = a.base_port or find_free_base(nports + 1)
        tg_port = base + nports
        for p in range(base, base + nports + 1):
            if not port_free(p):
                raise RuntimeError("port %d is in use" % p)
        interval = a.interval
        scale = a.time_scale or (30.0 / interval)
        pdir = os.path.join(tmp, "proj")
        info = gen_project.generate(pdir, a.groups, a.replicas, a.rules, a.total_series, a.nodes, base, tg_port, interval, scale, a.workers,
                                    canary=True, notify=not a.no_notify, db_dir=os.path.join(tmp, "run"))
        res["project"] = info
        res["ports"] = {"base": base, "tg": tg_port, "n": nports + 1}
        py = sys.executable
        t0 = time.time()
        farm_cmd = [py, os.path.join(HERE, "fake_prom_scale.py"), "--groups", str(a.groups), "--replicas", str(a.replicas), "--base-port", str(base),
                    "--queries-file", os.path.join(pdir, "queries.json"), "--rotate-seconds", str(a.rotate or max(2.0, 2 * interval)),
                    "--event-frac", str(a.event_frac)]
        if a.ceph_only_leader:
            farm_cmd.append("--ceph-only-leader")
        if a.flap_replica:
            farm_cmd += ["--flap-replica", "--flap-period", str(a.flap_period), "--flap-down", str(a.flap_down)]
        if a.farm_procs:
            farm_cmd += ["--procs", str(a.farm_procs)]
        _, line = procs.spawn(farm_cmd)
        ports = json.loads(line[len("READY "):])["ports"]
        res["farm_start_s"] = time.time() - t0
        procs.spawn([py, os.path.join(HERE, "fake_tg.py"), "--port", str(tg_port)])
        gc.collect()

        from alm import runtime
        from alm.util import Clock
        eng, warnings = runtime.build_engine(pdir, base=tmp, clock=Clock(), with_workers=True)
        col = Collector()
        install_wrappers(eng, col, a.fine_timing and not a.profile)
        gc.callbacks.append(col.gc_cb)
        fs0 = farm_stats(ports)
        tg0 = http_json(tg_port)
        cpu0, wall0 = time.process_time(), PERF()
        load0 = os.getloadavg()
        # startup probe (a real engine does the same in its first tick); measured separately
        tp = PERF()
        eng.ds.probe_all(eng.clock.now(), force=True)
        res["startup_probe_s"] = PERF() - tp
        col.take()
        loops = []
        prof_text = None
        end = time.time() + a.duration if a.duration else None
        rss_start = rss_mb()[0]
        n = 0
        while True:
            n += 1
            pr = None
            if a.profile and n == a.profile_loop:
                pr = cProfile.Profile()
                pr.enable()
            c0 = time.process_time()
            t = PERF()
            ts = time.time()
            st = eng.tick()
            dur = PERF() - t
            if pr is not None:
                pr.disable()
                prof_text = format_profile(pr)
            cpu = time.process_time() - c0
            ph, cn = col.take()
            gp, col.gc_pause = col.gc_pause, 0.0
            top_sum = sum(ph.get(k, 0.0) for k in TOP)
            ph["other"] = max(0.0, dur - top_sum)
            ph["evaluate_net"] = max(0.0, ph.get("evaluate", 0) - ph.get("notify_submit", 0) - ph.get("sql_silence", 0))
            ph["sqlite_total"] = sum(ph.get(k, 0.0) for k in ("sql_flush", "sql_events", "sql_loop", "sql_meta", "sql_baseline", "sql_silence"))
            loops.append({"n": n, "dur": dur, "cpu": cpu, "gc_pause": gp, "queries": st.get("queries", 0), "series": st.get("series", 0),
                          "failed_q": st.get("failed_q", 0), "rules": st.get("rules", 0), "firing": st.get("firing", 0), "sent": st.get("sent", 0),
                          "lag": st.get("lag", 0.0), "rss_mb": rss_mb()[0], "phases": ph, "counts": cn})
            if (end is not None and time.time() >= end) or (a.loops and n >= a.loops):
                break
            if a.duration == 0 and not a.loops:
                break
            rem = max(0.2, interval - dur)
            time.sleep(rem)
        wall = PERF() - wall0
        cpu_tot = time.process_time() - cpu0
        # let the notifier drain a moment so message counts are final
        t_drain = time.time() + 5
        while time.time() < t_drain:
            ns = eng.notifier.stats() if eng.notifier else {}
            if not ns.get("queued") and not ns.get("inflight", 0):
                break
            time.sleep(0.2)
        nstats = eng.notifier.stats() if eng.notifier else {}
        tg1 = http_json(tg_port)
        fs1 = farm_stats(ports)
        load1 = os.getloadavg()
        eng.shutdown()
        eng.db.close() if hasattr(eng.db, "close") else None
        gc.callbacks.remove(col.gc_cb)
        res.update(summarize(a, loops, wall, cpu_tot, rss_start, nstats, tg0, tg1, fs0, fs1, load0, load1, os.path.join(tmp, "run", "bench.sqlite"), prof_text,
                             warnings, col))
    finally:
        procs.stop()
        shutil.rmtree(tmp, ignore_errors=True)
    return res


def format_profile(pr):
    out = {}
    for key in ("tottime", "cumulative"):
        s = io.StringIO()
        ps = pstats.Stats(pr, stream=s)
        ps.strip_dirs().sort_stats(key).print_stats(25)
        out[key] = s.getvalue()
    return out


def summarize(a, loops, wall, cpu_tot, rss_start, nstats, tg0, tg1, fs0, fs1, load0, load1, dbpath, prof, warnings, col):
    warm = min(a.warmup, max(0, len(loops) - 1))
    steady = loops[warm:] or loops
    durs = [l["dur"] for l in steady]
    phn = set()
    for l in steady:
        phn.update(l["phases"])
    phases = {k: stat([l["phases"].get(k, 0.0) for l in steady]) for k in sorted(phn)}
    series = [l["series"] for l in steady]
    qs = [l["queries"] for l in steady]
    full = [l for l in steady if l["series"] >= 0.9 * max(series)] if series else []
    sps = [l["series"] / l["dur"] for l in steady if l["dur"] > 0]
    db_size = sum(os.path.getsize(dbpath + sfx) for sfx in ("", "-wal", "-shm") if os.path.exists(dbpath + sfx))
    cur_rss, peak_rss = rss_mb()
    fcpu = sum((fs1[p]["cpu_user"] + fs1[p]["cpu_sys"]) - (fs0[p]["cpu_user"] + fs0[p]["cpu_sys"]) for p in fs1 if p in fs0)
    freq = sum(fs1[p]["requests"] - fs0[p]["requests"] for p in fs1 if p in fs0)
    tgc = (tg1["cpu_user"] + tg1["cpu_sys"]) - (tg0["cpu_user"] + tg0["cpu_sys"])
    gcs = gc.get_stats()
    out = {
        "loops_total": len(loops), "loops_steady": len(steady), "warmup_loops": warm,
        "loop_duration_s": stat(durs),
        "loop_duration_full_loops_s": stat([l["dur"] for l in full]),
        "first_loop_s": loops[0]["dur"] if loops else 0.0,
        "phases_s": phases,
        "series_per_loop": stat(series), "queries_per_loop": stat(qs),
        "series_per_s_busy": stat(sps), "series_per_s_wall": (sum(series) / (len(steady) * a.interval)) if steady else 0.0,
        "failed_queries_total": sum(l["failed_q"] for l in loops),
        "lag_s": stat([l["lag"] for l in steady]),
        "firing_last": loops[-1]["firing"] if loops else 0,
        "rss_mb": {"start": rss_start, "end": cur_rss, "peak": peak_rss},
        "cpu": {"engine_cpu_s": cpu_tot, "wall_s": wall, "cpu_over_wall": cpu_tot / wall if wall else 0.0,
                "per_loop_cpu_s": stat([l["cpu"] for l in steady]), "farm_cpu_s": fcpu, "farm_requests": freq, "fake_tg_cpu_s": tgc},
        "sqlite": {"write_s_per_loop": stat([l["phases"].get("sqlite_total", 0.0) for l in steady]),
                   "flush_series_s": stat([l["phases"].get("sql_flush", 0.0) for l in steady]),
                   "events_s": stat([l["phases"].get("sql_events", 0.0) for l in steady]),
                   "db_bytes": db_size},
        "messages": {"notifier_stats": nstats, "fake_tg_received": tg1["messages"] - tg0["messages"], "engine_sent_sum": sum(l["sent"] for l in loops)},
        "gc": {"stats": gcs, "collections_in_run": col.gc_n, "pause_total_s": sum(l["gc_pause"] for l in loops),
               "pause_per_loop_max_s": max([l["gc_pause"] for l in loops] or [0])},
        "load_avg": {"before": load0, "after": load1},
        "lint_warnings": len(warnings),
        "per_loop": [{"n": l["n"], "dur": round(l["dur"], 4), "q": l["queries"], "series": l["series"], "firing": l["firing"], "sent": l["sent"],
                      "fetch": round(l["phases"].get("fetch", 0), 4), "eval": round(l["phases"].get("evaluate_net", 0), 4),
                      "persist": round(l["phases"].get("persist", 0), 4), "flush": round(l["phases"].get("notify_flush", 0), 4)} for l in loops],
    }
    if prof:
        out["profile"] = prof
    return out


def human(r):
    L = []
    c = r["config"]
    p = r["project"]
    L.append("== alm bench: %d groups x %d replicas, %d rules, ~%d series/loop (all due), workers=%s, interval=%ss, %s ==" % (
        p["groups"], p["replicas"], p["rules"], p["series_per_loop_all_due"], c["workers"], c["interval"], "notify off" if c["no_notify"] else "notify on"))
    d = r["loop_duration_s"]
    L.append("loops: %d total (%d steady, %d warmup); first loop %.2fs; farm start %.1fs" % (r["loops_total"], r["loops_steady"], r["warmup_loops"], r["first_loop_s"], r["farm_start_s"]))
    L.append("loop duration  p50 %.3fs  p95 %.3fs  max %.3fs  mean %.3fs   | full-loop only: p50 %.3fs max %.3fs" % (
        d["p50"], d["p95"], d["max"], d["mean"], r["loop_duration_full_loops_s"]["p50"], r["loop_duration_full_loops_s"]["max"]))
    L.append("queries/loop mean %.1f   series/loop mean %.0f max %.0f   series/s (busy) mean %.0f   failed queries %d   lag max %.2fs" % (
        r["queries_per_loop"]["mean"], r["series_per_loop"]["mean"], r["series_per_loop"]["max"], r["series_per_s_busy"]["mean"], r["failed_queries_total"], r["lag_s"]["max"]))
    L.append("phase timing (per loop, steady): mean / p95 / max seconds")
    for k, v in sorted(r["phases_s"].items(), key=lambda kv: -kv[1]["mean"]):
        L.append("  %-26s %8.4f %8.4f %8.4f" % (k, v["mean"], v["p95"], v["max"]))
    cp = r["cpu"]
    L.append("CPU: engine %.1fs over %.1fs wall (%.0f%% of one core); farm %.1fs (%d requests); fake telegram %.2fs" % (
        cp["engine_cpu_s"], cp["wall_s"], 100 * cp["cpu_over_wall"], cp["farm_cpu_s"], cp["farm_requests"], cp["fake_tg_cpu_s"]))
    L.append("RSS MB: start %.0f end %.0f peak %.0f" % (r["rss_mb"]["start"], r["rss_mb"]["end"], r["rss_mb"]["peak"]))
    s = r["sqlite"]
    L.append("SQLite write/loop mean %.4fs max %.4fs; db size %.1f MB" % (s["write_s_per_loop"]["mean"], s["write_s_per_loop"]["max"], s["db_bytes"] / 1048576.0))
    m = r["messages"]
    L.append("messages: fake telegram received %d, notifier %s" % (m["fake_tg_received"], {k: v for k, v in m["notifier_stats"].items() if k in ("sent", "failed", "queued", "dropped", "rate_limited")}))
    g = r["gc"]
    L.append("GC: collections gen0/1/2 in run %s, pause total %.3fs, worst per-loop %.3fs" % (g["collections_in_run"], g["pause_total_s"], g["pause_per_loop_max_s"]))
    L.append("load avg before %s after %s" % (tuple(round(x, 2) for x in r["load_avg"]["before"]), tuple(round(x, 2) for x in r["load_avg"]["after"])))
    L.append("per loop: n dur queries series firing sent | fetch eval persist flush")
    for l in r["per_loop"][:40]:
        L.append("  %3d %7.3f %4d %7d %6d %5d | %6.3f %6.3f %6.3f %6.3f" % (l["n"], l["dur"], l["q"], l["series"], l["firing"], l["sent"], l["fetch"], l["eval"], l["persist"], l["flush"]))
    if "profile" in r:
        L.append("---- cProfile of loop %d, main thread only (tottime top 25) ----" % c["profile_loop"])
        L.append(r["profile"]["tottime"])
        L.append("---- cProfile cumulative top 25 ----")
        L.append(r["profile"]["cumulative"])
    return "\n".join(L)


# --------------------------------------------------------------------------- sweep / main
def parser():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--groups", type=int, default=10)
    ap.add_argument("--replicas", type=int, default=3)
    ap.add_argument("--rules", type=int, default=60)
    ap.add_argument("--total-series", type=int, default=50000)
    ap.add_argument("--nodes", type=int, default=40)
    ap.add_argument("--workers", type=int, default=16, help="datasource_policy.max_workers")
    ap.add_argument("--duration", type=float, default=60, help="seconds (0 + no --loops = a single loop)")
    ap.add_argument("--loops", type=int, default=0, help="stop after N loops")
    ap.add_argument("--interval", type=int, default=10, help="engine interval (s)")
    ap.add_argument("--time-scale", type=float, default=0, help="divide rule every/for by this (default 30/interval)")
    ap.add_argument("--warmup", type=int, default=2, help="loops excluded from steady-state stats")
    ap.add_argument("--profile", action="store_true")
    ap.add_argument("--profile-loop", type=int, default=4)
    ap.add_argument("--fine-timing", action="store_true", help="also time state machine step / skey / parse / json / http (adds overhead; ignored with --profile)")
    ap.add_argument("--no-notify", action="store_true")
    ap.add_argument("--ceph-only-leader", action="store_true")
    ap.add_argument("--flap-replica", action="store_true")
    ap.add_argument("--flap-period", type=float, default=60.0)
    ap.add_argument("--flap-down", type=float, default=15.0)
    ap.add_argument("--event-frac", type=float, default=0.01)
    ap.add_argument("--rotate", type=float, default=0, help="farm variant rotation seconds (default 2*interval)")
    ap.add_argument("--farm-procs", type=int, default=0)
    ap.add_argument("--base-port", type=int, default=0, help="0 = pick a free range in 19100-19900")
    ap.add_argument("--sweep", default="", help="key=v1,v2,... (workers|rules|groups|total-series|interval) run once per value in a fresh process")
    ap.add_argument("--json-out", default="")
    ap.add_argument("--quiet", action="store_true", help="no per-loop table / JSON dump on stdout")
    return ap


def sweep(a, argv):
    key, vals = a.sweep.split("=", 1)
    rows = []
    for v in vals.split(","):
        cmd = [sys.executable, os.path.abspath(__file__)]
        skip = False
        for x in argv:
            if skip:
                skip = False
                continue
            if x == "--sweep":
                skip = True
                continue
            if x.startswith("--sweep=") or x == "--profile" or x.startswith("--json-out"):
                continue
            cmd.append(x)
        fd, jp = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        cmd += ["--%s" % key, v, "--json-out", jp, "--quiet"]
        sys.stderr.write("sweep %s=%s ...\n" % (key, v))
        subprocess.call(cmd, stdout=subprocess.DEVNULL)
        try:
            with open(jp) as f:
                r = json.load(f)
            rows.append((v, r))
        except Exception:
            rows.append((v, None))
        os.unlink(jp)
    print("%-10s %8s %8s %8s %9s %8s %7s %7s %7s %6s" % (key, "p50", "p95", "max", "series/s", "cpu%", "rssMB", "fetch", "eval", "fails"))
    for v, r in rows:
        if r is None:
            print("%-10s FAILED" % v)
            continue
        d, ph = r["loop_duration_s"], r["phases_s"]
        print("%-10s %8.3f %8.3f %8.3f %9.0f %8.0f %7.0f %7.3f %7.3f %6d" % (
            v, d["p50"], d["p95"], d["max"], r["series_per_s_busy"]["mean"], 100 * r["cpu"]["cpu_over_wall"], r["rss_mb"]["peak"],
            ph.get("fetch", {}).get("mean", 0), ph.get("evaluate_net", {}).get("mean", 0), r["failed_queries_total"]))
    if a.json_out:
        with open(a.json_out, "w") as f:
            json.dump([{"value": v, "result": r} for v, r in rows], f)
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    a = parser().parse_args(argv)
    if a.sweep:
        return sweep(a, argv)
    r = run_one(a)
    if a.json_out:
        with open(a.json_out, "w") as f:
            json.dump(r, f)
    if not a.quiet:
        print(human(r))
        slim = dict(r)
        slim.pop("profile", None)
        slim.pop("per_loop", None)
        print("---- JSON ----")
        print(json.dumps(slim, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
