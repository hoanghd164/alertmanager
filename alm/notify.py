"""Notifier: route events to receivers, render messages, digest, queue and deliver through channel plugins."""
from __future__ import annotations

import logging
import re
import threading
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
    if f == int(f) and abs(f) < 1e15:
        return str(int(f))
    return ("%.2f" % f).rstrip("0").rstrip(".")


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
            return str(vars_.get("endpoint", ""))
        if k.startswith("labels."):
            return str((getattr(event, "labels", None) or {}).get(k[7:], ""))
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
    retry_at: float = 0.0          # not before this time (backoff after a retryable failure)
    oid: int = 0                   # row id in the persistent outbox (0 = not persisted)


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
        self._next_wait = 1.0
        self._ring: deque = deque(maxlen=RING)
        self._sent = self._failed = self._dropped = self._rate_limited = self._retried = 0
        self._last_error = ""
        self._channels: Dict[str, Any] = {}

    def update_config(self, nc, settings) -> None:
        """Hot reload: swap receivers/channels and the tunables without losing the queue."""
        with self._cond:
            self.nc = nc
            self.settings = settings or {}
            msg = self.settings.get("msg") or {}
            self.send_msg = bool(msg.get("send_msg", True))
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
        parts = []
        for c in getattr(rule, "contacts", None) or []:
            h = (getattr(self.nc, "contacts", None) or {}).get(c)
            parts.append("%s (%s)" % (c, h) if h else str(c))
        return ", ".join(parts)

    @staticmethod
    def _host(labels: Dict[str, str]) -> str:
        for k in HOST_LABELS:
            if labels.get(k):
                return str(labels[k])
        return ""

    @staticmethod
    def _labels_str(labels: Dict[str, str], rename=None) -> str:
        rename = rename or {}
        return ", ".join("%s=%s" % (rename.get(k, k), labels[k]) for k in sorted(labels)) if labels else "-"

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

    def render(self, ev, rule) -> str:
        title = getattr(rule, "title", "") or getattr(rule, "id", "") or ev.rule_id
        lines = ["---- %s ----" % title, "Datasource_group: %s" % ev.grp]
        host = self._host(ev.labels or {})
        if host:
            lines.append("Hostname: %s" % host)
        else:
            lines.append("Labels: %s" % self._labels_str(ev.labels or {}, getattr(rule, "rename_labels", None)))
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
            host = self._host(ev.labels or {})
            lab = host or self._labels_str(ev.labels or {})
            if host and len(ev.labels) > 1:
                lab = self._labels_str(ev.labels)
            for r in rcvs:
                self._pending.append(_Pending(r, ev, rule, getattr(rule, "title", "") or getattr(rule, "id", ""), ev.grp, lab,
                                              self._message(ev, rule), self._header(ev, rule), text))

    def submit_text(self, text: str, receivers, tag: str = "") -> None:
        names: List[str] = []
        for r in receivers or []:
            for x in (self.nc.resolve(r) or []):
                if x not in names:
                    names.append(x)
        for r in names:
            self._enqueue(Item(r, text, self.clock.now(), "text", "", "", tag))

    def flush(self) -> None:
        pend, self._pending = self._pending, []
        groups: Dict[tuple, List[_Pending]] = {}
        for p in pend:
            groups.setdefault((p.rule.id if hasattr(p.rule, "id") else p.event.rule_id, p.event.kind, p.event.severity, p.receiver), []).append(p)
        for (rid, kind, sev, rcv), items in groups.items():
            if self.digest_threshold > 0 and len(items) > self.digest_threshold:
                self._enqueue(Item(rcv, self._digest_text(items), self.clock.now(), kind, rid, sev))
            else:
                for p in items:
                    self._enqueue(Item(rcv, p.text, self.clock.now(), kind, rid, sev))

    def _digest_text(self, items: List[_Pending]) -> str:
        first = items[0]
        grps: List[str] = []
        for p in items:
            if p.grp not in grps:
                grps.append(p.grp)
        multi = len(grps) > 1
        lines = ["---- %s ----" % first.title,
                 "Datasource_group: %s" % (", ".join(grps) if len(grps) <= 3 else "%d groups" % len(grps)),
                 "Severity: %s" % first.head,
                 "Count: %d" % len(items)]
        for p in items[:self.digest_max]:
            lines.append(" - %s%s · %s" % ("[%s] " % p.grp if multi else "", p.labels_str, p.msg))
        if len(items) > self.digest_max:
            lines.append("… and %d more" % (len(items) - self.digest_max))
        rb = getattr(first.rule, "runbook", "") or ""
        if rb and first.event.kind != "resolved":
            lines.append("Runbook: %s" % rb)
        c = self._contacts(first.rule)
        if c:
            lines.append("Contacts: %s" % c)
        return "\n".join(lines)

    # ------------------------------------------------------------ queue
    def _record(self, receiver, ok, detail, item=None):
        self._ring.append({"receiver": receiver, "ok": ok, "detail": scrub(detail), "ts": self.clock.now(),
                           "kind": item.kind if item else "", "rule_id": item.rule_id if item else ""})

    def _enqueue(self, item: Item) -> None:
        if self.sink:
            try:
                self.sink(item)
            except Exception:
                log.exception("notify sink failed")
        with self._cond:
            if not self.send_msg:
                self._record(item.receiver, True, "send_msg=false (not sent)", item)
                return
            if len(self._queue) >= self.queue_max:
                self._dropped += 1
                self._last_error = "queue full"
                self._record(item.receiver, False, "dropped: queue full", item)
                return
            if self.store is not None and not item.oid:
                try:
                    item.oid = int(self.store.outbox_add(item) or 0)
                except Exception:
                    log.exception("outbox write failed (message kept in memory only)")
            self._queue.append(item)
            self._cond.notify()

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
            c = get_channel(type_name, self.settings, self.clock.sleep)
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
        cap = max(1.0, self.per_chat_rate)
        tokens, ts = self._buckets.get(key, (cap, now))
        tokens = min(cap, tokens + max(0.0, now - ts) * self.per_chat_rate / 60.0)
        self._buckets[key] = (tokens, now)
        return tokens

    def _take_next(self, now) -> Optional[Tuple[Item, Tuple[str, str]]]:
        """Pick the first deliverable item (lock held). Preserves per-chat order."""
        blocked = set(self._busy)
        paced: set = set()
        waits: List[float] = []
        i = 0
        while i < len(self._queue):
            it = self._queue[i]
            if now - it.ts > self.max_age:
                del self._queue[i]
                self._dropped += 1
                self._last_error = "expired in queue"
                self._record(it.receiver, False, "dropped: older than %ds" % self.max_age, it)
                self._forget(it)
                continue
            key = self._bucket_key(it)
            if it.retry_at > now:                      # waiting for its backoff: later items of the same chat wait too (order)
                blocked.add(key)
                waits.append(it.retry_at - now)
                i += 1
                continue
            if key in blocked:
                if key in paced and not it.deferred:
                    it.deferred = True
                    self._rate_limited += 1
                i += 1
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
                    i += 1
                    continue
                self._buckets[key] = (tokens - 1.0, now)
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
        if cfg is None:
            detail = "unknown receiver %r" % item.receiver
        else:
            try:
                ch = self._channel(cfg["type"])
                chunks = ch.split(item.text)
                ok = True
                for c in chunks:
                    res = ch.send(cfg, c, (5, 10))
                    limited += res.rate_limited
                    if not res.ok:
                        ok, detail, retryable = False, res.detail, bool(res.retryable)
                        break
                    detail = "ok" if len(chunks) == 1 else "ok (%d parts)" % len(chunks)
            except Exception as e:
                ok, detail, retryable = False, "%s: %s" % (type(e).__name__, e), True
        detail = scrub(detail)
        with self._cond:
            self._rate_limited += limited
            if ok:
                self._sent += 1
                self._forget(item)
                self._record(item.receiver, True, detail, item)
            else:
                self._failed += 1
                self._last_error = "%s: %s" % (item.receiver, detail)
                now = self.clock.now()
                if retryable and now - item.ts < self.max_age and not self._stop.is_set():
                    # a transient outage must not lose an alert: retry with backoff until the TTL (queue_max_age_seconds) expires
                    item.tries += 1
                    item.retry_at = now + self.RETRY_BACKOFF[min(item.tries - 1, len(self.RETRY_BACKOFF) - 1)]
                    self._queue.insert(0, item)
                    self._retried += 1
                    log.warning("delivery to %s failed (%s); retry %d in %ds", item.receiver, detail, item.tries, item.retry_at - now)
                    self._record(item.receiver, False, detail + " (will retry)", item)
                else:
                    self._dropped += 1
                    log.error("delivery to %s failed for good: %s", item.receiver, detail)
                    self._record(item.receiver, False, detail, item)
                    self._forget(item)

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
            for r in rows:
                if r["id"] in have:
                    continue
                self._queue.append(Item(receiver=r["receiver"], text=r["text"], ts=r["ts"], kind=r["kind"], rule_id=r["rule_id"], severity=r["severity"],
                                        tag=r["tag"], oid=r["id"]))
                n += 1
            self._cond.notify_all()
        return n

    def run_pending(self, max_items: Optional[int] = None) -> int:
        """Deliver eligible queued items synchronously (tests / simulator). Returns number processed."""
        n = 0
        while max_items is None or n < max_items:
            with self._cond:
                got = self._take_next(self.clock.now())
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
    def start(self, workers: Optional[int] = None) -> None:
        if self._threads:
            return
        self.load_outbox()
        self._stop.clear()
        for i in range(workers or self.workers_n):
            t = threading.Thread(target=self._worker, name="notify-%d" % i, daemon=True)
            t.start()
            self._threads.append(t)

    def _worker(self) -> None:
        while not self._stop.is_set():
            with self._cond:
                got = self._take_next(self.clock.now())
                if got is None:
                    self._cond.wait(timeout=max(0.05, min(self._next_wait, 1.0)))
                    continue
                self._inflight += 1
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
        if wait and self._threads:
            import time as _t
            end = _t.monotonic() + timeout
            with self._cond:
                while (self._queue or self._inflight) and _t.monotonic() < end:
                    self._cond.wait(timeout=0.1)
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        for t in self._threads:
            t.join(timeout=2.0)
        self._threads = []

    # ------------------------------------------------------------ info / test
    def stats(self) -> Dict[str, Any]:
        with self._cond:
            return {"sent": self._sent, "failed": self._failed, "queued": len(self._queue), "dropped": self._dropped,
                    "rate_limited": self._rate_limited, "retried": self._retried, "last_error": self._last_error}

    def recent(self) -> List[Dict[str, Any]]:
        with self._cond:
            return list(self._ring)

    def send_test(self, target: str, text: str) -> List[Tuple[str, bool, str]]:
        names = self.nc.resolve(target) or []
        if not names:
            return [(target, False, "unknown receiver or group")]
        out = []
        for name in names:
            cfg = self._receiver_cfg(name)
            if cfg is None:
                out.append((name, False, "unknown receiver"))
                continue
            body = "[TEST] " + text
            if not self.send_msg:
                out.append((name, True, "send_msg=false (not sent)"))
                self._record(name, True, "test: send_msg=false")
                continue
            try:
                ch = self._channel(cfg["type"])
                ok, detail = True, "ok"
                for c in ch.split(body):
                    res = ch.send(cfg, c, (5, 10))
                    if not res.ok:
                        ok, detail = False, res.detail
                        break
            except Exception as e:
                ok, detail = False, "%s: %s" % (type(e).__name__, e)
            detail = scrub(detail)
            self._record(name, ok, "test: " + detail)
            out.append((name, ok, detail))
        return out
