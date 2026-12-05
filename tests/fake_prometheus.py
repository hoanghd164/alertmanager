"""Tiny in-process fake Prometheus (http.server) for datasource tests.

Endpoints: /-/ready, /api/v1/query, /api/v1/targets, /api/v1/status/buildinfo.
Scriptable: per-query results/errors, ready status, global failure mode, optional real delay.
Keep-alive is honoured (HTTP/1.1); stop() also drops open connections so the replica looks dead.
"""
from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


def vec(*items):
    """vec(({'a': 'b'}, 1.0), ...) -> Prometheus vector result list (values as strings)."""
    return [{"metric": dict(m), "value": [1.0, str(v)]} for m, v in items]


class FakePrometheus(object):
    def __init__(self):
        self.ready_status = 200
        self.results = {}        # query -> list (vector result) | callable(query)->list
        self.errors = {}         # query -> (status, body dict)
        self.default_empty = True  # unknown query -> empty vector
        self.fail_status = None  # if set, every request answers this status
        self.delay = 0.0         # real seconds slept before answering (use sparingly)
        self.targets = [{"labels": {"job": "ceph"}, "health": "up"}]
        self.log = []            # (path, query) tuples
        self.raw = {}            # query -> raw body bytes (200) for odd payloads
        self._srv = None
        self._thread = None
        self._conns = set()
        self._lock = threading.Lock()
        self.port = 0

    @property
    def addr(self):
        return "127.0.0.1:%d" % self.port

    def set_result(self, query, series):
        self.results[query] = series

    def queries(self):
        return [q for p, q in self.log if p == "/api/v1/query"]

    def start(self):
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self):
                BaseHTTPRequestHandler.setup(self)
                with outer._lock:
                    outer._conns.add(self.request)

            def finish(self):
                with outer._lock:
                    outer._conns.discard(self.request)
                BaseHTTPRequestHandler.finish(self)

            def log_message(self, *a):
                pass

            def _send(self, status, body):
                b = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                u = urlparse(self.path)
                qs = parse_qs(u.query)
                q = (qs.get("query") or [""])[0]
                with outer._lock:
                    outer.log.append((u.path, q))
                if outer.delay:
                    time.sleep(outer.delay)
                if outer.fail_status:
                    return self._send(outer.fail_status, {"status": "error", "error": "scripted failure"})
                if u.path == "/-/ready":
                    return self._send(outer.ready_status, b"Prometheus is Ready.\n")
                if u.path == "/api/v1/status/buildinfo":
                    return self._send(200, {"status": "success", "data": {"version": "2.45.0"}})
                if u.path == "/api/v1/targets":
                    return self._send(200, {"status": "success", "data": {"activeTargets": outer.targets}})
                if u.path == "/api/v1/query":
                    if q in outer.raw:
                        return self._send(200, outer.raw[q])
                    if q in outer.errors:
                        st, body = outer.errors[q]
                        return self._send(st, body)
                    if q == "1":
                        res = vec(({}, 1))
                    elif q in outer.results:
                        r = outer.results[q]
                        res = r(q) if callable(r) else r
                    elif outer.default_empty:
                        res = []
                    else:
                        return self._send(400, {"status": "error", "errorType": "bad_data", "error": "unknown"})
                    return self._send(200, {"status": "success", "data": {"resultType": "vector", "result": res}})
                self._send(404, {"status": "error", "error": "not found"})

        class Srv(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._srv = Srv(("127.0.0.1", self.port), H)
        self.port = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        if self._srv is None:
            return
        self._srv.shutdown()
        self._srv.server_close()
        with self._lock:
            conns = list(self._conns)
        for c in conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self._srv = None
