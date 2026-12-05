"""Filesystem layout of an installation (one place, so the CLI, the web console and the supervisor agree).

    base()          $ALM_HOME, else the directory that contains the ``alm`` package
    config_dir()    $ALM_CONFIG, else <base>/config
    projects_file() <config_dir>/projects.yml
    db_path(name)   <base>/db/<name>.sqlite (or settings.database.path, relative to base)
    log_dir()       <base>/log
"""
from __future__ import annotations

import os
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
