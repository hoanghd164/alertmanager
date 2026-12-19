"""Read-only PromQL access for outside clients: tokens (only their hash is stored) and bounded GET calls to Prometheus.

Tokens live in the `meta` table of the project's database. They grant ONLY the functions at the bottom of this module (query,
query_range, series, groups); no token can reach any other part of the console. The switch is `query_api.enable` in main.yml.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import secrets
import threading
import time
from typing import Any, Dict, List

from .util import parse_duration

TOKEN_PREFIX = "almq_"
META_KEY = "query_api_tokens"
MAX_TOKENS = 20
MAX_HOURS = 720                      # 30 days
RATE_PER_MIN = 60                    # requests per token per minute (this web process)
MAX_QUERY_LEN = 4000
MAX_BYTES = 8 * 1024 * 1024          # a larger Prometheus answer is refused, not buffered
MAX_RANGE_S = 31 * 86400
MAX_POINTS = 1000                    # per series in a range query
MAX_SERIES = 1000
MAX_TIMEOUT_S = 30
_LOCK = threading.Lock()
_HITS: Dict[str, List[float]] = {}


class QueryApiError(Exception):
    def __init__(self, code: str, message: str):
        Exception.__init__(self, message)
        self.code, self.message = code, message


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


def _load(db) -> List[Dict[str, Any]]:
    try:
        rows = json.loads(db.get_meta(META_KEY) or "[]")
    except (ValueError, TypeError):
        return []
    return [r for r in rows if isinstance(r, dict) and r.get("id") and r.get("hash")] if isinstance(rows, list) else []


def _store(db, rows) -> None:
    db.set_meta(META_KEY, json.dumps(rows))


SCOPES = ("query", "debug")          # query = Prometheus only; debug = that plus read-only views of alm itself (logs, state, DB)


def _public(r, now) -> Dict[str, Any]:
    out = {k: r.get(k) for k in ("id", "name", "created", "expires", "created_by", "last_used")}
    out["scope"] = r.get("scope") if r.get("scope") in SCOPES else "query"          # tokens made before scopes existed are `query`
    out["expired"] = float(r.get("expires") or 0) <= now
    return out


def tokens_list(db, now=None) -> List[Dict[str, Any]]:
    now = time.time() if now is None else now
    return [_public(r, now) for r in _load(db)] if db is not None else []


def token_create(db, name, hours, created_by="", now=None, scope="query") -> Dict[str, Any]:
    """-> the public row plus `token`, which is shown this once and never stored."""
    now = time.time() if now is None else now
    if scope not in SCOPES:
        raise QueryApiError("invalid", "scope must be one of: %s" % ", ".join(SCOPES))
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.@-]{0,39}", name):
        raise QueryApiError("invalid", "name: 1-40 letters, digits, space . _ @ -")
    if isinstance(hours, bool) or not isinstance(hours, (int, float)) or not 1 <= hours <= MAX_HOURS:
        raise QueryApiError("invalid", "hours must be between 1 and %d: a token always expires" % MAX_HOURS)
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    row = {"id": secrets.token_hex(4), "name": name, "hash": _hash(token), "created": now, "expires": now + float(hours) * 3600,
           "created_by": str(created_by)[:64], "last_used": 0, "scope": scope}
    with _LOCK:
        rows = [r for r in _load(db) if float(r.get("expires") or 0) > now]          # expired tokens are dropped here
        if len(rows) >= MAX_TOKENS:
            raise QueryApiError("conflict", "at most %d tokens: revoke one first" % MAX_TOKENS)
        _store(db, rows + [row])
    return dict(_public(row, now), token=token)


def token_revoke(db, token_id) -> Dict[str, Any]:
    with _LOCK:
        rows = _load(db)
        left = [r for r in rows if r["id"] != token_id]
        if len(left) == len(rows):
            raise QueryApiError("not_found", "token not found")
        _store(db, left)
        _HITS.pop(token_id, None)
    return {"revoked": token_id}


def token_check(db, token, now=None, rate=None, need="query") -> Dict[str, Any]:
    """The row of a valid, unexpired token, else QueryApiError(unauthorized / too_many). `need` = the scope of the route:
    a `debug` token may also call `query` routes, a `query` token never reaches `debug` routes."""
    now = time.time() if now is None else now
    bad = QueryApiError("unauthorized", "invalid, expired or revoked token")
    if db is None or not isinstance(token, str) or not token.startswith(TOKEN_PREFIX) or len(token) > 200:
        raise bad
    want = _hash(token)
    row = next((r for r in _load(db) if hmac.compare_digest(str(r["hash"]), want)), None)
    if row is None or float(row.get("expires") or 0) <= now:
        raise bad
    if need == "debug" and row.get("scope") != "debug":
        raise QueryApiError("forbidden", "this token has no access to the debug API (create a token with scope debug)")
    with _LOCK:
        live = set(str(r["id"]) for r in _load(db) if float(r.get("expires") or 0) > now)
        for k in [k for k in _HITS if k not in live]:
            _HITS.pop(k, None)                                  # revoked / expired token ids do not pile up
        hits = _HITS[row["id"]] =[t for t in _HITS.get(row["id"], []) if now - t < 60]
        limit = RATE_PER_MIN if rate is None else int(rate)        # 0 = unlimited (set in Settings > Query API)
        if limit > 0 and len(hits) >= limit:
            raise QueryApiError("too_many", "more than %d requests per minute for this token (raise it in Settings > Query API)" % limit)
        hits.append(now)
    return row


def token_touch(db_rw, token_id, now=None) -> None:
    """Remember the last use, written at most once a minute."""
    now = time.time() if now is None else now
    with _LOCK:
        rows = _load(db_rw)
        row = next((r for r in rows if r["id"] == token_id), None)
        if row is not None and now - float(row.get("last_used") or 0) >= 60:
            row["last_used"] = now
            _store(db_rw, rows)


# -------------------------------------------------------------------------------- parameters
def _text(v, what, required=True) -> str:
    v = (v or "").strip() if isinstance(v, str) else ""
    if required and not v:
        raise QueryApiError("invalid", "%s is required" % what)
    if len(v) > MAX_QUERY_LEN:
        raise QueryApiError("invalid", "%s is longer than %d characters" % (what, MAX_QUERY_LEN))
    return v


def _num(v, what, default, lo, hi) -> float:
    if v in (None, ""):
        return default
    try:
        if isinstance(v, str) and re.fullmatch(r"\s*\d+(\.\d+)?\s*[smhdw]\s*", v):      # "60s", "5m": the same durations the rest of alm takes
            x = float(parse_duration(v.strip()))
        else:
            x = float(v)
    except (TypeError, ValueError):
        raise QueryApiError("invalid", "%s must be a number or a duration like 60s" % what)
    if not math.isfinite(x) or not lo <= x <= hi:
        raise QueryApiError("invalid", "%s must be between %g and %g" % (what, lo, hi))
    return x


def _when(v, what, default, lo, hi, now) -> float:
    """An epoch, or a duration meaning "that long ago" (start=1h, time=5m)."""
    if isinstance(v, str) and re.fullmatch(r"\s*\d+(\.\d+)?\s*[smhdw]\s*", v):
        v = now - float(parse_duration(v.strip()))
    return _num(v, what, default, lo, hi)


def build_request(kind, args, now) -> Dict[str, Any]:
    """Client arguments -> (Prometheus path, parameters). Only these three read paths can ever be called."""
    if kind == "query":
        params = {"query": _text(args.get("query"), "query")}
        if args.get("time") not in (None, ""):
            params["time"] = _when(args.get("time"), "time", now, 0, now + 86400, now)
        return {"path": "/api/v1/query", "params": params}
    if kind in ("query_range", "series"):
        end = _when(args.get("end"), "end", now, 0, now + 86400, now)
        start = _when(args.get("start"), "start", end - 3600, 0, end, now)
        if end - start > MAX_RANGE_S:
            raise QueryApiError("invalid", "the time range is longer than %d days" % (MAX_RANGE_S // 86400))
        if kind == "series":
            return {"path": "/api/v1/series", "params": {"match[]": _text(args.get("match"), "match"), "start": start, "end": end}}
        step = _num(args.get("step"), "step", max(15.0, math.ceil((end - start) / 200.0)), 1, MAX_RANGE_S)
        if (end - start) / step > MAX_POINTS:
            raise QueryApiError("invalid", "more than %d points per series: use a larger step" % MAX_POINTS)
        return {"path": "/api/v1/query_range", "params": {"query": _text(args.get("query"), "query"), "start": start, "end": end, "step": step}}
    raise QueryApiError("not_found", "unknown query kind")
