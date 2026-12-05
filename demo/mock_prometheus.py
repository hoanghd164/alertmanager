#!/usr/bin/env python3
"""
Mock Prometheus HTTP API for local demo/testing of run.py (no real Prometheus needed).

It does NOT evaluate PromQL. Each query string (whitespace-normalized) is mapped to a
fixed list of series you define, so run.py gets exactly the vector you want back.

Endpoints (Prometheus-compatible):
  GET/POST /api/v1/query?query=...   -> {"status":"success","data":{"resultType":"vector","result":[...]}}
  GET      /api/v1/targets            -> fake targets list (for tool.py targets)
  GET      /-/healthy                 -> 200

Admin endpoints (to drive the demo):
  POST /admin/set    {"query": "...", "series": [{"labels": {...}, "value": 1}, ...]}
                     "series": [] means the query returns an empty vector (series absent)
  POST /admin/error  {"query": "...", "code": 400}   answer that query with an HTTP error (bad PromQL)
  POST /admin/clear  remove all series
  POST /admin/down   make /api/v1/* return HTTP 503 (simulate datasource unreachable)
  POST /admin/up     back to normal
  GET  /admin/state  dump current state

Scenario file (optional, --scenario): values change step by step over time, e.g.

  step_seconds: 10            # each value in "values" lasts this long
  loop: false                 # true = start over after the last value (endless alerts)
  series:
    - query: service_status
      labels: {instance: node1, service: nginx}
      values: [1, 0, 0, 0, 1]  # null = series absent at that step

Usage:
  python3 demo/mock_prometheus.py --port 9090
  python3 demo/mock_prometheus.py --port 9090 --scenario demo/scenario.yml
"""
import re
import sys
import json
import time
import argparse
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def norm_query(q):
    """Collapse whitespace so multi-line YAML queries match regardless of indentation."""
    return re.sub(r"\s+", " ", str(q or "")).strip()


class MockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.static = {}      # norm_query -> [ {labels, value} ]
        self.errors = {}      # norm_query -> HTTP code to answer with (bad PromQL simulation)
        self.scenario = []    # [ {query, labels, values} ]
        self.step_seconds = 10
        self.loop = False     # False: play the values once, then hold the last one
        self.started = time.time()
        self.down = False

    def set_series(self, query, series):
        with self.lock:
            self.static[norm_query(query)] = list(series or [])

    def clear(self):
        with self.lock:
            self.static.clear()
            self.errors.clear()
            self.scenario = []
            self.down = False

    def set_error(self, query, code):
        with self.lock:
            if code:
                self.errors[norm_query(query)] = int(code)
            else:
                self.errors.pop(norm_query(query), None)

    def error_for(self, query):
        with self.lock:
            return self.errors.get(norm_query(query))

    def load_scenario(self, doc):
        with self.lock:
            self.step_seconds = float(doc.get("step_seconds", 10))
            self.loop = bool(doc.get("loop", False))
            self.scenario = list(doc.get("series", []) or [])
            self.started = time.time()

    def current_step(self):
        return int((time.time() - self.started) // self.step_seconds)

    def lookup(self, query):
        key = norm_query(query)
        now = time.time()
        out = []
        with self.lock:
            for s in self.static.get(key, []):
                if s.get("value") is not None:
                    out.append(_vector_item(query, s.get("labels"), s["value"], now))
            step = self.current_step()
            for s in self.scenario:
                if norm_query(s.get("query")) != key:
                    continue
                values = s.get("values") or []
                if not values:
                    continue
                v = values[step % len(values)] if self.loop else values[min(step, len(values) - 1)]
                if v is not None:
                    out.append(_vector_item(query, s.get("labels"), v, now))
        return out

    def dump(self):
        with self.lock:
            return {
                "down": self.down,
                "step": self.current_step() if self.scenario else None,
                "step_seconds": self.step_seconds,
                "static": self.static,
                "scenario": self.scenario,
            }


def _vector_item(query, labels, value, ts):
    metric = dict(labels or {})
    # Bare metric-name queries get __name__ like real Prometheus; expressions do not.
    if re.fullmatch(r"[a-zA-Z_:][a-zA-Z0-9_:]*(\{.*\})?", norm_query(query)):
        metric.setdefault("__name__", norm_query(query).split("{", 1)[0])
    return {"metric": metric, "value": [ts, str(value)]}


STATE = MockState()


class Handler(BaseHTTPRequestHandler):
    server_version = "MockPrometheus/1.0"
    quiet = False

    def log_message(self, fmt, *args):
        if not self.quiet:
            sys.stderr.write("[mock-prom] " + (fmt % args) + "\n")

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _params(self):
        parsed = urllib.parse.urlparse(self.path)
        params = dict(urllib.parse.parse_qsl(parsed.query))
        body = b""
        if self.command == "POST":
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            ctype = self.headers.get("Content-Type", "")
            if "application/x-www-form-urlencoded" in ctype:
                params.update(dict(urllib.parse.parse_qsl(body.decode("utf-8"))))
        return parsed.path, params, body

    def _route(self):
        path, params, body = self._params()

        if path == "/-/healthy":
            return self._send(200, {"status": "ok"})

        if path.startswith("/api/v1/") and STATE.down:
            return self._send(503, {"status": "error", "error": "mock datasource is down"})

        if path == "/api/v1/query":
            q = params.get("query", "")
            code = STATE.error_for(q)
            if code:
                return self._send(code, {"status": "error", "errorType": "bad_data",
                                         "error": "parse error: mock rejected this query"})
            return self._send(200, {
                "status": "success",
                "data": {"resultType": "vector", "result": STATE.lookup(q)},
            })

        if path == "/api/v1/targets":
            return self._send(200, {"status": "success", "data": {"activeTargets": [{
                "labels": {"job": "mock", "instance": "127.0.0.1:9100"},
                "scrapeUrl": "http://127.0.0.1:9100/metrics",
                "health": "up", "lastError": "", "lastScrape": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }], "droppedTargets": []}})

        if path == "/admin/set" and self.command == "POST":
            doc = json.loads(body or b"{}")
            STATE.set_series(doc.get("query"), doc.get("series"))
            return self._send(200, {"ok": True})
        if path == "/admin/error" and self.command == "POST":
            doc = json.loads(body or b"{}")
            STATE.set_error(doc.get("query"), doc.get("code", 400))
            return self._send(200, {"ok": True})
        if path == "/admin/clear" and self.command == "POST":
            STATE.clear()
            return self._send(200, {"ok": True})
        if path == "/admin/down" and self.command == "POST":
            STATE.down = True
            return self._send(200, {"ok": True, "down": True})
        if path == "/admin/up" and self.command == "POST":
            STATE.down = False
            return self._send(200, {"ok": True, "down": False})
        if path == "/admin/state":
            return self._send(200, STATE.dump())

        return self._send(404, {"status": "error", "error": f"unknown path {path}"})

    do_GET = _route
    do_POST = _route


def start_server(host="127.0.0.1", port=9090, quiet=True):
    """Start in a background thread (used by test_rules.py). Returns the server."""
    Handler.quiet = quiet
    srv = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Mock Prometheus /api/v1/query for alertmanager demo")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9090)
    ap.add_argument("--scenario", help="YAML scenario file (values change over time)")
    ap.add_argument("--quiet", action="store_true", help="Do not log every request")
    a = ap.parse_args()

    if a.scenario:
        import yaml
        with open(a.scenario) as f:
            STATE.load_scenario(yaml.safe_load(f) or {})
        print(f"[mock-prom] scenario loaded: {len(STATE.scenario)} series, step={STATE.step_seconds}s")

    Handler.quiet = a.quiet
    print(f"[mock-prom] listening on http://{a.host}:{a.port}  (Ctrl+C to stop)")
    try:
        ThreadingHTTPServer((a.host, a.port), Handler).serve_forever()
    except KeyboardInterrupt:
        pass
