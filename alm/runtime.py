"""Wiring: build a real Engine (SQLite + datasource manager + notifier) for a project, set up logging, run it."""
from __future__ import annotations

import errno
import logging
import logging.handlers
import os
import sys

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None

from . import config as cfgmod
from . import paths
from .datasource import DatasourceManager, Policy
from .db import Db
from .engine import Engine
from .notify import Notifier
from .util import Clock


EXIT_ENGINE_LOCKED = 75          # another engine already owns this project (supervisor: do not restart-spam)
_LOCK_FDS = []                   # held for the process lifetime


def acquire_engine_lock(db_path, name):
    """Single-instance guard: exclusive non-blocking flock on <db dir>/<name>.engine.lock. Returns the fd, or None when
    another engine holds it. The fd stays open (and locked) until the process exits."""
    d = os.path.dirname(os.path.abspath(db_path))
    os.makedirs(d, exist_ok=True)
    fd = os.open(os.path.join(d, "%s.engine.lock" % name), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, IOError) as e:
        os.close(fd)
        if getattr(e, "errno", None) in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
            return None                                   # another engine holds the lock
        raise OSError(e.errno, "cannot take the engine lock %s.engine.lock in %s: %s" % (name, d, e.strerror or e))
    try:
        os.ftruncate(fd, 0)
        os.write(fd, ("%d\n" % os.getpid()).encode())
    except OSError:
        pass
    _LOCK_FDS.append(fd)
    return fd


def acquire_db_lock(db_path):
    """Second guard, tied to the resolved DATABASE file (not the project name): two projects whose database.path points to the same
    file would otherwise both run. flock on <realpath dir>/<db file name>.db.lock. Returns the fd, or None when it is held."""
    real = os.path.realpath(os.path.abspath(db_path))
    d = os.path.dirname(real)
    os.makedirs(d, exist_ok=True)
    fd = os.open(os.path.join(d, "%s.db.lock" % os.path.basename(real)), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, IOError) as e:
        os.close(fd)
        if getattr(e, "errno", None) in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
            return None
        raise OSError(e.errno, "cannot take the database lock for %s: %s" % (real, e.strerror or e))
    try:
        os.ftruncate(fd, 0)
        os.write(fd, ("%d\n" % os.getpid()).encode())
    except OSError:
        pass
    _LOCK_FDS.append(fd)
    return fd


def root_dir():
    return paths.base()


def _ident(project):
    """Name for the DB / lock / log files (paths.project_name): the directory name in the standard layout."""
    i = getattr(project, "ident", "")
    return i if isinstance(i, str) and i else project.name


def project_paths(project, base=None):
    base = paths.base(base)
    return {"base": base, "db": paths.db_path(_ident(project), project.settings, base)}


def setup_logging(project, base=None, console=None):
    s = (project.settings.get("logging") or {})
    d = paths.log_dir(base, s)
    os.makedirs(d, exist_ok=True)
    level = getattr(logging, str(s.get("level", "info")).upper(), logging.INFO)
    only = _level_set(s.get("levels"))                      # exactly these levels (a non-empty `levels` list) instead of "this level and above"
    if only:
        level = min(only)
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s", "%Y-%m-%d %H:%M:%S")
    mode = str(s.get("rotate", "size"))
    path = os.path.join(d, "%s.log" % (_ident(project)))
    if mode == "daily":
        fh = logging.handlers.TimedRotatingFileHandler(path, when="midnight", backupCount=int(s.get("backups", 7)), encoding="utf-8")
    elif mode == "none":
        fh = logging.FileHandler(path, encoding="utf-8")
    else:
        fh = logging.handlers.RotatingFileHandler(path, maxBytes=int(float(s.get("max_mb", 10)) * 1048576), backupCount=int(s.get("backups", 7)), encoding="utf-8")
    fh.setFormatter(fmt)
    if only:
        fh.addFilter(_OnlyLevels(only))
    root.addHandler(fh)
    if console if console is not None else bool(s.get("console", True)):
        ch = logging.StreamHandler(sys.stderr)
        ch.setFormatter(fmt)
        if only:
            ch.addFilter(_OnlyLevels(only))
        root.addHandler(ch)
    return path


def _level_set(names):
    """{'info', 'error'} -> {logging.INFO, logging.ERROR}; anything unknown is ignored; empty/None -> empty set (use the threshold)."""
    out = set()
    for n in names if isinstance(names, (list, tuple)) else ():
        v = getattr(logging, str(n).strip().upper(), None)
        if isinstance(v, int):
            out.add(v)
    return out


class _OnlyLevels(logging.Filter):
    """Pass a record only when its level is one of the chosen ones (the root level is set to the lowest chosen)."""
    def __init__(self, levels):
        super().__init__()
        self.levels = frozenset(levels)

    def filter(self, record):
        return record.levelno in self.levels


def build_engine(project_dir, base=None, clock=None, with_workers=True):
    project = cfgmod.load_project(project_dir)
    errors, warnings = cfgmod.lint(project)
    if errors:
        raise cfgmod.ConfigError(errors)
    paths = project_paths(project, base)
    db = Db(paths["db"])
    clock = clock or Clock()

    def ds_factory(proj, dbx, clk):
        dp = proj.settings.get("datasource_policy") or {}
        pol = Policy.from_settings(dp)
        return DatasourceManager(proj.datasources, proj.canary, pol, dbx, clk, group_policy=(dp.get("groups") or None))

    def n_factory(proj, dbx, clk):
        n = Notifier(proj.notify, proj.settings, clk, store=dbx)
        if with_workers:
            n.start()
        return n

    eng = Engine(project_dir, db, clock, project=project, ds_factory=ds_factory, notifier_factory=n_factory)
    return eng, warnings


def run_engine(project_dir, base=None):
    project = cfgmod.load_project(project_dir)
    setup_logging(project, base)
    log = logging.getLogger("alm")
    if fcntl is not None and acquire_engine_lock(paths.db_path(_ident(project), project.settings, base), _ident(project)) is None:
        log.error("another engine already owns project %s (lock %s.engine.lock is held); exiting with code %d",
                  project.name, _ident(project), EXIT_ENGINE_LOCKED)
        sys.exit(EXIT_ENGINE_LOCKED)
    if fcntl is not None and acquire_db_lock(paths.db_path(_ident(project), project.settings, base)) is None:
        log.error("another engine already uses the database file of project %s (%s); two projects must not share one database.path; "
                  "exiting with code %d", project.name, paths.db_path(_ident(project), project.settings, base), EXIT_ENGINE_LOCKED)
        sys.exit(EXIT_ENGINE_LOCKED)
    eng, warnings = build_engine(project_dir, base)
    try:                                 # records which directory owns this DB (paths.project_name legacy-name check)
        eng.db.set_meta("project_dir", os.path.realpath(project_dir))
    except Exception:
        log.exception("could not record meta.project_dir")
    for w in warnings:
        log.warning("lint: %s", w)
    import gc
    gc.collect()
    gc.freeze()                          # long-lived objects (config, loaded state) are never rescanned
    gc.set_threshold(50000, 20, 20)      # fewer, cheaper collections with hundreds of thousands of live entries
    log.info("engine started: project %s, %d rules", eng.project.name, len(eng.rules))
    eng.run_forever()
    log.info("engine stopped")
