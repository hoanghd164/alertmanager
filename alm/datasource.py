"""Datasource layer: per-group leader election over interchangeable Prometheus replicas.

Each group = several replicas of one logical Prometheus. With cephadm only one replica
holds the ceph metrics at a time although all are up, so every endpoint is lightly probed
(/-/ready, timed `query=1`, canary queries) and ONE leader per group is elected. The engine
queries only the leader. Stability beats speed: the leader is sticky and changes only on
clear evidence (see `elect`).

Layout
- Policy / EpObs / GroupState / Decision : plain data
- elect(gs, now, policy)                 : PURE election function (unit-tested table-driven)
- DatasourceManager                      : probing, state, events, fetching (I/O only here)
- MemoryStore                            : in-memory store implementing the duck-typed store API
"""
from __future__ import annotations

import math
import socket
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .util import Clock, parse_duration, scrub

try:  # optional fast JSON
    import orjson as _orjson

    def _loads(b):
        return _orjson.loads(b)
except Exception:  # pragma: no cover - depends on environment
    import json as _json

    def _loads(b):
        return _json.loads(b)

_INF = float("inf")
STANDBY_DOWN_COOLDOWN_S = 600.0     # min seconds between two "standby endpoint down" messages/events for one endpoint


# --------------------------------------------------------------------------- policy

def _num(d, names, default, conv=float):
    for n in names:
        if n in d and d[n] is not None:
            return conv(d[n])
    return default


def _dur(d, names, default):
    for n in names:
        if n in d and d[n] is not None:
            return parse_duration(d[n], default=0)
    return default


@dataclass
class Policy:
    probe_interval_s: float = 15
    promote_after: int = 3
    promote_min_s: float = 120
    unhealthy_after: int = 2
    nodata_after: int = 2
    latency_ratio: float = 2.0
    latency_min_diff_ms: float = 200
    latency_for_s: float = 300
    min_active_s: float = 600
    failover_grace_loops: int = 2
    timeout_s: float = 5
    max_workers: int = 16
    max_series: int = 200000
    proxies: Optional[Dict[str, str]] = None
    # extra knobs (not in settings.yml defaults; overridable)
    flap_window: int = 20            # probes kept for the error-rate window
    flap_min_samples: int = 10       # window must have this many samples to judge flapping
    flap_error_rate: float = 0.3     # error rate in the window that marks an endpoint as flapping
    ewma_alpha: float = 0.3
    targets_ttl_s: float = 60
    raw: Dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @classmethod
    def from_settings(cls, d=None, override=None):
        """Build from settings['datasource_policy'] (+ optional per-group override dict).

        Accepts the settings.yml names (promote_min_seconds, latency_for: 5m, ...) and the
        short field names (promote_min_s, latency_for_s, ...).
        """
        merged = dict(d or {})
        merged.update(override or {})
        dflt = cls()
        proxies = None
        px = merged.get("proxies")
        if isinstance(px, dict) and px.get("enable"):
            if px.get("http") or px.get("https"):
                proxies = {"http": px.get("http") or px.get("https"), "https": px.get("https") or px.get("http")}
            elif px.get("ipaddr"):
                u = "http://%s:%s" % (px["ipaddr"], px.get("port", 3128))
                proxies = {"http": u, "https": u}
        p = cls(
            probe_interval_s=_dur(merged, ("probe_interval", "probe_interval_s"), dflt.probe_interval_s),
            promote_after=_num(merged, ("promote_after",), dflt.promote_after, int),
            promote_min_s=_dur(merged, ("promote_min_seconds", "promote_min_s"), dflt.promote_min_s),
            unhealthy_after=max(1, _num(merged, ("unhealthy_after",), dflt.unhealthy_after, int)),
            nodata_after=max(1, _num(merged, ("nodata_after",), dflt.nodata_after, int)),
            latency_ratio=_num(merged, ("latency_ratio",), dflt.latency_ratio),
            latency_min_diff_ms=_num(merged, ("latency_min_diff_ms",), dflt.latency_min_diff_ms),
            latency_for_s=_dur(merged, ("latency_for", "latency_for_s"), dflt.latency_for_s),
            min_active_s=_dur(merged, ("min_active_seconds", "min_active_s"), dflt.min_active_s),
            failover_grace_loops=_num(merged, ("failover_grace_loops",), dflt.failover_grace_loops, int),
            timeout_s=_dur(merged, ("timeout_seconds", "timeout_s"), dflt.timeout_s) or dflt.timeout_s,
            max_workers=max(1, _num(merged, ("max_workers",), dflt.max_workers, int)),
            max_series=_num(merged, ("max_series",), dflt.max_series, int),
            proxies=proxies,
            flap_window=max(2, _num(merged, ("flap_window",), dflt.flap_window, int)),
            flap_min_samples=_num(merged, ("flap_min_samples",), dflt.flap_min_samples, int),
            flap_error_rate=_num(merged, ("flap_error_rate",), dflt.flap_error_rate),
            ewma_alpha=_num(merged, ("ewma_alpha",), dflt.ewma_alpha),
            targets_ttl_s=_dur(merged, ("targets_ttl", "targets_ttl_s"), dflt.targets_ttl_s),
        )
        p.raw = merged
        return p

    def with_override(self, override):
        """New Policy = this policy's raw settings + override (override wins)."""
        return Policy.from_settings(self.raw, override)


# --------------------------------------------------------------------------- election (pure)

@dataclass
class EpObs:
    """Observations of one endpoint, as the election sees them."""
    name: str
    priority: int = 0
    maintenance: bool = False
    state: str = "unknown"            # unknown | up | down
    fails: int = 0                    # consecutive failed probes
    ok_streak: int = 0                # consecutive GOOD probes (up AND all canaries pass)
    good_since: Optional[float] = None  # when the current good streak began
    canary_ok: int = 0
    canary_total: int = 0
    nodata_n: int = 0                 # consecutive probes: up but canaries incomplete
    ewma_ms: Optional[float] = None
    latency_ms: Optional[float] = None
    slow_since: Optional[float] = None  # leader only: since when it is meaningfully slower than a candidate
    last_ok: Optional[float] = None
    updated: Optional[float] = None
    leader_since: float = 0.0
    last_err: str = ""
    fetch_fail_n: int = 0             # consecutive failed REAL fetches (a good cheap probe does not reset it)
    recent: List[bool] = field(default_factory=list)  # recent probe outcomes (True = ok), newest last
    fetch_demoted_at: Optional[float] = None  # when it was demoted because of real-fetch failures (no re-promotion for min_active_s)


@dataclass
class GroupState:
    eps: Dict[str, EpObs] = field(default_factory=dict)   # insertion order = config order
    leader: Optional[str] = None
    leader_since: Optional[float] = None


@dataclass
class Decision:
    leader: Optional[str]
    reason: str          # elected | ok | sticky | down | maintenance | nodata | flapping | latency | priority | data_missing | group_down
    switch: bool
    detail: str = ""


def _canary_complete(o):
    return o.canary_total <= 0 or o.canary_ok >= o.canary_total


def _qualified(o):
    return (not o.maintenance) and o.state == "up" and o.fails == 0 and _canary_complete(o)


def _flapping(o, p):
    n = len(o.recent)
    if n < p.flap_min_samples:
        return False
    errs = sum(1 for x in o.recent if not x)
    return errs / float(n) >= p.flap_error_rate


def _promotable(o, now, p):
    return (_qualified(o) and o.ok_streak >= p.promote_after and o.good_since is not None
            and now - o.good_since >= p.promote_min_s and not _flapping(o, p))


def _cooling(o, now, p):
    """Demoted for real-fetch failures less than min_active_s ago: not eligible for leadership again yet."""
    return o.fetch_demoted_at is not None and 0 <= now - o.fetch_demoted_at < p.min_active_s


def _faster(a, b, p):
    """a is meaningfully faster than b (ratio AND absolute difference)."""
    if a.ewma_ms is None or b.ewma_ms is None:
        return False
    return a.ewma_ms * p.latency_ratio <= b.ewma_ms and (b.ewma_ms - a.ewma_ms) >= p.latency_min_diff_ms


def _pick(cands, p):
    """Highest priority first; among equals the config-order first unless another is meaningfully faster."""
    top = max(o.priority for o in cands)
    pool = [o for o in cands if o.priority == top]
    best = pool[0]
    faster = [o for o in pool[1:] if _faster(o, best, p)]
    if faster:                       # the FASTEST meaningfully-faster one, not the first in config order
        best = min(faster, key=lambda o: o.ewma_ms)
    return best


def update_slow(gs, now, p):
    """Maintain leader.slow_since (continuous 'meaningfully slower than a qualified candidate')."""
    lo = gs.eps.get(gs.leader) if gs.leader else None
    for o in gs.eps.values():
        if o is not lo:
            o.slow_since = None
    if lo is None:
        return
    slow = any(c is not lo and _qualified(c) and c.priority >= lo.priority and _faster(c, lo, p)
               for c in gs.eps.values())
    if slow:
        if lo.slow_since is None:
            lo.slow_since = now
    else:
        lo.slow_since = None


def _fallback(gs, p, lo):
    """Nobody passes all canaries: choose the usable endpoint passing the most canaries."""
    usable = [o for o in gs.eps.values()
              if not o.maintenance and o.state == "up" and o.fails < p.unhealthy_after]
    if not usable:
        return None
    best = max(o.canary_ok for o in usable)
    top = [o for o in usable if o.canary_ok == best]
    if lo is not None and lo in top:
        return lo
    return _pick(top, p)


def elect(gs, now, policy):
    """Pure leader election for one group. See module docstring for the rules."""
    p = policy
    eps = gs.eps
    lo = eps.get(gs.leader) if gs.leader else None

    def switch_to(o, reason, detail=""):
        return Decision(o.name, reason, (o is not lo), detail)

    # ---- no (valid) leader yet: first election, or recovery after the group was down
    if lo is None:
        q = [o for o in eps.values() if _qualified(o)]
        if q:
            best = _pick(q, p)
            return Decision(best.name, "elected", True, "%d/%d canaries" % (best.canary_ok, best.canary_total))
        fb = _fallback(gs, p, None)
        if fb is not None:
            return Decision(fb.name, "data_missing", True,
                            "no endpoint passes all canaries; %s has %d/%d" % (fb.name, fb.canary_ok, fb.canary_total))
        return Decision(None, "group_down", gs.leader is not None, "no endpoint up")

    # ---- leader health
    fetch_only = False                  # "down" only because real fetches fail while the cheap probes pass
    if lo.maintenance:
        bad = "maintenance"
    elif lo.state != "up" or lo.fails >= p.unhealthy_after or lo.fetch_fail_n >= p.unhealthy_after:
        bad = "down"
        fetch_only = lo.state == "up" and lo.fails < p.unhealthy_after
    elif (not _canary_complete(lo)) and lo.nodata_n >= p.nodata_after:
        bad = "nodata"
    else:
        bad = None

    others = [o for o in eps.values() if o is not lo]

    if bad:
        why = "%s (fails=%d, fetch_fails=%d, canaries %d/%d%s)" % (bad, lo.fails, lo.fetch_fail_n, lo.canary_ok, lo.canary_total,
                                                   (", err=%s" % lo.last_err) if lo.last_err else "")
        others_ok = others
        if fetch_only:
            # Real-fetch failures only: move to a replica that is not failing the same way and was not itself demoted for
            # fetch failures a moment ago. When no such replica exists the leader stays (switching would only flap).
            others_ok = [o for o in others if o.fetch_fail_n < p.unhealthy_after and not _cooling(o, now, p)]
        tier1 = [o for o in others_ok if _promotable(o, now, p)]
        if tier1:
            return switch_to(_pick(tier1, p), bad, why)
        tier2 = [o for o in others_ok if _qualified(o)]
        if fetch_only and not tier2:
            return Decision(lo.name, "sticky", False, "fetch failures but no better replica: " + why)
        if tier2:   # leader is dead/useless: an unproven qualified candidate beats staying
            return switch_to(_pick(tier2, p), bad, why + "; candidate not yet promoted")
        fb = _fallback(gs, p, lo if bad == "nodata" else None)
        if fb is None:
            return Decision(None, "group_down", True, why)
        if fb is lo:
            return Decision(lo.name, "data_missing", False, "no endpoint passes all canaries")
        return Decision(fb.name, "data_missing", True,
                        "no endpoint passes all canaries; %s has %d/%d; %s" % (fb.name, fb.canary_ok, fb.canary_total, why))

    # ---- leader is healthy: only soft reasons can move it, and only to a promoted candidate
    cands = [o for o in others if _promotable(o, now, p) and not _cooling(o, now, p)]
    target = None
    reason = ""
    detail = ""
    hi = [o for o in cands if o.priority > lo.priority]
    if hi:
        target, reason = _pick(hi, p), "priority"
        detail = "%s has priority %d > %d" % (target.name, target.priority, lo.priority)
    if target is None and _flapping(lo, p) and cands:
        target, reason = _pick(cands, p), "flapping"
        detail = "leader error rate %d/%d" % (sum(1 for x in lo.recent if not x), len(lo.recent))
    if (target is None and lo.slow_since is not None and now - lo.slow_since >= p.latency_for_s):
        same = [o for o in cands if o.priority == lo.priority and _faster(o, lo, p)]
        if same:
            b = min(same, key=lambda o: o.ewma_ms)       # fastest candidate that beats the leader (ties: config order)
            target, reason = b, "latency"
            detail = "leader %.0fms vs %s %.0fms for %ds" % (lo.ewma_ms or 0, b.name, b.ewma_ms or 0, now - lo.slow_since)
    if target is None:
        return Decision(lo.name, "sticky", False, "")
    held = (gs.leader_since is not None) and (now - gs.leader_since < p.min_active_s)
    if held:
        left = int(p.min_active_s - (now - gs.leader_since))
        return Decision(lo.name, "sticky", False, "switch to %s (%s) held by min_active, %ds left" % (target.name, reason, left))
    return Decision(target.name, reason, True, detail)


# --------------------------------------------------------------------------- results & store

@dataclass
class FetchResult:
    ok: Optional[bool]                       # True | False (unreachable/no leader) | None (query rejected, HTTP 4xx)
    series: List[Tuple[dict, float]] = field(default_factory=list)
    endpoint: Optional[str] = None
    err: Optional[str] = None
    truncated: bool = False


@dataclass
class SwitchEvent:
    kind: str            # switch | down | group_down | group_up | nodata
    grp: str
    from_ep: str
    to_ep: str
    reason: str
    detail: str
    ts: float


@dataclass
class ProbeResult:
    ok: bool
    err: str = ""
    latency_ms: Optional[float] = None
    canary_ok: int = 0
    canary_total: int = 0


class MemoryStore(object):
    """In-memory implementation of the store API (tests/dev). The SQLite store has the same methods."""

    def __init__(self):
        self.states = {}
        self.events = []     # (id, ts, grp, from_ep, to_ep, reason, detail, notified)
        self.stats = {}
        self._lock = threading.Lock()

    def load_endpoint_states(self):
        with self._lock:
            return {k: dict(v) for k, v in self.states.items()}

    def save_endpoint_state(self, grp, ep, d):
        with self._lock:
            self.states[(grp, ep)] = dict(d)

    def add_endpoint_event(self, ts, grp, from_ep, to_ep, reason, detail, notified):
        with self._lock:
            eid = len(self.events) + 1
            self.events.append((eid, ts, grp, from_ep, to_ep, reason, detail, int(notified)))
            return eid

    def bump_stats(self, grp, ep, day, probes=0, ok=0, leader_secs=0.0, nodata=0, switches=0, lat_sum=0.0, lat_n=0):
        with self._lock:
            s = self.stats.setdefault((grp, ep, day), dict(probes=0, ok=0, leader_secs=0.0, nodata=0,
                                                          switches=0, lat_sum=0.0, lat_n=0))
            s["probes"] += probes
            s["ok"] += ok
            s["leader_secs"] += leader_secs
            s["nodata"] += nodata
            s["switches"] += switches
            s["lat_sum"] += lat_sum
            s["lat_n"] += lat_n


# --------------------------------------------------------------------------- HTTP helpers

def _errstr(e):
    return scrub("%s: %s" % (type(e).__name__, str(e)[:160]))


def _default_session_factory(workers, proxies):
    def make(addr):
        import requests
        from requests.adapters import HTTPAdapter
        s = requests.Session()
        if not proxies:
            s.trust_env = False            # no per-request environment proxy lookup (measured ~6% of a loop); proxies are explicit in config
        ad = HTTPAdapter(pool_connections=1, pool_maxsize=max(1, workers))
        s.mount("http://", ad)
        s.mount("https://", ad)
        if proxies:
            s.proxies.update(proxies)
        return s
    return make


def _base(addr):
    return addr.rstrip("/") if "://" in addr else "http://" + addr


def _http_json(sess, url, params, timeout):
    """-> (status|None, obj|None, err|None). Never raises."""
    try:
        r = sess.get(url, params=params, timeout=timeout, stream=True)
    except TypeError:                                         # a test double without stream support
        try:
            r = sess.get(url, params=params, timeout=timeout)
        except Exception as e:
            return None, None, _errstr(e)
    except Exception as e:
        return None, None, _errstr(e)
    try:
        body = _read_bounded(r, timeout)
    except _TooBig as e:
        return r.status_code, None, str(e)                   # status set + err set: a rule-specific problem, not a dead endpoint
    except _SlowBody as e:
        return None, None, str(e)
    except Exception as e:
        return None, None, _errstr(e)
    try:
        obj = _loads(body)
    except Exception:
        obj = None
    return r.status_code, obj, None


BODY_MIN_S = 30.0                                        # a body may take at least this long once the headers are in (4 x the read timeout if larger)


MAX_BODY_BYTES = 64 * 1024 * 1024                        # a response body larger than this is refused (memory guard)


class _SlowBody(Exception):
    pass


class _TooBig(Exception):
    pass


def _collect(r):
    """The body of `r`, refusing more than MAX_BODY_BYTES (streamed, so a huge answer never sits in memory whole)."""
    msg = "response body larger than %d MiB (narrow the query)" % (MAX_BODY_BYTES // (1024 * 1024))
    try:
        cl = int((getattr(r, "headers", None) or {}).get("Content-Length") or 0)
    except (TypeError, ValueError, AttributeError):
        cl = 0
    if cl > MAX_BODY_BYTES:
        try:
            r.close()
        except Exception:
            pass
        raise _TooBig(msg)
    it = getattr(r, "iter_content", None)
    if it is None:
        data = r.content
        if len(data) > MAX_BODY_BYTES:
            raise _TooBig(msg)
        return data
    parts = []
    n = 0
    for chunk in it(65536):
        n += len(chunk)
        if n > MAX_BODY_BYTES:
            try:
                r.close()
            except Exception:
                pass
            raise _TooBig(msg)
        parts.append(chunk)
    return b"".join(parts)


def _read_bounded(r, timeout):
    """The body of `r`, read with a TOTAL deadline: requests' timeout is per socket read, so a peer that sends one byte every
    half second would otherwise hold the loop for minutes. A watchdog shuts the socket down when the deadline passes."""
    raw = getattr(r, "raw", None)
    sock = getattr(getattr(raw, "connection", None), "sock", None)
    if sock is None:                                         # urllib3 2.x detaches it: http.client keeps it under _fp.fp.raw._sock
        sock = getattr(getattr(getattr(getattr(raw, "_fp", None), "fp", None), "raw", None), "_sock", None)
    if sock is None:
        return _collect(r)                                   # a test double, or the body is already in memory
    rt = timeout[1] if isinstance(timeout, (tuple, list)) else timeout
    limit = max(4.0 * float(rt or 0), BODY_MIN_S)
    fired = []

    def cut():
        fired.append(1)
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    timer = threading.Timer(limit, cut)
    timer.daemon = True
    timer.start()
    try:
        data = _collect(r)
    except _TooBig:
        raise
    except Exception:
        if fired:
            raise _SlowBody("response body too slow (more than %ds in total)" % limit)
        raise
    finally:
        timer.cancel()
    if fired:
        raise _SlowBody("response body too slow (more than %ds in total)" % limit)
    return data


def _parse_series(data, max_series):
    """data = payload['data'] -> (series, truncated). One tuple per sample, nothing else.
    NaN/Inf samples are KEPT: the series is present. NaN classifies as OK (statemachine.classify), so a firing series whose
    query turns NaN recovers normally instead of looking absent; +/-Inf compare normally against thresholds.
    engine._evaluate collapses duplicate series NaN-safely (a NaN sample never replaces another sample)."""
    rt = data.get("resultType")
    res = data.get("result")
    if rt == "scalar":
        try:
            v = float(res[1])
        except Exception:
            return [], False
        return [({}, v)], False
    if not isinstance(res, list):
        return [], False
    trunc = False
    if max_series and len(res) > max_series:
        res = res[:max_series]
        trunc = True
    out = []
    ap = out.append
    if rt == "matrix":
        for r in res:
            vals = r.get("values")
            if not vals:
                continue
            f = float(vals[-1][1])
            m = r["metric"]
            m.pop("__name__", None)
            ap((m, f))
        return out, trunc
    for r in res:
        try:
            f = float(r["value"][1])
        except Exception:
            continue
        m = r["metric"]
        m.pop("__name__", None)
        ap((m, f))
    return out, trunc


# HTTP statuses of a query that say "this endpoint cannot serve it" (a failover candidate): only 401/403/407 (proxy or auth
# in front). 400/404/422 and 200 "execution" error bodies are deterministic RULE errors ("many-to-many matching", "too many
# samples"): counting them as endpoint failures would make one broken rule flap the leader of the whole group.
ENDPOINT_FAULT_STATUS = (401, 403, 407)
EXEC_ERROR_TYPES = ("internal", "unavailable", "timeout", "canceled")     # 200-body error types that are endpoint faults


def safe_endpoint(addr):
    """An endpoint address with any user:password@ part masked, for messages, events and logs."""
    return scrub(addr if addr is not None else "")


def _query_once(sess, addr, query, timeout, max_series):
    """Run one instant query -> FetchResult (endpoint filled by caller)."""
    status, obj, err = _http_json(sess, _base(addr) + "/api/v1/query", {"query": query}, timeout)
    if status is None:
        return FetchResult(False, [], addr, err)
    if err:                                                   # body too large: the query is the problem, not the endpoint
        return FetchResult(None, [], addr, scrub("HTTP %d: %s" % (status, err)))
    if status in ENDPOINT_FAULT_STATUS:                       # proxy/auth/path faults and execution errors: another replica may answer
        msg = obj.get("error") if isinstance(obj, dict) else None
        return FetchResult(False, [], addr, scrub("HTTP %d%s" % (status, (": " + str(msg)[:200]) if msg else "")))
    if 400 <= status < 500 and status not in (408, 429):      # 400 (bad PromQL) and other 4xx: permanent rule error
        msg = obj.get("error") if isinstance(obj, dict) else None
        return FetchResult(None, [], addr, scrub("HTTP %d: %s" % (status, (msg or "rejected")[:300])))
    if status != 200:
        msg = obj.get("error") if isinstance(obj, dict) else None
        return FetchResult(False, [], addr, scrub("HTTP %d%s" % (status, (": " + str(msg)[:200]) if msg else "")))
    if not isinstance(obj, dict) or obj.get("status") != "success" or not isinstance(obj.get("data"), dict):
        msg = obj.get("error") if isinstance(obj, dict) else None
        if isinstance(obj, dict) and obj.get("status") == "error":
            if str(obj.get("errorType") or "") in EXEC_ERROR_TYPES:
                return FetchResult(False, [], addr, scrub("query execution error: %s" % (str(msg)[:300],)))
            return FetchResult(None, [], addr, scrub("query error: %s" % (str(msg)[:300],)))
        return FetchResult(False, [], addr, "bad response body")
    try:
        series, trunc = _parse_series(obj["data"], max_series)
    except Exception as e:
        return FetchResult(False, [], addr, "parse error: " + _errstr(e))
    return FetchResult(True, series, addr, None, trunc)


def _count_series(obj):
    try:
        d = obj["data"]
        if d.get("resultType") == "scalar":
            return 1
        return len(d["result"])
    except Exception:
        return 0


# --------------------------------------------------------------------------- manager

class _Spec(object):
    __slots__ = ("addr", "priority", "note", "maint_until")

    def __init__(self, x):
        if isinstance(x, str):
            self.addr, self.priority, self.note, self.maint_until = x, 0, "", None
        elif isinstance(x, dict):
            self.addr = str(x.get("endpoint") or x.get("addr"))
            self.priority = int(x.get("priority") or 0)
            self.note = str(x.get("note") or "")
            mu = x.get("maintenance_until")
            self.maint_until = float(mu) if isinstance(mu, (int, float)) else None
        else:
            self.addr = str(getattr(x, "addr"))
            self.priority = int(getattr(x, "priority", 0) or 0)
            self.note = str(getattr(x, "note", "") or "")
            mu = getattr(x, "maintenance_until", None)
            self.maint_until = float(mu) if isinstance(mu, (int, float)) else None


def _day(ts):
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


class DatasourceManager(object):
    def __init__(self, groups, canary, policy, store, clock, session_factory=None, group_policy=None, perf=None):
        self.policy = policy
        self.store = store
        self.clock = clock if clock is not None else Clock()
        self._perf = perf or time.perf_counter
        self._group_policy_in = dict(group_policy or {})
        self._sf = session_factory or _default_session_factory(policy.max_workers, policy.proxies)
        self._lock = threading.RLock()
        self._gs = {}            # grp -> GroupState
        self._spec = {}          # grp -> {ep: _Spec}
        self._maint = {}         # (grp, ep) -> until ts
        self._canary = {}
        self._pol = {}
        self._sess = {}          # (grp, ep) -> session
        self._events = []
        self._grace = {}
        self._gdown = {}
        self._nodata_flag = set()
        self._last_probe = {}
        self._last_accr = {}
        self._targets = {}       # grp -> (ts, leader, list)
        self._lost_leader: Dict[str, str] = {}
        self._pool_obj = None
        self._probe_pool_obj = None                  # probes get their own small pool: dead replicas must not delay fetches
        self._pool_lock = threading.Lock()           # guards creation/shutdown of _pool_obj (separate from the RLock: no inversion)
        self._custom_sf = session_factory is not None
        self._cfg_maint = {}     # (grp, ep) -> maintenance_until value from config that was last APPLIED
        self._grace_used = {}    # grp -> in_grace() was consulted since the last end_loop
        self._grace_idle = {}    # grp -> end_loop calls with no consultation
        self._standby_down_at = {}   # (grp, ep) -> ts of the last "standby down" notification
        self._load_groups(groups, canary, first=True)

    # ---- setup / reload

    def _grp_policy(self, grp):
        o = self._group_policy_in.get(grp)
        if o is None:
            return self.policy
        if isinstance(o, Policy):
            return o
        return self.policy.with_override(o)

    def _load_groups(self, groups, canary, first=False):
        persisted = self.store.load_endpoint_states() if (first and self.store is not None) else {}
        with self._lock:
            self._canary = {g: list(q or []) for g, q in (canary or {}).items()}
            for g in list(self._gs):
                if g not in groups:
                    self._forget_group(g)
            for g, specs in groups.items():
                self._pol[g] = self._grp_policy(g)
                sp = {}
                for x in specs:
                    s = _Spec(x)
                    sp[s.addr] = s
                old = self._spec.get(g, {})
                gs = self._gs.get(g)
                if gs is None:
                    gs = self._gs[g] = GroupState()
                    self._gdown[g] = False
                for ep in list(gs.eps):
                    if ep not in sp:
                        del gs.eps[ep]
                        self._sess.pop((g, ep), None)
                        self._last_probe.pop((g, ep), None)
                        self._maint.pop((g, ep), None)
                        self._cfg_maint.pop((g, ep), None)
                        if gs.leader == ep:
                            gs.leader, gs.leader_since = None, None
                            self._lost_leader[g] = ep      # hot reload removed the leader: the next election is a failover, not a startup
                new_order = {}
                for ep, s in sp.items():
                    o = gs.eps.get(ep)
                    if o is None:
                        o = EpObs(ep)
                        self._restore(o, persisted.get((g, ep)), g)
                    o.priority = s.priority
                    key = (g, ep)
                    if first:
                        # startup: config wins. A DB-restored maintenance with no config value is dropped.
                        if s.maint_until is not None:
                            self._maint[key] = s.maint_until
                        else:
                            self._maint.pop(key, None)
                        self._cfg_maint[key] = s.maint_until
                    elif s.maint_until != self._cfg_maint.get(key):
                        # the config value itself changed: apply it. An unchanged config value never overrides control/DB state.
                        if s.maint_until is not None:
                            self._maint[key] = s.maint_until
                        else:
                            self._maint.pop(key, None)
                        self._cfg_maint[key] = s.maint_until
                    new_order[ep] = o
                gs.eps = new_order          # keep config order
                self._spec[g] = sp
                if first:
                    self._purge_expired_maint(g, self.clock.now())
                if first and gs.leader is None:
                    best = None
                    for o in gs.eps.values():
                        if o.leader_since and (best is None or o.leader_since > best.leader_since):
                            best = o
                    if best is not None:
                        gs.leader, gs.leader_since = best.name, best.leader_since
                for ep in gs.eps:
                    self._last_probe.pop((g, ep), None)   # re-probe soon after (re)load
                    if (g, ep) not in self._sess:
                        self._sess[(g, ep)] = self._sf(ep)

    def _purge_expired_maint(self, g, now):
        for k in [k for k in self._maint if k[0] == g and now >= self._maint[k]]:
            del self._maint[k]
            if k[1] in self._gs[g].eps and self.store is not None:
                self._persist(g, k[1], now)

    def _restore(self, o, d, grp):
        if not d:
            return
        o.state = d.get("state") or "unknown"
        o.last_ok = d.get("last_ok")
        o.fails = int(d.get("fails") or 0)
        o.latency_ms = d.get("latency_ms")
        o.ewma_ms = d.get("ewma_ms")
        o.canary_ok = int(d.get("canary_ok") or 0)
        o.canary_total = int(d.get("canary_total") or 0)
        o.ok_streak = int(d.get("ok_streak") or 0)
        o.leader_since = float(d.get("leader_since") or 0.0)
        o.updated = d.get("updated")
        du = d.get("disabled_until")
        if du:
            self._maint[(grp, o.name)] = float(du)
        if o.ok_streak > 0:
            o.good_since = o.updated or o.last_ok

    def _forget_group(self, g):
        for d in (self._gs, self._spec, self._pol, self._grace, self._gdown, self._last_accr, self._targets, self._lost_leader):
            d.pop(g, None)
        self._nodata_flag.discard(g)
        for k in [k for k in self._sess if k[0] == g]:
            del self._sess[k]
        for k in [k for k in self._last_probe if k[0] == g]:
            del self._last_probe[k]
        for k in [k for k in self._maint if k[0] == g]:
            del self._maint[k]
        for k in [k for k in self._cfg_maint if k[0] == g]:
            del self._cfg_maint[k]
        for d in (self._grace_used, self._grace_idle):
            d.pop(g, None)
        for k in [k for k in self._standby_down_at if k[0] == g]:
            del self._standby_down_at[k]

    def update_groups(self, groups, canary, settings=None):
        """Hot reload: keep state of unchanged endpoints, forget removed ones.

        With `settings` (project.settings) the datasource_policy is rebuilt: per-group Policy objects are recreated and the
        cached HTTP sessions are dropped so new proxies / timeouts / worker limits apply. Everything that can raise (bad
        per-group values, bad endpoint specs) is built into locals first; on any failure the old config stays in force."""
        with self._lock:
            drop = False
            old = (self.policy, self._group_policy_in, self._sf, dict(self._sess))
            snap = self._snapshot_groups()
            try:
                if settings is not None:
                    dp = settings.get("datasource_policy") or {}
                    new_policy = Policy.from_settings(dp)
                    new_in = dict(dp.get("groups") or {})
                    new_sf = self._sf if self._custom_sf else _default_session_factory(new_policy.max_workers, new_policy.proxies)
                    for g in groups:                       # validate everything BEFORE touching live state
                        o = new_in.get(g)
                        if o is not None and not isinstance(o, Policy):
                            new_policy.with_override(o)
                    for specs in groups.values():
                        for x in specs:
                            _Spec(x)
                    self.policy, self._group_policy_in, self._sf = new_policy, new_in, new_sf
                    self._sess.clear()                   # _load_groups recreates them under the same lock
                    drop = True
                self._load_groups(groups, canary, first=False)
            except Exception:
                self.policy, self._group_policy_in, self._sf = old[0], old[1], old[2]
                self._sess.clear()
                self._sess.update(old[3])
                self._restore_groups(snap)             # _load_groups mutates many dicts incrementally: undo all of it
                raise
        if drop:
            self._drop_pool()
            self._drop_pool(probe=True)

    _GROUP_DICTS = ("_pol", "_gs", "_gdown", "_spec", "_maint", "_cfg_maint", "_last_probe", "_lost_leader",
                    "_grace", "_last_accr", "_targets", "_grace_used", "_grace_idle", "_standby_down_at")

    def _snapshot_groups(self):
        """Copy of everything _load_groups mutates (caller holds the lock)."""
        snap = {"_canary": dict(self._canary), "_nodata_flag": set(self._nodata_flag)}
        for n in self._GROUP_DICTS:
            snap[n] = dict(getattr(self, n))
        snap["_gs_state"] = [(gs, dict(gs.eps), gs.leader, gs.leader_since) for gs in self._gs.values()]
        return snap

    def _restore_groups(self, snap):
        self._canary = snap["_canary"]
        self._nodata_flag.clear()
        self._nodata_flag.update(snap["_nodata_flag"])
        for n in self._GROUP_DICTS:
            d = getattr(self, n)
            d.clear()
            d.update(snap[n])
        for gs, eps, leader, since in snap["_gs_state"]:
            gs.eps, gs.leader, gs.leader_since = eps, leader, since

    def _drop_pool(self, only=None, probe=False):
        """Detach and shut down the fetch pool (or the probe pool); only when it is still `only`, if given."""
        with self._pool_lock:
            pool = self._probe_pool_obj if probe else self._pool_obj
            if pool is None or (only is not None and pool is not only):
                return
            if probe:
                self._probe_pool_obj = None
            else:
                self._pool_obj = None
        pool.shutdown(wait=False)

    def close(self):
        self._drop_pool()
        self._drop_pool(probe=True)

    def _pool(self, workers=None, probe=False):
        w = workers or self.policy.max_workers
        if probe:
            with self._pool_lock:
                if self._probe_pool_obj is None:
                    self._probe_pool_obj = ThreadPoolExecutor(max_workers=max(2, min(8, self.policy.max_workers)))
                return self._probe_pool_obj, False
        if workers and workers != self.policy.max_workers:
            return ThreadPoolExecutor(max_workers=w), True
        with self._pool_lock:
            if self._pool_obj is None:
                self._pool_obj = ThreadPoolExecutor(max_workers=self.policy.max_workers)
            return self._pool_obj, False

    def _submit_many(self, calls, workers=None, probe=False):
        """Run [(fn, args)] on the pool and return the results in order. A pool that was shut down by a concurrent hot reload
        ('cannot schedule new futures after shutdown') is replaced and only the not-yet-submitted calls are submitted again."""
        futs = []
        for attempt in (0, 1):
            pool, tmp = self._pool(workers, probe)
            try:
                try:
                    while len(futs) < len(calls):
                        fn, args = calls[len(futs)]
                        futs.append(pool.submit(fn, *args))
                except RuntimeError:
                    if attempt:
                        raise
                    if not tmp:
                        self._drop_pool(only=pool, probe=probe)
                    continue
                return [f.result() for f in futs]
            finally:
                if tmp:
                    pool.shutdown(wait=False)

    # ---- public read API

    def leader(self, grp):
        gs = self._gs.get(grp)
        return gs.leader if gs else None

    def leaders(self):
        return {g: gs.leader for g, gs in self._gs.items()}

    def drain_events(self):
        with self._lock:
            ev, self._events = self._events, []
        return ev

    def data_ok(self, grp):
        """False while the group's leader is up but fails some canary queries (e.g. cephadm: this replica holds no ceph metrics).
        The engine then does not count absent series as No data for that group."""
        with self._lock:
            gs = self._gs.get(grp)
            o = gs.eps.get(gs.leader) if gs is not None and gs.leader else None
            return not (o is not None and o.canary_total and o.canary_ok < o.canary_total)

    def in_grace(self, grp):
        if self._grace.get(grp, 0) > 0:
            self._grace_used[grp] = True
            return True
        return False

    def end_loop(self):
        """A grace loop counts only when the loop actually consulted in_grace() while the grace was active, so a failover that
        happens in the async probe thread MID-loop (after the engine already looked) does not burn one of the grace loops.
        A group nobody consults decays after 2 idle loops."""
        with self._lock:
            for g in list(self._grace):
                if self._grace[g] <= 0:
                    continue
                if self._grace_used.pop(g, False):
                    self._grace[g] -= 1
                    self._grace_idle[g] = 0
                else:
                    self._grace_idle[g] = self._grace_idle.get(g, 0) + 1
                    if self._grace_idle[g] >= 2:
                        self._grace[g] -= 1
                        self._grace_idle[g] = 0

    def set_maintenance(self, grp, ep, until_ts):
        with self._lock:
            if grp not in self._gs or ep not in self._gs[grp].eps:
                raise KeyError("unknown endpoint %s/%s" % (grp, ep))
            if until_ts is None:
                self._maint.pop((grp, ep), None)
            else:
                self._maint[(grp, ep)] = float(until_ts)
            self._persist(grp, ep, self.clock.now())

    def snapshot(self):
        """{grp: {'leader', 'leader_since', 'endpoints': [dict]}} for CLI/web."""
        out = {}
        with self._lock:
            for g, gs in self._gs.items():
                out[g] = {"leader": gs.leader, "leader_since": gs.leader_since,
                          "endpoints": [dict(self._state_dict(g, o), name=o.name, priority=o.priority,
                                             maintenance=o.maintenance, nodata_n=o.nodata_n, last_err=o.last_err)
                                        for o in gs.eps.values()]}
        return out

    # ---- probing

    def _probe_one(self, grp, ep, canaries, pol, sess):
        """Blocking network probe of one endpoint. Never raises."""
        try:
            t = (min(3.0, pol.timeout_s), pol.timeout_s)
            base = _base(ep)
            st, _obj, err = _http_json(sess, base + "/-/ready", None, t)
            if st is None:
                return ProbeResult(False, err)
            if st != 200 and st != 404:     # 404: proxies/forks without /-/ready; the query below decides
                return ProbeResult(False, "ready: HTTP %d" % st)
            t0 = self._perf()
            st, obj, err = _http_json(sess, base + "/api/v1/query", {"query": "1"}, t)
            lat = (self._perf() - t0) * 1000.0
            if st is None:
                return ProbeResult(False, err)
            if st != 200:
                return ProbeResult(False, "query=1: HTTP %d" % st)
            cok = 0
            for q in canaries:
                st, obj, err = _http_json(sess, base + "/api/v1/query", {"query": q}, t)
                if st is None:
                    return ProbeResult(False, "canary: " + (err or ""))
                if st >= 500 or st in (408, 429):
                    return ProbeResult(False, "canary: HTTP %d" % st)
                if st == 200 and _count_series(obj) >= 1:
                    cok += 1
            return ProbeResult(True, "", lat, cok, len(canaries))
        except Exception as e:  # pragma: no cover - defensive
            return ProbeResult(False, _errstr(e))

    def probe_all(self, now, force=False):
        """Probe every endpoint that is due, then (re-)elect every group."""
        jobs = []
        with self._lock:
            for g, gs in self._gs.items():
                pol = self._pol[g]
                for ep in gs.eps:
                    last = self._last_probe.get((g, ep))
                    if last is not None and now < last:      # wall clock stepped back: do not wait out the difference
                        self._last_probe[(g, ep)] = now
                        last = None
                    if force or last is None or now - last >= pol.probe_interval_s:
                        jobs.append((g, ep, list(self._canary.get(g, ())), pol, self._sess[(g, ep)]))
        if jobs:
            results = list(zip(jobs, self._submit_many([(self._probe_one, (j[0], j[1], j[2], j[3], j[4])) for j in jobs], probe=True)))
            for j, pr in results:
                self._apply_probe(j[0], j[1], pr, now)
        with self._lock:
            for g in list(self._gs):
                self._accrue_leader(g, now)
                self._elect(g, now)

    def _accrue_leader(self, g, now):
        last = self._last_accr.get(g)
        self._last_accr[g] = now
        gs = self._gs[g]
        if last is None or gs.leader is None:
            return
        dt = now - last
        cap = max(60.0, 4 * self._pol[g].probe_interval_s)
        if dt > 0:
            self.store.bump_stats(g, gs.leader, _day(now), leader_secs=min(dt, cap))

    def _apply_probe(self, grp, ep, pr, now):
        with self._lock:
            gs = self._gs.get(grp)
            if gs is None or ep not in gs.eps:
                return
            pol = self._pol[grp]
            o = gs.eps[ep]
            o.updated = now
            self._last_probe[(grp, ep)] = now
            nodata = 0
            if pr.ok:
                o.state = "up"
                o.fails = 0
                o.last_ok = now
                o.last_err = ""
                o.latency_ms = pr.latency_ms
                if pr.latency_ms is not None:
                    o.ewma_ms = pr.latency_ms if o.ewma_ms is None else (
                        pol.ewma_alpha * pr.latency_ms + (1 - pol.ewma_alpha) * o.ewma_ms)
                o.canary_ok, o.canary_total = pr.canary_ok, pr.canary_total
                if _canary_complete(o):
                    o.nodata_n = 0
                    o.ok_streak += 1
                    if o.good_since is None:
                        o.good_since = now
                else:
                    o.nodata_n += 1
                    o.ok_streak = 0
                    o.good_since = None
                    nodata = 1
                self._push_recent(o, True, pol)
            else:
                self._mark_fail(grp, o, pr.err, now, pol)
            self.store.bump_stats(grp, ep, _day(now), probes=1, ok=1 if pr.ok else 0, nodata=nodata,
                                  lat_sum=(pr.latency_ms or 0.0) if pr.ok else 0.0,
                                  lat_n=1 if (pr.ok and pr.latency_ms is not None) else 0)
            self._persist(grp, ep, now)

    @staticmethod
    def _push_recent(o, ok, pol):
        o.recent.append(ok)
        if len(o.recent) > pol.flap_window:
            del o.recent[0:len(o.recent) - pol.flap_window]

    def _mark_fail(self, grp, o, err, now, pol):
        gs = self._gs[grp]
        o.fails += 1
        o.ok_streak = 0
        o.good_since = None
        o.nodata_n = 0
        o.last_err = scrub(err or "")
        self._push_recent(o, False, pol)
        was = o.state
        if o.fails >= pol.unhealthy_after or o.state == "unknown":
            o.state = "down"
        if was != "down" and o.state == "down" and gs.leader != o.name and self._standby_may_notify(grp, o.name, now):
            self._emit("down", grp, o.name, "", "down", "standby endpoint down: %s" % o.last_err, now)

    def _standby_may_notify(self, grp, ep, now):
        """Per-endpoint cooldown so a flapping standby does not produce a message+event on every fail/ok/fail cycle."""
        k = (grp, ep)
        last = self._standby_down_at.get(k)
        if last is not None and 0 <= now - last < STANDBY_DOWN_COOLDOWN_S:
            return False
        self._standby_down_at[k] = now
        return True

    def _state_dict(self, grp, o):
        return {"state": o.state, "last_ok": o.last_ok, "fails": o.fails, "latency_ms": o.latency_ms,
                "ewma_ms": o.ewma_ms, "canary_ok": o.canary_ok, "canary_total": o.canary_total,
                "disabled_until": self._maint.get((grp, o.name)), "ok_streak": o.ok_streak,
                "leader_since": o.leader_since, "updated": o.updated}

    def _persist(self, grp, ep, now):
        o = self._gs[grp].eps.get(ep)
        if o is not None:
            self.store.save_endpoint_state(grp, ep, self._state_dict(grp, o))

    def _emit(self, kind, grp, from_ep, to_ep, reason, detail, ts, notify=True):
        detail = scrub(detail)
        self.store.add_endpoint_event(ts, grp, from_ep, to_ep, reason, detail, 0)
        if notify:
            self._events.append(SwitchEvent(kind, grp, from_ep, to_ep, reason, detail, ts))

    # ---- election

    def _elect(self, grp, now):
        """Run election for grp and apply the decision. Caller holds the lock."""
        gs = self._gs[grp]
        pol = self._pol[grp]
        if gs.leader_since is not None and gs.leader_since > now:       # wall clock stepped back
            gs.leader_since = now
        for o in gs.eps.values():
            for attr in ("good_since", "slow_since"):
                if getattr(o, attr) is not None and getattr(o, attr) > now:
                    setattr(o, attr, now)
            mu = self._maint.get((grp, o.name))
            if mu is not None and now >= mu:                             # expired: purge so it is not restored later
                del self._maint[(grp, o.name)]
                self._persist(grp, o.name, now)
                mu = None
            o.maintenance = mu is not None and now < mu
        update_slow(gs, now, pol)
        d = elect(gs, now, pol)
        old = gs.leader
        if d.reason == "data_missing":
            if grp not in self._nodata_flag:
                self._nodata_flag.add(grp)
                self._emit("nodata", grp, old or "", d.leader or "", "data_missing", d.detail, now)
        else:
            self._nodata_flag.discard(grp)
        if d.leader == old:
            if old is None and not self._gdown.get(grp):
                # group has no eligible endpoint at startup: announce it once (group_up follows, with grace)
                self._gdown[grp] = True
                self._emit("group_down", grp, "", "", "group_down", d.detail, now)
            return d
        day = _day(now)
        if old is not None and old in gs.eps:
            gs.eps[old].leader_since = 0.0
            gs.eps[old].slow_since = None
            if gs.eps[old].fetch_fail_n >= pol.unhealthy_after:
                gs.eps[old].fetch_demoted_at = now
            gs.eps[old].fetch_fail_n = 0         # demoted: it must earn leadership back through the normal probe rules
        if d.leader is None:
            gs.leader, gs.leader_since = None, None
            self._gdown[grp] = True
            self._emit("group_down", grp, old or "", "", "group_down", d.detail, now)
        else:
            new = gs.eps[d.leader]
            gs.leader, gs.leader_since = d.leader, now
            new.leader_since = now
            new.slow_since = None
            self.store.bump_stats(grp, d.leader, day, switches=1)
            if old is None:
                if self._gdown.get(grp):
                    self._gdown[grp] = False
                    self._grace[grp] = pol.failover_grace_loops
                    self._emit("group_up", grp, "", d.leader, "group_up", d.detail, now)
                elif grp in self._lost_leader:     # the leader was removed from the config by a hot reload: normal failover
                    self._grace[grp] = pol.failover_grace_loops
                    self._emit("switch", grp, self._lost_leader[grp], d.leader, d.reason, d.detail, now)
                else:   # startup election: recorded for history, not notified
                    self._emit("switch", grp, "", d.leader, d.reason, d.detail, now, notify=False)
            else:
                self._grace[grp] = pol.failover_grace_loops
                self._emit("switch", grp, old, d.leader, d.reason, d.detail, now)
            self._lost_leader.pop(grp, None)
        if old is not None:
            self._persist(grp, old, now)
        if d.leader is not None:
            self._persist(grp, d.leader, now)
        return d

    def note_failure(self, grp, ep, err):
        """A failed fetch counts as an unhealthy probe and triggers immediate re-election."""
        now = self.clock.now()
        with self._lock:
            gs = self._gs.get(grp)
            if gs is None or ep not in gs.eps:
                return
            pol = self._pol[grp]
            o = gs.eps[ep]
            o.updated = now
            o.fetch_fail_n += 1
            self._mark_fail(grp, o, err, now, pol)
            self.store.bump_stats(grp, ep, _day(now), probes=1)
            self._persist(grp, ep, now)
            self._elect(grp, now)

    def note_success(self, grp, ep):
        """A real fetch succeeded: the consecutive real-fetch failure counter restarts."""
        with self._lock:
            gs = self._gs.get(grp)
            o = gs.eps.get(ep) if gs is not None else None
            if o is not None and o.fetch_fail_n:
                o.fetch_fail_n = 0

    # ---- fetching

    def _run_queries(self, jobs, timeout, workers, max_series):
        """jobs: [(grp, query, ep)] -> {(grp, query): FetchResult}"""
        out = {}
        if not jobs:
            return out
        calls = []
        for g, q, ep in jobs:
            pol = self._pol.get(g, self.policy)
            to = timeout if timeout is not None else pol.timeout_s
            ms = max_series if max_series is not None else pol.max_series
            calls.append((self._query_job, (g, ep, q, (min(3.0, to), to), ms)))
        for (g, q, _ep), r in zip(jobs, self._submit_many(calls, workers)):
            out[(g, q)] = r
        return out

    def _query_job(self, grp, ep, query, timeout, max_series):
        try:
            sess = self._sess.get((grp, ep))
            if sess is None:
                return FetchResult(False, [], ep, "endpoint removed")
            return _query_once(sess, ep, query, timeout, max_series)
        except Exception as e:  # pragma: no cover - defensive
            return FetchResult(False, [], ep, _errstr(e))

    def fetch_all(self, tasks, timeout=None, workers=None, max_series=None):
        uniq = list(dict.fromkeys((g, q) for g, q in tasks))
        results = {}
        jobs = []
        for g, q in uniq:
            ld = self.leader(g)
            if ld is None:
                results[(g, q)] = FetchResult(False, [], None, "no usable endpoint in group")
            else:
                jobs.append((g, q, ld))
        results.update(self._run_queries(jobs, timeout, workers, max_series))
        # failures: count against the leader, re-elect, retry once on a replacement
        failed = {}
        okeps = set()
        for (g, q), r in results.items():
            if r.ok is True and r.endpoint:
                okeps.add((g, r.endpoint))
            if r.ok is False and r.endpoint:
                failed.setdefault(g, {}).setdefault(r.endpoint, r.err)
        for g, ep in okeps:
            self.note_success(g, ep)
            failed.get(g, {}).pop(ep, None)      # one good query in this loop: the endpoint works, a bad query is not its fault
        failed = {g: eps for g, eps in failed.items() if eps}
        retry = []
        for g, eps in failed.items():
            for ep, err in eps.items():
                self.note_failure(g, ep, err)
                if self.leader(g) == ep:
                    self._reprobe(g, ep)
            new = self.leader(g)
            if new is not None and new not in eps:
                for (gg, q), r in results.items():
                    if gg == g and r.ok is False and r.endpoint:
                        retry.append((g, q, new))
        if retry:
            rr = self._run_queries(retry, timeout, workers, max_series)
            noted = set()
            for key, r in rr.items():
                results[key] = r
                if r.ok is True and r.endpoint:
                    self.note_success(key[0], r.endpoint)
                if r.ok is False and r.endpoint and (key[0], r.endpoint) not in noted:
                    noted.add((key[0], r.endpoint))
                    self.note_failure(key[0], r.endpoint, r.err)
        return results

    def _reprobe(self, grp, ep):
        """Confirm a failing leader right away (a single failed fetch may not reach unhealthy_after)."""
        with self._lock:
            gs = self._gs.get(grp)
            if gs is None or ep not in gs.eps:
                return
            o = gs.eps[ep]
            if o.fails >= self._pol[grp].unhealthy_after:
                return
            pol = self._pol[grp]
            args = (grp, ep, list(self._canary.get(grp, ())), pol, self._sess[(grp, ep)])
        pr = self._probe_one(*args)
        now = self.clock.now()
        self._apply_probe(grp, ep, pr, now)
        with self._lock:
            if grp in self._gs:
                self._elect(grp, now)

    # ---- targets

    def targets(self, grp):
        now = self.clock.now()
        with self._lock:
            ld = self.leader(grp)
            c = self._targets.get(grp)
            ttl = self._pol[grp].targets_ttl_s if grp in self._pol else self.policy.targets_ttl_s
            if c and c[1] == ld and 0 <= now - c[0] < ttl:
                return c[2]
            if ld is None:
                return c[2] if c else []
            sess = self._sess.get((grp, ld))
            to = self._pol[grp].timeout_s
        status, obj, _err = _http_json(sess, _base(ld) + "/api/v1/targets", {"state": "active"}, (min(3.0, to), to))
        if status == 200 and isinstance(obj, dict) and obj.get("status") == "success":
            try:
                lst = list(obj["data"].get("activeTargets") or [])
            except Exception:
                lst = []
            with self._lock:
                self._targets[grp] = (now, ld, lst)
            return lst
        return c[2] if c else []
