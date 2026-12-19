"""Filesystem layout of an installation (one place, so the CLI, the web console and the supervisor agree).

    base()          $ALM_HOME, else the directory that contains the ``alm`` package
    config_dir()    $ALM_CONFIG, else <base>/config
    projects_file() <config_dir>/projects.yml
    db_path(name)   <base>/db/<name>.sqlite (or settings.database.path, relative to base)
    log_dir()       <base>/log
"""
from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import time
import urllib.parse
from typing import Any, Dict, Optional


def _pkg_parent():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def base(base_dir: Optional[str] = None) -> str:
    return os.path.abspath(base_dir or os.environ.get("ALM_HOME") or _pkg_parent())


def config_dir(base_dir: Optional[str] = None, config: Optional[str] = None) -> str:
    if config:
        return os.path.abspath(config)
    env = os.environ.get("ALM_CONFIG")
    if env:
        return os.path.abspath(env)
    return os.path.join(base(base_dir), "config")


def projects_file(base_dir: Optional[str] = None, config: Optional[str] = None) -> str:
    return os.path.join(config_dir(base_dir, config), "projects.yml")


def project_name(project_dir: str, config: Optional[str] = None) -> str:
    """Project name used for the default DB/lock/log names.

    STANDARD layout -> just the directory name: the parent directory (abspath; the project dir itself is never resolved, so a
    symlinked project keeps its name) is named `config`, OR contains a projects.yml, OR is the active config dir (-c / ALM_CONFIG).
    Any other directory (--project-dir) gets `<basename>-<6 hex of sha1(realpath)>` so two directories with the same basename never
    share a database, UNLESS `db/<basename>.sqlite` already exists (an existing database keeps its legacy name, so an upgrade never
    silently switches an install to an empty database)."""
    ap = os.path.abspath(project_dir)
    base_name = os.path.basename(ap.rstrip(os.sep))
    parent = os.path.dirname(ap)
    cfg = config_dir(None, config)
    if (os.path.basename(parent) == "config" or os.path.isfile(os.path.join(parent, "projects.yml"))
            or parent == cfg or os.path.realpath(parent) == os.path.realpath(cfg)):
        return base_name
    legacy = db_path(base_name)
    if os.path.exists(legacy):
        owner = _db_owner(legacy)
        if owner is _READ_ERROR:                       # fail open: an existing db is never abandoned for a new empty one
            hashed = "%s-%s" % (base_name, hashlib.sha1(os.path.realpath(ap).encode("utf-8")).hexdigest()[:6])
            if os.path.exists(db_path(hashed)):        # THIS dir already owns a hashed db: do not fall back onto the shared legacy one
                _warn_once("db %s cannot be read to find its owner; project %s uses its existing hashed database" % (legacy, ap))
                return hashed
            _warn_once("db %s cannot be read to find its owner; project %s keeps the legacy database name" % (legacy, ap))
            return base_name
        if owner is None or owner == os.path.realpath(ap):
            return base_name
    return "%s-%s" % (base_name, hashlib.sha1(os.path.realpath(ap).encode("utf-8")).hexdigest()[:6])


_READ_ERROR = object()                                 # _db_owner result: the database could not be read (not "no owner")
_WARNED: set = set()


def _warn_once(msg):
    if msg not in _WARNED:
        _WARNED.add(msg)
        logging.getLogger("alm.paths").warning("%s", msg)


def _db_owner(path: str, tries: int = 3):
    """meta.project_dir of an existing database (read-only plain sqlite3). None = readable but no owner recorded (no meta
    table / no row: a legacy database); _READ_ERROR = the database could not be read (locked, corrupt ...) after `tries` tries."""
    for i in range(tries):
        try:
            c = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(os.path.abspath(path)), uri=True, timeout=1.0)
            try:
                r = c.execute("SELECT value FROM meta WHERE key='project_dir'").fetchone()
            finally:
                c.close()
            return r[0] if r and r[0] else None
        except sqlite3.OperationalError as e:
            if "no such table" in str(e):
                return None
            err = e
        except Exception as e:
            err = e
        if i + 1 < tries:
            time.sleep(0.1)
    return _READ_ERROR


def db_path(project: str, settings: Optional[Dict[str, Any]] = None, base_dir: Optional[str] = None) -> str:
    p = ((settings or {}).get("database") or {}).get("path") or os.path.join("db", "%s.sqlite" % project)
    p = str(p).replace("<project>", project)
    if not os.path.isabs(p):
        p = os.path.join(base(base_dir), p)
    return p


def log_dir(base_dir: Optional[str] = None, settings: Optional[Dict[str, Any]] = None) -> str:
    d = ((settings or {}).get("logging") or {}).get("dir") or "log"
    return d if os.path.isabs(d) else os.path.join(base(base_dir), d)


def run_dir(base_dir: Optional[str] = None) -> str:
    """Where the supervisor writes its heartbeat (next to the databases)."""
    return os.path.join(base(base_dir), "db")
