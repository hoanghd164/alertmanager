"""Lean fake Telegram Bot API: counts and discards messages. GET /__stats -> counters + own CPU."""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time

import leanhttp


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    a = ap.parse_args(argv)
    st = {"messages": 0, "bytes": 0, "other": 0}
    ok = leanhttp.response(200, b'{"ok":true,"result":{"message_id":1}}')

    def app(method, path, body):
        if path == "/__stats":
            u, s = leanhttp.cpu_seconds()
            return leanhttp.response(200, json.dumps(dict(st, pid=os.getpid(), cpu_user=u, cpu_sys=s)).encode())
        if method == "POST" and path.endswith("/sendMessage"):
            st["messages"] += 1
            st["bytes"] += len(body)
        else:
            st["other"] += 1
        return ok

    srv = leanhttp.Server(("127.0.0.1", a.port), app)
    leanhttp.watch_parent()
    signal.signal(signal.SIGTERM, lambda *x: os._exit(0))
    srv.serve_background()
    print("READY %d" % a.port, flush=True)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
