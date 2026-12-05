"""Project registry: ``config/projects.yml`` (port of the legacy projects.py, hardened).

    default: vng                 # project the web console opens first
    projects:
      vng:  {enabled: true}      # the supervisor runs one engine per enabled project
      demo: {enabled: false}
    web:                         # console options shared by every project
      title: Alertmanager
      language: en               # en | vi
      theme: auto                # auto | light | dark

A project is a directory ``config/<name>/`` containing ``main.yml``. Every function takes ``path`` (the
registry file, default ``<root>/config/projects.yml``); the config directory is the directory of that file,
so tests can point everything at a temp dir.

Security: project names must match NAME_RE, are never joined blindly (see ``project_dir``), and resolved
paths must stay inside the config directory.
"""
from __future__ import annotations

import fcntl
import glob
import os
import re
import shutil
import time
from contextlib import contextmanager
from typing import Any, Dict, List, Optional

from .util import atomic_write

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_DIR = os.path.join(ROOT, "config")
FILE = os.path.join(CONFIG_DIR, "projects.yml")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,40}$")
RESERVED = ("shared",)                        # config/shared holds files shared by projects
LANGUAGES = ("en", "vi")
THEMES = ("auto", "light", "dark")


def _yaml():
    from ruamel.yaml import YAML
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    return y


def _cdir(path=FILE):
    return os.path.dirname(os.path.abspath(path))


def check_name(name) -> str:
    """Validate a project name; returns it or raises ValueError."""
    if not isinstance(name, str) or not NAME_RE.match(name) or ".." in name:
        raise ValueError("project name: letters, digits, '-', '_' or '.', starting with a letter or digit, max 41 characters")
    if name.lower() in RESERVED:
        raise ValueError("project name '%s' is reserved" % name)
    return name


def project_dir(name, path=FILE) -> str:
    """Absolute directory of an existing project. Raises ValueError (bad name / outside config dir) or
    KeyError (no such project). Always use this instead of os.path.join(CONFIG_DIR, name)."""
    check_name(name)
    cdir = os.path.realpath(_cdir(path))
    d = os.path.realpath(os.path.join(cdir, name))
    if os.path.commonpath([cdir, d]) != cdir or d == cdir:
        raise ValueError("project path escapes the config directory")
    if not os.path.isfile(os.path.join(d, "main.yml")):
        raise KeyError("project '%s' not found" % name)
    return d


@contextmanager
def _locked(path):
    cdir = _cdir(path)
    os.makedirs(cdir, exist_ok=True)
    fd = os.open(os.path.join(cdir, ".projects.lock"), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def discover(path=FILE) -> List[str]:
    """Project directories (valid names only) that have a main.yml."""
    out = []
    for p in glob.glob(os.path.join(_cdir(path), "*", "main.yml")):
        n = os.path.basename(os.path.dirname(p))
        if NAME_RE.match(n) and n.lower() not in RESERVED:
            out.append(n)
    return sorted(out)


def _load(path, create, enable=None):
    if not os.path.exists(path):
        if not create:
            return {"default": None, "projects": {}, "web": {}}
        found = discover(path)
        enable = [e for e in (enable or []) if e in found]
        data = {
            "default": (enable or found or [None])[0],
            "projects": {n: {"enabled": n in enable} for n in found},
            "web": {"title": "Alertmanager", "language": "en", "theme": "auto"},
        }
        _save(data, path)
        return data
    with open(path, "r", encoding="utf-8") as f:
        data = _yaml().load(f) or {}
    if not data.get("projects"):
        data["projects"] = {}
    if data.get("web") is None:
        data["web"] = {}
    found = discover(path)
    for name in found:                       # directories added by hand show up (disabled)
        if name not in data["projects"]:
            data["projects"][name] = {"enabled": False}
    for name in list(data["projects"].keys()):   # deleted / invalid ones disappear
        if name not in found:
            del data["projects"][name]
    if data.get("default") not in data["projects"]:
        data["default"] = next(iter(data["projects"]), None)
    return data


def load(path=FILE, create=True, enable=None) -> Dict[str, Any]:
    """Read projects.yml (created from the config directories when missing and `create`)."""
    if create and not os.path.exists(path):
        with _locked(path):
            return _load(path, True, enable)
    return _load(path, create, enable)


def _save(data, path):
    import io
    buf = io.StringIO()
    _yaml().dump(data, buf)
    atomic_write(path, buf.getvalue(), backup_dir=os.path.join(_cdir(path), ".backup"))


def save(data, path=FILE) -> None:
    """Write the registry atomically (with backup)."""
    with _locked(path):
        _save(data, path)


def enabled(path=FILE) -> List[str]:
    """Names of enabled projects."""
    data = load(path)
    return [n for n, p in data["projects"].items() if (p or {}).get("enabled")]


def _mutate(path, fn):
    with _locked(path):
        data = _load(path, True)
        fn(data)
        _save(data, path)
        return data


def set_enabled(name, flag, path=FILE):
    """Enable/disable a project. KeyError when it does not exist."""
    check_name(name)

    def fn(data):
        if name not in data["projects"]:
            raise KeyError("project '%s' not found" % name)
        if not isinstance(data["projects"][name], dict):
            data["projects"][name] = {}
        data["projects"][name]["enabled"] = bool(flag)

    return _mutate(path, fn)


def set_default(name, path=FILE):
    """Project opened first by the console."""
    check_name(name)

    def fn(data):
        if name not in data["projects"]:
            raise KeyError("project '%s' not found" % name)
        data["default"] = name

    return _mutate(path, fn)


def create(name, copy_from=None, path=FILE):
    """New project directory (disabled): a copy of another project, or a minimal skeleton."""
    check_name(name)
    if copy_from is not None:
        check_name(copy_from)
    cdir = _cdir(path)

    def fn(data):
        dst = os.path.join(cdir, name)
        if os.path.exists(dst):
            raise FileExistsError("config/%s already exists" % name)
        if copy_from:
            src = project_dir(copy_from, path)          # validated + inside the config dir
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".backup", ".lock", "*.tmp", ".tmp-*", "._*"))
        else:
            os.makedirs(os.path.join(dst, "rules"))
            for rel, text in (("main.yml", MINIMAL_MAIN), ("notify.yml", MINIMAL_NOTIFY),
                              (os.path.join("rules", "common.yml"), MINIMAL_RULES)):
                with open(os.path.join(dst, rel), "w", encoding="utf-8") as f:
                    f.write(text)
        data["projects"][name] = {"enabled": False}

    return _mutate(path, fn)


def delete(name, path=FILE):
    """Move config/<name> to config/.trash/<name>.<timestamp> (never deletes outright). The project must be
    disabled first."""
    check_name(name)
    cdir = _cdir(path)

    def fn(data):
        if name not in data["projects"]:
            raise KeyError("project '%s' not found" % name)
        if (data["projects"][name] or {}).get("enabled"):
            raise ValueError("disable the project first")
        src = project_dir(name, path)
        trash = os.path.join(cdir, ".trash")
        os.makedirs(trash, exist_ok=True)
        dst = os.path.join(trash, "%s.%s" % (name, time.strftime("%Y%m%d-%H%M%S")))
        n = 1
        while os.path.exists(dst):
            dst = os.path.join(trash, "%s.%s.%d" % (name, time.strftime("%Y%m%d-%H%M%S"), n))
            n += 1
        shutil.move(src, dst)
        del data["projects"][name]
        if data.get("default") == name:
            data["default"] = next(iter(data["projects"]), None)

    return _mutate(path, fn)


def web_options(path=FILE) -> Dict[str, str]:
    """Console options {title, language, theme} with defaults (auth hash is never returned)."""
    w = load(path).get("web") or {}
    return {"title": str(w.get("title") or "Alertmanager"),
            "language": w.get("language") if w.get("language") in LANGUAGES else "en",
            "theme": w.get("theme") if w.get("theme") in THEMES else "auto"}


def set_web(title=None, language=None, theme=None, path=FILE):
    """Update console options; invalid language/theme raise ValueError."""
    if language is not None and language not in LANGUAGES:
        raise ValueError("language must be one of %s" % ", ".join(LANGUAGES))
    if theme is not None and theme not in THEMES:
        raise ValueError("theme must be one of %s" % ", ".join(THEMES))
    if title is not None and (not str(title).strip() or len(str(title)) > 80):
        raise ValueError("title must be 1-80 characters")

    def fn(data):
        web = data.get("web")
        if web is None:
            web = data["web"] = {}
        if title:
            web["title"] = str(title).strip()
        if language:
            web["language"] = language
        if theme:
            web["theme"] = theme

    return _mutate(path, fn)


def set_auth(username, password, path=FILE):
    """Legacy console login stored in projects.yml (scrypt hash; needs werkzeug)."""
    from werkzeug.security import generate_password_hash

    def fn(data):
        web = data.get("web")
        if web is None:
            web = data["web"] = {}
        web["auth"] = {"username": username, "password": generate_password_hash(password)}

    return _mutate(path, fn)


MINIMAL_MAIN = """## New project. Add datasources and notify.yml receivers, then enable it in Projects.
default:
  interval: 30
  healthcheck: {enable: false}
  config_files: [rules/common.yml]
  rule_defaults:
    for: 2m
    every: 30s
    notify: ''

datasources:
  prometheus:
    DEFAULT:
      - 127.0.0.1:9090
"""

MINIMAL_NOTIFY = """## channels -> receivers -> groups. Rules refer to a group or receiver name.
channels: {}
receivers: {}
groups: {}
contacts: {}
"""

MINIMAL_RULES = """# rules for this project (format v2)
rules: []
"""
