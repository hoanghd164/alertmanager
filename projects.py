"""
Project registry: config/projects.yml

    default: vng                 # project the web console opens first
    projects:
      vng:  {enabled: true}      # run.py (supervisor mode) runs one engine process per enabled project
      demo: {enabled: false}
    web:                         # console options shared by every project
      title: Alertmanager
      language: vi               # en | vi
      theme: auto                # auto | light | dark
      auth: {username: admin, password: ...}   # omit to disable the login screen

A project is a directory config/<name>/ with a main.yml. Command line: `python3 projects.py`
(show), `init NAME...` (create and enable), `set-auth USER PASSWORD` (console login). The file is created on first use from
the directories found (nothing enabled unless asked), and is hot reloaded by the supervisor.
"""
import os
import re
import glob
import shutil
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_DIR = os.path.join(ROOT, "config")
FILE = os.path.join(CONFIG_DIR, "projects.yml")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,40}$")


def _yaml():
    from ruamel.yaml import YAML
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    return y


def discover():
    """Project directories that have a main.yml."""
    return sorted(os.path.basename(os.path.dirname(p)) for p in glob.glob(os.path.join(CONFIG_DIR, "*", "main.yml")))


def load(path=FILE, create=True, enable=None):
    """Read projects.yml; create it from the config directories when missing."""
    if not os.path.exists(path):
        if not create:
            return {"default": None, "projects": {}, "web": {}}
        found = discover()
        enable = set(enable or [])
        data = {
            "default": (list(enable) or found or [None])[0],
            "projects": {name: {"enabled": name in enable} for name in found},
            "web": {"title": "Alertmanager", "language": "en", "theme": "auto"},
        }
        save(data, path)
        return data
    with open(path) as f:
        data = _yaml().load(f) or {}
    data.setdefault("projects", {})
    data.setdefault("web", {})
    # directories added by hand show up (disabled); deleted ones disappear
    found = discover()
    for name in found:
        data["projects"].setdefault(name, {"enabled": False})
    for name in list(data["projects"].keys()):
        if name not in found:
            del data["projects"][name]
    if data.get("default") not in data["projects"]:
        data["default"] = next(iter(data["projects"]), None)
    return data


def save(data, path=FILE):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        _yaml().dump(data, f)
    os.replace(tmp, path)


def enabled(path=FILE):
    data = load(path)
    return [n for n, p in data["projects"].items() if (p or {}).get("enabled")]


def set_enabled(name, flag, path=FILE):
    data = load(path)
    if name not in data["projects"]:
        raise KeyError(f"project '{name}' not found")
    data["projects"][name]["enabled"] = bool(flag)
    save(data, path)
    return data


def set_default(name, path=FILE):
    data = load(path)
    if name not in data["projects"]:
        raise KeyError(f"project '{name}' not found")
    data["default"] = name
    save(data, path)
    return data


def create(name, copy_from=None, path=FILE):
    """New project directory: a copy of another project, or a minimal main.yml."""
    if not NAME_RE.match(name or ""):
        raise ValueError("project name: letters, digits, '-', '_' or '.', max 41 characters")
    dst = os.path.join(CONFIG_DIR, name)
    if os.path.exists(dst):
        raise FileExistsError(f"config/{name} already exists")
    if copy_from:
        src = os.path.join(CONFIG_DIR, copy_from)
        if not os.path.isfile(os.path.join(src, "main.yml")):
            raise KeyError(f"project '{copy_from}' not found")
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".backup", "*.tmp"))
    else:
        os.makedirs(dst)
        with open(os.path.join(dst, "main.yml"), "w") as f:
            f.write(MINIMAL_MAIN)
        with open(os.path.join(dst, "rules.yml"), "w") as f:
            f.write("# rules for this project (format v2, see README)\nrules: []\n")
    data = load(path)
    data["projects"][name] = {"enabled": False}
    save(data, path)
    return data


def delete(name, path=FILE):
    """Move config/<name> to config/.trash/<name>.<timestamp> (never deletes outright)."""
    data = load(path)
    if name not in data["projects"]:
        raise KeyError(f"project '{name}' not found")
    if (data["projects"][name] or {}).get("enabled"):
        raise ValueError("disable the project first")
    trash = os.path.join(CONFIG_DIR, ".trash")
    os.makedirs(trash, exist_ok=True)
    shutil.move(os.path.join(CONFIG_DIR, name), os.path.join(trash, f"{name}.{time.strftime('%Y%m%d-%H%M%S')}"))
    del data["projects"][name]
    if data.get("default") == name:
        data["default"] = next(iter(data["projects"]), None)
    save(data, path)
    return data


MINIMAL_MAIN = """## New project. Fill in datasources and rule_defaults.notify, then enable it in Projects.
default:
  interval: 30
  debug: false
  duration: true
  banner: false

  startup:
    silence_existing: true
  notify_band_change: up_only

  rule_defaults:
    notify: {bot_id: '', chat_id: ''}
    contacts: []
    verify: 2
    resend: 0
    drop_labels: [job, alias, role, prometheus, prometheus_replica, __replica__, description]
    rename_labels: {group_name: datasource_group}

  digest: {threshold: 5, max_items: 20}
  flapping: {window_seconds: 600, max_reopens: 3, mute_seconds: 1800}
  silences: []

  logging: {dir: log, level: info, rotate: size, max_mb: 10, backups: 7, console: true}

  healthcheck:
    enable: false

  datasource_policy:
    active_per_group: 1
    timeout_seconds: 5
    fail_threshold: 1
    cooldown_seconds: 300
    max_workers: 16
    telegram_workers: 4

  config_files:
    - rules.yml

  datasources:
    prometheus:
      DEFAULT:
        - 127.0.0.1:9090

  database:
    type: file
    host: ''
    port: 0
    username: ''
    password: ''
    reset_on_start: false

  msg:
    telegram_proxies: {enable: false}
    send_msg: true
    form_msg: text
    default_bot: {enable: false}

rules:
  - title: Check Datasource Status
    query: datasource_status
    states: {0: unreachable, 1: reachable}
    bad: {0: error}
    message: Datasource is {{ state }}
    silence_existing: false
    drop_labels: [job, instance, alias, role, prometheus, description]
"""


def set_auth(username, password, path=FILE):
    """Set the console login in projects.yml (password stored as a scrypt hash)."""
    from werkzeug.security import generate_password_hash
    data = load(path)
    web = data.setdefault("web", {})
    web["auth"] = {"username": username, "password": generate_password_hash(password)}
    save(data, path)


def set_web(title=None, language=None, theme=None, path=FILE):
    data = load(path)
    web = data.setdefault("web", {})
    if title:
        web["title"] = title
    if language:
        web["language"] = language
    if theme:
        web["theme"] = theme
    save(data, path)


if __name__ == "__main__":
    import sys
    import json
    if len(sys.argv) >= 4 and sys.argv[1] == "set-auth":
        set_auth(sys.argv[2], sys.argv[3])
        sys.exit(0)
    if len(sys.argv) >= 3 and sys.argv[1] in ("enable", "disable", "default", "create", "delete"):
        cmd, name = sys.argv[1], sys.argv[2]
        try:
            if cmd == "enable":
                set_enabled(name, True)
            elif cmd == "disable":
                set_enabled(name, False)
            elif cmd == "default":
                set_default(name)
            elif cmd == "create":
                create(name, sys.argv[3] if len(sys.argv) > 3 else None)
            else:
                delete(name)
        except (KeyError, ValueError, FileExistsError) as e:
            print(f"error: {e}", file=sys.stderr)
            sys.exit(1)
        sys.exit(0)
    if len(sys.argv) >= 2 and sys.argv[1] == "init":
        enable = sys.argv[2:]
        data = load(enable=enable)
        for n in enable:
            if n in data["projects"]:
                data["projects"][n]["enabled"] = True
        if enable and data.get("default") not in enable:
            data["default"] = enable[0]
        save(data)
    print(json.dumps(load(create=False), indent=2, default=str))
