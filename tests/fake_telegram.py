"""In-process fake Telegram Bot API (http.server on 127.0.0.1) recording requests, with fault injection."""
from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeTelegram(object):
    """script: list of actions consumed one per sendMessage request (default: ok).
    Actions: 'ok', ('429', retry_after), ('400', description), ('500',), ('401',), ('slow', seconds), ('drop',)."""

    def __init__(self):
        self.requests = []       # dicts: path, method, body, ts
        self.script = []
        self._lock = threading.Lock()
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                with outer._lock:
                    outer.requests.append({"path": self.path, "method": "GET", "body": None})
                if self.path.endswith("/getMe"):
                    self._reply(200, {"ok": True, "result": {"username": "fake_bot"}})
                else:
                    self._reply(404, {"ok": False, "description": "Not Found"})

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(n)
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = None
                with outer._lock:
                    outer.requests.append({"path": self.path, "method": "POST", "body": body, "ts": time.time()})
                    act = outer.script.pop(0) if outer.script else "ok"
                if isinstance(act, str):
                    act = (act,)
                kind = act[0]
                if kind == "slow":
                    time.sleep(act[1])
                    kind = "ok"
                if kind == "drop":
                    try:
                        self.request.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    self.close_connection = True
                    return
                if kind == "429":
                    self._reply(429, {"ok": False, "error_code": 429, "description": "Too Many Requests: retry after %s" % act[1],
                                      "parameters": {"retry_after": act[1]}})
                elif kind == "400":
                    self._reply(400, {"ok": False, "error_code": 400, "description": act[1] if len(act) > 1 else "Bad Request"})
                elif kind == "401":
                    self._reply(401, {"ok": False, "error_code": 401, "description": "Unauthorized"})
                elif kind == "500":
                    self._reply(500, {"ok": False, "error_code": 500, "description": "Internal Server Error"})
                else:
                    self._reply(200, {"ok": True, "result": {"message_id": len(outer.requests)}})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = "http://127.0.0.1:%d" % self.port
        self.thread = threading.Thread(target=lambda: self.httpd.serve_forever(poll_interval=0.01), daemon=True)
        self.thread.start()

    def sends(self):
        return [r for r in self.requests if r["method"] == "POST"]

    def texts(self):
        return [r["body"]["text"] for r in self.sends() if r["body"]]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
