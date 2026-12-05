#!/usr/bin/env python3
"""
Test Lab runner: executes one scenario against the real engine (run.py) with the mock
Prometheus, fully isolated from production (own process, temp DB, Telegram intercepted),
and streams JSON lines so web.py can show progress tick by tick.

  --presets           list the built-in scenarios (the cases of demo/test_rules.py)
  --case N            run built-in scenario N, report PASS/FAIL against its expectations
  --spec spec.json    run a custom scenario:
        {"title": "...",            rule title (from the project's rules), or
         "rule": {...v2 rule...},   an ad-hoc rule (normalized with the project defaults)
         "match": "#1",             optional, picks an internal rule of a split v2 rule
         "series": [{"labels": {...}, "values": [50, 95, null, ...]}],   null = absent
         "down": [4, 5],            ticks where the datasource answers 503
         "restart_at": 4,           simulate a run.py restart before this tick
         "override": {"verify": 2, "silence_existing": false, "notify_band_change": "both"},
         "tick_ms": 300}            pause between ticks (so the UI can animate)
  --suite             run demo/test_rules.py and stream PASS/FAIL per case

Output: one JSON object per line
  {"type":"start","ticks":N,"rule":{...}}
  {"type":"tick","tick":i,"values":{"<series>":v},"down":bool,"restart":bool,"messages":[{"severity","text","topic"}]}
  {"type":"done","status":"PASS|FAIL|RUN","expected":[...],"got":[...]}
  {"type":"error","error":"..."}
"""
import os
import sys
import json
import copy
import time
import socket
import argparse
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def series_name(labels):
    return ", ".join(f"{k}={v}" for k, v in labels.items()) or "value"


def rule_summary(rule):
    return {
        "title": rule["title"], "key": rule.get("_key"), "query": rule["query"],
        "compare": rule["compare"], "verify": rule["msg"]["verify"],
        "thresholds": [list(d.items())[0] for d in rule["values"].get("threshold_warn", [])],
        "levels": rule.get("levels_map") or {},
        "silence_existing": rule["msg"].get("silence_existing"),
        "notify_band_change": rule["msg"].get("notify_band_change"),
    }


def pick_internal_rule(T, rules, title, series):
    """A v2 rule with `overrides` is several internal rules (title#0, #1, ...). Pick the one that
    owns the labels of the first series; fall back to the base rule."""
    hits = [r for r in rules if r["title"] == title]
    if len(hits) <= 1:
        return None
    labels = series[0]["labels"]
    for r in hits:
        if T.run._series_selected(labels, {"series_match": r.get("series_match"),
                                           "series_exclude": r.get("series_exclude")}):
            return r.get("_key")
    return hits[0].get("_key")


def run_timeline(T, case, rules, ds, port, tick_ms=0):
    """Same loop as test_rules.run_case, but emitting JSON per tick."""
    run = T.run
    rule = copy.deepcopy(T.find_rule(rules, case.title, case.match))
    rule["msg"].update(case.override)
    with open(run.DB_FILE_PATH, "w") as f:
        json.dump([], f)
    T.admin(port, "/admin/clear")
    run.BASELINE_DONE.clear()
    emit({"type": "start", "ticks": case.ticks, "rule": rule_summary(rule),
          "series": [series_name(s["labels"]) for s in case.series]})

    got = []
    for tick in range(1, case.ticks + 1):
        restart = case.restart_at == tick
        if restart:
            run.prune_stale_entries([rule], ds)
            run.BASELINE_DONE.clear()
            run.count = 0
        down = tick in case.down
        T.admin(port, "/admin/down" if down else "/admin/up")
        series = [{"labels": s["labels"], "value": case.value_at(s, tick)}
                  for s in case.series if case.value_at(s, tick) is not None]
        T.admin(port, "/admin/set", {"query": rule["query"], "series": series})

        T.SENT.clear()
        run.run_alertmanager(ds, [rule], True)
        run.count += 1

        msgs = [{"severity": T.severity_of(m["text"]), "text": m["text"], "topic": m["topic"],
                 "message": T.message_of(m["text"])} for m in T.SENT]
        got += [(tick, m["severity"], m["text"]) for m in msgs]
        emit({"type": "tick", "tick": tick, "down": down, "restart": restart,
              "values": {series_name(s["labels"]): case.value_at(s, tick) for s in case.series},
              "messages": msgs})
        if tick_ms:
            time.sleep(tick_ms / 1000.0)

    if case.expect:
        ok = len(got) == len(case.expect) and all(
            g[0] == e[0] and g[1].startswith(e[1]) and e[2] in g[2] for g, e in zip(got, case.expect))
        status = "PASS" if ok else "FAIL"
    else:
        status = "RUN"
    emit({"type": "done", "status": status,
          "expected": [list(e) for e in case.expect],
          "got": [[g[0], g[1], T.message_of(g[2])] for g in got]})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--presets", action="store_true")
    ap.add_argument("--case", type=int)
    ap.add_argument("--spec")
    ap.add_argument("--suite", action="store_true")
    ap.add_argument("--project", default="test")
    a = ap.parse_args()

    if a.suite:
        proc = subprocess.Popen([sys.executable, os.path.join(HERE, "test_rules.py"), "--port", str(free_port())],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        import re
        for line in proc.stdout:
            line = re.sub(r"\x1b\[[0-9;]*m", "", line.rstrip("\n"))
            m = re.match(r"^\[(PASS|FAIL|KNOWN|FIXED)\s*\] (.*)$", line)
            if m:
                emit({"type": "case", "status": m.group(1), "name": m.group(2)})
            elif line.strip():
                emit({"type": "log", "line": line})
        proc.wait()
        emit({"type": "done", "status": "PASS" if proc.returncode == 0 else "FAIL"})
        return

    import test_rules as T
    T.PROJECT = a.project

    if a.presets:
        out = []
        for i, c in enumerate(T.CASES):
            out.append({"index": i, "name": c.name, "title": c.title, "match": c.match,
                        "series": [{"labels": s["labels"], "values": s["values"]} for s in c.series],
                        "down": sorted(c.down), "restart_at": c.restart_at, "override": c.override,
                        "expect": [list(e) for e in c.expect], "ticks": c.ticks})
        emit({"type": "presets", "presets": out})
        return

    port = free_port()
    srv = T.mock_prometheus.start_server(port=port, quiet=True)
    try:
        rules, ds = T.setup_engine(port)
        tick_ms = 0
        if a.spec is not None:
            spec = json.load(open(a.spec)) if os.path.exists(a.spec) else json.loads(a.spec)
            tick_ms = int(spec.get("tick_ms", 0))
            if spec.get("rule"):
                import rulefmt
                defaults = (T.run.config.get("default") or {}).get("rule_defaults") or {}
                extra = rulefmt.normalize_rules([spec["rule"]], defaults)
                # replace rules sharing the ad-hoc title so find_rule is unambiguous
                rules = [r for r in rules if r["title"] != extra[0]["title"]] + extra
                title = extra[0]["title"]
            else:
                title = spec["title"]
            series = [T.S(s.get("labels") or {}, s.get("values") or []) for s in spec.get("series") or []]
            if not series:
                raise ValueError("spec needs at least one series")
            match = spec.get("match") or pick_internal_rule(T, rules, title, series)
            case = T.Case("custom", title, series, [], match=match, down=spec.get("down") or (),
                          restart_at=spec.get("restart_at"), override=spec.get("override") or {})
        elif a.case is not None:
            case = T.CASES[a.case]
            tick_ms = 150
        else:
            raise ValueError("nothing to run")
        run_timeline(T, case, rules, ds, port, tick_ms)
    except Exception as e:
        emit({"type": "error", "error": f"{type(e).__name__}: {e}"})
        sys.exit(1)
    finally:
        srv.shutdown()


if __name__ == "__main__":
    main()
