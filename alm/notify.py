"""Notifier: route events to receivers, render messages, digest, queue and deliver through channel plugins."""
from __future__ import annotations

import hashlib
import inspect
import logging
import math
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from .channels.base import get_channel
from .util import Clock, fmt_duration, scrub

log = logging.getLogger("alm.notify")

SEV_LABEL = {"info": "Info ℹ️", "warning": "Warning ⚠️", "error": "Error ❌", "critical": "Critical \U0001f525"}
SEV_ORDER = ("info", "warning", "error", "critical")
OPS = {">=": "≥", ">": ">", "<": "<", "<=": "≤"}
HOST_LABELS = ("hostname", "host", "node", "nodename", "instance")
_PH = re.compile(r"\{\{\s*([A-Za-z_][\w.\-]*)\s*\}\}")
RING = 200


def fmt_value(v) -> str:
    if v is None:
        return ""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    if not math.isfinite(f):
        return "NaN" if f != f else ("Inf" if f > 0 else "-Inf")
    if f == int(f) and abs(f) < 1e15:
        return str(int(f))
    if abs(f) < 0.005:                                   # "%.2f" would print 0 for a non-zero value
        return "%.3g" % f
    return ("%.2f" % f).rstrip("0").rstrip(".")


def _clean(s) -> str:
    """One line: control characters (newline, CR, tab, ...) become spaces, so a label cannot forge message lines."""
    return "".join(" " if (ord(c) < 32 or ord(c) == 127) else c for c in str(s)) if s is not None else ""


def endpoint_label(addr) -> str:
    """An endpoint address safe for messages (user:password@ masked)."""
    return scrub(str(addr if addr is not None else ""))


def render_template(tpl: str, event, rule) -> str:
    """Substitute {{ value }} {{ unit }} {{ state }} {{ labels.x }} {{ rule }} {{ group }}; unknown -> ''."""
    if not tpl:
        return ""
    vars_ = getattr(event, "vars", None) or {}

    def sub(m):
        k = m.group(1)
        if k == "value":
            return fmt_value(getattr(event, "value", None))
        if k == "unit":
            return str(vars_.get("unit") or getattr(rule, "unit", "") or "")
        if k == "state":
            return str(vars_.get("state") or "")
        if k == "rule":
            return str(getattr(rule, "id", "") or "")
        if k == "group":
            return str(getattr(event, "grp", "") or "")
        if k == "title":
            return str(getattr(rule, "title", "") or "")
        if k == "severity":
            return str(getattr(event, "severity", "") or "")
        if k == "band":
            return str(getattr(event, "band", "") or "")
        if k == "duration":
            return fmt_duration(vars_.get("duration_s", 0)) if vars_.get("duration_s") is not None else ""
        if k == "flaps":
            return str(vars_.get("flaps", ""))
        if k == "endpoint":
            return endpoint_label(vars_.get("endpoint", ""))
        if k.startswith("labels."):
            return _clean((getattr(event, "labels", None) or {}).get(k[7:], ""))     # a label value must not forge extra message lines
        return ""
    return _PH.sub(sub, str(tpl))


def _mins(s) -> str:
    s = int(s or 0)
    if 0 < s < 3600 and s % 60 == 0:
        return "%d min" % (s // 60)
    return fmt_duration(s)


@dataclass
class Item:
    receiver: str
    text: str
    ts: float
    kind: str = "text"
    rule_id: str = ""
    severity: str = ""
    tag: str = ""
    deferred: bool = False
    tries: int = 0                 # delivery attempts so far
    retry_at: float = 0.0          # not before this time on the MONOTONIC scale (backoff after a retryable failure)
    mono_ts: float = 0.0           # creation time on the monotonic scale (0 = derived lazily from the wall-clock age)
    oid: int = 0                   # row id in the persistent outbox (0 = not persisted)
    sent_parts: int = 0            # chunks already delivered (a retry resumes after them; also persisted in outbox.sent_parts)
    sent_sig: str = ""             # signature of the split that sent_parts refers to (a different split restarts at 0)
    charged: int = 0               # pacing tokens charged when the item was taken (unused ones are refunded)


@dataclass
class _Pending:
    receiver: str
    event: Any
    rule: Any
    title: str
    grp: str
    labels_str: str
    msg: str
    head: str            # severity/kind header line value
    text: str            # full single-message text


class Notifier(object):
    def __init__(self, nc, settings: Dict[str, Any], clock=None, sink: Optional[Callable[[Item], None]] = None, store=None):
        self.store = store          # optional: object with outbox_add(item)->id, outbox_del(id), outbox_load(min_ts)->[dict] (the SQLite Db)
        self.nc = nc
        self.settings = settings or {}
        self.clock = clock or Clock()
        self.sink = sink
        msg = self.settings.get("msg") or {}
        self.send_msg = bool(msg.get("send_msg", True))
        self.show_group = bool(msg.get("show_group", True))
        self.queue_max = int(msg.get("queue_max_size", 1000))
        self.max_age = float(msg.get("queue_max_age_seconds", 900))
        self.workers_n = int(msg.get("telegram_workers", 8))
        self.per_chat_rate = float(msg.get("per_chat_rate", 20))
        dg = self.settings.get("digest") or {}
        self.digest_threshold = int(dg.get("threshold", 5))
        self.digest_max = int(dg.get("max_items", 20))
        self._cond = threading.Condition(threading.RLock())
        self._queue: List[Item] = []
        self._pending: List[_Pending] = []
        self._buckets: Dict[Tuple[str, str], Tuple[float, float]] = {}
        self._busy: set = set()
        self._inflight = 0
        self._threads: List[threading.Thread] = []
        self._stop = threading.Event()
        self._life = threading.RLock()                    # serialises start() / stop()
        self._retry_cancel = threading.Event()
        self._next_wait = 1.0
        self._ring: deque = deque(maxlen=RING)
        self._sent = self._failed = self._dropped = self._rate_limited = self._retried = 0
        self._last_error = ""
        self._win: Dict[int, List[int]] = {}      # minute -> [sent, failed, rate_limited] (health check window)
        self._channels: Dict[str, Any] = {}
        self._to_forget: List[Item] = []         # expired items whose outbox rows are deleted outside the lock

    def update_config(self, nc, settings) -> None:
        """Hot reload: swap receivers/channels and the tunables without losing the queue."""
        with self._cond:
            self.nc = nc
            self.settings = settings or {}
            msg = self.settings.get("msg") or {}
            self.send_msg = bool(msg.get("send_msg", True))
            self.show_group = bool(msg.get("show_group", True))
            self.queue_max = int(msg.get("queue_max_size", 1000))
            self.max_age = float(msg.get("queue_max_age_seconds", 900))
            self.per_chat_rate = float(msg.get("per_chat_rate", 20))
            dg = self.settings.get("digest") or {}
            self.digest_threshold = int(dg.get("threshold", 5))
            self.digest_max = int(dg.get("max_items", 20))
            self._channels = {}

    # ------------------------------------------------------------ routing
    def route(self, rule, severity: str) -> List[str]:
        if hasattr(rule, "route_name"):
            name = rule.route_name(severity)
        else:
            n = getattr(rule, "notify", None) or {}
            name = n.get(severity) or n.get("default") if isinstance(n, dict) else n
        out: List[str] = []
        for r in self.nc.resolve(name) if name else []:
            if r not in out:
                out.append(r)
        return out

    # ------------------------------------------------------------ rendering
    def _contacts(self, rule) -> str:
        return ", ".join(str(c) for c in getattr(rule, "contacts", None) or [])        # names only: the handle is for the config, not the message

    @staticmethod
    def _host(labels: Dict[str, str]) -> str:
        for k in HOST_LABELS:
            if labels.get(k):
                return _clean(labels[k])
        return ""

    @staticmethod
    def _labels_str(labels: Dict[str, str], rename=None) -> str:
        rename = rename or {}
        return ", ".join("%s=%s" % (rename.get(k, k), str(labels[k]).replace("\r", " ").replace("\n", " ")) for k in sorted(labels)) if labels else "-"

    @staticmethod
    def _shown(ev, rule) -> Dict[str, str]:
        """Labels printed in the message: everything except the rule's hide_labels (templates still see all labels)."""
        hide = {str(x).strip().lower() for x in (getattr(rule, "hide_labels", None) or ())}
        lab = ev.labels or {}
        return {k: v for k, v in lab.items() if str(k).lower() not in hide} if hide else lab

    def _header(self, ev, rule) -> str:
        v = ev.vars or {}
        sev = SEV_LABEL.get(ev.severity, ev.severity.capitalize() if ev.severity else "")
        k = ev.kind
        if k == "resolved":
            return "Resolved ✅"
        if k == "nodata":
            return "No data ❓"
        if k == "reminder":
            return "Reminder \U0001f514 (still alerting after %s)%s" % (fmt_duration(v.get("duration_s", 0)), " · " + sev if sev else "")
        if k == "flapping":
            return "Flapping \U0001f501 (%s reopens in %s)%s" % (v.get("flaps", "?"), _mins(v.get("window_s", 600)), " · " + sev if sev else "")
        if k == "flap_muted":
            return "Flap muted ⏸ (muted for %s)" % _mins(v.get("mute_s", 1800))
        if k == "improving":
            op = OPS.get(str(v.get("when", ">=")), ">=")
            arrow = "⬇️" if op in ("≥", ">") else "⬆️"
            was = v.get("old_band", "?")
            return "Improving %s (was %s %s → now %s %s)%s" % (arrow, op, was, op, ev.band or "?", " · " + sev if sev else "")
        return sev

    def _message(self, ev, rule) -> str:
        v = ev.vars or {}
        k = ev.kind
        if k == "resolved":
            m = render_template(getattr(rule, "resolved_message", "") or "", ev, rule) or "Back to normal"
            if v.get("absent"):
                m += " (metric absent)"
            return m
        if k == "nodata":
            last = v.get("last_value", ev.value)
            unit = str(v.get("unit") or getattr(rule, "unit", "") or "")
            return "No data: metric stopped" + (", last value %s" % ("%s %s" % (fmt_value(last), unit)).strip() if last is not None else "")
        if k == "flap_muted":
            return "Alert is flapping; notifications muted for %s" % _mins(v.get("mute_s", 1800))
        m = render_template(getattr(rule, "message", "") or "", ev, rule)
        if not m:
            state = v.get("state")
            unit = v.get("unit") or getattr(rule, "unit", "") or ""
            m = str(state) if state else ("%s %s" % (fmt_value(ev.value), unit)).strip()
        return m

    @staticmethod
    def _title(ev, rule) -> str:
        title = getattr(rule, "title", "") or getattr(rule, "id", "") or ev.rule_id
        rendered = render_template(title, ev, rule)
        return rendered if rendered.strip() or "{{" not in title else (getattr(rule, "id", "") or ev.rule_id)      # an all-empty title template falls back to the rule id, not to raw braces

    def render(self, ev, rule) -> str:
        title = self._title(ev, rule)
        lines = ["---- %s ----" % title]
        hidden = {str(x).strip().lower() for x in (getattr(rule, "hide_labels", None) or ())}
        if self.show_group and "datasource_group" not in hidden:          # not a label: a fixed line, so hide_labels knows it by name too
            lines.append("Datasource_group: %s" % ev.grp)
        shown = self._shown(ev, rule)
        extra = [n for n in (getattr(rule, "show_labels", None) or ()) if (ev.labels or {}).get(n) not in (None, "")]
        host_key = next((k for k in HOST_LABELS if shown.get(k)), None)   # decided BEFORE the extra lines are taken out of `shown`
        if extra:                                                          # printed as their own lines, so not repeated in `Labels:`
            shown = {k: v for k, v in shown.items() if k not in extra}
        if host_key is not None:
            if host_key not in extra:                                      # a host label picked as an extra line is printed there instead
                lines.append("Hostname: %s" % _clean(ev.labels[host_key]))
        elif shown or not extra:
            lines.append("Labels: %s" % self._labels_str(shown, getattr(rule, "rename_labels", None)))
        for n in extra:
            lines.append("%s: %s" % (n[:1].upper() + n[1:], _clean(ev.labels[n])))
        lines.append("Severity: %s" % self._header(ev, rule))
        lines.append("Message: %s" % self._message(ev, rule))
        if ev.kind == "resolved" and (ev.vars or {}).get("duration_s") is not None:
            lines.append("Duration: %s" % fmt_duration(ev.vars["duration_s"]))
        rb = getattr(rule, "runbook", "") or ""
        if rb and ev.kind != "resolved":
            lines.append("Runbook: %s" % rb)
        c = self._contacts(rule)
        if c:
            lines.append("Contacts: %s" % c)
        return "\n".join(lines)

    # ------------------------------------------------------------ submit / flush
    def submit(self, events, rule) -> None:
        for ev in events:
            if getattr(ev, "quiet", False):
                continue
            rcvs = list(ev.receivers) or self.route(rule, ev.severity)
            if not rcvs:
                log.warning("no receivers for rule %s kind %s", getattr(rule, "id", "?"), ev.kind)
                continue
            text = self.render(ev, rule)
            shown = self._shown(ev, rule)
            host = self._host(shown)
            lab = host or self._labels_str(shown)
            if host and len(shown) > 1:
                lab = self._labels_str(shown)
            for r in rcvs:
                self._pending.append(_Pending(r, ev, rule, getattr(rule, "title", "") or getattr(rule, "id", ""), ev.grp, lab,
                                              self._message(ev, rule), self._header(ev, rule), text))

    def submit_text(self, text: str, receivers, tag: str = "") -> None:
        names: List[str] = []
        for r in receivers or []:
            res = self.nc.resolve(r) or []
            if not res:
                log.warning("submit_text: receiver or group %r resolves to nothing (message %r dropped for it)", r, tag or text[:40])
            for x in res:
                if x not in names:
                    names.append(x)
        for r in names:
            self._enqueue(Item(r, text, self.clock.now(), "text", "", "", tag))

    def flush(self) -> None:
        """Group the tick's events per (rule, kind, severity, receiver). Output order = order of each group's first event.
        An event never joins a group if that would reorder it against another event of the same series and receiver."""
        pend, self._pending = self._pending, []
        try:
            groups = self._group(pend)
        except Exception:
            log.exception("flush: grouping failed; sending %d message(s) one by one", len(pend))
            groups = [[p] for p in pend]
        for items in groups:
            done: list = []                                  # items already enqueued by the failing group: never resent below
            try:
                self._flush_group(items, done)
            except Exception:
                log.exception("flush: group of %d failed; falling back to single messages", len(items))
                for p in items[len(done):]:
                    try:
                        self._enqueue(Item(p.receiver, p.text, self.clock.now(), p.event.kind,
                                           getattr(p.rule, "id", "") or p.event.rule_id, p.event.severity))
                    except Exception:
                        log.exception("flush: single message failed")

    def _group(self, pend: List[_Pending]) -> List[List[_Pending]]:
        groups: List[List[_Pending]] = []
        by_key: Dict[tuple, List[List[_Pending]]] = {}
        first_idx: Dict[int, int] = {}
        seen: Dict[tuple, List[List[_Pending]]] = {}        # (receiver, skey) -> groups of the earlier events of that series
        for i, p in enumerate(pend):
            key = (p.rule.id if hasattr(p.rule, "id") else p.event.rule_id, p.event.kind, p.event.severity, p.receiver)
            sk = (p.receiver, getattr(p.event, "skey", None))
            target = None
            for g in by_key.get(key, []):
                if all(g2 is g or first_idx[id(g2)] < first_idx[id(g)] for g2 in seen.get(sk, [])):
                    target = g
                    break
            if target is None:
                target = []
                groups.append(target)
                first_idx[id(target)] = i
                by_key.setdefault(key, []).append(target)
            target.append(p)
            seen.setdefault(sk, []).append(target)
        return groups

    def _flush_group(self, items: List[_Pending], done: Optional[list] = None) -> None:
        first = items[0]
        rid = first.rule.id if hasattr(first.rule, "id") else first.event.rule_id
        kind, sev, rcv = first.event.kind, first.event.severity, first.receiver
        if self.digest_threshold > 0 and len(items) > self.digest_threshold:
            text = self._digest_text(items)                  # rendered BEFORE anything is enqueued: a failure leaves nothing half-sent
            self._enqueue(Item(rcv, text, self.clock.now(), kind, rid, sev))
            if done is not None:
                done.extend([1] * len(items))                # the digest covers every item: never re-send them as singles
        else:
            for p in items:
                self._enqueue(Item(rcv, p.text, self.clock.now(), kind, rid, sev))
                if done is not None:
                    done.append(1)

    GENERIC_HEAD = {"reminder": "Reminder \U0001f514", "flapping": "Flapping \U0001f501", "improving": "Improving", "resolved": "Resolved ✅"}

    def _digest_text(self, items: List[_Pending]) -> str:
        first = items[0]
        kind = first.event.kind
        grps: List[str] = []
        for p in items:
            if p.grp not in grps:
                grps.append(p.grp)
        multi = len(grps) > 1
        head = first.head
        if kind in self.GENERIC_HEAD:                     # per-item details (durations, flaps, bands) differ: do not show the first item's
            head = "%s (%d items)" % (self.GENERIC_HEAD[kind], len(items))
        lines = ["---- %s ----" % self._title(first.event, first.rule)]
        hidden = {str(x).strip().lower() for x in (getattr(first.rule, "hide_labels", None) or ())}
        if self.show_group and "datasource_group" not in hidden:
            lines.append("Datasource_group: %s" % (", ".join(grps) if len(grps) <= 3 else "%d groups" % len(grps)))
        lines += ["Severity: %s" % head, "Count: %d" % len(items)]
        for p in items[:self.digest_max]:
            extra = ""
            dur = (p.event.vars or {}).get("duration_s")
            if kind == "resolved" and dur is not None:
                extra = " · Duration: %s" % fmt_duration(dur)
            lines.append(" - %s%s · %s%s" % ("[%s] " % p.grp if multi else "", _clean(p.labels_str), _clean(p.msg), extra))
        if len(items) > self.digest_max:
            lines.append("… and %d more" % (len(items) - self.digest_max))
        rb = getattr(first.rule, "runbook", "") or ""
        if rb and kind != "resolved":
            lines.append("Runbook: %s" % rb)
        c = self._contacts(first.rule)
        if c:
            lines.append("Contacts: %s" % c)
        return "\n".join(lines)

    # ------------------------------------------------------------ queue
    def _record(self, receiver, ok, detail, item=None):
        self._ring.append({"receiver": receiver, "ok": ok, "detail": scrub(detail), "ts": self.clock.now(),
                           "kind": item.kind if item else "", "rule_id": item.rule_id if item else ""})

    @staticmethod
    def _low_priority(item: Item) -> bool:
        return item.kind in ("reminder", "improving", "flapping") or (item.severity == "info" and item.kind != "resolved")

    @classmethod
    def _prio(cls, item: Item) -> int:
        """0 = Resolved and critical/error, 1 = the rest, 2 = low priority. Delivery and eviction prefer the smaller number."""
        if cls._low_priority(item):
            return 2
        return 0 if (item.kind == "resolved" or item.severity in ("critical", "error")) else 1

    def _enqueue(self, item: Item) -> None:
        if self.sink:
            try:
                self.sink(item)
            except Exception:
                log.exception("notify sink failed")
        if not self.send_msg:
            with self._cond:
                self._record(item.receiver, True, "send_msg=false (not sent)", item)
            return
        self._age(item, self._mono())                     # pin the monotonic birth time now (a later wall-clock step must not age it)
        if self.store is not None and not item.oid:       # persist FIRST (outside the queue lock): at-least-once, and before any drop decision
            try:
                item.oid = int(self.store.outbox_add(item) or 0)
            except Exception:
                log.exception("outbox write failed (message kept in memory only)")
        evicted: Optional[Item] = None
        drop_incoming = False
        with self._cond:
            if len(self._queue) >= self.queue_max:
                victim = next((q for q in self._queue if self._low_priority(q)), None)   # oldest low-priority item first
                if victim is None:
                    if self._low_priority(item) or not self._queue:
                        drop_incoming = True
                    else:                                                              # the oldest item of the lowest priority, never a more important one
                        worst = max(self._prio(q) for q in self._queue)
                        if self._prio(item) > worst:
                            drop_incoming = True
                        else:
                            victim = next(q for q in self._queue if self._prio(q) == worst)
                if victim is not None:
                    self._queue.remove(victim)
                    evicted = victim
                self._dropped += 1
                self._last_error = "queue full"
                dropped = item if drop_incoming else victim
                self._record(dropped.receiver, False, "dropped: queue full" + (" (evicted for a newer item)" if victim is not None else ""), dropped)
            if not drop_incoming:
                self._queue.append(item)
                self._cond.notify()
        if evicted is not None:
            log.warning("queue full (%d): evicted %s item for %s to make room for a %s item", self.queue_max, evicted.kind, evicted.receiver, item.kind)
            self._forget(evicted)
        if drop_incoming:
            log.warning("queue full (%d): dropped incoming %s item for %s", self.queue_max, item.kind, item.receiver)
            self._forget(item)

    def _receiver_cfg(self, name: str) -> Optional[Dict[str, Any]]:
        r = (getattr(self.nc, "receivers", None) or {}).get(name)
        if not r:
            return None
        ch = (getattr(self.nc, "channels", None) or {}).get(r.get("channel")) or {}
        cfg = dict(ch)
        cfg.update({k: v for k, v in r.items() if k != "channel"})
        cfg["name"] = name
        cfg["channel_name"] = r.get("channel")
        cfg.setdefault("type", "telegram")
        return cfg

    def _channel(self, type_name: str):
        c = self._channels.get(type_name)
        if c is None:
            c = get_channel(type_name, self.settings, self._sleep)
            self._channels[type_name] = c
        return c

    def _bucket_key(self, item: Item) -> Tuple[str, str]:
        cfg = self._receiver_cfg(item.receiver)
        if not cfg:
            return ("?", item.receiver)
        try:
            return (str(cfg.get("channel_name")), self._channel(cfg["type"]).rate_key(cfg))
        except Exception:
            return ("?", item.receiver)

    def _bucket_state(self, key, now) -> float:
        cap = max(1.0, min(self.per_chat_rate, 10.0))      # burst: at most 10 messages, then paced at per_chat_rate/min
        tokens, ts = self._buckets.get(key, (cap, now))
        tokens = min(cap, tokens + max(0.0, now - ts) * self.per_chat_rate / 60.0)
        self._buckets[key] = (tokens, now)
        return tokens

    def _sleep(self, secs) -> None:
        """Inline sleep in small steps so a worker sleeping on a 429 notices stop()."""
        rem = float(secs)
        while rem > 0 and not self._stop.is_set():
            step = min(0.25, rem)
            self.clock.sleep(step)
            rem -= step

    def _split_sig(self, chunks: List[str]) -> str:
        form = str((self.settings.get("msg") or {}).get("form_msg", "")) if isinstance(self.settings, dict) else ""
        h = hashlib.sha1(form.encode("utf-8"))
        for c in chunks:
            h.update(b"\0")
            h.update(c.encode("utf-8", "replace"))
        return h.hexdigest()

    def _resume_point(self, item: Item, chunks: List[str]) -> Tuple[int, str, str]:
        """(first chunk to send, signature of this split, reason when sent_parts was discarded)."""
        sig = self._split_sig(chunks)
        n = item.sent_parts
        if n <= 0:
            return 0, sig, ""
        if n >= len(chunks):
            return 0, sig, "sent_parts=%d >= %d chunks" % (n, len(chunks))
        if item.sent_sig != sig:
            return 0, sig, "the message split changed since the previous attempt"
        return n, sig, ""

    def _set_parts(self, item: Item, parts: int, sig: str) -> None:
        fn = getattr(self.store, "outbox_set_parts", None)
        if not item.oid or fn is None:
            return
        try:
            try:
                ok_sig = "sig" in inspect.signature(fn).parameters
            except (TypeError, ValueError):
                ok_sig = False
            if ok_sig:
                fn(item.oid, parts, sig=sig)
            else:
                fn(item.oid, parts)
        except Exception:
            log.exception("outbox sent_parts update failed")

    def _flush_forget(self) -> None:
        """Delete the outbox rows of items expired inside _take_next (called without the lock)."""
        with self._cond:
            items, self._to_forget = self._to_forget, []
        for it in items:
            self._forget(it)

    def _chunks_needed(self, item: Item) -> int:
        cfg = self._receiver_cfg(item.receiver)
        if not cfg:
            return 1
        try:
            chunks = self._channel(cfg["type"]).split(item.text)
            return max(1, len(chunks) - self._resume_point(item, chunks)[0])
        except Exception:
            return 1

    def _mono(self, now: Optional[float] = None) -> float:
        """A clock that does not jump when NTP steps the wall clock. A fake/injected clock without monotonic() is its own scale.
        `now` is only the fallback for a bare object without a clock (unit tests that bypass __init__)."""
        clk = getattr(self, "clock", None)
        if clk is None:
            return now if now is not None else time.monotonic()
        m = getattr(clk, "monotonic", None)
        if callable(m):
            return float(m())
        return time.monotonic() if type(clk) is Clock else clk.now()

    def _age(self, it: Item, mnow: float) -> float:
        """Seconds the item has lived. The persisted `ts` is wall-clock (valid across restarts); it is converted to the
        monotonic scale once, the first time the item is looked at in this process."""
        if not it.mono_ts:
            clk = getattr(self, "clock", None)
            it.mono_ts = mnow - (max(0.0, clk.now() - it.ts) if clk is not None else 0.0)
        return mnow - it.mono_ts

    def _bump(self, idx: int, n: int = 1) -> None:
        """Count into the 15-minute window (idx 0 sent, 1 failed, 2 rate_limited). Lock held."""
        if n <= 0:
            return
        m = int(self._mono() // 60)
        b = self._win.get(m)
        if b is None:
            for k in [k for k in self._win if k <= m - 16]:
                del self._win[k]
            b = self._win[m] = [0, 0, 0]
        b[idx] += n

    def _take_next(self, now) -> Optional[Tuple[Item, Tuple[str, str]]]:
        """Pick the first deliverable item (lock held). Preserves per-chat order."""
        blocked = set(self._busy)
        paced: set = set()
        waits: List[float] = []
        mnow = self._mono(now)
        i = 0
        while i < len(self._queue):                      # expire first, so the priority pass below sees only live items
            it = self._queue[i]
            if self._age(it, mnow) > self.max_age:
                del self._queue[i]
                self._dropped += 1
                self._last_error = "expired in queue"
                self._record(it.receiver, False, "dropped: older than %ds" % self.max_age, it)
                self._to_forget.append(it)
                continue
            i += 1
        order = sorted(range(len(self._queue)), key=lambda j: (self._prio(self._queue[j]), j))     # important first; stable inside a priority
        first_of: Dict[Tuple[Tuple[str, str], str], int] = {}
        for j, q in enumerate(self._queue):
            first_of.setdefault((self._bucket_key(q), q.rule_id), j)
            if q.retry_at > mnow:                        # a chat in backoff (flood wait, 5xx) is closed to EVERY priority, not only to later items
                blocked.add(self._bucket_key(q))
                waits.append(q.retry_at - mnow)
        for i in order:
            it = self._queue[i]
            key = self._bucket_key(it)
            if it.rule_id and first_of[(key, it.rule_id)] != i:
                continue                               # never overtake an older message of the same rule in the same chat (a Resolved must not pass its alert)
            if it.retry_at > mnow:                     # waiting for its backoff: later items of the same chat wait too (order)
                blocked.add(key)
                waits.append(it.retry_at - mnow)
                continue
            if key in blocked:
                if key in paced and not it.deferred:
                    it.deferred = True
                    self._rate_limited += 1
                    self._bump(2)
                continue
            if self.per_chat_rate > 0:
                tokens = self._bucket_state(key, now)
                if tokens < 1.0:
                    blocked.add(key)
                    paced.add(key)
                    waits.append((1.0 - tokens) * 60.0 / self.per_chat_rate)
                    if not it.deferred:
                        it.deferred = True
                        self._rate_limited += 1
                        self._bump(2)
                    continue
                it.charged = self._chunks_needed(it)
                self._buckets[key] = (tokens - it.charged, now)       # one token per chunk (may go negative: pays back later)
            del self._queue[i]
            self._busy.add(key)
            return it, key
        self._next_wait = min(waits) if waits else 1.0
        return None

    def _forget(self, item: Item) -> None:
        if self.store is not None and item.oid:
            try:
                self.store.outbox_del(item.oid)
            except Exception:
                log.exception("outbox delete failed")

    RETRY_BACKOFF = (5, 10, 20, 40, 60)

    def _deliver(self, item: Item) -> None:
        cfg = self._receiver_cfg(item.receiver)
        ok, detail = False, ""
        limited = 0
        retryable = False
        retry_after: Optional[float] = None
        total = 0
        delivered = 0
        forget = False
        if cfg is None:
            detail = "unknown receiver %r" % item.receiver
            if item.kind == "resolved":
                log.warning("Resolved notification for receiver %r dropped: the receiver is no longer configured (hot reload?)", item.receiver)
        else:
            try:
                ch = self._channel(cfg["type"])
                chunks = ch.split(item.text)
                total = len(chunks)
                ok = True
                start, sig, why = self._resume_point(item, chunks)
                if why:
                    log.warning("outbox resume for %s restarts at part 1/%d (%s): a duplicate is preferred over a loss", item.receiver, total, why)
                    item.sent_parts = 0
                    self._set_parts(item, 0, sig)
                item.sent_sig = sig
                for idx in range(start, total):       # resume after the chunks already delivered
                    res = ch.send(cfg, chunks[idx], (5, 10))
                    limited += res.rate_limited
                    if not res.ok:
                        ok, detail, retryable, retry_after = False, res.detail, bool(res.retryable), res.retry_after
                        if total > 1:
                            detail += " (part %d/%d, %d delivered)" % (idx + 1, total, idx)
                        break
                    item.sent_parts = idx + 1
                    delivered += 1
                    if total > 1 and idx + 1 < total:
                        self._set_parts(item, item.sent_parts, sig)      # a restart resumes at the first undelivered chunk
                if ok:
                    detail = "ok" if total == 1 else "ok (%d parts)" % total
            except Exception as e:
                ok, detail, retryable = False, "%s: %s" % (type(e).__name__, e), True
        detail = scrub(detail)
        with self._cond:
            self._rate_limited += limited
            self._bump(2, limited)
            if self.per_chat_rate > 0 and item.charged > delivered:
                try:
                    bkey = self._bucket_key(item)
                    tk, bts = self._buckets.get(bkey, (0.0, self.clock.now()))
                    self._buckets[bkey] = (tk + item.charged - delivered, bts)      # refund chunks that were not delivered
                except Exception:
                    pass
            item.charged = 0
            if ok:
                self._sent += 1
                self._bump(0)
                forget = True
                self._record(item.receiver, True, detail, item)
            else:
                self._failed += 1
                self._bump(1)
                self._last_error = "%s: %s" % (item.receiver, detail)
                mnow = self._mono()
                can_retry = retryable and self._age(item, mnow) < self.max_age
                if can_retry and self._stop.is_set():
                    # shutting down: keep the outbox row so load_outbox() redelivers it on the next start
                    kept = "kept in outbox" if item.oid else "lost (no outbox row)"
                    log.warning("delivery to %s failed during shutdown (%s); %s", item.receiver, detail, kept)
                    self._record(item.receiver, False, detail + " (%s)" % kept, item)
                elif can_retry:
                    # a transient outage must not lose an alert: retry with backoff until the TTL (queue_max_age_seconds) expires
                    item.tries += 1
                    backoff = float(self.RETRY_BACKOFF[min(item.tries - 1, len(self.RETRY_BACKOFF) - 1)])
                    if retry_after:
                        backoff = max(backoff, float(retry_after))        # honour Telegram's retry_after (not capped here)
                    item.retry_at = mnow + backoff
                    self._queue.insert(0, item)
                    self._retried += 1
                    log.warning("delivery to %s failed (%s); retry %d in %.0fs", item.receiver, detail, item.tries, backoff)
                    self._record(item.receiver, False, detail + " (will retry)", item)
                else:
                    self._dropped += 1
                    if item.sent_parts and total and item.sent_parts < total:
                        log.error("delivery to %s failed for good after %d of %d parts: the remaining %d part(s) are LOST: %s",
                                  item.receiver, item.sent_parts, total, total - item.sent_parts, detail)
                    else:
                        log.error("delivery to %s failed for good: %s", item.receiver, detail)
                    self._record(item.receiver, False, detail, item)
                    forget = True
        if forget:
            self._forget(item)          # DB delete outside the queue lock

    def load_outbox(self) -> int:
        """Re-queue messages that were persisted but never confirmed (engine restart / crash). At-least-once: a message may repeat."""
        if self.store is None:
            return 0
        n = 0
        try:
            rows = self.store.outbox_load(self.clock.now() - self.max_age)
        except Exception:
            log.exception("outbox load failed")
            return 0
        with self._cond:
            have = {i.oid for i in self._queue if i.oid}
            mnow = self._mono()
            for r in rows:
                if r["id"] in have:
                    continue
                self._queue.append(Item(receiver=r["receiver"], text=r["text"], ts=r["ts"], kind=r["kind"], rule_id=r["rule_id"], severity=r["severity"],
                                        tag=r["tag"], oid=r["id"], sent_parts=int(r.get("sent_parts") or 0),
                                        sent_sig=str(r.get("sent_sig") or "")))
                self._age(self._queue[-1], mnow)        # persisted ts is wall-clock: convert its age once, now
                n += 1
            self._cond.notify_all()
        return n

    def run_pending(self, max_items: Optional[int] = None) -> int:
        """Deliver eligible queued items synchronously (tests / simulator). Returns number processed."""
        n = 0
        while max_items is None or n < max_items:
            with self._cond:
                got = self._take_next(self.clock.now())
            self._flush_forget()
            if got is None:
                break
            item, key = got
            try:
                self._deliver(item)
            finally:
                with self._cond:
                    self._busy.discard(key)
            n += 1
        return n

    def drain_once(self) -> int:
        return self.run_pending(None)

    # ------------------------------------------------------------ workers
    def start(self, workers: Optional[int] = None, wait: float = 10.0) -> None:
        """Start the worker threads (idempotent, serialised with stop()). Workers left over from a stop() whose join timed
        out are waited for (bounded by `wait`); when they are still busy afterwards a background retry keeps trying every
        second until they are gone (or stop() cancels it) instead of silently not starting."""
        with self._life:
            self._retry_cancel.clear()
            if self._try_start(workers, wait):
                return
        t = threading.Thread(target=self._start_retry, args=(workers,), name="notify-start-retry", daemon=True)
        t.start()

    def _try_start(self, workers, wait) -> bool:
        """Lock (_life) held. True when workers are running."""
        import time as _t
        if self._threads and not self._stop.is_set():
            return True
        end = _t.monotonic() + max(0.0, wait)
        alive = [t for t in self._threads if t.is_alive()]      # leftovers of a stop() whose join timed out
        for t in alive:
            t.join(timeout=max(0.0, end - _t.monotonic()))
        alive = [t for t in alive if t.is_alive()]
        if alive:
            log.warning("start(): %d previous notify worker(s) still busy; will retry", len(alive))
            self._threads = alive
            return False
        self._threads = []
        self.load_outbox()
        self._stop.clear()
        for i in range(workers or self.workers_n):
            t = threading.Thread(target=self._worker, name="notify-%d" % i, daemon=True)
            t.start()
            self._threads.append(t)
        return True

    def _start_retry(self, workers) -> None:
        while not self._retry_cancel.wait(1.0):
            with self._life:
                if self._retry_cancel.is_set() or self._try_start(workers, 0.0):
                    return

    def _worker(self) -> None:
        while not self._stop.is_set():
            with self._cond:
                got = self._take_next(self.clock.now())
                if got is not None:
                    self._inflight += 1
            self._flush_forget()
            if got is None:
                with self._cond:
                    self._cond.wait(timeout=max(0.05, min(self._next_wait, 1.0)))
                continue
            item, key = got
            try:
                self._deliver(item)
            except Exception:
                log.exception("notify worker error")
            finally:
                with self._cond:
                    self._busy.discard(key)
                    self._inflight -= 1
                    self._cond.notify_all()

    def stop(self, wait: bool = True, timeout: float = 10.0) -> None:
        """Drain (bounded) and stop the workers. The whole call shares ONE deadline (< 12 s, under the supervisor's KILL_AFTER)."""
        import time as _t
        self._retry_cancel.set()
        with self._life:
            t0 = _t.monotonic()
            drain_end = t0 + min(max(timeout, 0.0), 9.5)
            total_end = t0 + min(max(timeout, 0.0) + 2.0, 11.5)
            if wait and self._threads:
                with self._cond:
                    while (self._inflight or self._has_due()) and _t.monotonic() < drain_end:
                        self._cond.wait(timeout=0.1)
            self._stop.set()
            with self._cond:
                self._cond.notify_all()
            for t in self._threads:
                t.join(timeout=max(0.0, total_end - _t.monotonic()))
            self._threads = [t for t in self._threads if t.is_alive()]      # start() must not run beside a stuck worker

    def _has_due(self) -> bool:
        """True when a queued item could be delivered now (future retries and paced items stay in the outbox). Lock held."""
        now = self.clock.now()
        mnow = self._mono()
        blocked = set()
        for it in self._queue:
            key = self._bucket_key(it)
            if it.retry_at > mnow:
                blocked.add(key)
                continue
            if key in blocked:
                continue
            if self.per_chat_rate > 0:
                cap = max(1.0, min(self.per_chat_rate, 10.0))
                tk, ts = self._buckets.get(key, (cap, now))
                if min(cap, tk + max(0.0, now - ts) * self.per_chat_rate / 60.0) < 1.0:
                    blocked.add(key)
                    continue
            return True
        return False

    # ------------------------------------------------------------ info / test
    def stats(self) -> Dict[str, Any]:
        with self._cond:
            m = int(self._mono() // 60)
            w = [0, 0, 0]
            for k, b in self._win.items():
                if m - 15 < k <= m:
                    for i in range(3):
                        w[i] += b[i]
            return {"sent": self._sent, "failed": self._failed, "queued": len(self._queue), "dropped": self._dropped,
                    "rate_limited": self._rate_limited, "retried": self._retried, "last_error": self._last_error,
                    "sent_15m": w[0], "failed_15m": w[1], "rate_limited_15m": w[2]}

    def recent(self) -> List[Dict[str, Any]]:
        with self._cond:
            return list(self._ring)

    TEST_MAX_WAIT = 30.0
    TEST_MAX_429 = 10.0

    def _acquire_test_slot(self, name: str, text_parts: int):
        """Wait (<= TEST_MAX_WAIT s) for the receiver's chat to be idle and for pacing tokens; mark it busy. Returns (key, None) or (None, error)."""
        import time as _t
        item = Item(name, "", self.clock.now())
        real_end = _t.monotonic() + self.TEST_MAX_WAIT
        clock_end = self.clock.now() + self.TEST_MAX_WAIT
        while True:
            need = 0.0
            with self._cond:
                key = self._bucket_key(item)
                if key not in self._busy:
                    if self.per_chat_rate > 0:
                        now = self.clock.now()
                        tokens = self._bucket_state(key, now)
                        if tokens >= 1.0:
                            self._buckets[key] = (tokens - text_parts, now)
                            self._busy.add(key)
                            return key, None
                        need = (1.0 - tokens) * 60.0 / self.per_chat_rate
                    else:
                        self._busy.add(key)
                        return key, None
                else:
                    if _t.monotonic() >= real_end:
                        return None, "chat busy: waited %ds for the queue" % self.TEST_MAX_WAIT
                    self._cond.wait(timeout=0.1)
                    continue
            if need > clock_end - self.clock.now():
                return None, "rate limited: next free slot in %ds (per_chat_rate=%s/min)" % (need, self.per_chat_rate)
            self.clock.sleep(need)

    @staticmethod
    def _accepts_max_wait(ch) -> bool:
        import inspect
        try:
            ps = inspect.signature(ch.send).parameters
        except (TypeError, ValueError):
            return False
        return "max_wait" in ps or any(p.kind == p.VAR_KEYWORD for p in ps.values())

    def send_test(self, target: str, text: str, prefix: str = "[TEST] ") -> List[Tuple[str, bool, str]]:
        names = self.nc.resolve(target) or []
        if not names:
            return [(target, False, "unknown receiver or group")]
        out = []
        for name in names:
            cfg = self._receiver_cfg(name)
            if cfg is None:
                out.append((name, False, "unknown receiver"))
                continue
            body = prefix + text
            key = None
            try:                                      # a test message is always really sent: send_msg only gates alerts
                ch = self._channel(cfg["type"])
                parts = ch.split(body)
                key, err = self._acquire_test_slot(name, len(parts))
                if err:
                    ok, detail = False, err
                else:
                    ok, detail = True, "ok"
                    kw = {"max_wait": self.TEST_MAX_429} if self._accepts_max_wait(ch) else {}      # tolerate plugins without the param
                    for c in parts:
                        res = ch.send(cfg, c, (5, 10), **kw)
                        if not res.ok:
                            ok, detail = False, res.detail
                            break
            except Exception as e:
                ok, detail = False, "%s: %s" % (type(e).__name__, e)
            finally:
                if key is not None:
                    with self._cond:
                        self._busy.discard(key)
                        self._cond.notify_all()
            detail = scrub(detail)
            self._record(name, ok, "test: " + detail)
            out.append((name, ok, detail))
        return out
