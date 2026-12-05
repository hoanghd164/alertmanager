"""Wiring: build a real Engine (SQLite + datasource manager + notifier) for a project, set up logging, run it."""
from __future__ import annotations

import logging
import logging.handlers
import os
import sys

from . import config as cfgmod
from . import paths
from .datasource import DatasourceManager, Policy
from .db import Db
from .engine import Engine
from .notify import Notifier
from .util import Clock


def root_dir():
    return paths.base()


def project_paths(project, base=None):
    base = paths.base(base)
    return {"base": base, "db": paths.db_path(project.name, project.settings, base)}


def setup_logging(project, base=None, console=None):
    s = (project.settings.get("logging") or {})
    d = paths.log_dir(base, s)
    os.makedirs(d, exist_ok=True)
    level = getattr(logging, str(s.get("level", "info")).upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s", "%Y-%m-%d %H:%M:%S")
    mode = str(s.get("rotate", "size"))
    path = os.path.join(d, "%s.log" % project.name)
    if mode == "daily":
        fh = logging.handlers.TimedRotatingFileHandler(path, when="midnight", backupCount=int(s.get("backups", 7)), encoding="utf-8")
    elif mode == "none":
        fh = logging.FileHandler(path, encoding="utf-8")
    else:
        fh = logging.handlers.RotatingFileHandler(path, maxBytes=int(float(s.get("max_mb", 10)) * 1048576), backupCount=int(s.get("backups", 7)), encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if console if console is not None else bool(s.get("console", True)):
        ch = logging.StreamHandler(sys.stderr)
        ch.setFormatter(fmt)
        root.addHandler(ch)
    return path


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
    eng, warnings = build_engine(project_dir, base)
    for w in warnings:
        log.warning("lint: %s", w)
    import gc
    gc.collect()
    gc.freeze()                          # long-lived objects (config, loaded state) are never rescanned
    gc.set_threshold(50000, 20, 20)      # fewer, cheaper collections with hundreds of thousands of live entries
    log.info("engine started: project %s, %d rules", eng.project.name, len(eng.rules))
    eng.run_forever()
    log.info("engine stopped")
