"""Flask JSON API for the alm console. Every route is a thin wrapper over alm.service.

Security model (see memory/API.md): fail-closed auth, signed session cookie with idle expiry and password-change
revocation, CSRF (JSON content type + same-origin + per-session token), viewer = read-only, bounded inputs,
strict security headers, no stack traces in responses.
"""
from __future__ import annotations

import argparse
import errno
import fcntl
import hmac
import json
import logging
import logging.handlers
import math
import os
import re
import secrets
import sys
import threading
import time
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from flask import Flask, Response, g, jsonify, redirect, request, send_from_directory, session
from flask.sessions import SecureCookieSessionInterface

from alm import auth
from alm import paths
from alm import service
from alm.service import ServiceError
from alm.statemachine import json_safe        # NaN/Inf are kept as sample values since 2026-12-19: never put them on the wire (not valid JSON)

log = logging.getLogger("alm.web")

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
IDLE_SECONDS = 12 * 3600
KNOWN_PROJECTS_TTL = 5.0                          # seconds the project list is cached for token / project checks
EXT_BAD_PER_MIN = 30                              # refused token attempts per client IP per minute before 429
SESSION_MAX_SECONDS = 7 * 86400                 # absolute session lifetime, whatever the activity
MAX_BODY = 1024 * 1024
PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
STATUS = {"not_found": 404, "invalid": 400, "conflict": 409, "forbidden": 403, "unavailable": 503, "internal": 500,
          "unauthorized": 401, "too_many": 429}
# endpoints a user who still has to change the password may call
REVOKED = {}          # session ids ended by logout -> expiry (in memory; a web restart forgets them, the 12 h idle limit still applies)
MUST_CHANGE_OK = ("/api/me", "/api/password", "/api/logout")
# mutations any logged-in user may call (own account)
SELF_SERVICE = ("/api/password", "/api/logout", "/api/rules/check-yaml", "/api/rules/lint",    # these only validate, never write
                "/api/bell/read")                                                              # own read marks
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; font-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


class ApiError(Exception):
    def __init__(self, code, message, status=None, details=None):
        Exception.__init__(self, message)
        self.code, self.message, self.status, self.details = code, message, status or STATUS.get(code, 400), details


def err_response(code, message, status, details=None):
    r = jsonify({"error": {"code": code, "message": message, "details": details}})
    r.status_code = status
    if status == 429 and isinstance(details, dict) and details.get("retry_after"):
        r.headers["Retry-After"] = str(int(details["retry_after"]))
    return r


class _Session(SecureCookieSessionInterface):
    """Secure flag decided per request: web.cookie_secure, or HTTPS seen through a trusted proxy."""

    def get_cookie_secure(self, app):
        try:
            return bool(app.config["ALM_COOKIE_SECURE"] or (app.config["ALM_TRUST_PROXY"] and request.is_secure))
        except Exception:
            return bool(app.config["ALM_COOKIE_SECURE"])


def _write_secret_atomic(path):
    """Write a fresh key to a temp file (0600), fsync, rename over `path` (never leaves a half-written file)."""
    key = secrets.token_hex(32)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(key)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return key


def _load_secret(path):
    """Read (or create, mode 0600) the session signing key stored next to the database. An empty or truncated file
    (crash during the first write) is regenerated atomically; this only logs the users out.
    The whole read-or-create step runs under an flock on `<path>.lock`, so two web processes starting together agree on one key."""
    lock_fd = None
    try:
        lock_fd = os.open(path + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
    except OSError:
        lock_fd = None                                  # cannot lock (read-only fs ...): fall back to the O_EXCL protocol below
    try:
        return _load_secret_locked(path)
    finally:
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)


def _load_secret_locked(path):
    try:
        with open(path) as f:
            key = f.read().strip()
    except FileNotFoundError:
        key = ""
    if len(key) < 32:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
            key = _write_secret_atomic(path)
        except FileExistsError:
            with open(path) as f:
                key = f.read().strip()
            if len(key) < 32:
                key = _write_secret_atomic(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key


def _bad_const(name):
    raise ApiError("invalid", "%s is not allowed in JSON (use a finite number)" % name, 400)


def _finite(o):
    if isinstance(o, float):
        return math.isfinite(o)
    if isinstance(o, dict):
        return all(_finite(v) for v in o.values())
    if isinstance(o, list):
        return all(_finite(v) for v in o)
    return True


def _parse_json(raw):
    """Strict JSON: NaN / Infinity / -Infinity and overflowing literals (1e999) are a 400, never a 500 or invalid output."""
    try:
        d = json.loads(raw.decode("utf-8"), parse_constant=_bad_const)
    except ApiError:
        raise
    except (ValueError, RecursionError):
        raise ApiError("invalid", "body must be valid JSON", 400)
    if not _finite(d):
        raise ApiError("invalid", "numbers must be finite", 400)
    return d


MAX_UNTIL_YEARS = 10
_PATH_RE = re.compile(r"(?<![\w.:/])(?:/[^/\s,;:'\"()\[\]]+)+")
_SECRET_KEY = re.compile(r"(token|password|passwd|secret|api_key)", re.I)


def _basenames(text):
    """Strip directory parts from absolute paths inside a message (viewers must not learn the install layout)."""
    return _PATH_RE.sub(lambda m: m.group(0).rsplit("/", 1)[-1], str(text))


_PATH_SKIP = ("/api/",)                                            # request paths in audit messages are not install paths
_URL_CRED = re.compile(r"(://)[^/\s:@]+:[^/\s@]+@")                 # scheme://user:pass@host
_BARE_CRED = re.compile(r"(?<![\w.@/:=-])[A-Za-z_][\w.-]*:(?=[^\s@/:]*[A-Za-z])[^\s@/:]{3,}@(?=[\w.-])")  # user:pass@host (no scheme)
_REDACT_KEYS = ("msg", "message", "detail", "summary", "text", "cfg_error", "rows")


def _redact_paths(text):
    """Basename-only for absolute paths (viewers must not learn the install layout); /api/... request paths are kept."""
    def sub(m):
        t = m.group(0)
        return t if t.startswith(_PATH_SKIP) else t.rsplit("/", 1)[-1]
    return _PATH_RE.sub(sub, str(text))


def _known_paths(ctx):
    """The install directories/files of this installation (root, config dir, db file, log dir, home), longest first."""
    out = set()
    for fn in (lambda: ctx.base, lambda: ctx.config_dir, lambda: ctx.db_file,
               lambda: paths.log_dir(ctx.base, ctx.settings()), lambda: os.path.expanduser("~")):
        try:
            p = str(fn() or "").rstrip("/")
        except Exception:
            continue
        if not p:
            continue
        for v in (p, os.path.realpath(p), os.path.abspath(p)):      # symlinked home, /private/var vs /var, relative base
            v = v.rstrip("/")
            if v.startswith("/") and len(v) >= 4:                   # never '/', '' or short roots like '/a'
                out.add(v)
    return sorted(out, key=len, reverse=True)


def _mask_known(text, known):
    """Replace only the known install paths by their basename: other paths (mount points, devices) are real data and stay."""
    text = str(text)
    for p in known:
        # left boundary: '/mnt/opt/alm' is not '/opt/alm'; right boundary: '/opt/almost' is not '/opt/alm'
        text = re.sub(r"(?<![\w.:/-])" + re.escape(p) + r"(?![\w.-])", os.path.basename(p), text)
    return text


def _redact_obj(o, key=None, known=None):
    """Deep copy where message-like strings (msg/detail/summary...) lose their directory parts (viewer accounts).
    With `known` (list of install paths) EVERY string is masked by known-path replacement only (debug tokens, event rows)."""
    if isinstance(o, dict):
        return {k: _redact_obj(v, k, known) for k, v in o.items()}
    if isinstance(o, list):
        return [_redact_obj(x, key, known) for x in o]
    if isinstance(o, str):
        if known is not None:
            return _mask_known(o, known)
        if key in _REDACT_KEYS:
            return _redact_paths(o)
    return o


def _mask_creds(text, bare=True):
    """Mask credentials inside a string: `://user:pass@host` and (viewers) a bare `user:pass@host`."""
    text = _URL_CRED.sub(r"\1***:***@", text)
    return _BARE_CRED.sub("***:***@", text) if bare else text


_ENDPOINT_KEY = re.compile(r"proxy|proxies|url|uri|endpoint|addr|ipaddr|host|dsn", re.I)   # keys whose values may be user:pass@host


def _mask_obj(o, bare=True, ep=False):
    """`ep` = an ancestor key (or this one) looks like an endpoint: only then is a scheme-less user:pass@host masked."""
    if isinstance(o, dict):
        return {k: _mask_obj(v, bare, ep or bool(_ENDPOINT_KEY.search(str(k)))) for k, v in o.items()}
    if isinstance(o, list):
        return [_mask_obj(x, bare, ep) for x in o]
    return _mask_creds(o, bare and ep) if isinstance(o, str) else o


_clean = auth.clean_for_log


def _viewer_secrets(o, ep=False):
    """Deep copy where secret-looking strings show at most their last 4 characters (viewer accounts); `scheme://user:pass@`
    is masked in every string, a scheme-less user:pass@host only under endpoint-like keys (proxy, url, host, addr, dsn...)."""
    if isinstance(o, dict):
        return {k: (("***" + v[-4:] if len(v) >= 12 else "***") if _SECRET_KEY.search(str(k)) and isinstance(v, str) and v
                    else _viewer_secrets(v, ep or bool(_ENDPOINT_KEY.search(str(k)))))
                for k, v in o.items()}
    if isinstance(o, list):
        return [_viewer_secrets(x, ep) for x in o]
    return _mask_creds(o, ep) if isinstance(o, str) else o


def web_options(base, config_dir):
    """`web:` section of projects.yml (cookie_secure, trust_proxy, title, language, theme)."""
    try:
        from alm import projects
        w = dict(projects.load(paths.projects_file(base, config_dir), create=False).get("web") or {})
        return {k: (w[k] if k in w else None) for k in ("cookie_secure", "trust_proxy", "title", "language", "theme")}
    except Exception:
        return {}


def create_app(base=None, config_dir=None):
    app = Flask(__name__, static_folder=None)
    opts = web_options(base, config_dir)
    app.config.update(MAX_CONTENT_LENGTH=MAX_BODY, SESSION_COOKIE_NAME="alm_session", SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_PATH="/", JSON_SORT_KEYS=False,
                      ALM_COOKIE_SECURE=bool(opts.get("cookie_secure")), ALM_TRUST_PROXY=bool(opts.get("trust_proxy")),
                      PROPAGATE_EXCEPTIONS=False, ALM_BASE=base)
    app.session_interface = _Session()
    try:
        app.json.default = lambda o: str(o)
        app.json.sort_keys = False
    except Exception:
        pass
    if app.config["ALM_TRUST_PROXY"]:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    ctxs: Dict[Any, Any] = {}
    ctx_lock = threading.Lock()

    def get_ctx(project=None):
        if project is not None and not PROJECT_RE.match(project):
            raise ApiError("invalid", "invalid project name", 400)
        with ctx_lock:
            c = ctxs.get(project)
            if c is None:
                c = ctxs[project] = service.Context(project=project, base=base, config_dir=config_dir)
            return c

    _kp_cache = [-1e9, set()]
    _ext_bad: Dict[str, list] = {}
    _ext_lock = threading.Lock()

    def known_projects(fresh=False):
        """Registered project names: unknown names never reach (or get cached by) the service layer."""
        now = time.monotonic()
        if fresh or now - _kp_cache[0] > KNOWN_PROJECTS_TTL:         # projects.yml is read at most once per TTL, not once per request
            _kp_cache[1] = set(p["name"] for p in service.projects(auth_ctx)["projects"])
            _kp_cache[0] = now
        return _kp_cache[1]

    def ext_bad(ip, now=None, add=False):
        """Per-IP count of refused token attempts in the last minute (add=True records one). -> (count, first_in_window)."""
        now = time.monotonic() if now is None else now
        with _ext_lock:
            hits = [t for t in _ext_bad.get(ip, []) if now - t < 60]
            first = not hits
            if add:
                hits.append(now)
            if hits:
                _ext_bad[ip] = hits
            else:
                _ext_bad.pop(ip, None)
            if len(_ext_bad) > 5000:                          # bound memory against spoofed-IP floods
                for k in list(_ext_bad)[:2500]:
                    _ext_bad.pop(k, None)
            return len(hits), first

    app.extensions["alm_ctx"] = get_ctx
    auth_ctx = get_ctx(None)                      # users live in the default project's database
    try:
        app.secret_key = _load_secret(os.path.join(os.path.dirname(os.path.abspath(auth_ctx.db_rw().path)), ".web_secret"))
    except Exception:
        log.exception("cannot initialise the web secret")
        raise

    # ------------------------------------------------------------------ helpers
    def body():
        if request.content_length and request.content_length > MAX_BODY:
            raise ApiError("invalid", "request body too large", 413)
        raw = request.get_data(cache=True)
        if raw in (b"", None):
            return {}
        d = _parse_json(raw)
        if not isinstance(d, dict):
            raise ApiError("invalid", "body must be a JSON object", 400)
        return d

    def iparam(name, default, lo, hi):
        v = request.args.get(name)
        if v is None or v == "":
            return default
        try:
            n = int(v)
        except ValueError:
            raise ApiError("invalid", "%s must be an integer" % name, 400)
        return max(lo, min(hi, n))

    def fparam(name, default=None):
        v = request.args.get(name)
        if v is None or v == "":
            return default
        try:
            return float(v)
        except ValueError:
            raise ApiError("invalid", "%s must be a number" % name, 400)

    def bfield(d, key, default=False):
        """A JSON boolean field: a missing key gives `default` (None = required), anything but a real bool is a 400."""
        if key not in d:
            if default is None:
                raise ApiError("invalid", "%s is required (true or false)" % key, 400)
            return default
        v = d[key]
        if not isinstance(v, bool):
            raise ApiError("invalid", "%s must be true or false" % key, 400)
        return v

    def sfield(d, key, maxlen=128, required=False):
        v = d.get(key)
        if v is None or v == "":
            if required:
                raise ApiError("invalid", "%s is required" % key, 400)
            return ""
        if not isinstance(v, str):
            raise ApiError("invalid", "%s must be a string" % key, 400)
        return v[:maxlen]

    def str_list(d, key, required=False, allow_dicts=False):
        """A JSON list of strings (or, with allow_dicts, of {endpoint, priority, note} objects); a string or anything else is a 400."""
        v = d.get(key)
        if v is None:
            if required:
                raise ApiError("invalid", "%s is required (a list)" % key, 400)
            return []
        if not isinstance(v, list):
            raise ApiError("invalid", "%s must be a list" % key, 400)
        for x in v:
            if isinstance(x, str):
                continue
            if allow_dicts and isinstance(x, dict):
                continue
            raise ApiError("invalid", "%s items must be strings%s" % (key, " or objects" if allow_dicts else ""), 400)
        return v

    LIST_KEYS = ("depends_on", "match_on", "contacts", "drop_labels", "hide_labels", "show_labels", "members")

    def check_lists(o, keys=LIST_KEYS):
        """Reject a string (or any non-list) for the keys that must be lists of strings."""
        if isinstance(o, dict):
            for k in keys:
                if k in o and o[k] is not None:
                    str_list(o, k)
        return o

    def check_until(v, what="until", current=None):
        """until: finite epoch / ISO / duration / the documented 'forever' keyword; must be in the future and within 10 years.
        `current` = the stored value of the thing being edited: resending it unchanged is not re-validated (a 'forever' or
        already expired silence can still get a new reason)."""
        if v in (None, "", False):
            return v
        if current is not None and not isinstance(v, bool):
            try:
                if float(v) == float(current):
                    return v
            except (TypeError, ValueError):
                pass
        if isinstance(v, bool):
            raise ApiError("invalid", "%s is not a time" % what, 400)
        if isinstance(v, str) and v.strip().lower() in ("forever", "true", "indefinitely"):
            return v
        now = time.time()
        try:
            ts = service.parse_when(v, now, what)
        except ServiceError:
            raise
        except (ValueError, OverflowError, OSError):
            raise ApiError("invalid", "%s is not a valid time" % what, 400)
        if not math.isfinite(ts) or ts <= now:
            raise ApiError("invalid", "%s must be in the future" % what, 400)
        if ts > now + MAX_UNTIL_YEARS * 365 * 86400:
            raise ApiError("invalid", "%s is more than %d years away (use 'forever' for no end)" % (what, MAX_UNTIL_YEARS), 400)
        return v

    def num_field(d, key, default, lo, hi):
        """A JSON number (int, not bool) inside [lo, hi]; a missing key gives the default."""
        v = d.get(key, default)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise ApiError("invalid", "%s must be a number between %s and %s" % (key, lo, hi), 400)
        return v

    def bparam(name):
        return str(request.args.get(name, "")).lower() in ("1", "true", "yes", "on")

    def sparam(name, maxlen=256):
        v = request.args.get(name)
        return None if v in (None, "") else str(v)[:maxlen]

    def public_user(u):
        return {"name": u["name"], "role": u.get("role") or "viewer", "must_change": bool(u.get("must_change"))}

    def start_session(u):
        session.clear()
        session.permanent = False
        session.update({"u": u["name"], "fp": u["fp"], "csrf": secrets.token_urlsafe(24), "last": time.time(), "iat": time.time(), "sid": secrets.token_urlsafe(16)})

    def audit(user, extra=""):
        """Record a mutation as an `audit` event (never the request body: it may carry secrets)."""
        try:
            ctx = g.get("ctx") or auth_ctx
            msg = "%s %s %s" % (user, request.method, request.path)
            if extra:
                msg += " " + extra
            ctx.db_rw().add_events([(time.time(), "audit", None, None, None, "info", "audit", msg, None, None, None)])
        except Exception:
            log.warning("audit write failed", exc_info=True)

    # ------------------------------------------------------------------ guards
    def same_origin():
        origin = request.headers.get("Origin")
        if origin is None:
            return True
        if origin == "null":
            return False
        try:
            return urlsplit(origin).netloc.lower() == request.host.lower()
        except Exception:
            return False

    def ext_guard():
        """/api/ext/*: GET only, `Authorization: Bearer <token>`; the cookie session is ignored here and tokens work nowhere else."""
        g.token = None
        if request.method not in ("GET", "HEAD"):
            return err_response("method_not_allowed", "this API is read only (GET)", 405)
        kind, _, token = request.headers.get("Authorization", "").partition(" ")
        if kind.lower() != "bearer" or not token.strip():
            return err_response("unauthorized", "send Authorization: Bearer <token>", 401)
        ip = str(request.remote_addr or "")
        try:
            proj = sparam("project", 64)
            unknown = proj is not None and proj not in known_projects()
            # the token is validated FIRST: a valid token is never throttled by the bad-attempt counter. An unknown project
            # is checked against the default project (so a typo with a valid token adds no bad hit) and then refused.
            g.ctx = get_ctx(None if unknown else proj)
            g.token = service.query_token_check(g.ctx, token.strip(), "debug" if request.path.startswith("/api/ext/debug/") else "query")
            if unknown:
                g.token = None
                return err_response("unauthorized", "invalid, expired or revoked token", 401)
        except ServiceError as e:
            if e.code == "unauthorized":
                if ext_bad(ip)[0] >= EXT_BAD_PER_MIN:        # only requests with an invalid token are throttled (and counted)
                    return err_response("too_many", "too many refused tokens from this address, try again later", 429, {"retry_after": 60})
                n, first = ext_bad(ip, add=True)
                if first:                                    # one line per IP per minute, not one per request
                    log.warning("query API: refused token from %s", ip)
            return err_response(e.code, e.message, STATUS.get(e.code, 400))
        except ApiError as e:
            return err_response(e.code, e.message, e.status)
        except Exception:
            log.exception("query API auth failed (failing closed)")
            return err_response("unavailable", "authentication backend unavailable", 503)
        return None

    @app.before_request
    def guard():
        g.user = None
        g.ctx = None
        p = request.path
        if not p.startswith("/api/"):
            return None
        if p.startswith("/api/ext/"):
            return ext_guard()                              # token clients: read only, never a session
        mutation = request.method not in ("GET", "HEAD", "OPTIONS")
        if mutation:
            if request.mimetype != ("application/octet-stream" if p == "/api/config/import" else "application/json"):   # the upload is a raw tar.gz
                return err_response("invalid", "Content-Type must be application/json", 415)
            if not same_origin():
                return err_response("forbidden", "cross-origin request refused", 403)
        if p == "/api/login":
            return None                                     # throttled by service.authenticate; no session yet
        try:
            name = session.get("u")
            if not name:
                return err_response("unauthorized", "authentication required", 401)
            now = time.time()
            if now - float(session.get("last") or 0) > IDLE_SECONDS or now - float(session.get("iat") or 0) > SESSION_MAX_SECONDS:
                session.clear()
                return err_response("unauthorized", "session expired", 401)
            if REVOKED:
                for k in [k for k, exp in REVOKED.items() if exp < now]:
                    REVOKED.pop(k, None)
            if session.get("sid") in REVOKED:
                session.clear()
                return err_response("unauthorized", "session ended", 401)
            row = service.session_user(auth_ctx, name, str(session.get("fp") or ""))
            if not row:                                     # user deleted/locked or password changed
                session.clear()
                return err_response("unauthorized", "session revoked", 401)
            session["last"] = now
            g.user = public_user(row)
        except Exception:
            log.exception("auth resolution failed (failing closed)")
            session.clear()
            return err_response("unavailable", "authentication backend unavailable", 503)
        if mutation:
            tok = request.headers.get("X-ALM-CSRF", "")
            if not tok or not hmac.compare_digest(tok.encode("utf-8", "replace"), str(session.get("csrf") or "").encode("utf-8")):
                return err_response("forbidden", "missing or invalid CSRF token", 403)
        if g.user["must_change"] and p not in MUST_CHANGE_OK:
            return err_response("must_change_password", "password change required", 403)
        if mutation and g.user["role"] != "admin" and p not in SELF_SERVICE:
            return err_response("forbidden", "read-only account", 403)
        try:
            proj = sparam("project", 64)
            if proj is not None and proj not in known_projects(fresh=True):          # logged-in callers: always the current list
                return err_response("not_found", "unknown project", 404)
            g.ctx = get_ctx(proj)
        except ApiError as e:
            return err_response(e.code, e.message, e.status)
        return None

    @app.after_request
    def headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Content-Security-Policy"] = CSP
        resp.headers.setdefault("Cache-Control", "no-store" if request.path.startswith("/api/") else "no-cache")
        return resp

    @app.errorhandler(ApiError)
    def _apierr(e):
        return err_response(e.code, e.message, e.status, e.details)

    @app.errorhandler(ServiceError)
    def _svcerr(e):
        code = getattr(e, "code", "internal")
        msg = getattr(e, "message", None) or str(e)
        if code == "internal":
            log.error("service internal error: %s", msg)
            msg = "internal error"
        return err_response(code, msg, STATUS.get(code, 400), getattr(e, "details", None))

    @app.errorhandler(404)
    def _404(e):
        return err_response("not_found", "not found", 404)

    @app.errorhandler(405)
    def _405(e):
        return err_response("method_not_allowed", "method not allowed", 405)

    @app.errorhandler(413)
    def _413(e):
        return err_response("invalid", "request body too large", 413)

    @app.errorhandler(Exception)
    def _500(e):
        from werkzeug.exceptions import HTTPException
        if isinstance(e, HTTPException):
            return err_response("invalid", e.description or e.name, e.code or 400)
        log.exception("unhandled error")
        return err_response("internal", "internal error", 500)

    # ------------------------------------------------------------------ routes
    def api(rule, methods=("GET",), audited=None):
        """Register a route; mutations are audited after success (audited=True/False overrides)."""
        def deco(fn):
            def wrapper(**kw):
                out = fn(g.ctx, **kw)
                if (audited if audited is not None else request.method != "GET") and g.user:
                    audit(g.user["name"], "project=%s" % getattr(g.ctx, "name", ""))
                if isinstance(out, tuple) and len(out) == 2 and isinstance(out[1], int):
                    r = jsonify(json_safe(out[0]))
                    r.status_code = out[1]
                    return r
                return jsonify(json_safe(out) if out is not None else {"ok": True})
            wrapper.__name__ = "api_" + re.sub(r"\W", "_", rule + "_".join(methods))
            app.route(rule, methods=list(methods))(wrapper)
            return fn
        return deco

    # ---- auth
    @app.route("/api/login", methods=["POST"])
    def login():
        d = body()
        name, pw = str(d.get("username") or d.get("name") or ""), str(d.get("password") or "")
        if not name or not pw or len(name) > 128 or len(pw) > 512:
            raise ApiError("invalid", "username and password are required", 400)
        try:
            user = service.authenticate(auth_ctx, name, pw, ip=request.remote_addr)
        except ServiceError as e:
            if e.code == "forbidden":
                raise ApiError("too_many_attempts", e.message, 429, e.details)
            raise
        for who in auth.THROTTLE.pop_spray():
            audit(_clean(who), "possible password spraying on %s" % _clean(who))
        if not user:
            note = ""
            if request.headers.get("X-Forwarded-For") and not app.config["ALM_TRUST_PROXY"]:
                note = " (X-Forwarded-For present but web.trust_proxy is off: every client behind the proxy shares this IP throttle)"
            log.warning("login failed user=%s ip=%s%s", _clean(name), request.remote_addr, note)
            raise ApiError("invalid_credentials", "invalid username or password", 401)
        start_session(user)
        return jsonify(me_payload(public_user(user)))

    @app.route("/api/logout", methods=["POST"])
    def logout():
        sid = session.get("sid")
        if sid:                                       # the cookie is self-contained: remember the id so a copied cookie stops working
            REVOKED[sid] = time.time() + IDLE_SECONDS
        session.clear()
        return jsonify({"ok": True})

    def me_payload(user):
        ui = web_options(base, config_dir)
        try:
            pj = service.projects(auth_ctx)
            projs = [p["name"] for p in pj["projects"] if p.get("enabled")]
            default = pj.get("default") or auth_ctx.name
        except Exception:
            projs, default = [], None
        return {"user": user, "csrf": session.get("csrf"), "projects": projs, "default_project": default,
                "ui": {"title": ui.get("title") or "Alertmanager", "language": ui.get("language") or "en",
                       "theme": ui.get("theme") or "auto"}}

    @app.route("/api/me")
    def me():
        return jsonify(me_payload(g.user))

    @app.route("/api/password", methods=["POST"])
    def password():
        d = body()
        old, new = str(d.get("old") or ""), str(d.get("new") or "")
        row = service.change_password(auth_ctx, g.user["name"], old, new)
        start_session(row)                                   # old sessions (other browsers) die with the old fingerprint
        audit(g.user["name"], "password changed")
        return jsonify(me_payload(public_user(row)))

    # ---- read-only status
    @api("/api/status")
    def r_status(ctx):
        out = service.status(ctx)
        return out if g.user["role"] == "admin" else _redact_obj(out)

    @api("/api/health")
    def r_health(ctx):
        out = service.health(ctx)
        return out if g.user["role"] == "admin" else _redact_obj(out)

    @api("/api/overview")
    def r_overview(ctx):
        out = {"status": service.status(ctx), "health": service.health(ctx), "events": service.events(ctx, limit=15)}
        try:
            out["endpoints"] = service.endpoints(ctx)
        except ServiceError:
            out["endpoints"] = {"groups": []}
        try:
            out["loops"] = [{"ts": r["ts"], "dur": r["dur"], "firing": r["firing"]}
                            for r in reversed(ctx.db_ro().recent_loops(40))]
        except Exception:
            out["loops"] = []
        try:
            out["switches"] = service.endpoint_history(ctx, since=time.time() - 7 * 86400, limit=10)
        except Exception:
            out["switches"] = []
        return out if g.user["role"] == "admin" else _redact_obj(out)

    @api("/api/alerts")
    def r_alerts(ctx):
        return service.alerts(ctx, state=sparam("state"), severity=sparam("severity"), rule=sparam("rule"),
                              group=sparam("group"), q=sparam("q"), limit=iparam("limit", 200, 1, 500),
                              offset=iparam("offset", 0, 0, 1000000), cat=sparam("cat"), sort=sparam("sort"), direction=sparam("dir"))

    @api("/api/bell")
    def r_bell(ctx):
        return service.bell(ctx, g.user["name"], limit=iparam("limit", 50, 1, 500), show=sparam("show", 16))

    @api("/api/bell/read", ("POST",), audited=False)
    def r_bell_read(ctx):
        """Own read marks only: {all: true, upto[, show]} or {id, event}. Any logged-in user."""
        d = body()
        if bfield(d, "all"):
            service.bell_read(ctx, g.user["name"], upto=d.get("upto"), show=d.get("show"))
        else:
            service.bell_read(ctx, g.user["name"], alert=d.get("id") or "", event=d.get("event"))
        return service.bell(ctx, g.user["name"], show=sparam("show", 16))

    @api("/api/alerts/silence", ("POST",))
    def r_alert_silence(ctx):
        d = body()
        return service.silence_save(ctx, id=None, rule=d.get("rule"), match=d.get("match") or {}, until=check_until(d.get("until")),
                                    reason=d.get("reason") or "", by=g.user["name"])

    @api("/api/alerts/<alert_id>")
    def r_alert(ctx, alert_id):
        try:
            alert_id = int(alert_id)
        except ValueError:
            pass
        return service.alert(ctx, alert_id)

    @api("/api/alerts/<alert_id>/timeline")
    def r_alert_timeline(ctx, alert_id):
        return service.alert_timeline(ctx, alert_id, episode=sparam("episode", 32))

    @api("/api/alerts/<alert_id>/values")
    def r_alert_values(ctx, alert_id):
        return service.alert_values(ctx, alert_id, episode=sparam("episode", 32))

    @api("/api/alerts/<alert_id>/reset", ("POST",))
    def r_alert_reset(ctx, alert_id):
        """Forget one tracked alert (keeps the rule and its baseline); the engine does it on its next loop. Admin; audited."""
        return service.alert_reset(ctx, alert_id, dry=bfield(body(), "dry"))

    @api("/api/alerts/<alert_id>/ack", ("POST",))
    def r_alert_ack(ctx, alert_id):
        """Mark an alert as known (hidden from the working lists until it recovers or `until`). Admin; audited. Never changes sending."""
        d = body()
        return service.alert_ack(ctx, alert_id, d.get("reason"), g.user["name"], until=d.get("until"))

    @api("/api/alerts/<alert_id>/ack", ("DELETE",))
    def r_alert_unack(ctx, alert_id):
        return service.alert_unack(ctx, alert_id)

    @api("/api/alerts/ack", ("POST",))
    def r_alerts_ack(ctx):
        """Acknowledge several alerts with one reason: {ids: [...], reason, until?}. Per-id failures are reported, not fatal."""
        d = body()
        ids = d.get("ids")
        if not isinstance(ids, list) or not ids or len(ids) > 500 or not all(isinstance(x, str) for x in ids):
            raise ApiError("invalid", "ids must be a list of 1..500 alert ids", 400)
        service._ack_reason(d.get("reason"))                       # validated ONCE, before anything is written (a 400 means nothing changed)
        service._ack_until(d.get("until"), ctx.now())
        ctx.db_rw().prune_acks()
        done, failed = [], []
        for i in ids:
            try:
                service.alert_ack(ctx, i, d.get("reason"), g.user["name"], until=d.get("until"), prune=False)
                done.append(i)
            except ServiceError as e:
                failed.append({"id": i, "error": e.message})
        return {"acked": len(done), "failed": failed}

    @api("/api/events")
    def r_events(ctx):
        out = service.events(ctx, limit=iparam("limit", 100, 1, 1000), kind=sparam("kind"), rule=sparam("rule"),
                             group=sparam("group"), before_id=iparam("before_id", None, 1, 2 ** 62))
        return out if g.user["role"] == "admin" else _redact_obj(out, known=_known_paths(ctx))

    # ---- rules
    @api("/api/rules")
    def r_rules(ctx):
        return service.rules(ctx)

    @api("/api/rules", ("POST",))
    def r_rule_new(ctx):
        d = body()
        return service.rule_save(ctx, check_lists(d.get("rule", d)), orig_id=None), 201

    @api("/api/rules/lint", ("POST",), audited=False)
    def r_rule_lint(ctx):
        d = body()
        return service.rule_lint(ctx, check_lists(d.get("rule", {})), orig_id=d.get("orig_id"))

    @api("/api/rules/simulate", ("POST",), audited=False)
    def r_rule_sim(ctx):
        d = body()
        iv = d.get("interval", 30)
        if isinstance(iv, bool) or not isinstance(iv, (int, float)) or iv < 1 or iv > 86400:
            raise ApiError("invalid", "interval must be 1..86400 seconds", 400)
        vals = str(d.get("values") or "")
        if len(vals) > 20000:
            raise ApiError("invalid", "values too long", 400)
        return service.rule_simulate(ctx, d.get("rule") or d.get("id"), vals, interval=iv, hold=d.get("hold"))

    @api("/api/rules/import", ("POST",))
    def r_rule_import(ctx):
        """Import rules from YAML text ({rules: [...]} or a bare list); the logic lives in service.rule_import."""
        d = body()
        return service.rule_import(ctx, d.get("text"), overwrite=bfield(d, "overwrite"))

    @api("/api/rules/check-yaml", ("POST",), audited=False)
    def r_rule_check_yaml(ctx):
        """Validate pasted rules YAML (syntax + lint per rule) without saving; any signed-in user."""
        d = body()
        if not isinstance(d.get("text"), str):
            raise ApiError("invalid", "text must be a string", 400)
        return service.rule_check_text(ctx, d["text"], with_rules=d.get("with_rules") is True)

    @api("/api/rules/samples")
    def r_rule_samples(ctx):
        """Ready-to-edit manifests of both rule types."""
        return service.rule_samples(ctx)

    @api("/api/rules/detect-labels", ("POST",), audited=False)
    def r_rule_detect_labels(ctx):
        """Run the editor's query once on a live Prometheus and list the label names (for hide_labels / show_labels). Stores nothing."""
        d = body()
        return service.rule_detect_labels(ctx, d.get("query"), sfield(d, "groups", 256) or ".*")

    @api("/api/rules/preview", ("POST",), audited=False)
    def r_rule_preview(ctx):
        """The message an alert of this unsaved rule would carry (a real series when labels/value are given). Sends and stores nothing."""
        d = body()
        if not isinstance(d.get("rule"), dict):
            raise ApiError("invalid", "rule must be a mapping", 400)
        return service.rule_preview(ctx, check_lists(d["rule"]), labels=d.get("labels"), value=d.get("value"),
                                    grp=sfield(d, "group") or None, kind=sfield(d, "kind") or "alert")

    @api("/api/rules/add-matcher", ("POST",), audited=False)
    def r_rule_add_matcher(ctx):
        """Rewrite a PromQL text: add `label op "value"` to every metric selector (the editor's exclude/only-this-value suggestion). Pure text."""
        d = body()
        return service.promql_add_matcher(sfield(d, "query", 20000), sfield(d, "label", 128), sfield(d, "op", 4), d.get("value") if isinstance(d.get("value"), str) else None)

    @api("/api/rules/test-query", ("POST",), audited=False)
    def r_rule_test_query(ctx):
        """A few real series of this unsaved rule's query, with the level each would get. Sends and stores nothing."""
        d = body()
        if not isinstance(d.get("rule"), dict):
            raise ApiError("invalid", "rule must be a mapping", 400)
        return service.rule_test_query(ctx, check_lists(d["rule"]))

    @api("/api/rules/<rule_id>")
    def r_rule(ctx, rule_id):
        return service.rule(ctx, rule_id)

    @api("/api/rules/<rule_id>", ("PUT",))
    def r_rule_put(ctx, rule_id):
        d = body()
        return service.rule_save(ctx, check_lists(d.get("rule", d)), orig_id=rule_id)

    @api("/api/rules/<rule_id>", ("DELETE",))
    def r_rule_del(ctx, rule_id):
        return service.rule_delete(ctx, rule_id, purge=bparam("purge_history"))     # ?purge_history=1 also deletes events/baselines/silences

    @api("/api/rules/<rule_id>/enable", ("POST",))
    def r_rule_en(ctx, rule_id):
        d = body()
        return service.rule_set_enabled(ctx, rule_id, bfield(d, "enabled", None))

    @api("/api/rules/<rule_id>/test", ("POST",), audited=False)
    def r_rule_test(ctx, rule_id):
        d = body()
        lim = d.get("limit", 50)
        if isinstance(lim, bool):
            raise ApiError("invalid", "limit must be a number", 400)
        lim = max(1, min(500, lim)) if isinstance(lim, int) else 50
        return service.rule_test(ctx, rule_id, group=sfield(d, "group") or None, limit=lim)

    @api("/api/rules/<rule_id>/send-test", ("POST",), audited=False)
    def r_rule_send_test(ctx, rule_id):
        """Render a sample alert of the rule and (unless preview) really send it to a receiver/group: always, even with send_msg false."""
        d = body()
        target = sfield(d, "target")
        preview = bfield(d, "preview")
        band = d.get("band")
        if band is not None and not isinstance(band, (str, int, float)) or isinstance(band, bool):
            raise ApiError("invalid", "band must be a string or number", 400)
        out = service.rule_send_test(ctx, rule_id, target, band=band, preview=preview, kind=sfield(d, "kind") or "alert",
                                     live=not bfield(d, "sample"))      # real series by default; sample=true = made-up host (CLI/tests)
        if not preview and g.user:
            audit(g.user["name"], "rule-send-test rule=%s target=%s" % (rule_id, target))
        return out

    @api("/api/alerts/<alert_id>/query", ("POST",), audited=False)
    def r_alert_query(ctx, alert_id):
        """The rule's query narrowed to this alert's labels; run=true also runs it once on the alert's group. Read only."""
        return service.alert_query(ctx, alert_id, run=bfield(body(), "run", False))

    @api("/api/alerts/<alert_id>/send-test", ("POST",), audited=False)
    def r_alert_send_test(ctx, alert_id):
        """Render the message of this real series and (unless preview) send it as [TEST]. Never changes the state database."""
        d = body()
        target = sfield(d, "target")
        preview = bfield(d, "preview")
        out = service.alert_send_test(ctx, alert_id, target, preview=preview, kind=sfield(d, "kind") or "alert")
        if not preview and g.user:
            audit(g.user["name"], "alert-send-test alert=%s target=%s" % (alert_id, target))
        return out

    # ---- endpoints
    @api("/api/endpoints")
    def r_eps(ctx):
        return service.endpoints(ctx)

    @api("/api/endpoints/history")
    def r_ep_hist(ctx):
        return service.endpoint_history(ctx, since=sparam("since", 64), group=sparam("group"),      # "24h", "7d", epoch or ISO: the service parses it
                                        limit=iparam("limit", 200, 1, 2000))

    @api("/api/endpoints/stats")
    def r_ep_stats(ctx):
        return service.endpoint_stats(ctx, days=iparam("days", 30, 1, 365))

    @api("/api/endpoints/probe", ("POST",), audited=False)
    def r_ep_probe(ctx):
        return service.endpoint_probe(ctx, group=sfield(body(), "group") or None)

    @api("/api/endpoints/groups", ("POST",))
    def r_grp_new(ctx):
        d = body()
        return service.group_save(ctx, d.get("name"), str_list(d, "endpoints", allow_dicts=True), str_list(d, "canary"), orig_name=None), 201

    @api("/api/endpoints/groups/<name>", ("PUT",))
    def r_grp_put(ctx, name):
        d = body()
        return service.group_save(ctx, d.get("name") or name, str_list(d, "endpoints", allow_dicts=True), str_list(d, "canary"), orig_name=name,
                                  force=bfield(d, "force"), dry=bfield(d, "dry"))

    @api("/api/endpoints/groups/<name>", ("DELETE",))
    def r_grp_del(ctx, name):
        d = body()
        return service.group_delete(ctx, name, force=bfield(d, "force"), dry=bfield(d, "dry"))

    @api("/api/endpoints/groups/<grp>/endpoints", ("POST",))
    def r_ep_new(ctx, grp):
        d = body()
        return service.endpoint_save(ctx, grp, d.get("endpoint", d), orig_addr=None), 201

    @api("/api/endpoints/groups/<grp>/endpoints/<addr>", ("PUT",))
    def r_ep_put(ctx, grp, addr):
        d = body()
        return service.endpoint_save(ctx, grp, d.get("endpoint", d), orig_addr=addr)

    @api("/api/endpoints/groups/<grp>/endpoints/<addr>", ("DELETE",))
    def r_ep_del(ctx, grp, addr):
        return service.endpoint_delete(ctx, grp, addr)

    @api("/api/endpoints/groups/<grp>/endpoints/<addr>/maintenance", ("POST",))
    def r_ep_maint(ctx, grp, addr):
        return service.endpoint_maintenance(ctx, grp, addr, until=check_until(body().get("until")))

    @api("/api/targets")
    def r_targets(ctx):
        live = bparam("refresh") and g.user["role"] == "admin"      # a live fetch hits Prometheus: admins only
        return service.targets(ctx, group=sparam("group"), down_only=bparam("down_only"), host=sparam("host"),
                               refresh=live, job=sparam("job"))

    @api("/api/targets/host")
    def r_target_host(ctx):
        """Look one host up: its targets, the rules that watch its job, their open alerts and the child alerts held because of them."""
        host = sparam("host", 200)
        if not host or not host.strip():
            raise ApiError("invalid", "host is required", 400)
        live = bparam("refresh") and g.user["role"] == "admin"
        return service.target_show(ctx, host.strip(), group=sparam("group"), refresh=live)

    # ---- notify
    @api("/api/notify")
    def r_notify(ctx):
        out = service.notify_get(ctx)
        return out if g.user["role"] == "admin" else _viewer_secrets(out)

    @api("/api/notify/test", ("POST",), audited=False)
    def r_notify_test(ctx):
        d = body()
        name = sfield(d, "name", 128, required=True)
        out = service.notify_test(ctx, name, text=sfield(d, "text", 2000) or None)
        if g.user:
            audit(g.user["name"], "notify-test name=%s" % name)
        return out

    @api("/api/notify/check", ("POST",), audited=False)
    def r_bot_check(ctx):
        return service.bot_check(ctx, sfield(body(), "id", 128, required=True))

    @api("/api/notify/<kind>", ("POST",))
    def r_notify_new(ctx, kind):
        d = body()
        return service.notify_save(ctx, kind, check_lists(d.get("item", d), ("members", "receivers") if kind == "group" else ()), orig_id=None), 201

    @api("/api/notify/<kind>/<item_id>", ("PUT",))
    def r_notify_put(ctx, kind, item_id):
        d = body()
        return service.notify_save(ctx, kind, check_lists(d.get("item", d), ("members", "receivers") if kind == "group" else ()), orig_id=item_id)

    @api("/api/notify/<kind>/<item_id>", ("DELETE",))
    def r_notify_del(ctx, kind, item_id):
        return service.notify_delete(ctx, kind, item_id)

    # ---- silences
    @api("/api/silences")
    def r_sil(ctx):
        return service.silences(ctx, active_only=bparam("active_only"))

    @api("/api/silences", ("POST",))
    def r_sil_new(ctx):
        d = body()
        return service.silence_save(ctx, id=None, rule=d.get("rule"), match=d.get("match") or {}, until=check_until(d.get("until")),
                                    reason=d.get("reason") or "", by=g.user["name"]), 201

    @api("/api/silences/preview", ("POST",), audited=False)
    def r_sil_prev(ctx):
        d = body()
        return service.silence_preview(ctx, d.get("rule"), d.get("match") or {})

    @api("/api/silences/<sid>", ("PUT",))
    def r_sil_put(ctx, sid):
        d = body()
        found = [x for x in service.silences(ctx) if x.get("id") == sid]
        cur = found[0].get("until") if found else None
        until = d.get("until")
        if until in (None, "", False):
            if not found:                                  # nothing to inherit `until` from: a missing silence is a 404, not a 400
                raise ApiError("not_found", "silence %s not found" % sid, 404)
            until = cur                                    # the UI omits an unchanged `until`
        return service.silence_save(ctx, id=sid, rule=d.get("rule"), match=d.get("match") or {}, until=check_until(until, current=cur),
                                    reason=d.get("reason") or "", by=g.user["name"])

    @api("/api/silences/<sid>", ("DELETE",))
    def r_sil_del(ctx, sid):
        return service.silence_delete(ctx, sid)

    @api("/api/silences/<sid>/expire", ("POST",))
    def r_sil_exp(ctx, sid):
        return service.silence_expire(ctx, sid)

    # ---- state maintenance
    @api("/api/state/orphans")
    def r_orph(ctx):
        return service.state_orphans(ctx, older_s=iparam("older_s", 0, 0, 10 * 365 * 86400))

    @api("/api/state/prune", ("POST",))
    def r_prune(ctx):
        d = body()
        older = d.get("older_s", 0)
        if isinstance(older, bool) or not isinstance(older, int) or older < 0:
            raise ApiError("invalid", "older_s must be a non-negative integer", 400)
        return service.state_prune(ctx, older, dry=bfield(d, "dry", True), wait=bfield(d, "wait", True))

    @api("/api/state/reset", ("POST",))
    def r_reset(ctx):
        d = body()
        if d.get("confirm") != "RESET":
            raise ApiError("invalid", "type RESET in `confirm` to reset state", 400)
        return service.state_reset(ctx, rule=sfield(d, "rule", 128) or None, wait=bfield(d, "wait", True))

    # ---- settings / projects / users
    # ---- read-only query API: token management (admin session) and the token endpoints (/api/ext/, see ext_guard)
    def admin_only():
        if g.user["role"] != "admin":
            raise ApiError("forbidden", "administrators only", 403)

    @api("/api/query-tokens")
    def r_query_tokens(ctx):
        admin_only()
        return service.query_tokens(ctx)

    @api("/api/query-tokens", ("POST",))
    def r_query_token_create(ctx):
        d = body()
        return service.query_token_create(ctx, d.get("name"), d.get("hours"), g.user["name"], d.get("scope") or "query")

    @api("/api/query-tokens/<token_id>", ("DELETE",))
    def r_query_token_revoke(ctx, token_id):
        return service.query_token_revoke(ctx, token_id)

    @api("/api/ext/groups")
    def r_ext_groups(ctx):
        return service.query_api_groups(ctx)

    def ext_run(ctx, kind):
        args = {k: request.args.get(k) for k in ("query", "match", "group", "time", "start", "end", "step", "limit", "timeout")}
        out = service.query_api_run(ctx, kind, {k: v for k, v in args.items() if v is not None})
        log.info("query API: token=%s(%s) ip=%s project=%s kind=%s group=%s ms=%s series=%s error=%s q=%s", g.token["name"], g.token["id"],
                 request.remote_addr, ctx.name, kind, out.get("group"), out.get("took_ms"), out.get("series_count"), bool(out.get("error")),
                 auth.clean_for_log(args.get("query") or args.get("match") or "", 300))
        return out

    @api("/api/ext/query")
    def r_ext_query(ctx):
        return ext_run(ctx, "query")

    @api("/api/ext/query_range")
    def r_ext_range(ctx):
        return ext_run(ctx, "query_range")

    @api("/api/ext/series")
    def r_ext_series(ctx):
        return ext_run(ctx, "series")

    # ---- debug API: tokens of scope `debug`, GET only. The same service functions the console uses, so what a token sees is what the
    # web/CLI show; secrets are masked, nothing here can change state. One log line per call (who, from where, what).
    def dbg(ctx, what, out, **kw):
        log.info("debug API: token=%s(%s) ip=%s project=%s what=%s %s", g.token["name"], g.token["id"], request.remote_addr, ctx.name, what,
                 auth.clean_for_log(" ".join("%s=%s" % kv for kv in sorted(kw.items()) if kv[1] not in (None, "")), 300))
        return _redact_obj(_viewer_secrets(out), known=_known_paths(ctx))          # a debug token must not learn the install paths either

    @api("/api/ext/debug/status")
    def r_dbg_status(ctx):
        return dbg(ctx, "status", {"status": service.status(ctx), "health": service.health(ctx)})

    @api("/api/ext/debug/alerts")
    def r_dbg_alerts(ctx):
        a = {k: sparam(k) for k in ("state", "severity", "rule", "group", "q", "cat", "sort")}
        return dbg(ctx, "alerts", service.alerts(ctx, state=a["state"], severity=a["severity"], rule=a["rule"], group=a["group"], q=a["q"],
                                                 limit=iparam("limit", 200, 1, 500), offset=iparam("offset", 0, 0, 1000000), cat=a["cat"],
                                                 sort=a["sort"], direction=sparam("dir")), **a)

    @api("/api/ext/debug/alerts/<alert_id>/timeline")
    def r_dbg_timeline(ctx, alert_id):
        return dbg(ctx, "timeline", service.alert_timeline(ctx, alert_id, episode=sparam("episode", 32)), alert=alert_id)

    @api("/api/ext/debug/events")
    def r_dbg_events(ctx):
        a = {k: sparam(k) for k in ("kind", "rule", "group")}
        return dbg(ctx, "events", service.events(ctx, limit=iparam("limit", 200, 1, 2000), before_id=iparam("before_id", None, 1, 2 ** 62), **a), **a)

    @api("/api/ext/debug/logs")
    def r_dbg_logs(ctx):
        src = sparam("source", 32) or "engine"
        if src not in ("engine", "supervisor", "web"):
            raise ApiError("invalid", "source must be engine, supervisor or web", 400)
        return dbg(ctx, "logs", service.logs(ctx, source=src, level=sparam("level", 16), q=sparam("q", 100), limit=iparam("limit", 500, 1, 5000),
                                             before=sparam("before", 32)), source=src, level=sparam("level", 16), q=sparam("q", 100))

    @api("/api/ext/debug/rules")
    def r_dbg_rules(ctx):
        return dbg(ctx, "rules", service.rules(ctx))

    @api("/api/ext/debug/rules/<rule_id>")
    def r_dbg_rule(ctx, rule_id):
        return dbg(ctx, "rule", service.rule(ctx, rule_id), rule=rule_id)

    @api("/api/ext/debug/silences")
    def r_dbg_silences(ctx):
        return dbg(ctx, "silences", service.silences(ctx, active_only=bparam("active_only")))

    @api("/api/ext/debug/endpoints")
    def r_dbg_endpoints(ctx):
        return dbg(ctx, "endpoints", {"groups": service.endpoints(ctx),
                                      "history": service.endpoint_history(ctx, since=sparam("since", 64) or "24h", group=sparam("group"), limit=iparam("limit", 200, 1, 2000)),
                                      "stats": service.endpoint_stats(ctx, days=iparam("days", 7, 1, 365))}, since=sparam("since", 64))

    @api("/api/ext/debug/targets")
    def r_dbg_targets(ctx):                                    # from the engine's cache: a token never makes alm call Prometheus here
        return dbg(ctx, "targets", service.targets(ctx, group=sparam("group"), down_only=bparam("down_only"), host=sparam("host"), refresh=False,
                                                   job=sparam("job")), group=sparam("group"), host=sparam("host"))

    @api("/api/ext/debug/settings")
    def r_dbg_settings(ctx):
        return dbg(ctx, "settings", _mask_obj(service.settings_get(ctx), bare=False))

    @api("/api/ext/debug/notify")
    def r_dbg_notify(ctx):
        return dbg(ctx, "notify", service.notify_get(ctx))

    @api("/api/ext/debug/config-check")
    def r_dbg_check(ctx):
        return dbg(ctx, "config-check", service.config_check(ctx, network=False))

    @api("/api/ext/debug/db")
    def r_dbg_db(ctx):
        return dbg(ctx, "db", {"info": {k: v for k, v in service.db_info(ctx).items() if k != "path"}, "tables": service.debug_db_tables(ctx)})

    @api("/api/ext/debug/db/sql")
    def r_dbg_sql(ctx):
        sql = request.args.get("sql")
        return dbg(ctx, "sql", service.debug_db_select(ctx, sql, iparam("limit", 500, 1, 2000)), sql=sql)

    @api("/api/ext/debug/db/<table>")
    def r_dbg_table(ctx, table):
        where = {k[6:]: v for k, v in request.args.items() if k.startswith("where_")}        # ?where_rule_id=disk&where_kind=alert
        return dbg(ctx, "table", service.debug_db_rows(ctx, table, iparam("limit", 100, 1, 2000), iparam("before_id", None, 1, 2 ** 62), where), table=table, **where)

    @api("/api/settings")
    def r_settings(ctx):
        out = service.settings_get(ctx)
        try:
            out["console"] = service.projects(ctx)["web"]
        except Exception:
            out["console"] = {}
        return _mask_obj(out, bare=False) if g.user["role"] == "admin" else _viewer_secrets(out)

    @api("/api/settings/console", ("PUT",))
    def r_settings_console(ctx):
        """Console options (title/language/theme) live in projects.yml, not in a project: no service wrapper exists."""
        d = body()
        from alm import projects as projmod
        try:
            projmod.set_web(title=d.get("title"), language=d.get("language"), theme=d.get("theme"), path=ctx.projects_file)
        except ValueError as e:
            raise ApiError("invalid", str(e), 400)
        return service.projects(ctx)["web"]

    @api("/api/settings", ("PUT",))
    def r_settings_put(ctx):
        d = body()
        patch = d.get("patch", d)
        if isinstance(patch, dict):
            check_lists(patch)
            check_lists(patch.get("rule_defaults"))
        return service.settings_save(ctx, patch)

    @api("/api/projects")
    def r_projects(ctx):
        return service.projects(ctx)

    @api("/api/projects", ("POST",))
    def r_proj_new(ctx):
        d = body()
        return service.project_create(ctx, d.get("name"), d.get("copy_from")), 201

    @api("/api/projects/<name>/enable", ("POST",))
    def r_proj_en(ctx, name):
        return service.project_enable(ctx, name)

    @api("/api/projects/<name>/disable", ("POST",))
    def r_proj_dis(ctx, name):
        return service.project_disable(ctx, name)

    @api("/api/projects/<name>/default", ("POST",))
    def r_proj_def(ctx, name):
        return service.project_set_default(ctx, name)

    @api("/api/projects/<name>", ("DELETE",))
    def r_proj_del(ctx, name):
        return service.project_delete(ctx, name)

    @api("/api/users")
    def r_users(ctx):
        keep = ("name", "role", "must_change", "locked_until", "locked", "last_login", "created")
        rows = service.users(auth_ctx)
        if g.user["role"] != "admin":
            rows = [u for u in rows if u.get("name") == g.user["name"]]          # viewers see only their own account
        return [{k: u.get(k) for k in keep if k in u} for u in rows]   # never pw_hash / fails

    # ---- logs / engine / config / db
    @api("/api/logs")
    def r_logs(ctx):
        src = sparam("source", 32) or "engine"
        if src not in ("engine", "supervisor", "web"):
            raise ApiError("invalid", "source must be engine, supervisor or web", 400)
        lim = iparam("limit", 300, 1, 2000)
        q = sparam("q", 100)
        after = sparam("after", 64)
        cursor = None
        if after:
            try:
                cursor = float(after)
            except ValueError:
                raise ApiError("invalid", "after must be a number", 400)
            if not math.isfinite(cursor):
                raise ApiError("invalid", "after must be a finite number", 400)
        # `q` is a plain case-insensitive substring (done by the service): no regex, so no ReDoS
        # with a cursor the service reads its maximum (5000 lines) and `limit` applies AFTER the cursor filter
        lines = service.logs(ctx, source=src, level=sparam("level", 16), q=q, limit=5000 if cursor is not None else lim,
                             before=sparam("before", 64), all_projects=(g.user["role"] == "admin"))
        truncated = False
        if cursor is not None:
            # the service only keeps its newest 5000 matching lines: when the oldest of them is already at/after the cursor, older new
            # lines may have been dropped (hidden tab, busy log) and the UI is told so
            truncated = len(lines) >= 5000 and _after(lines[0], cursor)
            lines = [x for x in lines if _after(x, cursor)]
            lines = lines[:lim]                     # oldest first: the cursor then advances page by page without gaps
        if g.user["role"] != "admin":
            lines = [dict(x, msg=_redact_paths(x.get("msg", ""))) if isinstance(x, dict) else x for x in lines]
        if bparam("meta"):
            return {"items": lines, "truncated": truncated}
        return lines

    def _after(line, cursor):
        """Keep lines at or after the cursor (cursor = the `ts` of the newest line the client has). `>=` so that lines of the same
        second as the cursor are never lost (this also covers one ts step of DST fall-back skew); the client de-duplicates by
        (ts, seq, text hash)."""
        for key in ("id", "ts", "t"):
            if isinstance(line, dict) and key in line:
                try:
                    return float(line[key]) >= float(cursor)
                except (TypeError, ValueError):
                    return False
        return True

    @api("/api/engine/<kind>", ("POST",))
    def r_engine(ctx, kind):
        if kind not in ("reload", "pause", "resume", "probe_now"):
            raise ApiError("not_found", "unknown engine command", 404)
        return service.engine_control(ctx, kind, wait=bfield(body(), "wait", True))

    @api("/api/config/check")
    def r_cfgcheck(ctx):
        out = service.config_check(ctx, network=bparam("network") and g.user["role"] == "admin")      # a network check probes out: admins only
        if g.user["role"] != "admin":
            out = [dict(x, detail=_basenames(x.get("detail", ""))) if isinstance(x, dict) else x for x in out]
        return out

    @api("/api/db")
    def r_db(ctx):
        out = service.db_info(ctx)
        if g.user["role"] != "admin":
            out = {k: v for k, v in out.items() if k != "path"}       # the file path is for admins only
        return out

    @api("/api/db/backup", ("POST",))
    def r_db_backup(ctx):
        return service.db_backup(ctx, dest=None)              # destination is never client-controlled

    @app.route("/api/config/export")
    def r_config_export():
        admin_only()                                          # the archive holds bot tokens and datasource credentials
        name, data = service.config_export(g.ctx)
        audit(g.user["name"], "project=%s config export" % getattr(g.ctx, "name", ""))
        r = Response(data, mimetype="application/gzip")
        r.headers["Content-Disposition"] = 'attachment; filename="%s"' % name
        r.headers["Cache-Control"] = "no-store"
        return r

    @api("/api/config/import", ("POST",))
    def r_config_import(ctx):
        admin_only()
        if request.content_length and request.content_length > MAX_BODY:
            raise ApiError("invalid", "the file is too large (max %d KB)" % (MAX_BODY // 1024), 413)
        return service.config_import(ctx, request.get_data(cache=True), dry=not bparam("apply"))     # preview unless ?apply=1

    @api("/api/config/reset", ("POST",))
    def r_config_reset(ctx):
        admin_only()
        d = body()
        if bfield(d, "apply", False) and str(d.get("confirm") or "") != "RESET":
            raise ApiError("invalid", "type RESET to confirm", 400)
        return service.config_reset(ctx, dry=not bfield(d, "apply", False))

    @api("/api/db/vacuum", ("POST",))
    def r_db_vacuum(ctx):
        return service.db_vacuum(ctx)

    # ------------------------------------------------------------------ static files
    @app.route("/")
    def index():
        return redirect("/overview.html")

    @app.route("/favicon.ico")
    def favicon():
        return redirect("/assets/favicon.svg")

    @app.route("/<path:filename>")
    def static_files(filename):
        if filename.startswith("api/") or any(part.startswith(".") for part in filename.split("/")):
            raise ApiError("not_found", "not found", 404)
        return send_from_directory(STATIC_DIR, filename)

    return app


def main(argv=None):
    ap = argparse.ArgumentParser(prog="alm web", description="alm web console")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--project", default=None)
    ap.add_argument("--config-dir", default=None)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:                                              # the console's Logs page reads log/web.log
        ld = paths.log_dir()
        os.makedirs(ld, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(os.path.join(ld, "web.log"), maxBytes=10 * 1048576, backupCount=5, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        logging.getLogger().addHandler(fh)
    except Exception:
        log.exception("cannot open log/web.log")
    if a.project:
        os.environ["ALM_PROJECT"] = a.project
    app = create_app(config_dir=a.config_dir)
    try:
        if service.ensure_admin(app.extensions["alm_ctx"](None)):
            log.warning("created the default admin account: its password must be changed at the first login (see the documentation)")
    except Exception:
        log.exception("cannot ensure the default admin")
    try:
        from waitress import serve
    except ImportError:
        serve = None
    try:
        if serve is not None:
            log.info("serving on http://%s:%d (waitress)", a.host, a.port)
            serve(app, host=a.host, port=a.port, threads=8)
        else:
            log.warning("waitress is not installed: using werkzeug's threaded server (fine for light use only)")
            app.run(host=a.host, port=a.port, threaded=True, use_reloader=False)
    except OSError as e:                              # bind failures: one clear line, no traceback
        log.error("%s", listen_error_message(a.host, a.port, e))
        return 2
    return 0


def listen_error_message(host, port, e):
    """A one-line, actionable explanation of why the console could not listen."""
    where = "%s:%s" % (host, port)
    code = getattr(e, "errno", None)
    if code == errno.EADDRINUSE:
        return ("alm web: cannot listen on %s: the port is already in use by another process. Find it with: ss -ltnp | grep ':%s'. "
                "Use a free port: alm web --port <N> (systemd: change --port in alm-web.service, then systemctl daemon-reload && systemctl restart alm-web)"
                % (where, port))
    if code == errno.EACCES:
        return "alm web: cannot listen on %s: permission denied (ports below 1024 need root; use a port >= 1024)" % where
    if code == errno.EADDRNOTAVAIL:
        return "alm web: cannot listen on %s: that address is not configured on this machine (use --host 127.0.0.1 or 0.0.0.0)" % where
    return "alm web: cannot listen on %s: %s" % (where, e)


if __name__ == "__main__":
    sys.exit(main())
