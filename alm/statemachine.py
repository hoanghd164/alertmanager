"""Pure alert state machine: one series sample in, new entry state + events out. No I/O, no clock reads.

Semantics are frozen in memory/ARCH.md ("Quy tac ngu nghia"). The same code drives the engine, `alm rule simulate`
and the web Test lab, so what you simulate is what runs.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .events import Event

SEV_ORDER = {"info": 0, "warning": 1, "error": 2, "critical": 3}


def json_safe(o):
    """Copy of `o` with every NaN/Inf float replaced by None (NaN is not valid JSON; strict parsers reject it)."""
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [json_safe(v) for v in o]
    return o


def dumps_safe(o, **kw):
    """json.dumps that never emits NaN/Infinity: the fast path is strict, a non-finite value falls back to json_safe()."""
    import json
    try:
        return json.dumps(o, allow_nan=False, **kw)
    except ValueError:
        return json.dumps(json_safe(o), allow_nan=False, **kw)


# ---------------------------------------------------------------- data classes
@dataclass
class Settings:
    flap_window: int = 600
    flap_max: int = 3
    flap_mute: int = 1800
    band_change: str = "up_only"      # up_only | improving | both


@dataclass
class Band:
    key: str                          # threshold ("75") or state key ("1", "4xx")
    sev: str
    name: str = ""
    thr: Optional[float] = None       # numeric threshold for levels
    rank: int = 0                     # badness rank among the rule's levels (higher = worse)


@dataclass
class Entry:
    rule_id: str
    grp: str
    skey: str
    labels: Dict[str, str] = field(default_factory=dict)
    state: str = "pending"            # pending | firing | nodata | closed
    band: str = ""
    sev: str = ""
    value: Optional[float] = None
    since: float = 0.0
    notified_at: float = 0.0
    pend_n: int = 0
    rec_n: int = 0
    abs_n: int = 0
    cand: str = ""
    cand_n: int = 0
    quiet: bool = False               # baseline-quiet: only an escalation may announce it
    announced: bool = False           # the first message of the episode has been sent
    flaps: int = 0
    flap_until: float = 0.0
    closed_at: float = 0.0
    pending_resolved: Optional[dict] = None
    receivers: List[str] = field(default_factory=list)
    last_seen: float = 0.0
    nodata_since: float = 0.0
    extra: Dict[str, Any] = field(default_factory=dict)

    persisted_at: float = field(default=0.0, repr=False, compare=False)     # engine bookkeeping, never stored

    def sig(self):
        """Fields whose change must be written to the database (value/last_seen are refreshed only periodically)."""
        return (self.state, self.band, self.sev, self.pend_n, self.rec_n, self.abs_n, self.cand, self.cand_n, self.quiet, self.announced,
                self.flaps, self.flap_until, self.closed_at, self.nodata_since, self.notified_at, bool(self.pending_resolved),
                len(self.receivers))

    COLUMNS = ("rule_id", "grp", "skey", "labels", "state", "band", "sev", "value", "since", "notified_at", "pend_n", "rec_n",
               "abs_n", "cand", "cand_n", "quiet", "announced", "flaps", "flap_until", "closed_at", "pending_resolved",
               "receivers", "last_seen", "nodata_since", "extra")

    def to_row(self):
        import json
        return (self.rule_id, self.grp, self.skey, json.dumps(self.labels, sort_keys=True, separators=(",", ":")), self.state, self.band,
                self.sev, self.value, self.since, self.notified_at, self.pend_n, self.rec_n, self.abs_n, self.cand, self.cand_n,
                int(self.quiet), int(self.announced), self.flaps, self.flap_until, self.closed_at,
                dumps_safe(self.pending_resolved) if self.pending_resolved else None, json.dumps(self.receivers),
                self.last_seen, self.nodata_since, dumps_safe(self.extra) if self.extra else None)

    @classmethod
    def from_row(cls, r):
        import json
        return cls(rule_id=r[0], grp=r[1], skey=r[2], labels=json.loads(r[3] or "{}"), state=r[4], band=r[5] or "", sev=r[6] or "",
                   value=r[7], since=r[8] or 0.0, notified_at=r[9] or 0.0, pend_n=r[10] or 0, rec_n=r[11] or 0, abs_n=r[12] or 0,
                   cand=r[13] or "", cand_n=r[14] or 0, quiet=bool(r[15]), announced=bool(r[16]), flaps=r[17] or 0,
                   flap_until=r[18] or 0.0, closed_at=r[19] or 0.0, pending_resolved=json.loads(r[20]) if r[20] else None,
                   receivers=json.loads(r[21] or "[]"), last_seen=r[22] or 0.0, nodata_since=r[23] or 0.0,
                   extra=json.loads(r[24]) if r[24] else {})


@dataclass
class Ctx:
    now: float
    loop_s: float                     # the rule's evaluation interval (every_s)
    settings: Settings = field(default_factory=Settings)
    baseline: bool = False            # first evaluation of (rule, group) with silence_existing on
    hold: Optional[str] = None        # None | 'parent_pending' (ignore absent samples) | 'inhibited' (no transitions)
    n: int = 0                        # loops in `for`; 0 = compute from the rule (the engine passes it once per rule)


# ---------------------------------------------------------------- classification
def fmt_thr(t):
    t = float(t)
    if not math.isfinite(t):
        return "NaN" if t != t else ("Inf" if t > 0 else "-Inf")
    return str(int(t)) if t.is_integer() else repr(t)


def kind_of(rule):
    """'levels' or 'states' (alm.config.Rule exposes .kind; simple stand-ins expose .type)."""
    return getattr(rule, "kind", None) or rule.type


def _ov_get(ov, name, default=None):
    return ov.get(name, default) if isinstance(ov, dict) else getattr(ov, name, default)


def _levels_for(rule, labels):
    """(levels, hysteresis) for this series: the first matching override, else the rule's own."""
    import re
    for ov in (getattr(rule, "overrides", None) or []):
        m = _ov_get(ov, "match") or {}
        if all(re.fullmatch(str(rx), str(labels.get(k, ""))) for k, rx in m.items()):
            h = _ov_get(ov, "hysteresis")
            return _ov_get(ov, "levels"), (rule.hysteresis if h is None else h)
    return rule.levels, getattr(rule, "hysteresis", 0)


def _badness_sorted(rule, levels):
    """Levels ordered from least to most severe for the rule's operator (cached on the rule object; the rule keeps `levels` alive)."""
    cache = rule.__dict__.setdefault("_alm_ord", {})
    got = cache.get(id(levels))
    if got is None:
        when = getattr(rule, "when", ">=") or ">="
        lv = sorted(levels, key=lambda x: x[0])
        got = cache[id(levels)] = (lv if when in (">", ">=") else list(reversed(lv)))
    return got


def _level_hit(when, value, thr):
    if when == ">=":
        return value >= thr
    if when == ">":
        return value > thr
    if when == "<=":
        return value <= thr
    return value < thr


def classify(rule, labels, value, cur_key=""):
    """Band the value falls in (None = OK). Applies hysteresis relative to the currently notified band."""
    if value is None or (isinstance(value, float) and math.isnan(value)):      # only NaN is neutral; +/-Inf compare normally
        return None
    if kind_of(rule) == "levels":
        levels, hyst = _levels_for(rule, labels)
        ordered = _badness_sorted(rule, levels)
        when = getattr(rule, "when", ">=") or ">="
        hit = None
        rank = -1
        for i, (thr, sev) in enumerate(ordered):
            if _level_hit(when, value, thr):
                hit, rank = (thr, sev), i
        h = float(hyst or 0)
        band = Band(fmt_thr(hit[0]), hit[1], "", float(hit[0]), rank) if hit else None
        if h and cur_key:
            cur = None
            for i, (thr, sev) in enumerate(ordered):
                if fmt_thr(thr) == cur_key:
                    cur = Band(fmt_thr(thr), sev, "", float(thr), i)
            if cur is not None and (band is None or band.rank < cur.rank):
                if when in (">", ">="):
                    stay = value >= cur.thr - h if when == ">=" else value > cur.thr - h
                else:
                    stay = value <= cur.thr + h if when == "<=" else value < cur.thr + h
                if stay:
                    band = cur
        return band
    # states
    exact = None
    ranged = None
    for sp in rule.states:
        if sp.lo == sp.hi:
            if value == sp.lo:
                exact = sp
        elif sp.lo <= value <= sp.hi and ranged is None:
            ranged = sp
    sp = exact or ranged
    if sp is None or not sp.sev:
        return None
    return Band(sp.key, sp.sev, sp.name or fmt_thr(value), None, 0)


def is_worse(rule, old_key, new_band, labels=None):
    if kind_of(rule) != "levels":
        return True
    levels = _badness_sorted(rule, _levels_for(rule, labels or {})[0])        # the series' own (override) levels
    old_rank = -1
    for i, (thr, sev) in enumerate(levels):
        if fmt_thr(thr) == old_key:
            old_rank = i
    return new_band.rank > old_rank


def _n_loops(rule, loop_s):
    return max(1, int(math.ceil((getattr(rule, "for_s", 0) or 0) / float(max(loop_s, 1)))))


# ---------------------------------------------------------------- the step function
def step(rule, entry, value, ctx, labels, grp, skey):
    """Advance one series by one evaluation. value None = the datasource answered but the series is absent.
    Returns (entry or None, [Event])."""
    now = ctx.now
    N = ctx.n or _n_loops(rule, ctx.loop_s)
    st = ctx.settings
    ev: List[Event] = []
    absent = value is None

    def mk(kind, e, band=None, **vars_):
        v = {"title": rule.title, "unit": getattr(rule, "unit", "") or "", "state": band.name if band else "", "rule": rule.id, "group": grp,
             "when": getattr(rule, "when", ">=") or ">="}
        v.update(vars_)
        return Event(kind=kind, rule_id=rule.id, grp=grp, skey=skey, severity=(band.sev if band else e.sev), value=value if value is not None else e.value,
                     band=(band.key if band else e.band), labels=dict(labels), vars=v, ts=now)

    if ctx.hold == "inhibited":
        if entry is not None:
            entry.extra["inhibited"] = 1
        return entry, ev
    if entry is not None and entry.extra.pop("inhibited", None):
        pass  # just released: continue normally

    if entry is not None and ctx.hold == "parent_pending" and absent and entry.state != "closed":
        return entry, ev

    cur_key = entry.band if entry is not None and entry.state in ("firing", "nodata") else ""
    band = None if absent else classify(rule, labels, value, cur_key)

    # ------------------------------------------------ no entry yet
    if entry is None:
        if band is None:
            return None, ev
        e = Entry(rule.id, grp, skey, dict(labels), "pending", band.key, band.sev, value, now, 0.0, 1, 0, 0, "", 0, bool(ctx.baseline), False,
                  0, 0.0, 0.0, None, [], now, 0.0, {})
        e.extra["name"] = band.name
        if e.pend_n >= N:
            _fire(rule, e, band, ctx, ev, mk, N)
        return e, ev

    e = entry
    if not absent:
        e.last_seen = now
        e.value = value

    muted = e.flap_until > now

    # ------------------------------------------------ closed (kept for the flapping window)
    if e.state == "closed":
        if band is None:
            if e.pending_resolved and e.flap_until <= now:
                pr = e.pending_resolved
                e.pending_resolved = None
                ev.append(Event(kind="resolved", rule_id=rule.id, grp=grp, skey=skey, severity=pr.get("severity", ""), value=pr.get("value"),
                                band=pr.get("band", ""), labels=dict(labels), vars=pr.get("vars", {}), ts=now))
            if not e.pending_resolved and now - e.closed_at > st.flap_window:
                return None, ev
            return e, ev
        # V3: the mute is over and a RESOLVED is still owed: deliver it first, the new failure is a fresh episode
        if e.pending_resolved and e.flap_until <= now:
            pr = e.pending_resolved
            e.pending_resolved = None
            ev.append(Event(kind="resolved", rule_id=rule.id, grp=grp, skey=skey, severity=pr.get("severity", ""), value=pr.get("value"),
                            band=pr.get("band", ""), labels=dict(labels), vars=pr.get("vars", {}), ts=now,
                            receivers=list(e.receivers)))            # the old episode's receivers, before the reset below
        # failing again: reopen
        if e.flap_until and now > e.flap_until:
            flaps, flap_until = 0, 0.0
        else:
            # R7: only reopens that follow a SHORT episode count; a previous episode longer than the window was a real incident
            long_prev = e.closed_at and e.since and (e.closed_at - e.since) > st.flap_window
            long_prev = long_prev and e.flap_until <= now      # an active flap mute is never cancelled by the decay
            flaps = e.flaps + 1 if ((now - e.closed_at) <= st.flap_window and not long_prev) else 0
            if e.flap_until > now:             # inside an active mute the count must stay: flaps=0 here would send a plain alert
                flaps = max(flaps, e.flaps)    # and drop the deferred Resolved the muted episode still owes
            flap_until = e.flap_until
        had_deferred = bool(e.pending_resolved)
        carry = e.pending_resolved
        e.state, e.band, e.sev, e.value = "pending", band.key, band.sev, value
        e.pend_n, e.rec_n, e.abs_n, e.cand, e.cand_n = 1, 0, 0, "", 0
        e.flaps, e.flap_until, e.closed_at, e.since = flaps, flap_until, 0.0, now
        e.pending_resolved = None
        e.announced = had_deferred            # a RESOLVED that was never sent: the receiver still sees one open episode
        e.quiet = False
        if not had_deferred:
            e.receivers = []                  # a NEW episode is routed afresh; only a continued (deferred-resolved) one keeps them
        e.extra["name"] = band.name
        if had_deferred:
            e.extra["carry_resolved"] = carry   # V2: if this reopening turns out to be a blip, the owed RESOLVED is still delivered
        if e.pend_n >= N:
            _fire(rule, e, band, ctx, ev, mk, N)
        return e, ev

    # ------------------------------------------------ pending
    if e.state == "pending":
        if band is None:
            carry = e.extra.pop("carry_resolved", None)
            if carry and e.announced:                     # V2: an announced episode that only blipped: back to "resolved, owed"
                e.state, e.closed_at, e.pend_n = "closed", now, 0
                e.pending_resolved = carry
                if e.flap_until <= now:                   # the mute has ended: deliver it now
                    e.pending_resolved = None
                    ev.append(Event(kind="resolved", rule_id=rule.id, grp=grp, skey=skey, severity=carry.get("severity", ""), value=carry.get("value"),
                                    band=carry.get("band", ""), labels=dict(labels), vars=carry.get("vars", {}), ts=now))
                return e, ev
            return None, ev            # spike shorter than `for`, or series gone: forget silently
        e.pend_n += 1
        e.band, e.sev, e.extra["name"] = band.key, band.sev, band.name
        if e.pend_n >= N:
            _fire(rule, e, band, ctx, ev, mk, N)
        return e, ev

    # ------------------------------------------------ firing / nodata
    if absent:
        e.rec_n = 0
        if e.state == "nodata":
            ex = getattr(rule, "nodata_expire_s", 0) or 0
            if ex and now - e.nodata_since >= ex:
                x = mk("nodata_closed", e)
                x.quiet = True
                ev.append(x)
                return None, ev
            return e, ev
        e.abs_n += 1
        if e.abs_n >= N:
            mode = getattr(rule, "on_absent", "nodata") or "nodata"
            if mode == "resolve":
                _resolve(rule, e, ctx, ev, mk, absent=True)
            else:
                e.state, e.nodata_since = "nodata", now
                x = mk("nodata", e, None, last_value=e.value, absent=True)
                if muted or not e.announced:
                    x.quiet = True
                ev.append(x)
        return e, ev

    if band is None:
        e.abs_n = 0
        e.cand, e.cand_n = "", 0
        e.rec_n += 1
        if e.rec_n >= N:
            _resolve(rule, e, ctx, ev, mk, absent=False)
        return e, ev

    # bad sample
    e.rec_n = 0
    e.abs_n = 0
    if e.state == "nodata":
        e.state = "firing"
        e.nodata_since = 0.0
    if band.key == e.band:
        e.cand, e.cand_n = "", 0
        rep = getattr(rule, "repeat_s", 0) or 0
        if rep and e.announced and not e.quiet and not muted and now - (e.notified_at or e.since) >= rep:
            e.notified_at = now
            ev.append(mk("reminder", e, band, since=e.since, duration_s=now - e.since))
        return e, ev
    if e.cand != band.key:
        e.cand, e.cand_n = band.key, 1
    else:
        e.cand_n += 1
    if e.cand_n >= N:
        worse = is_worse(rule, e.band, band, labels)
        old = e.band
        e.band, e.sev, e.cand, e.cand_n = band.key, band.sev, "", 0
        e.extra["name"] = band.name
        policy = getattr(rule, "band_change", None) or st.band_change
        if worse or policy == "both":
            kind = "band_up"
        elif policy == "improving":
            kind = "improving"
        else:
            kind = "band_down"
        x = mk(kind, e, band, old_band=old)
        if kind == "band_down":
            x.quiet = True                       # tracked silently (up_only)
        elif e.quiet:
            if worse:                            # baseline-quiet entry escalates: first message of the episode
                e.quiet = False
                x.kind = "alert"
                e.announced = True
                e.notified_at = now
            else:
                x.quiet = True
        elif muted:
            x.quiet = True
        else:
            if not e.announced:
                x.kind = "alert"
                e.announced = True
            e.notified_at = now
        ev.append(x)
    return e, ev


def _fire(rule, e, band, ctx, ev, mk, N):
    now, st = ctx.now, ctx.settings
    e.extra.pop("carry_resolved", None)               # the episode continues: the owed RESOLVED is void
    e.state = "firing"
    e.rec_n = e.abs_n = 0
    e.cand, e.cand_n = "", 0
    muted = e.flap_until > now
    if e.quiet:
        x = mk("silenced", e, band)
        x.quiet = True
        ev.append(x)
        return
    if e.announced and e.flaps:
        return                                    # reopened while the previous RESOLVED was still deferred: same episode
    if e.flaps and st.flap_window:
        if muted:
            x = mk("flap_muted", e, band, flaps=e.flaps)
            x.quiet = True
            ev.append(x)
            return
        if e.flaps >= st.flap_max:
            e.flap_until = now + st.flap_mute
            e.announced = True
            e.notified_at = now
            ev.append(mk("flap_muted", e, band, flaps=e.flaps, mute_s=st.flap_mute, window_s=st.flap_window))
            return
        e.announced = True
        e.notified_at = now
        ev.append(mk("flapping", e, band, flaps=e.flaps, window_s=st.flap_window))
        return
    e.announced = True
    e.notified_at = now
    ev.append(mk("alert", e, band))


def _resolve(rule, e, ctx, ev, mk, absent):
    now, st = ctx.now, ctx.settings
    muted = e.flap_until > now
    dur = now - e.since
    e.rec_n = e.abs_n = 0
    e.cand, e.cand_n = "", 0
    send = e.announced and not e.quiet
    x = mk("resolved", e, None, duration_s=dur, absent=absent, last_value=e.value)
    if not send:
        e.state = "gone"          # nobody was told about it: nothing to resolve; the engine forgets the entry
        return
    if st.flap_window:
        e.state, e.closed_at = "closed", now
        e.band, e.sev = "", ""
        if muted:
            e.pending_resolved = {"severity": x.severity, "value": x.value, "band": "", "vars": x.vars}
        else:
            ev.append(x)
    else:
        e.state = "gone"
        ev.append(x)


# ---------------------------------------------------------------- simulate (CLI, web test lab, tests)
@dataclass
class Row:
    loop: int
    t: float
    value: Any
    band: str
    state: str
    messages: List[str]
    events: List[Event]


def simulate(rule, values, interval_s=30, settings=None, route=None, baseline=False, hold_for=None):
    """Run a rule over a list of values (float | None for absent). Returns [Row]. No I/O.
    route(severity)->receiver names (optional, for display); hold_for = {loop_index: hold} to test depends_on."""
    from .util import fmt_duration
    settings = settings or Settings()
    entry = None
    rows: List[Row] = []
    t = 0.0
    labels = {"series": "sim"}
    for i, v in enumerate(values):
        hold = (hold_for or {}).get(i)
        entry, ev = step(rule, entry, None if v is None else float(v), Ctx(1_800_000_000.0 + t, interval_s, settings, baseline and i == 0, hold),
                         labels, "SIM", "sim")
        if entry is not None and entry.state == "gone":
            entry = None
        msgs = []
        for x in ev:
            if x.quiet or (x.kind == "resolved" and not getattr(rule, "send_resolved", True)):
                continue
            to = ""
            if route:
                to = " -> " + ", ".join(route(x.severity or "warning", x))
            msgs.append(_sim_text(rule, x, fmt_duration) + to)
        if entry is None:
            st = "ok"
        else:
            st = entry.state
            if st == "pending":
                st = "pending %d/%d" % (entry.pend_n, _n_loops(rule, interval_s))
            elif st == "firing" and entry.cand:
                st = "firing (band %s %d/%d)" % (entry.cand, entry.cand_n, _n_loops(rule, interval_s))
            elif st == "firing" and entry.rec_n:
                st = "recover %d/%d" % (entry.rec_n, _n_loops(rule, interval_s))
            elif st == "firing" and entry.abs_n:
                st = "absent %d/%d" % (entry.abs_n, _n_loops(rule, interval_s))
            elif st == "closed":
                st = "resolved" if any(x.kind == "resolved" for x in ev) else "ok"
        if any(x.kind == "nodata_closed" for x in ev):
            st = "nodata closed (silent)"
        rows.append(Row(i + 1, t, v, entry.band if entry is not None and entry.band else "-", st, msgs, ev))
        t += interval_s
    return rows


def _sim_text(rule, x, fmt_duration):
    emo = {"info": "ℹ️ Info", "warning": "⚠️ Warning", "error": "❌ Error", "critical": "🔥 Critical"}.get(x.severity, x.severity)
    unit = getattr(rule, "unit", "") or ""
    what = ("%s%s" % (fmt_thr(x.value) if x.value is not None and (float(x.value).is_integer() or not math.isfinite(float(x.value))) else x.value, unit)) if kind_of(rule) == "levels" else "[%s]" % x.vars.get("state", "")
    k = x.kind
    if k in ("alert", "band_up"):
        return "%s: %s %s" % (emo, rule.title, what)
    if k == "improving":
        return "Improving: %s %s (was %s)" % (rule.title, what, x.vars.get("old_band"))
    if k == "flapping":
        return "Flapping 🔁 (%s reopens): %s" % (x.vars.get("flaps"), rule.title)
    if k == "flap_muted":
        return "Flapping ⏸ muted: %s" % rule.title
    if k == "reminder":
        return "Reminder 🔔 (still alerting after %s): %s %s" % (fmt_duration(x.vars.get("duration_s", 0)), rule.title, what)
    if k == "nodata":
        lv = x.vars.get("last_value")
        lv = int(lv) if isinstance(lv, float) and lv.is_integer() else lv
        return "❓ No data: %s (last value %s)" % (rule.title, ("%s %s" % (lv, unit)).strip())
    if k == "resolved":
        return "✅ Resolved: %s%s · %s" % (rule.title, " (series gone)" if x.vars.get("absent") else "", fmt_duration(x.vars.get("duration_s", 0)))
    return k
