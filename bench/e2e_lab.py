#!/usr/bin/env python3
"""End-to-end smoke of the WHOLE system with real processes (no mocks of our own code):

  fake Prometheus farm + fake Telegram  ->  `alm supervisor` (real child engine process, SQLite)  ->  `alm` CLI
  -> `alm web` (real HTTP, login/CSRF/password change) -> rule edit through the API -> hot reload -> kill -9 the engine
  -> supervisor restarts it, state survives -> SIGTERM the supervisor, children exit.

Everything lives in one temp dir (ALM_HOME), uses free ports, and is cleaned up on exit. Safe on the shared lab server:
only touches its own temp dir and processes it started. Exit code 0 = every check passed.

    python bench/e2e_lab.py [--workdir DIR] [--keep] [--groups 2] [--timeout 120]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import requests  # noqa: E402

import gen_project  # noqa: E402
from run_bench import Procs, find_free_base, port_free  # noqa: E402

PY = sys.executable
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), str(detail)))
    print("[%s] %s%s" % ("PASS" if ok else "FAIL", name, (" — " + str(detail)) if detail else ""), flush=True)
    return ok


def cli(env, *args, timeout=60):
    p = subprocess.run([PY, "-m", "alm"] + list(args), cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def cli_json(env, *args):
    rc, out, err = cli(env, *(list(args) + ["--json"]))
    try:
        return rc, json.loads(out)
    except Exception:
        return rc, {"_raw": out[-400:], "_err": err[-400:]}


def wait_for(fn, timeout, step=1.0):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = fn()
            if last:
                return last
        except Exception as e:  # noqa: BLE001
            last = None
            _ = e
        time.sleep(step)
    return last


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir", default=None)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--groups", type=int, default=2)
    ap.add_argument("--timeout", type=float, default=120)
    a = ap.parse_args()

    root = a.workdir or tempfile.mkdtemp(prefix="alm-e2e-")
    os.makedirs(root, exist_ok=True)
    procs = Procs()
    sup = web = None
    try:
        replicas = 3
        nports = a.groups * replicas
        base = find_free_base(nports + 2)
        tg_port, web_port = base + nports, base + nports + 1
        if not port_free(web_port):
            raise RuntimeError("web port busy")
        pdir = os.path.join(root, "config", "e2e")
        interval = 5
        info = gen_project.generate(pdir, a.groups, replicas, 24, 2400, 8, base, tg_port, interval, 6.0, 8, canary=True, notify=True,
                                    db_dir=os.path.join(root, "db"))
        with open(os.path.join(root, "config", "projects.yml"), "w") as f:
            f.write("default: e2e\nprojects:\n  e2e: {enabled: true}\nweb: {title: E2E, language: en, theme: auto}\n")
        _, line = procs.spawn([PY, os.path.join(HERE, "fake_prom_scale.py"), "--groups", str(a.groups), "--replicas", str(replicas), "--base-port", str(base),
                               "--queries-file", os.path.join(pdir, "queries.json"), "--rotate-seconds", "10", "--event-frac", "0.05"])
        procs.spawn([PY, os.path.join(HERE, "fake_tg.py"), "--port", str(tg_port)])

        def tg_count():
            return requests.get("http://127.0.0.1:%d/__stats" % tg_port, timeout=3).json().get("messages", 0)

        env = dict(os.environ, ALM_HOME=root, ALM_CONFIG=os.path.join(root, "config"), PYTHONDONTWRITEBYTECODE="1")
        sup_log = open(os.path.join(root, "supervisor.out"), "w")
        sup = subprocess.Popen([PY, "-m", "alm", "supervisor"], cwd=ROOT, env=env, stdout=sup_log, stderr=subprocess.STDOUT, start_new_session=True)

        st = wait_for(lambda: (lambda r: r[1] if r[1].get("engine", {}).get("alive") else None)(cli_json(env, "status", "-p", "e2e")), a.timeout, 2)
        check("supervisor started an engine process; `alm status` sees it alive", st, (st or {}).get("engine"))
        if not st:
            print(open(os.path.join(root, "supervisor.out")).read()[-2000:])
            return finish(root, a)
        pid1 = st["engine"]["pid"]

        rc, rules = cli_json(env, "rule", "list", "-p", "e2e")
        n_rules = len(rules if isinstance(rules, list) else rules.get("rules", rules.get("items", [])))
        check("`alm rule list` shows the generated rules", n_rules >= 20, "%d rules (project has %s)" % (n_rules, info.get("rules")))
        def leaders():
            rc, ep = cli_json(env, "endpoint", "list", "-p", "e2e")
            gs = ep.get("groups", []) if isinstance(ep, dict) else ep
            return gs if gs and all(g.get("leader") for g in gs) else None
        gs = wait_for(leaders, 60, 2)
        check("every datasource group has a leader", gs, [(g.get("name"), g.get("leader")) for g in (gs or [])][:4])
        fired = wait_for(lambda: (lambda r: r[1] if (r[1].get("total") or 0) > 0 else None)(cli_json(env, "alert", "list", "-p", "e2e")), a.timeout, 3)
        check("alerts appear from the churning fake Prometheus", fired, "total=%s" % (fired or {}).get("total"))
        sent = wait_for(lambda: tg_count() > 0, a.timeout, 2)
        check("messages reach the (fake) Telegram", sent, "received=%s" % tg_count())

        rcv = None
        try:
            import yaml
            nc = yaml.safe_load(open(os.path.join(pdir, "notify.yml")))
            rcv = sorted(nc["receivers"])[0]
        except Exception:
            pass
        before = tg_count()
        rc, out, err = cli(env, "notify", "test", rcv or "bench", "-p", "e2e") if rcv else (1, "", "no receiver")
        check("`alm notify test` delivers a [TEST] message", rc == 0 and tg_count() > before, "rc=%s %s" % (rc, (out or err)[-120:].strip()))

        # ---- web
        web = subprocess.Popen([PY, "-m", "alm", "web", "--port", str(web_port), "-p", "e2e"], cwd=ROOT, env=env,
                               stdout=open(os.path.join(root, "web.out"), "w"), stderr=subprocess.STDOUT, start_new_session=True)
        url = "http://127.0.0.1:%d" % web_port
        up = wait_for(lambda: requests.get(url + "/api/me", timeout=2).status_code in (200, 401), 40, 1)
        check("web console is serving", up)
        s = requests.Session()
        hdr = {"Origin": url}
        r = s.post(url + "/api/login", json={"username": "admin", "password": "admin"}, headers=hdr, timeout=10)
        csrf = (r.json() or {}).get("csrf")
        check("default admin/admin logs in", r.status_code == 200 and csrf, r.status_code)
        hdr["X-ALM-CSRF"] = csrf or ""
        r = s.get(url + "/api/status", timeout=10)
        check("first login is forced to change the password (403 must_change_password)", r.status_code == 403 and "must_change" in r.text, r.status_code)
        newpw = "Correct-Horse-Battery-9"
        r = s.post(url + "/api/password", json={"old": "admin", "new": newpw}, headers=hdr, timeout=10)
        csrf = (r.json() or {}).get("csrf") or csrf
        hdr["X-ALM-CSRF"] = csrf
        check("password change accepted", r.status_code == 200, r.status_code)
        r = s.get(url + "/api/status?project=e2e", timeout=10)
        check("authenticated /api/status works", r.status_code == 200 and r.json().get("engine", {}).get("alive"), r.status_code)
        r = s.post(url + "/api/silences", json={"rule": "x", "match": {}, "until": "+1h", "reason": "csrf probe"}, headers={"Origin": "http://evil.example"}, timeout=10)
        check("cross-origin mutation is refused", r.status_code == 403, r.status_code)
        r = s.post(url + "/api/silences", json={"rule": "x", "match": {}, "until": "+1h", "reason": "no token"}, headers={"Origin": url}, timeout=10)
        check("mutation without CSRF token is refused", r.status_code == 403, r.status_code)
        r = s.get(url + "/api/notify", timeout=10)
        body = r.text
        check("API responses never contain the bot token", r.status_code == 200 and "AAFAKE" not in body and "bot_token\": \"1" not in body, r.status_code)

        # ---- edit a rule through the API; engine must hot reload it
        r = s.get(url + "/api/rules?project=e2e", timeout=10)
        lst = r.json()
        items = lst if isinstance(lst, list) else lst.get("rules", lst.get("items", []))
        rid = items[0]["id"]
        r = s.get(url + "/api/rules/%s?project=e2e" % rid, timeout=10)
        rd = r.json().get("rule") or r.json()
        rd["title"] = "E2E edited title"
        r = s.put(url + "/api/rules/%s?project=e2e" % rid, json={"rule": rd}, headers=hdr, timeout=15)
        check("rule edit through the API is accepted", r.status_code == 200, "%s %s" % (r.status_code, r.text[:160]))
        got = wait_for(lambda: "E2E edited title" in cli(env, "rule", "show", rid, "-p", "e2e")[1], 40, 2)
        check("`alm rule show` sees the edit", got)
        def cfg_events():
            j = s.get(url + "/api/events?project=e2e&limit=100&kind=config", timeout=10).json()
            items = j if isinstance(j, list) else (j.get("items") or j.get("events") or [])
            return [e for e in items if e.get("kind") == "config"]
        reloaded = wait_for(cfg_events, 40, 2)
        check("engine hot-reloaded the config (event recorded)", reloaded)

        # ---- kill -9 the engine: supervisor restarts it, state survives
        rc, st_before = cli_json(env, "status", "-p", "e2e")
        firing_before = (st_before.get("alerts") or {}).get("firing", 0)
        os.kill(pid1, signal.SIGKILL)
        new = wait_for(lambda: (lambda r: r[1]["engine"]["pid"] if r[1].get("engine", {}).get("alive") and r[1]["engine"]["pid"] != pid1 else None)(cli_json(env, "status", "-p", "e2e")), 90, 2)
        check("supervisor restarted the killed engine (new pid)", new, "old %s -> new %s" % (pid1, new))
        time.sleep(3 * interval)
        rc, st_after = cli_json(env, "status", "-p", "e2e")
        firing_after = (st_after.get("alerts") or {}).get("firing", 0)
        check("alert state survived the restart (firing count kept)", firing_after >= max(1, int(0.8 * firing_before)), "%s -> %s" % (firing_before, firing_after))

        # ---- orderly shutdown
        os.killpg(sup.pid, signal.SIGTERM)
        gone = wait_for(lambda: sup.poll() is not None, 40, 1)
        check("SIGTERM stops the supervisor", gone)
        left = subprocess.run(["pgrep", "-f", "alm engine run -p e2e"], capture_output=True, text=True).stdout.split()
        check("no engine process is left behind", not left, left)
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("script ran without an unexpected exception", False, repr(e))
    finally:
        for p in (web, sup):
            if p is not None and p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except OSError:
                    pass
        procs.stop()
    return finish(root, a)


def finish(root, a):
    fails = [r for r in RESULTS if not r[1]]
    print("\n== e2e: %d checks, %d passed, %d failed ==" % (len(RESULTS), len(RESULTS) - len(fails), len(fails)))
    if fails:
        for n, _, d in fails:
            print("  FAILED:", n, d)
        for fn in ("supervisor.out", "web.out"):
            p = os.path.join(root, fn)
            if os.path.exists(p):
                print("--- tail of %s ---" % fn)
                print(open(p).read()[-1500:])
    if not a.keep and not fails:
        shutil.rmtree(root, ignore_errors=True)
    else:
        print("workdir kept:", root)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
