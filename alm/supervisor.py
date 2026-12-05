"""Supervisor: one `python -m alm engine run -p NAME` child per enabled project.

* hot reload of projects.yml (start newly enabled, stop disabled projects);
* a dead child is restarted with backoff 5 s .. 60 s (reset after it ran stably for 120 s);
* a HUNG child (state-db heartbeat older than max(120 s, 5 x interval), after a start grace) is killed and restarted;
* SIGTERM/SIGINT -> SIGTERM to every child, SIGKILL after 15 s;
* heartbeat JSON next to the databases (db/supervisor.json) every loop.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import time
from typing import Any, Callable, Dict, List, Optional

from . import paths, projects as projmod
from . import config as cfgmod
from .db import Db
from .util import atomic_write

LOG = logging.getLogger("alm.supervisor")
BACKOFF_MIN = 5.0
BACKOFF_MAX = 60.0
STABLE_AFTER = 120.0
KILL_AFTER = 15.0
HUNG_MIN = 120.0
START_GRACE = 90.0
TICK = 1.0


class Child(object):
    def __init__(self, name):
        self.name = name
        self.proc: Optional[subprocess.Popen] = None
        self.started = 0.0
        self.restarts = 0
        self.backoff = BACKOFF_MIN
        self.next_start = 0.0
        self.last_exit: Optional[int] = None
        self.killing_since = 0.0


def default_spawn(name, base, config_dir):
    cmd = [sys.executable, "-m", "alm", "-p", name, "engine", "run"]
    if config_dir:
        cmd[3:3] = ["-c", config_dir]
    env = dict(os.environ)
    env["ALM_HOME"] = base
    env["PYTHONPATH"] = os.pathsep.join([paths._pkg_parent()] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    return subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL)


class Supervisor(object):
    def __init__(self, base=None, config_dir=None, spawn: Optional[Callable] = None, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, hb_reader: Optional[Callable] = None):
        self.base = paths.base(base)
        self.config_dir = config_dir
        self.pfile = paths.projects_file(self.base, config_dir)
        self.spawn = spawn or (lambda name: default_spawn(name, self.base, self.config_dir))
        self.clock, self.sleep = clock, sleep
        self.hb_reader = hb_reader or self._read_heartbeat
        self.children: Dict[str, Child] = {}
        self.stopping = False
        self.started = clock()
        self.hb_path = os.path.join(paths.run_dir(self.base), "supervisor.json")

    # ---- heartbeat of an engine (age in seconds, interval) or None when unknown
    def _read_heartbeat(self, name):
        try:
            pd = projmod.project_dir(name, self.pfile)
            proj = cfgmod.load_project(pd)
            dbf = paths.db_path(name, proj.settings, self.base)
            if not os.path.exists(dbf):
                return None
            db = Db(dbf, readonly=True)
            try:
                hb = db.get_meta("heartbeat")
            finally:
                db.close()
            if not hb:
                return None
            return max(0.0, self.clock() - float(hb)), float(proj.settings.get("interval") or 30)
        except Exception:
            return None

    def wanted(self) -> List[str]:
        try:
            return projmod.enabled(self.pfile)
        except Exception as e:
            LOG.error("cannot read %s: %s (keeping the current children)", self.pfile, e)
            return list(self.children)

    # ---- one supervision step (testable without real time)
    def step(self) -> None:
        now = self.clock()
        want = self.wanted()
        for name in want:
            self.children.setdefault(name, Child(name))
        for name, ch in list(self.children.items()):
            if name not in want:
                self._terminate(ch, now)
                if ch.proc is not None and ch.proc.poll() is None and ch.killing_since and now - ch.killing_since > KILL_AFTER:
                    self._kill(ch)
                if ch.proc is None or ch.proc.poll() is not None:
                    del self.children[name]
                continue
            p = ch.proc
            if p is not None:
                rc = p.poll()
                if rc is not None:
                    ch.last_exit = rc
                    ch.proc = None
                    ran = now - ch.started
                    if ran >= STABLE_AFTER:
                        ch.backoff = BACKOFF_MIN
                    wait = ch.backoff
                    ch.backoff = min(ch.backoff * 2, BACKOFF_MAX)
                    ch.next_start = now + wait
                    LOG.warning("engine %s exited with %s after %ds; restart in %ds", name, rc, ran, wait)
                elif ch.killing_since:
                    if now - ch.killing_since > KILL_AFTER:
                        self._kill(ch)
                elif now - ch.started > START_GRACE:
                    hb = self.hb_reader(name)
                    if hb is not None and hb[0] > max(HUNG_MIN, 5 * hb[1]):
                        LOG.error("engine %s looks hung (heartbeat %ds old); restarting", name, hb[0])
                        self._terminate(ch, now)
            if ch.proc is None and not self.stopping and now >= ch.next_start:
                try:
                    ch.proc = self.spawn(name)
                    ch.started = now
                    ch.restarts += 1
                    ch.killing_since = 0.0
                    LOG.info("engine %s started (pid %s)", name, getattr(ch.proc, "pid", "?"))
                except Exception as e:
                    ch.next_start = now + ch.backoff
                    ch.backoff = min(ch.backoff * 2, BACKOFF_MAX)
                    LOG.error("cannot start engine %s: %s", name, e)
        self.write_heartbeat(now)

    def _terminate(self, ch, now):
        p = ch.proc
        if p is None or p.poll() is not None:
            ch.proc = None
            return
        if not ch.killing_since:
            ch.killing_since = now
            try:
                p.terminate()
            except OSError:
                pass

    def _kill(self, ch):
        p = ch.proc
        if p is not None:
            try:
                p.kill()
            except OSError:
                pass

    def write_heartbeat(self, now=None):
        now = now or self.clock()
        doc = {"ts": now, "pid": os.getpid(), "started": self.started, "children": {
            n: {"pid": getattr(c.proc, "pid", None) if c.proc is not None and c.proc.poll() is None else None,
                "restarts": c.restarts, "last_exit": c.last_exit, "started": c.started} for n, c in self.children.items()}}
        try:
            atomic_write(self.hb_path, json.dumps(doc))
        except OSError as e:
            LOG.warning("cannot write heartbeat %s: %s", self.hb_path, e)

    def stop_all(self):
        """SIGTERM to every child, SIGKILL after KILL_AFTER seconds."""
        self.stopping = True
        t0 = self.clock()
        for ch in self.children.values():
            self._terminate(ch, t0)
        while any(c.proc is not None and c.proc.poll() is None for c in self.children.values()):
            if self.clock() - t0 > KILL_AFTER:
                for c in self.children.values():
                    if c.proc is not None and c.proc.poll() is None:
                        LOG.error("engine %s did not stop in %ds; killing", c.name, KILL_AFTER)
                        self._kill(c)
                        try:
                            c.proc.wait(5)
                        except Exception:
                            pass
                break
            self.sleep(0.2)
        self.write_heartbeat()

    def run_forever(self):
        def stop(signum, frame):
            self.stopping = True
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        LOG.info("supervisor started (pid %d), projects file %s", os.getpid(), self.pfile)
        while not self.stopping:
            try:
                self.step()
            except Exception:
                LOG.exception("supervisor step failed")
            for _ in range(int(TICK * 5)):
                if self.stopping:
                    break
                self.sleep(TICK / 5)
        LOG.info("supervisor stopping")
        self.stop_all()
