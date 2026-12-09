"""Supervisor: one `python -m alm engine run -p NAME` child per enabled project.

* hot reload of projects.yml (start newly enabled, stop disabled projects);
* a dead child is restarted with backoff 5 s .. 60 s (reset after it ran stably for 120 s);
* a HUNG child (state-db heartbeat OF THE CURRENT RUN older than max(120 s, 5 x interval), after a start grace; a child that
  never writes a heartbeat within START_DEADLINE is hung too) is killed and restarted; checked every HB_CHECK_EVERY seconds;
* a project is stopped only after it was absent/disabled on continuously for STOP_CONFIRM_SECONDS (a truncated file must not
  stop every engine); an engine that exits with EXIT_ENGINE_LOCKED (another engine owns the project) is retried only slowly;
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
KILL_AFTER = 25.0                     # an engine may finish its tick and flush the notifier (about 12 s) before SIGKILL; systemd waits 30 s
HUNG_MIN = 120.0
START_GRACE = 90.0
TICK = 1.0
HB_CHECK_EVERY = 10.0
START_DEADLINE = 300.0
STOP_CONFIRM_SECONDS = 10.0        # a project must be absent/disabled in projects.yml for this long before its engine is stopped
LOCKED_BACKOFF = 30.0              # short: an orphan engine holding the lock may die any time; re-check often, log once
UNKNOWN = object()                 # hb_reader result: the heartbeat could not be read at all (no verdict, never a kill reason)
EXIT_ENGINE_LOCKED = 75            # keep in sync with alm.runtime.EXIT_ENGINE_LOCKED


class Child(object):
    def __init__(self, name):
        self.name = name
        self.proc: Optional[subprocess.Popen] = None
        self.started = 0.0
        self.started_mono = 0.0
        self.restarts = 0
        self.backoff = BACKOFF_MIN
        self.next_start = 0.0
        self.last_exit: Optional[int] = None
        self.killing_since = 0.0
        self.next_hb_check = 0.0
        self.absent_reads = 0
        self.absent_since = 0.0
        self.hb_unknown: Optional[str] = None   # last heartbeat-read error (None = the reader works)
        self.last_good_hb = 0.0     # last time the heartbeat reader gave a verdict (not UNKNOWN)
        self.locked_logged = False


def default_spawn(name, base, config_dir):
    cmd = [sys.executable, "-m", "alm", "-p", name, "engine", "run"]
    if config_dir:
        cmd[3:3] = ["-c", config_dir]
    env = dict(os.environ)
    env["ALM_HOME"] = base
    if config_dir:
        env["ALM_CONFIG"] = os.path.abspath(config_dir)      # the child resolves project_name() exactly like the supervisor
    env["PYTHONPATH"] = os.pathsep.join([paths._pkg_parent()] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    return subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL)


class Supervisor(object):
    def __init__(self, base=None, config_dir=None, spawn: Optional[Callable] = None, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, hb_reader: Optional[Callable] = None,
                 mono: Optional[Callable[[], float]] = None):
        self.base = paths.base(base)
        self.config_dir = config_dir
        self.pfile = paths.projects_file(self.base, config_dir)
        self.spawn = spawn or (lambda name: default_spawn(name, self.base, self.config_dir))
        self.clock, self.sleep = clock, sleep
        self.mono = mono or (time.monotonic if clock is time.time else clock)      # tests pass one fake clock for both
        self.hb_reader = hb_reader or self._read_heartbeat
        self.children: Dict[str, Child] = {}
        self.stopping = False
        self.started = clock()
        self.hb_path = os.path.join(paths.run_dir(self.base), "supervisor.json")
        self._interval_cache: Dict[str, Any] = {}     # name -> (config signature, interval)
        self._last_want_err = None
        self._last_cfg_err: Dict[str, str] = {}
        self._pfile_missing_logged = False
        self.hb_errors: Dict[str, str] = {}           # name -> last heartbeat-read error
        self._last_hb_err: Dict[str, str] = {}

    # ---- heartbeat of an engine (age in seconds, interval) or None when unknown
    def _read_heartbeat(self, name):
        try:
            pd = projmod.project_dir(name, self.pfile)
            mf = os.path.join(pd, "main.yml")
            try:
                st = os.stat(mf)
                sig = (st.st_mtime_ns, st.st_size)
            except OSError:
                sig = None
            c = self._interval_cache.get(name)
            if c is None or sig is None or c[0] != sig:
                try:
                    proj = cfgmod.load_project(pd)
                    c = (sig, float(proj.settings.get("interval") or 30), paths.db_path(proj.ident or name, proj.settings, self.base))
                    self._last_cfg_err.pop(name, None)
                except Exception as e:
                    # A broken config must not hide a healthy engine (it keeps running on its old config): reuse the cached
                    # interval / DB path, else the defaults, and still read the heartbeat from the DB.
                    msg = str(e)
                    if self._last_cfg_err.get(name) != msg:
                        self._last_cfg_err[name] = msg
                        LOG.error("project %s: config cannot be loaded (%s); heartbeat check uses the %s settings", name, msg,
                                  "last good" if c is not None else "default")
                    if c is None:
                        c = (None, 30.0, paths.db_path(paths.project_name(pd), None, self.base))
                    # not cached: the next read retries the load (a fixed file is picked up at once)
                else:
                    self._interval_cache[name] = c
            dbf = c[2]
            if not os.path.exists(dbf):
                return None
            db = Db(dbf, readonly=True)
            try:
                hb = db.get_meta("heartbeat")
            finally:
                db.close()
            if not hb:
                return None
            return max(0.0, self.clock() - float(hb)), c[1]
        except Exception as e:
            self.hb_errors[name] = "%s: %s" % (type(e).__name__, e)
            return UNKNOWN

    def wanted(self) -> List[str]:
        try:
            if not os.path.exists(self.pfile):             # never recreate it (that would disable every project): keep what runs
                if not self._pfile_missing_logged:
                    self._pfile_missing_logged = True
                    LOG.error("%s is missing (keeping the current children)", self.pfile)
                return list(self.children)
            self._pfile_missing_logged = False
            self._last_want_err = None
            return projmod.enabled(self.pfile, create=False)
        except Exception as e:
            msg = str(e)
            if msg != self._last_want_err:                 # log once per distinct error, not every second
                LOG.error("cannot read %s: %s (keeping the current children)", self.pfile, e)
                self._last_want_err = msg
            return list(self.children)

    # ---- one supervision step (testable without real time)
    def step(self) -> None:
        now = self.clock()
        mono = self.mono()                 # timers (backoff, kill, heartbeat checks) use the monotonic clock: an NTP step must not freeze them
        want = self.wanted()
        for name in want:
            self.children.setdefault(name, Child(name))
            self.children[name].absent_reads = 0
            self.children[name].absent_since = 0.0
        for name, ch in list(self.children.items()):
            if name not in want:
                ch.absent_reads += 1
                if not ch.absent_since:
                    ch.absent_since = mono
                if mono - ch.absent_since < STOP_CONFIRM_SECONDS and ch.proc is not None and ch.proc.poll() is None:
                    continue                               # one odd read (empty/truncated file) never stops an engine
                self._terminate(ch, mono)
                if ch.proc is not None and ch.proc.poll() is None and ch.killing_since and mono - ch.killing_since > KILL_AFTER:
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
                    ran = mono - ch.started_mono
                    if ran >= STABLE_AFTER:
                        ch.backoff = BACKOFF_MIN
                    wait = ch.backoff
                    ch.backoff = min(ch.backoff * 2, BACKOFF_MAX)
                    if rc == EXIT_ENGINE_LOCKED:
                        wait = LOCKED_BACKOFF
                        if not ch.locked_logged:
                            ch.locked_logged = True
                            LOG.error("engine %s: another engine owns this project (lock held); retrying every %ds, not restarting faster",
                                      name, wait)
                    else:
                        ch.locked_logged = False
                        LOG.warning("engine %s exited with %s after %ds; restart in %ds", name, rc, ran, wait)
                    ch.next_start = mono + wait
                elif ch.killing_since:
                    if mono - ch.killing_since > KILL_AFTER:
                        self._kill(ch)
                elif mono - ch.started_mono > START_GRACE and mono >= ch.next_hb_check:
                    ch.next_hb_check = mono + HB_CHECK_EVERY
                    hb = self.hb_reader(name)
                    if hb is UNKNOWN:
                        # The reader itself failed (permissions on DB/-shm/-wal, a persistent lock ...): that says nothing about
                        # the engine, so it is NEVER a reason to kill it (no restart storm of a healthy engine). Only a positive
                        # verdict (no heartbeat row / a stale heartbeat read successfully) can terminate. Logged once per error.
                        msg = self.hb_errors.get(name, "unknown error")
                        ch.hb_unknown = msg
                        if self._last_hb_err.get(name) != msg:
                            self._last_hb_err[name] = msg
                            LOG.error("engine %s: heartbeat cannot be read (%s); not restarting it for that", name, msg)
                    else:
                        ch.hb_unknown = None
                        self._last_hb_err.pop(name, None)
                        ch.last_good_hb = now
                        if hb is not None and hb[0] > mono - ch.started_mono:
                            hb = None                      # heartbeat of a previous run: says nothing about this one
                        if hb is not None:
                            if hb[0] > max(HUNG_MIN, 5 * hb[1]):
                                LOG.error("engine %s looks hung (heartbeat %ds old); restarting", name, hb[0])
                                self._terminate(ch, mono)
                        elif mono - ch.started_mono > START_DEADLINE:
                            LOG.error("engine %s wrote no heartbeat within %ds of starting; restarting", name, START_DEADLINE)
                            self._terminate(ch, mono)
            if ch.proc is None and not self.stopping and mono >= ch.next_start:
                try:
                    ch.proc = self.spawn(name)
                    ch.started = now
                    ch.next_hb_check = mono
                    ch.restarts += 1
                    ch.killing_since = 0.0
                    ch.started_mono = mono
                    LOG.info("engine %s started (pid %s)", name, getattr(ch.proc, "pid", "?"))
                except Exception as e:
                    ch.next_start = mono + ch.backoff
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
                "restarts": c.restarts, "last_exit": c.last_exit, "started": c.started,
                "hb_unknown": c.hb_unknown} for n, c in self.children.items()}}
        try:
            atomic_write(self.hb_path, json.dumps(doc))
        except OSError as e:
            LOG.warning("cannot write heartbeat %s: %s", self.hb_path, e)

    def stop_all(self):
        """SIGTERM to every child, SIGKILL after KILL_AFTER seconds."""
        self.stopping = True
        t0 = self.mono()
        for ch in self.children.values():
            self._terminate(ch, t0)
        while any(c.proc is not None and c.proc.poll() is None for c in self.children.values()):
            if self.mono() - t0 > KILL_AFTER:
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
