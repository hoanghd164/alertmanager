#!/usr/bin/env python3
"""
Alertmanager web UI: overview, live metrics/targets, rule editor, settings editor, test lab.

    python3 web.py --project vng --host 127.0.0.1 --port 8080

Everything is a JSON API under /api/*; the page in web/ is a single-page app that never
reloads. Config edits are written back to config/<project>/*.yml (backup kept in
config/<project>/.backup/), and run.py picks them up on its next loop (hot reload).

Optional login (HTTP basic) in main.yml:
    default:
      web:
        auth: {username: admin, password: secret}
"""
import os
import re
import sys
import json
import copy
import time
import uuid
import glob
import shutil
import argparse
import threading
import subprocess
from concurrent.futures import ThreadPoolExecutor

import yaml
import requests
from ruamel.yaml import YAML
import secrets
import datetime
from flask import Flask, jsonify, request, send_from_directory, Response, session
from werkzeug.security import generate_password_hash, check_password_hash

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
import rulefmt            # noqa: E402
import projects           # noqa: E402
import store              # noqa: E402
import run as engine      # noqa: E402  (helpers only; nothing runs on import)

WEB_DIR = os.path.join(ROOT, "web")
RUNNER = os.path.join(ROOT, "demo", "testlab_runner.py")
BACKUPS_KEEP = 20


# ====================================================================== project access
class Project:
    def __init__(self, name):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", name or ""):
            raise ValueError("bad project name")
        self.name = name
        self.dir = os.path.join(ROOT, "config", name)
        self.main = os.path.join(self.dir, "main.yml")
        if not os.path.isfile(self.main):
            raise FileNotFoundError(f"config/{name}/main.yml not found")

    # ---- read
    def config(self):
        with open(self.main) as f:
            return yaml.safe_load(f) or {}

    def defaults(self, cfg=None):
        return ((cfg or self.config()).get("default") or {}).get("rule_defaults") or {}

    def files(self, cfg=None):
        return list(((cfg or self.config()).get("default") or {}).get("config_files") or [])

    def path(self, fname):
        full = os.path.normpath(os.path.join(self.dir, fname))
        if not full.endswith(".yml") or not full.startswith(os.path.join(ROOT, "config")):
            raise ValueError("bad file name")
        return full

    def rules_of(self, fname):
        try:
            with open(self.path(fname)) as f:
                return list((yaml.safe_load(f) or {}).get("rules") or [])
        except FileNotFoundError:
            return []

    def all_rules(self):
        cfg = self.config()
        out = [{"file": "main.yml", "rules": list(cfg.get("rules") or [])}]
        for f in self.files(cfg):
            out.append({"file": f, "rules": self.rules_of(f)})
        return out

    def internal_rules(self):
        cfg = self.config()
        raw = []
        for block in self.all_rules():
            raw += block["rules"]
        return rulefmt.normalize_rules(raw, self.defaults(cfg))

    def store(self):
        return store.Store(self.config(), self.name, ROOT)

    # ---- write (round-trip YAML keeps comments outside the replaced subtree)
    def backup(self, full):
        if not os.path.exists(full):
            return
        bdir = os.path.join(self.dir, ".backup")
        os.makedirs(bdir, exist_ok=True)
        base = os.path.basename(full)
        shutil.copy2(full, os.path.join(bdir, f"{base}.{time.strftime('%Y%m%d-%H%M%S')}"))
        old = sorted(glob.glob(os.path.join(bdir, f"{base}.*")))
        for f in old[:-BACKUPS_KEEP]:
            os.remove(f)

    def _rt(self):
        y = YAML()
        y.preserve_quotes = True
        y.width = 4096
        return y

    def write_rules(self, fname, rules):
        full = self.path(fname)
        y = self._rt()
        if os.path.exists(full):
            with open(full) as f:
                data = y.load(f) or {}
        else:
            data = {}
        data["rules"] = numeric_keys(json.loads(json.dumps(rules)))   # plain containers, 80 not '80'
        self.backup(full)
        tmp = full + ".tmp"
        with open(tmp, "w") as f:
            y.dump(data, f)
        os.replace(tmp, full)

    def write_default(self, default):
        y = self._rt()
        with open(self.main) as f:
            data = y.load(f) or {}
        cur = data.setdefault("default", {})
        new = json.loads(json.dumps(default))
        for k in list(cur.keys()):
            if k not in new:
                del cur[k]
        for k, v in new.items():
            cur[k] = v
        self.backup(self.main)
        tmp = self.main + ".tmp"
        with open(tmp, "w") as f:
            y.dump(data, f)
        os.replace(tmp, self.main)

    def write_main_text(self, text):
        yaml.safe_load(text)  # must parse
        self.backup(self.main)
        tmp = self.main + ".tmp"
        with open(tmp, "w") as f:
            f.write(text)
        os.replace(tmp, self.main)


def numeric_keys(rules):
    """JSON object keys are strings; thresholds/states must be written back as numbers."""
    def conv(d):
        out = {}
        for k, v in (d or {}).items():
            try:
                f = float(k)
                k = int(f) if f.is_integer() else f
            except (TypeError, ValueError):
                pass
            out[k] = v
        return out
    for r in rules:
        if not isinstance(r, dict):
            continue
        for key in ("levels", "states"):
            if isinstance(r.get(key), dict):
                r[key] = conv(r[key])
        if isinstance(r.get("bad"), dict):
            r["bad"] = conv(r["bad"])
        for ov in r.get("overrides") or []:
            if isinstance(ov, dict) and isinstance(ov.get("levels"), dict):
                ov["levels"] = conv(ov["levels"])
    return rules


def registry():
    return projects.load()


def console_cfg():
    """Console options: projects.yml -> web, falling back to the default project's default.web."""
    reg = registry()
    w = dict(reg.get("web") or {})
    if not w or not w.get("auth"):
        try:
            legacy = ((Project(reg.get("default")).config().get("default") or {}).get("web") or {})
            for k, v in legacy.items():
                w.setdefault(k, v)
        except Exception:
            pass
    return w


def web_cfg(cfg=None):
    return console_cfg()


def web_users(cfg=None):
    """[{username, password}] from the console auth (single user or users: [...])."""
    auth = console_cfg().get("auth") or {}
    users = []
    if auth.get("username"):
        users.append({"username": str(auth["username"]), "password": str(auth.get("password") or "")})
    for u in auth.get("users") or []:
        if isinstance(u, dict) and u.get("username"):
            users.append({"username": str(u["username"]), "password": str(u.get("password") or "")})
    return users


def is_hashed(pw):
    return isinstance(pw, str) and (pw.startswith("pbkdf2:") or pw.startswith("scrypt:"))


def password_ok(stored, given):
    if not stored:
        return False
    if is_hashed(stored):
        try:
            return check_password_hash(stored, given)
        except Exception:
            return False
    return secrets.compare_digest(str(stored), str(given))


def hash_passwords(default):
    """Plain passwords in web.auth are stored hashed (pbkdf2) when settings are saved."""
    auth = ((default.get("web") or {}).get("auth") or {})
    if auth.get("password") and not is_hashed(auth["password"]):
        auth["password"] = generate_password_hash(str(auth["password"]))
    for u in auth.get("users") or []:
        if isinstance(u, dict) and u.get("password") and not is_hashed(u["password"]):
            u["password"] = generate_password_hash(str(u["password"]))


def secret_key():
    path = os.path.join(ROOT, "db", ".web_secret")
    try:
        with open(path) as f:
            k = f.read().strip()
            if len(k) >= 32:
                return k
    except OSError:
        pass
    k = secrets.token_hex(32)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(k)
        os.chmod(path, 0o600)
    except OSError:
        pass
    return k


def parse_until(v):
    """ISO string / epoch -> epoch float, None if unset."""
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    return datetime.datetime.fromisoformat(str(v)).timestamp()


def list_projects():
    return list(registry()["projects"].keys())


# ====================================================================== Prometheus helpers
def _raw_groups(cfg):
    prom = ((cfg.get("default") or {}).get("datasources") or {}).get("prometheus") or {}
    if isinstance(prom, list):
        return {"DEFAULT": prom}
    return {str(k): list(v or []) for k, v in prom.items()}


def prom_specs(cfg):
    """group -> [{endpoint, priority, maintenance, maintenance_until, note, order}]"""
    return {g: rulefmt.endpoint_specs(eps) for g, eps in _raw_groups(cfg).items()}


def no_endpoint_error(cfg, group):
    """A clear reason when a group has nothing to query."""
    specs = prom_specs(cfg).get(group)
    if specs is None:
        return f"group '{group}' does not exist"
    if not specs:
        return f"group '{group}' has no endpoints"
    in_maint = [sp for sp in specs if sp["maintenance"]]
    if len(in_maint) == len(specs):
        until = max((sp["maintenance_until"] or 0) for sp in in_maint)
        when = (" until " + datetime.datetime.fromtimestamp(until).strftime("%Y-%m-%d %H:%M")) if until else ""
        return (f"every endpoint of group '{group}' is in maintenance{when}: "
                f"end the maintenance in Metrics → Endpoints (or Settings → Datasources)")
    return f"no endpoint of group '{group}' answers (checked: {', '.join(sp['endpoint'] for sp in specs if not sp['maintenance'])})"


def prom_groups(cfg):
    """group -> usable endpoint names, preferred first (maintenance excluded)."""
    out = {}
    for g, specs in prom_specs(cfg).items():
        live = [sp for sp in specs if not sp["maintenance"]]
        live.sort(key=lambda sp: (-sp["priority"], sp["order"]))
        out[g] = [sp["endpoint"] for sp in live]
    return out


def prom_get(endpoint, path, params=None, timeout=3):
    r = requests.get(f"http://{endpoint}{path}", params=params, timeout=timeout)
    r.raise_for_status()
    return r.json()


def endpoint_status(endpoint, timeout=2):
    t = time.time()
    try:
        r = requests.get(f"http://{endpoint}/-/healthy", timeout=timeout)
        ok = r.status_code < 500
        if not ok:
            # some mocks/older versions: fall back to a trivial query
            r = requests.get(f"http://{endpoint}/api/v1/query", params={"query": "1"}, timeout=timeout)
            ok = r.status_code == 200
        return {"endpoint": endpoint, "up": ok, "latency_ms": round((time.time() - t) * 1000), "error": None if ok else f"HTTP {r.status_code}"}
    except requests.exceptions.ConnectTimeout:
        return {"endpoint": endpoint, "up": False, "latency_ms": None, "error": f"timeout ({timeout}s)"}
    except requests.exceptions.ReadTimeout:
        return {"endpoint": endpoint, "up": False, "latency_ms": None, "error": f"no answer within {timeout}s"}
    except requests.exceptions.ConnectionError as e:
        msg = str(e)
        short = ("connection refused" if "refused" in msg.lower() or "Errno 61" in msg or "Errno 111" in msg
                 else "host not found" if "resolve" in msg.lower() or "Name or service" in msg
                 else "no route to host" if "route" in msg.lower() else "cannot connect")
        return {"endpoint": endpoint, "up": False, "latency_ms": None, "error": short}
    except Exception as e:
        return {"endpoint": endpoint, "up": False, "latency_ms": None, "error": str(e)[:120]}


def pick_endpoint(endpoints, timeout=2):
    for ep in endpoints:
        if endpoint_status(ep, timeout)["up"]:
            return ep
    return None


def classify(rule, value):
    """Where a value sits for a rule: (alerting, band, level, name)."""
    warn = [list(d.keys())[0] for d in rule["values"].get("threshold_warn", [])]
    cmp = rule["compare"]
    band = None
    alerting = False
    if cmp in (">", ">=", "<", "<="):
        g, ge, s, se = engine.find_nearest_numbers(warn, value)
        band = {">": s, ">=": se, "<": g, "<=": ge}[cmp]
        alerting = band is not None and engine.compare_values(value, band, cmp)
    else:
        for w in warn:
            if engine.compare_values(value, w, "=="):
                band = w
                alerting = True
                break
    name = None
    for lst in (rule["values"].get("threshold_warn", []), rule["values"].get("threshold_info") or []):
        for d in lst:
            for k, v in d.items():
                if engine.compare_values(value, k, "=="):
                    name = v
    if name is None and rule["values"].get("threshold_unit"):
        name = rule["values"]["threshold_unit"][0].get("unit")
    level = engine._level_for(rule.get("levels_map") or {}, band) if alerting else None
    if alerting and level is None:
        level = "warning"
    return alerting, band, level, name


# ====================================================================== app
def make_app(default_project=None):
    def current_default():
        return default_project or registry().get("default")

    app = Flask(__name__, static_folder=None)
    app.json.sort_keys = False      # keep rule field order as written / as the editor sends it
    app.secret_key = secret_key()
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.permanent_session_lifetime = datetime.timedelta(days=30)
    jobs = {}
    jobs_lock = threading.Lock()
    login_fails = {}                # ip -> [count, locked_until]
    PUBLIC = ("/", "/api/login", "/api/me", "/api/logout")

    def proj():
        return Project(request.args.get("project") or (request.json or {}).get("project") if request.is_json else request.args.get("project") or default_project)

    def P():
        name = request.args.get("project") or current_default()
        return Project(name)

    def auth_required():
        try:
            return bool(web_users())
        except Exception:
            return False

    @app.before_request
    def auth():
        """Session login (web/login screen). Login is per web instance, not per project."""
        if request.path in PUBLIC or request.path.startswith("/static/"):
            return None
        if not auth_required() or session.get("user"):
            return None
        return jsonify({"error": "login required", "login": True}), 401

    @app.route("/api/me")
    def api_me():
        w = console_cfg()
        return jsonify({"auth_required": auth_required(), "user": session.get("user"),
                        "language": w.get("language") or "en", "theme": w.get("theme") or "auto",
                        "project": current_default(), "title": w.get("title") or "Alertmanager"})

    @app.route("/api/login", methods=["POST"])
    def api_login():
        body = request.get_json(force=True) or {}
        ip = request.remote_addr or "?"
        fails = login_fails.get(ip, [0, 0])
        if fails[1] > time.time():
            return jsonify({"error": "too many attempts, try again later", "retry_after": int(fails[1] - time.time())}), 429
        users = web_users()
        u = next((x for x in users if x["username"] == str(body.get("username", "")).strip()), None)
        if not u or not password_ok(u["password"], str(body.get("password", ""))):
            fails[0] += 1
            if fails[0] >= 5:
                fails = [0, time.time() + 60]
            login_fails[ip] = fails
            time.sleep(0.5)
            return jsonify({"error": "wrong username or password"}), 401
        login_fails.pop(ip, None)
        session.clear()
        session["user"] = u["username"]
        session.permanent = bool(body.get("remember"))
        return jsonify({"ok": True, "user": u["username"]})

    @app.route("/api/logout", methods=["POST"])
    def api_logout():
        session.clear()
        return jsonify({"ok": True})

    @app.errorhandler(Exception)
    def on_error(e):
        code = 400 if isinstance(e, (ValueError, KeyError, rulefmt.RuleError, FileNotFoundError)) else 500
        return jsonify({"error": f"{type(e).__name__}: {e}"}), code

    # ---------------------------------------------------------------- static
    @app.route("/")
    def index():
        return send_from_directory(WEB_DIR, "index.html")

    @app.route("/static/<path:path>")
    def static_files(path):
        return send_from_directory(WEB_DIR, path)

    def engine_status(name):
        try:
            p = Project(name)
            cfg = p.config()
            st = p.store()
            meta = st.read_loop_meta() or {}
            now = time.time()
            last = meta.get("ts")
            interval = (cfg.get("default") or {}).get("interval", 30)
            state = "unknown" if not last else ("running" if now - last < max(3 * interval, 60) else "stale")
            return {"state": state, "last": last, "age": (now - last) if last else None, "count": meta.get("count"),
                    "open": meta.get("open"), "duration": meta.get("duration"), "interval": interval, "error": None}
        except Exception as e:
            return {"state": "error", "error": str(e)[:200]}

    def supervisor_status():
        path = os.path.join(ROOT, "db", "supervisor.json")
        try:
            with open(path) as f:
                doc = json.load(f)
            doc["running"] = (time.time() - doc.get("ts", 0)) < 15
            return doc
        except (OSError, ValueError):
            return {"running": False, "children": {}}

    @app.route("/api/projects")
    def api_projects():
        reg = registry()
        sup = supervisor_status()
        out = []
        for name, pc in reg["projects"].items():
            child = (sup.get("children") or {}).get(name) or {}
            out.append({"name": name, "enabled": bool((pc or {}).get("enabled")), "default": name == reg.get("default"),
                        "engine": engine_status(name), "process": child})
        return jsonify({"projects": [x["name"] for x in out], "detail": out, "default": current_default(),
                        "supervisor": {"running": sup.get("running"), "ts": sup.get("ts"), "pid": sup.get("pid")}})

    @app.route("/api/projects", methods=["POST"])
    def api_projects_add():
        body = request.get_json(force=True) or {}
        projects.create(str(body.get("name", "")).strip(), (body.get("copy_from") or "").strip() or None)
        return jsonify({"ok": True})

    @app.route("/api/projects/<name>/enabled", methods=["POST"])
    def api_projects_enable(name):
        body = request.get_json(force=True) or {}
        projects.set_enabled(name, bool(body.get("enabled")))
        return jsonify({"ok": True, "note": "the supervisor applies it within a few seconds"})

    @app.route("/api/projects/<name>/default", methods=["POST"])
    def api_projects_default(name):
        projects.set_default(name)
        return jsonify({"ok": True})

    @app.route("/api/projects/<name>", methods=["DELETE"])
    def api_projects_delete(name):
        projects.delete(name)
        return jsonify({"ok": True, "note": "moved to config/.trash"})

    # ---------------------------------------------------------------- console options (projects.yml -> web)
    @app.route("/api/console")
    def api_console():
        w = console_cfg()
        auth = dict(w.get("auth") or {})
        out = {"title": w.get("title") or "Alertmanager", "language": w.get("language") or "en", "theme": w.get("theme") or "auto",
               "auth": {"username": auth.get("username") or "", "password": "", "has_password": bool(auth.get("password"))}}
        return jsonify(out)

    @app.route("/api/console", methods=["PUT"])
    def api_console_put():
        body = request.get_json(force=True) or {}
        if body.get("language") not in (None, "", "en", "vi"):
            raise ValueError("language must be en or vi")
        if body.get("theme") not in (None, "", "auto", "light", "dark"):
            raise ValueError("theme must be auto, light or dark")
        reg = registry()
        w = dict(reg.get("web") or {})
        old_auth = dict(w.get("auth") or {})
        w["title"] = (body.get("title") or "Alertmanager").strip()
        w["language"] = body.get("language") or "en"
        w["theme"] = body.get("theme") or "auto"
        a = body.get("auth") or {}
        if a.get("username"):
            pw = a.get("password") or ""
            if not pw and old_auth.get("username") == a["username"] and old_auth.get("password"):
                pw = old_auth["password"]
            if not pw:
                raise ValueError("a password is required for a new login")
            w["auth"] = {"username": str(a["username"]).strip(), "password": pw if is_hashed(pw) else generate_password_hash(pw)}
        else:
            w.pop("auth", None)
        reg["web"] = w
        projects.save(reg)
        return jsonify({"ok": True})

    # ---------------------------------------------------------------- overview
    @app.route("/api/overview")
    def api_overview():
        p = P()
        cfg = p.config()
        st = p.store()
        entries = st.read_state()
        now = time.time()
        engine.apply_antispam_config(cfg.get("default") or {})
        alerts = []
        closed = 0
        for e in entries:
            if e.get("closed"):
                closed += 1
                continue
            d = e.get("data") or {}
            title = (e.get("static_msg") or "").split("\n", 1)[0].strip("- ").strip() or (d.get("rule_key") or "").split("#")[0]
            alerts.append({
                "id": e.get("id"), "title": title, "rule_key": d.get("rule_key") or d.get("metric_name"),
                "group": d.get("group_name"),
                "labels": {k: v for k, v in d.items() if k not in ("metric_name", "rule_key", "group_name", "__name__")},
                "value": e.get("value"), "pending_band": e.get("pending_band"),
                "alert": bool(e.get("alert")), "silenced": bool(e.get("silenced")),
                "recovering": e.get("compare") is False, "recover_verify": e.get("recover_verify"),
                "verify": e.get("verify"), "count": e.get("count"),
                "since": e.get("timestamp"), "age": now - (e.get("timestamp") or now),
                "quiet": bool(e.get("quiet")), "flaps": e.get("flaps") or 0,
                "flap_muted_until": e.get("flap_muted_until") or 0,
                "silence": (engine.active_silence(e, now) or {}).get("id"),
            })
        alerts.sort(key=lambda a: (not a["alert"], a["silenced"], -(a["age"] or 0)))
        groups = prom_groups(cfg)
        health = st.read_health()
        meta = st.read_loop_meta() or {}
        interval = (cfg.get("default") or {}).get("interval", 30)
        last = meta.get("ts")
        engine_state = "unknown" if not last else ("running" if now - last < max(3 * interval, 60) else "stale")
        counts = {
            "alerting": sum(1 for a in alerts if a["alert"] and not a["silenced"]),
            "silenced": sum(1 for a in alerts if a["alert"] and a["silenced"]),
            "pending": sum(1 for a in alerts if not a["alert"]),
            "recovering": sum(1 for a in alerts if a["recovering"]),
            "quiet": sum(1 for a in alerts if a["quiet"]),
            "closed": closed,
            "silences": sum(1 for s_ in engine.SILENCES if s_["until"] is None or s_["until"] > now),
        }
        return jsonify({
            "project": p.name, "now": now, "alerts": alerts, "counts": counts,
            "groups": {g: {"endpoints": [sp["endpoint"] for sp in specs], "specs": specs, "health": health.get(g, {})}
                       for g, specs in prom_specs(cfg).items()},
            "engine": {"state": engine_state, "last": last, "age": (now - last) if last else None, **meta},
            "interval": interval,
            "store": {"type": st.type},
        })

    @app.route("/api/events")
    def api_events():
        st = P().store()
        return jsonify({"events": st.read_events(limit=int(request.args.get("limit", 200)),
                                                 since=request.args.get("since", type=float))})

    @app.route("/api/stats")
    def api_stats():
        st = P().store()
        days = int(request.args.get("days", 14))
        since = time.time() - days * 86400
        events = st.read_events(limit=20000, since=since)
        per_day = {}
        per_rule = {}
        mttr = []
        for e in events:
            day = time.strftime("%Y-%m-%d", time.localtime(e.get("ts", 0)))
            k = e.get("kind")
            per_day.setdefault(day, {"alert": 0, "RESOLVED": 0, "band-change": 0, "silenced": 0})
            if k in per_day[day]:
                per_day[day][k] += 1
            if k in ("alert", "band-change"):
                t = e.get("title") or "?"
                per_rule[t] = per_rule.get(t, 0) + 1
            if k == "RESOLVED" and e.get("since"):
                mttr.append(e["ts"] - e["since"])
        days_list = [time.strftime("%Y-%m-%d", time.localtime(time.time() - i * 86400)) for i in range(days - 1, -1, -1)]
        return jsonify({
            "days": [{"day": d, **per_day.get(d, {"alert": 0, "RESOLVED": 0, "band-change": 0, "silenced": 0})} for d in days_list],
            "top_rules": sorted(({"title": t, "count": c} for t, c in per_rule.items()), key=lambda x: -x["count"])[:10],
            "mttr": (sum(mttr) / len(mttr)) if mttr else None, "resolved": len(mttr),
            "total": len(events),
        })

    # ---------------------------------------------------------------- datasources / metrics / targets
    @app.route("/api/datasources")
    def api_datasources():
        p = P()
        cfg = p.config()
        specs = prom_specs(cfg)
        health = p.store().read_health()
        now = time.time()
        jobs_ = [(g, sp) for g, lst in specs.items() for sp in lst]

        def probe(j):
            g, sp = j
            if sp["maintenance"]:
                r = {"endpoint": sp["endpoint"], "up": None, "latency_ms": None, "error": None}
            else:
                r = endpoint_status(sp["endpoint"])
            r.update(priority=sp["priority"], maintenance=sp["maintenance"],
                     maintenance_until=sp["maintenance_until"], note=sp["note"])
            return g, r

        with ThreadPoolExecutor(max_workers=16) as pool:
            res = list(pool.map(probe, jobs_))
        out = {}
        for g, r in res:
            h = (health.get(g) or {}).get(r["endpoint"]) or {}
            r["disabled_until"] = h.get("disabled_until") or 0
            r["cooldown"] = max(0, (h.get("disabled_until") or 0) - now)
            r["fail_count"] = h.get("fail_count", 0)
            r["last_ok"] = h.get("last_ok")
            out.setdefault(g, []).append(r)
        return jsonify({"groups": out})

    @app.route("/api/datasources/maintenance", methods=["POST"])
    def api_ds_maintenance():
        """Put one endpoint in / out of maintenance: {group, endpoint, minutes | until | off: true}."""
        p = P()
        body = request.get_json(force=True) or {}
        g, ep = str(body.get("group")), str(body.get("endpoint"))
        cfg = p.config()
        d = cfg.get("default") or {}
        prom = (d.get("datasources") or {}).get("prometheus")
        if isinstance(prom, list):
            raise ValueError("convert datasources.prometheus to named groups first")
        lst = list((prom or {}).get(g) or [])
        idx = next((i for i, x in enumerate(lst) if (x.get("endpoint") if isinstance(x, dict) else str(x)) == ep), None)
        if idx is None:
            raise FileNotFoundError(f"endpoint {ep} not in group {g}")
        item = dict(lst[idx]) if isinstance(lst[idx], dict) else {"endpoint": ep}
        item.pop("maintenance", None)
        item.pop("maintenance_until", None)
        if not body.get("off"):
            if body.get("until"):
                until = parse_until(body["until"])
            else:
                until = time.time() + int(body.get("minutes") or 60) * 60
            item["maintenance_until"] = datetime.datetime.fromtimestamp(until).isoformat(timespec="seconds")
            if body.get("note"):
                item["note"] = str(body["note"])
        # keep the short "host:port" form when nothing else is set
        lst[idx] = item if set(item) - {"endpoint"} else ep
        prom[g] = lst
        p.write_default(d)
        return jsonify({"ok": True, "endpoint": lst[idx]})

    @app.route("/api/prom/query")
    def api_prom_query():
        p = P()
        groups = prom_groups(p.config())
        g = request.args.get("group") or next(iter(groups), None)
        q = request.args.get("q") or "up"
        ep = request.args.get("endpoint") or pick_endpoint(groups.get(g, []))
        if not ep:
            raise ValueError(no_endpoint_error(p.config(), g))
        data = prom_get(ep, "/api/v1/query", {"query": q})
        return jsonify({"group": g, "endpoint": ep, "query": q, "result": data.get("data", {}).get("result", []),
                        "status": data.get("status")})

    @app.route("/api/prom/targets")
    def api_prom_targets():
        p = P()
        groups = prom_groups(p.config())
        g = request.args.get("group") or next(iter(groups), None)
        ep = request.args.get("endpoint") or pick_endpoint(groups.get(g, []))
        if not ep:
            raise ValueError(no_endpoint_error(p.config(), g))
        data = prom_get(ep, "/api/v1/targets")
        active = data.get("data", {}).get("activeTargets", [])
        return jsonify({"group": g, "endpoint": ep, "targets": active, "dropped": len(data.get("data", {}).get("droppedTargets", []))})

    @app.route("/api/metrics/live")
    def api_metrics_live():
        """Evaluate every rule's query right now (no state involved)."""
        p = P()
        cfg = p.config()
        rules = p.internal_rules()
        groups = prom_groups(cfg)
        want = request.args.get("group")
        eps, eps_err = {}, {}
        for g, lst in groups.items():
            if want and g != want:
                continue
            eps[g] = pick_endpoint(lst)
            if not eps[g]:
                eps_err[g] = no_endpoint_error(cfg, g)
        queries = []
        for r in rules:
            if r.get("enable", True) and r["query"] not in queries:
                queries.append(r["query"])
        tasks = [(g, ep, q) for g, ep in eps.items() if ep for q in queries]

        def fetch(t):
            g, ep, q = t
            try:
                return t, prom_get(ep, "/api/v1/query", {"query": q}, timeout=5).get("data", {}).get("result", []), None
            except Exception as e:
                return t, [], str(e)[:200]

        with ThreadPoolExecutor(max_workers=16) as pool:
            fetched = {t: (res, err) for t, res, err in pool.map(fetch, tasks)}
        out = []
        for r in rules:
            if not r.get("enable", True):
                continue
            opts = {"series_match": r.get("series_match"), "series_exclude": r.get("series_exclude")}
            rows = []
            errors = []
            for g, ep in eps.items():
                if not ep:
                    errors.append(eps_err.get(g) or f"{g}: no reachable endpoint")
                    continue
                res, err = fetched.get((g, ep, r["query"]), ([], None))
                if err:
                    errors.append(f"{g}: {err}")
                for item in res:
                    m = item.get("metric") or {}
                    if not engine._series_selected(m, opts):
                        continue
                    try:
                        v = float(item["value"][1])
                    except Exception:
                        continue
                    alerting, band, level, name = classify(r, v)
                    rows.append({"group": g, "labels": {k: x for k, x in m.items() if k != "__name__"},
                                 "value": v, "alerting": alerting, "band": band, "level": level, "name": name})
            rows.sort(key=lambda x: (not x["alerting"], x["group"]))
            out.append({"title": r["title"], "key": r.get("_key"), "query": r["query"], "compare": r["compare"],
                        "verify": r["msg"]["verify"], "series": rows, "errors": errors,
                        "alerting": sum(1 for x in rows if x["alerting"]), "total": len(rows)})
        return jsonify({"rules": out, "endpoints": eps})

    # ---------------------------------------------------------------- rules
    @app.route("/api/rules")
    def api_rules():
        p = P()
        cfg = p.config()
        defaults = p.defaults(cfg)
        files = []
        for block in p.all_rules():
            errors, warnings = rulefmt.lint(block["rules"], defaults, "")
            files.append({"file": block["file"], "rules": block["rules"], "errors": errors, "warnings": warnings,
                          "v2": [rulefmt.is_v2(r) for r in block["rules"]]})
        return jsonify({"files": files, "defaults": defaults, "severities": list(rulefmt.SEVERITY)})

    @app.route("/api/rules/lint", methods=["POST"])
    def api_rules_lint():
        p = P()
        body = request.get_json(force=True)
        rules = body.get("rules") if "rules" in body else [body.get("rule")]
        errors, warnings = rulefmt.lint(rules, p.defaults(), "")
        preview = None
        if not errors and body.get("rule") is not None:
            internal = rulefmt.normalize_rule(body["rule"], p.defaults())
            preview = []
            for ir in internal:
                for sample in body.get("samples") or []:
                    try:
                        v = float(sample)
                    except Exception:
                        continue
                    alerting, band, level, name = classify(ir, v)
                    alerts = [a for a in ir["alerts"] if a["compare"] == alerting and (a.get("level") in (None, level))]
                    sev = alerts[0]["severity"] if alerts else ("?" if alerting else "OK")
                    msgs = alerts[0]["message"] if alerts else []
                    text = " / ".join(str(m).replace("{{ value }}", str(round(v))).replace("{{ unit }}", str(name or "")) for m in msgs)
                    preview.append({"rule": ir.get("_key"), "value": v, "alerting": alerting, "severity": sev, "message": text})
            internal_keys = [ir.get("_key") for ir in internal]
        else:
            internal_keys = []
        return jsonify({"errors": errors, "warnings": warnings, "preview": preview, "internal": internal_keys})

    @app.route("/api/rules/<path:fname>", methods=["PUT"])
    def api_rules_put(fname):
        p = P()
        rules = (request.get_json(force=True) or {}).get("rules") or []
        errors, warnings = rulefmt.lint(rules, p.defaults(), "")
        if errors:
            return jsonify({"error": "rules are invalid", "errors": errors, "warnings": warnings}), 400
        if fname == "main.yml":
            y = p._rt()
            with open(p.main) as f:
                data = y.load(f) or {}
            data["rules"] = numeric_keys(json.loads(json.dumps(rules)))
            p.backup(p.main)
            with open(p.main + ".tmp", "w") as f:
                y.dump(data, f)
            os.replace(p.main + ".tmp", p.main)
        else:
            p.write_rules(fname, rules)
        return jsonify({"ok": True, "warnings": warnings})

    @app.route("/api/rules/files", methods=["POST"])
    def api_rules_files_add():
        p = P()
        name = (request.get_json(force=True) or {}).get("name", "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]+\.yml", name):
            raise ValueError("file name must look like name.yml")
        cfg = p.config()
        files = p.files(cfg)
        if name not in files:
            d = cfg.get("default") or {}
            d["config_files"] = files + [name]
            p.write_default(d)
        full = p.path(name)
        if not os.path.exists(full):
            with open(full, "w") as f:
                f.write(f"# {name} (rule format v2, see rulefmt.py)\nrules: []\n")
        return jsonify({"ok": True, "files": p.files()})

    @app.route("/api/rules/files/<path:fname>", methods=["DELETE"])
    def api_rules_files_del(fname):
        p = P()
        cfg = p.config()
        d = cfg.get("default") or {}
        d["config_files"] = [f for f in p.files(cfg) if f != fname]
        if not d["config_files"]:
            raise ValueError("at least one rule file must remain")
        p.write_default(d)
        return jsonify({"ok": True, "files": d["config_files"], "note": f"{fname} kept on disk, removed from config_files"})

    # ---------------------------------------------------------------- silences (stored in main.yml -> default.silences)
    def _silences(cfg):
        return list((cfg.get("default") or {}).get("silences") or [])

    @app.route("/api/silences")
    def api_silences():
        now = time.time()
        out = []
        for sl in _silences(P().config()):
            try:
                until = parse_until(sl.get("until"))
            except ValueError:
                until = None
            out.append({**sl, "until_ts": until, "active": until is None or until > now})
        out.sort(key=lambda x: (not x["active"], -(x["until_ts"] or 0)))
        return jsonify({"silences": out, "now": now})

    @app.route("/api/silences", methods=["POST"])
    def api_silences_add():
        p = P()
        body = request.get_json(force=True) or {}
        match = parse_labels(body.get("match"))
        rule = (body.get("rule") or "").strip() or None
        if not match and not rule:
            raise ValueError("a silence needs a label match or a rule pattern")
        if rule:
            re.compile(rule)
        for rx in match.values():
            re.compile(rx)
        if body.get("until"):
            until = parse_until(body["until"])
        else:
            until = time.time() + int(body.get("duration_seconds") or 3600)
        cfg = p.config()
        d = cfg.get("default") or {}
        now = time.time()
        keep = []
        for sl in _silences(cfg):      # drop silences expired more than 7 days ago
            try:
                u = parse_until(sl.get("until"))
            except ValueError:
                u = None
            if u is None or u > now - 7 * 86400:
                keep.append(sl)
        sil = {"id": uuid.uuid4().hex[:8], "match": match, "until": datetime.datetime.fromtimestamp(until).isoformat(timespec="seconds"),
               "reason": (body.get("reason") or "").strip(), "by": session.get("user") or "web",
               "created": datetime.datetime.now().isoformat(timespec="seconds")}
        if rule:
            sil["rule"] = rule
        d["silences"] = keep + [sil]
        p.write_default(d)
        return jsonify({"ok": True, "silence": sil})

    @app.route("/api/silences/<sid>", methods=["DELETE"])
    def api_silences_del(sid):
        p = P()
        cfg = p.config()
        d = cfg.get("default") or {}
        before = _silences(cfg)
        d["silences"] = [sl for sl in before if str(sl.get("id")) != sid]
        if len(d["silences"]) == len(before):
            raise FileNotFoundError("silence not found")
        p.write_default(d)
        return jsonify({"ok": True})

    # ---------------------------------------------------------------- settings
    @app.route("/api/settings")
    def api_settings():
        p = P()
        with open(p.main) as f:
            text = f.read()
        cfg = yaml.safe_load(text) or {}
        st_ok, st_detail = p.store().ping()
        d = copy.deepcopy(cfg.get("default") or {})
        auth = ((d.get("web") or {}).get("auth") or {})
        if auth.get("password"):
            auth["password"] = ""          # never sent to the browser; empty on save = keep
            auth["has_password"] = True
        for u in auth.get("users") or []:
            if isinstance(u, dict) and u.get("password"):
                u["password"] = ""
                u["has_password"] = True
        return jsonify({"default": d, "yaml": text, "path": os.path.relpath(p.main, ROOT),
                        "store": {"ok": st_ok, "detail": st_detail},
                        "backups": sorted(os.path.basename(b) for b in glob.glob(os.path.join(p.dir, ".backup", "*")))[-10:]})

    @app.route("/api/settings", methods=["PUT"])
    def api_settings_put():
        p = P()
        body = request.get_json(force=True) or {}
        if "yaml" in body:
            cfg = yaml.safe_load(body["yaml"]) or {}
            _check_default(cfg.get("default") or {})
            p.write_main_text(body["yaml"])
        else:
            d = body.get("default") or {}
            _check_default(d)
            _merge_passwords(d, p.config().get("default") or {})
            hash_passwords(d)
            p.write_default(d)
        return jsonify({"ok": True})

    def _merge_passwords(new, old):
        """Empty password fields from the form mean 'unchanged'."""
        na = ((new.get("web") or {}).get("auth") or {})
        oa = ((old.get("web") or {}).get("auth") or {})
        na.pop("has_password", None)
        if "password" in na and not na["password"]:
            if oa.get("password"):
                na["password"] = oa["password"]
            else:
                na.pop("password", None)
        old_users = {u.get("username"): u.get("password") for u in (oa.get("users") or []) if isinstance(u, dict)}
        for u in na.get("users") or []:
            if isinstance(u, dict):
                u.pop("has_password", None)
                if not u.get("password") and old_users.get(u.get("username")):
                    u["password"] = old_users[u["username"]]

    def _check_default(d):
        for k in ("interval", "datasources", "database", "msg", "config_files"):
            if k not in d:
                raise ValueError(f"default.{k} is required")
        for path, n in (("rule_defaults.notify", (d.get("rule_defaults") or {}).get("notify")),
                        ("msg.default_bot", (d.get("msg") or {}).get("default_bot")),
                        ("healthcheck.telegram", (d.get("healthcheck") or {}).get("telegram"))):
            if isinstance(n, dict) and n.get("topic_id") not in (None, ""):
                rulefmt.check_topic_id(n["topic_id"], path)
        if not prom_specs({"default": d}) or not any(prom_specs({"default": d}).values()):
            raise ValueError("default.datasources.prometheus must have at least one group with an endpoint")
        for g, eps in _raw_groups({"default": d}).items():
            for ep in eps:
                if isinstance(ep, dict):
                    if not ep.get("endpoint"):
                        raise ValueError(f"group {g}: an endpoint entry has no 'endpoint'")
                    if ep.get("priority") not in (None, "") and not isinstance(ep.get("priority"), (int, float)):
                        raise ValueError(f"group {g}: priority of {ep['endpoint']} must be a number")
                    if ep.get("maintenance_until") not in (None, ""):
                        parse_until(ep["maintenance_until"])
        w = d.get("web") or {}
        if w.get("language") not in (None, "", "en", "vi"):
            raise ValueError("web.language must be en or vi")
        if w.get("theme") not in (None, "", "auto", "light", "dark"):
            raise ValueError("web.theme must be auto, light or dark")
        for key, fields in (("digest", ("threshold", "max_items")), ("flapping", ("window_seconds", "max_reopens", "mute_seconds"))):
            for f in fields:
                v = (d.get(key) or {}).get(f)
                if v is not None and (not isinstance(v, (int, float)) or v < 0):
                    raise ValueError(f"{key}.{f} must be a number >= 0")
        for sl in d.get("silences") or []:
            parse_until((sl or {}).get("until"))
        for f in d.get("config_files") or []:
            if not os.path.isfile(P().path(f)):
                raise ValueError(f"config file not found: {f}")

    @app.route("/api/logs")
    def api_logs():
        """Tail of info.log / error.log (+ list of rotated files) from default.logging.dir."""
        p = P()
        cfg = (p.config().get("default") or {}).get("logging") or {}
        d = engine.log_dir(cfg)
        which = request.args.get("file", "info")
        if which not in ("info", "error"):
            raise ValueError("file must be info or error")
        lines_wanted = max(10, min(int(request.args.get("lines", 300)), 5000))
        grep = (request.args.get("q") or "").lower()
        path = os.path.join(d, f"{which}.log")
        tail = []
        if os.path.exists(path):
            with open(path, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                block, data = 64 * 1024, b""
                pos = size
                while pos > 0 and data.count(b"\n") <= lines_wanted * (8 if grep else 1):
                    step = min(block, pos)
                    pos -= step
                    f.seek(pos)
                    data = f.read(step) + data
            tail = data.decode("utf-8", "replace").splitlines()
            if grep:
                tail = [l for l in tail if grep in l.lower()]
            tail = tail[-lines_wanted:]
        files = []
        for f in sorted(glob.glob(os.path.join(d, "*.log*"))):
            st = os.stat(f)
            files.append({"name": os.path.basename(f), "size": st.st_size, "mtime": st.st_mtime})
        return jsonify({"dir": d, "file": which, "lines": tail, "files": files,
                        "settings": engine.log_settings(cfg)})

    @app.route("/api/test/telegram", methods=["POST"])
    def api_test_telegram():
        p = P()
        body = request.get_json(force=True) or {}
        cfg = p.config()
        msg_cfg = (cfg.get("default") or {}).get("msg") or {}
        proxies = None
        tp = msg_cfg.get("telegram_proxies") or {}
        if tp.get("enable"):
            proxies = {"http": f"http://{tp['ipaddr']}:{tp['port']}", "https": f"http://{tp['ipaddr']}:{tp['port']}"}
        text = body.get("text") or f"---- Alertmanager test ----\nProject: {p.name}\nTime: {time.strftime('%Y-%m-%d %H:%M:%S')}\nStatus: web UI test message ✅"
        params = {"chat_id": body.get("chat_id"), "text": text}
        if body.get("topic_id") not in (None, ""):
            params["message_thread_id"] = body["topic_id"]
        r = requests.get(f"https://api.telegram.org/bot{body.get('bot_id')}/sendMessage", params=params, proxies=proxies, timeout=10)
        try:
            payload = r.json()
        except Exception:
            payload = {"raw": r.text[:300]}
        return jsonify({"ok": r.status_code == 200, "status": r.status_code, "response": payload})

    @app.route("/api/test/datasource", methods=["POST"])
    def api_test_datasource():
        ep = (request.get_json(force=True) or {}).get("endpoint")
        return jsonify(endpoint_status(ep))

    # ---------------------------------------------------------------- test lab
    @app.route("/api/testlab/presets")
    def api_presets():
        out = subprocess.run([sys.executable, RUNNER, "--presets"], capture_output=True, text=True, timeout=60)
        for line in out.stdout.splitlines():
            if line.startswith("{"):
                return jsonify(json.loads(line))
        raise RuntimeError(out.stderr[-500:] or "runner produced no output")

    @app.route("/api/testlab/run", methods=["POST"])
    def api_testlab_run():
        body = request.get_json(force=True) or {}
        mode = body.get("mode")
        if mode == "suite":
            cmd = [sys.executable, RUNNER, "--suite"]
        elif mode == "case":
            cmd = [sys.executable, RUNNER, "--case", str(int(body["index"]))]
        elif mode == "custom":
            spec = dict(body.get("spec") or {})
            spec["series"] = [{"labels": parse_labels(s.get("labels")), "values": parse_values(s.get("values"))["values"]}
                              for s in spec.get("series") or []]
            down = set(spec.get("down") or [])
            for s in body.get("spec", {}).get("series") or []:
                down |= set(parse_values(s.get("values"))["down"])
            spec["down"] = sorted(down)
            if spec.get("rule_yaml"):
                spec["rule"] = yaml.safe_load(spec.pop("rule_yaml"))
            cmd = [sys.executable, RUNNER, "--spec", json.dumps(spec)]
        else:
            raise ValueError("mode must be suite|case|custom")
        job_id = uuid.uuid4().hex[:12]
        job = {"id": job_id, "status": "running", "lines": [], "mode": mode, "started": time.time()}
        with jobs_lock:
            jobs[job_id] = job

        def pump():
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=ROOT)
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    obj = {"type": "log", "line": line}
                with jobs_lock:
                    job["lines"].append(obj)
            err = proc.stderr.read()
            proc.wait()
            with jobs_lock:
                if err.strip():
                    job["lines"].append({"type": "log", "line": err.strip()[-2000:]})
                job["status"] = "done" if proc.returncode == 0 else "failed"
                job["ended"] = time.time()

        threading.Thread(target=pump, daemon=True).start()
        return jsonify({"job": job_id})

    @app.route("/api/testlab/jobs/<job_id>")
    def api_testlab_job(job_id):
        offset = int(request.args.get("offset", 0))
        with jobs_lock:
            job = jobs.get(job_id)
            if not job:
                raise FileNotFoundError("job not found")
            return jsonify({"id": job_id, "status": job["status"], "mode": job["mode"],
                            "lines": job["lines"][offset:], "offset": len(job["lines"])})

    return app


def parse_labels(text):
    if isinstance(text, dict):
        return text
    out = {}
    for part in re.split(r"[,\n]+", text or ""):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip().strip('"')
    return out


def parse_values(text):
    """'50, 95x3, -, DOWN, 60' -> values [50,95,95,95,None,None,60], down ticks [6]."""
    if isinstance(text, list):
        return {"values": text, "down": []}
    values, down = [], []
    for tok in re.split(r"[,\s]+", str(text or "").strip()):
        if not tok:
            continue
        rep = 1
        m = re.fullmatch(r"(.+?)[xX*](\d+)", tok)
        if m:
            tok, rep = m.group(1), int(m.group(2))
        for _ in range(rep):
            if tok.lower() in ("-", "null", "none", "absent"):
                values.append(None)
            elif tok.lower() == "down":
                values.append(None)
                down.append(len(values))
            else:
                values.append(float(tok) if "." in tok else int(tok))
    return {"values": values, "down": down}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Alertmanager web UI")
    ap.add_argument("--project", default=None, help="default project (default: config/projects.yml -> default)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--debug", action="store_true")
    a = ap.parse_args()
    reg = projects.load()
    if a.project:
        Project(a.project)  # fail early
    print(f"web UI: http://{a.host}:{a.port}/  (default project {a.project or reg.get('default')}, registry {projects.FILE})")
    make_app(a.project).run(host=a.host, port=a.port, debug=a.debug, threaded=True)
