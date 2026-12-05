"""Lean keep-alive HTTP/1.1 server used by the bench fakes.

No email-style header parsing, one sendall() per response; the app is a plain function
app(method, path, body) -> full response bytes (status line + headers + body).
"""
from __future__ import annotations

import os
import resource
import socket
import socketserver
import threading
import time

_STATUS = {200: b"OK", 404: b"Not Found", 500: b"Internal Server Error", 503: b"Service Unavailable"}


def response(status, body, ctype=b"application/json"):
    return b"HTTP/1.1 %d %s\r\nContent-Type: %s\r\nContent-Length: %d\r\n\r\n%s" % (
        status, _STATUS.get(status, b"Error"), ctype, len(body), body)


class _Handler(socketserver.StreamRequestHandler):
    rbufsize = 65536
    wbufsize = 0

    def setup(self):
        socketserver.StreamRequestHandler.setup(self)
        try:
            self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

    def handle(self):
        rf, sock, app = self.rfile, self.request, self.server.app
        while True:
            try:
                line = rf.readline(65537)
                if not line:
                    return
                parts = line.split()
                if len(parts) < 2:
                    return
                clen, close = 0, False
                while True:
                    h = rf.readline(65537)
                    if h in (b"\r\n", b"\n", b""):
                        break
                    hl = h[:16].lower()
                    if hl.startswith(b"content-length:"):
                        clen = int(h[15:])
                    elif hl.startswith(b"connection:") and b"close" in h.lower():
                        close = True
                body = rf.read(clen) if clen else b""
                try:
                    resp = app(parts[0].decode("latin-1"), parts[1].decode("latin-1"), body)
                except Exception:
                    resp = response(500, b'{"status":"error"}')
                sock.sendall(resp)
                if close:
                    return
            except (OSError, ValueError):
                return


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 512

    def __init__(self, addr, app):
        self.app = app
        socketserver.ThreadingTCPServer.__init__(self, addr, _Handler)

    def serve_background(self):
        t = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
        t.start()
        return t


def cpu_seconds():
    r = resource.getrusage(resource.RUSAGE_SELF)
    return r.ru_utime, r.ru_stime


def watch_parent(interval=1.0):
    """Exit when the parent process dies (so a crashed bench never leaves fakes behind)."""
    ppid = os.getppid()

    def run():
        while True:
            time.sleep(interval)
            if os.getppid() != ppid:
                os._exit(0)
    threading.Thread(target=run, daemon=True).start()
