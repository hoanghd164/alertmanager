"""The evaluation loop. Single decision thread; HTTP fetch/probe/send run in worker threads inside the datasource/notify modules.

tick(): control queue -> hot reload -> probe -> due rules -> fetch (leader of each group) -> state machine per series -> events
-> silences/pause -> notifier -> persist (one transaction) -> loop stats.
"""
from __future__ import annotations

import json
import logging
import os
import math
import re
import signal
import sqlite3
import threading
import time
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from . import config as cfgmod
from . import trace
from .db import Db
from .events import Event
from .statemachine import Ctx, Entry, Settings, step, classify, kind_of, _n_loops, SEV_ORDER as SEV_RANK
from .util import Clock, fmt_duration, fmt_ts, parse_duration, skey as make_skey

LOG = logging.getLogger("alm.engine")

REARM = ("alert", "flapping", "flap_muted")        # events that open an episode
SENDABLE_SILENCEABLE = ("alert", "band_up", "band_down", "improving", "nodata", "reminder", "flapping", "flap_muted")


def _rank_state(entry):
    return 2 if entry.state == "firing" else (1 if entry.state == "pending" else 0)


class Engine(object):
    def __init__(self, project_dir, db, clock=None, ds=None, notifier=None, project=None, ds_factory=None, notifier_factory=None):
        self.dir = project_dir
        self.db = db
        self.clock = clock or Clock()
        self.project = project or cfgmod.load_project(project_dir)
        self.ds_factory, self.notifier_factory = ds_factory, notifier_factory
        self.ds = ds
        self.notifier = notifier
        self.sig = cfgmod.signature(project_dir)
        self.entries: Dict[Tuple[str, str], Dict[str, Entry]] = defaultdict(dict)     # (rule, grp) -> skey -> Entry
        self.dirty: Dict[Tuple[str, str, str], Entry] = {}
        self.deleted: set = set()
        self.baselines = set()
        self.next_due: Dict[str, float] = {}
        self.paused = False
        try:
            self.paused = self.db.get_meta("paused") == "1"           # R19: a pause survives an engine restart
        except Exception:
            LOG.warning("paused flag unreadable; starting unpaused")
        self.stopping = False
        self.loop_n = 0
        self._pending_traces: list = []
        self._trace_trims = 0
        self._last_t0 = 0.0
        self.value_refresh_s = 300.0
        self.started = self.clock.now()
        self._force_probe = False
        self._probe_thread = None
        self.async_probe = type(self.clock) is Clock
        self.rule_errors: Dict[str, int] = {}
        self.rule_fail_n: Dict[Any, int] = {}        # (rule, group) -> consecutive loops whose query failed (ok is False)
        self._series_errors: Dict[tuple, int] = {}
        self.rule_capped: Dict[Tuple[str, str], float] = {}
        self.rule_times: Dict[str, float] = {}
        self._targets_at = 0.0
        self._targets_thread = None
        self.cfg_error: Optional[str] = None
        self._skey_cache: Dict[tuple, str] = {}
        self._sil_cache: List[tuple] = []
        self._sil_loaded = 0.0
        self._pending_events: List[tuple] = []
        self.last_stats: Dict[str, Any] = {}
        self._apply_project(self.project, first=True)
        self._prune_after_apply()

    # ------------------------------------------------------------------ setup / reload
    _APPLIED = ("sm_settings", "interval", "silence_existing", "timeline_keep", "_trace_pruned","rules", "rules_by_id", "order", "_rx", "drop", "project")

    def _apply_project(self, project, first=False):
        """Apply a loaded project. Transactional for the engine's own attributes: on any failure they are restored
        (self.project/self.rules only change when everything succeeded) and the exception propagates."""
        saved = {k: getattr(self, k) for k in self._APPLIED if hasattr(self, k)}
        try:
            self._apply_project_inner(project, first)
        except Exception:
            for k, v in saved.items():
                setattr(self, k, v)
            raise

    def _apply_project_inner(self, project, first):
        s = project.settings
        d = s
        fl = d.get("flapping") or {}
        self.sm_settings = Settings(int(fl.get("window_seconds", 600)), int(fl.get("max_reopens", 3)), int(fl.get("mute_seconds", 1800)),
                                    str(d.get("notify_band_change", "up_only")))
        self.interval = max(1, int(parse_duration(d.get("interval", 30), 30)))
        self.silence_existing = bool((d.get("startup") or {}).get("silence_existing", True))
        self.timeline_keep = parse_duration(d.get("timeline_keep", "7d"), 0)     # how long the timeline of a resolved alert is kept; 0 = not at all
        self._trace_pruned = 0.0                                                 # a changed value applies on the next loop
        self.rules = [r for r in project.rules if r.enable]
        self.rules_by_id = {r.id: r for r in project.rules}
        self.order = self._topo(self.rules)
        self._rx = {r.id: re.compile(r.groups or ".*") for r in self.rules}
        self.drop = {r.id: set(cfgmod.IDENTITY_DROP) for r in self.rules}              # fixed: metric name + HA replica labels only
        # Everything that can raise happens before shared collaborators are mutated for good: the notifier config is applied
        # first; if the datasource update then fails, the notifier is rolled back so both never sit on different configs.
        prev = getattr(self, "project", None)
        notifier_updated = False
        if self.notifier_factory:
            if self.notifier is None:
                self.notifier = self.notifier_factory(project, self.db, self.clock)
            elif hasattr(self.notifier, "update_config"):
                self.notifier.update_config(project.notify, project.settings)
                notifier_updated = prev is not None
        try:
            if self.ds_factory:
                if self.ds is None:
                    self.ds = self.ds_factory(project, self.db, self.clock)
                else:
                    self.ds.update_groups(project.datasources, project.canary, settings=project.settings)
            elif self.ds is not None and hasattr(self.ds, "update_groups"):
                self.ds.update_groups(project.datasources, project.canary, settings=project.settings)
        except Exception:
            if notifier_updated:
                try:
                    self.notifier.update_config(prev.notify, prev.settings)
                except Exception:
                    LOG.exception("rolling back the notifier config failed")
            raise
        if first:
            self.baselines = self.db.baselines()
            for (rid, grp, sk), e in self.db.load_series().items():
                self.entries[(rid, grp)][sk] = e
        self.project = project
        for r in self.rules:
            self.next_due.setdefault(r.id, 0.0)
        for rid in list(self.next_due):
            if rid not in self.rules_by_id:
                del self.next_due[rid]

    def _note_rule_changes(self):
        """Mark an edited rule in the timeline of its open alerts, so "why did it resolve?" has an answer. The previous rule is
        remembered in the database, so edits made while the engine was stopped are seen too. Display only."""
        try:
            now = self.clock.now()
            for rule in self.project.rules:
                if not rule.enable:
                    continue
                key = "rulesig:%s" % rule.id
                new = trace.rule_sig(rule)
                text = json.dumps(new, sort_keys=True)
                before = self.db.get_meta(key)
                if before == text:
                    continue
                if before is not None:
                    old, rows = json.loads(before), []
                    for (rid, grp), series in self.entries.items():
                        if rid != rule.id:
                            continue
                        for sk, e in series.items():
                            if e.state not in ("firing", "nodata"):
                                continue
                            change = trace.rule_change(old, new, e.labels or {})
                            if change:
                                rows.append((now, rid, grp, sk, e.since, "rule", e.value, e.band or "", e.sev or "", 0, 0, "", 0.0,
                                             json.dumps(change, sort_keys=True)))
                    if rows:
                        self.db.add_traces(rows)
                self.db.set_meta(key, text)
        except Exception:
            LOG.exception("rule edits not marked in the alert timelines")

    def _prune_after_apply(self):
        """DB-side pruning after a successful apply; a failure here must not undo the applied config."""
        self._note_rule_changes()
        try:
            self.db.prune_baseline([r.id for r in self.project.rules])
            self._prune_stale()
        except Exception:
            LOG.exception("pruning after config apply failed (will be retried on the next reload)")

    def _topo(self, rules):
        by = {r.id: r for r in rules}
        out, seen = [], set()

        def visit(r, stack=()):
            if r.id in seen or r.id in stack:
                return
            for p in (r.depends_on or []):
                if p in by:
                    visit(by[p], stack + (r.id,))
            seen.add(r.id)
            out.append(r)
        for r in rules:
            visit(r)
        return out

    def _prune_stale(self):
        """Entries of removed rules or removed datasource groups are dropped (no messages); baselines of removed rules too."""
        groups = set(self.project.datasources.keys())
        for (rid, grp), m in list(self.entries.items()):
            rule = self.rules_by_id.get(rid)
            rx = self._rx.get(rid)
            if rule is None or not rule.enable or rx is None or not rx.fullmatch(grp) or grp not in groups:
                for sk in list(m):
                    self.deleted.add((rid, grp, sk))
                    self.dirty.pop((rid, grp, sk), None)
                del self.entries[(rid, grp)]
        if self.deleted:
            self.db.flush_series([], self.deleted)
            self.deleted = set()
        self.baselines = {b for b in self.baselines if b[0] in self.rules_by_id}

    def reload_if_changed(self, force=False):
        sig = cfgmod.signature(self.dir)
        if sig == self.sig and not force:
            return False
        try:
            project = cfgmod.load_project(self.dir)
            errors, warnings = cfgmod.lint(project)
            if errors:
                raise cfgmod.ConfigError(errors)
        except Exception as e:
            self.sig = sig                              # the files themselves are bad: nothing to retry until they change
            msg = "; ".join(getattr(e, "problems", None) or [str(e)])[:500]
            if msg != self.cfg_error:
                LOG.error("config reload failed, keeping the previous config: %s", msg)
                self._record("config_error", "", "", "", "", "Config reload failed", msg)
            self.cfg_error = msg
            return False
        try:
            self._apply_project(project)
        except Exception as e:
            # R14: sig is NOT advanced, so the next tick retries; the old project/rules stay in force
            msg = ("apply failed: %s" % e)[:500]
            if msg != self.cfg_error:
                LOG.exception("config apply failed, keeping the previous config (will retry)")
                self._record("config_error", "", "", "", "", "Config reload failed", msg)
            self.cfg_error = msg
            return False
        self.sig = sig
        self.cfg_error = None
        self._skey_cache.clear()
        self._prune_after_apply()
        self._record("config", "", "", "", "", "Config reloaded", "%d rules" % len(project.rules))
        LOG.info("config reloaded: %d rules", len(project.rules))
        return True

    # ------------------------------------------------------------------ control queue
    def handle_control(self):
        try:
            queue = self.db.control_poll()
        except sqlite3.Error as e:
            LOG.warning("control queue unreadable this tick (%s)", e)
            return
        for c in queue:
            kind, args = c["kind"], c["args"]
            try:
                if kind == "reload":
                    res = {"reloaded": self.reload_if_changed(force=True), "error": self.cfg_error}
                elif kind == "pause":
                    self.paused = True
                    self.db.set_meta("paused", "1")
                    res = {"paused": True}
                elif kind == "resume":
                    self.paused = False
                    self.db.set_meta("paused", "0")
                    res = {"paused": False}
                elif kind == "state_prune":
                    res = self._state_prune(float(args.get("older_s", 86400)), bool(args.get("dry")), args.get("state", "nodata"))
                elif kind == "state_reset":
                    res = self._state_reset(args.get("rule"))
                elif kind == "rule_purge":
                    res = self._rule_purge(str(args.get("rule") or ""))
                elif kind == "alert_reset":
                    res = self._alert_reset(str(args.get("rule") or ""), str(args.get("group") or ""), str(args.get("skey") or ""))
                elif kind == "silence_changed":
                    self._sil_loaded = 0
                    res = {"ok": True}
                elif kind == "probe_now":
                    self._force_probe = True
                    res = {"ok": True}
                elif kind == "endpoint_maintenance":
                    self.ds.set_maintenance(args["group"], args["endpoint"], args.get("until"))
                    res = {"ok": True}
                elif kind == "db_vacuum":
                    import os as _os
                    before = _os.path.getsize(self.db.path)
                    self.db.vacuum()
                    res = {"before": before, "after": _os.path.getsize(self.db.path)}
                elif kind == "db_backup":
                    dest = args.get("path")
                    self.db.backup(dest)
                    res = {"path": dest}
                else:
                    self.db.control_done(c["id"], {"error": "unknown kind %s" % kind}, "error")
                    continue
                self.db.control_done(c["id"], res, "done")
            except Exception as e:
                LOG.exception("control %s failed", kind)
                self.db.control_done(c["id"], {"error": str(e)}, "error")
        try:
            self.db.control_trim()
        except sqlite3.Error as e:
            LOG.warning("control_trim skipped (%s)", e)

    def _state_prune(self, older_s, dry, state):
        now = self.clock.now()
        hit = []
        for (rid, grp), m in list(self.entries.items()):
            for sk, e in list(m.items()):
                since = e.nodata_since if e.state == "nodata" else e.since
                if (state in (None, "", "any") or e.state == state) and now - (since or now) >= older_s:
                    hit.append({"rule": rid, "group": grp, "labels": e.labels, "state": e.state, "since": since})
                    if not dry:
                        del m[sk]
                        self.dirty.pop((rid, grp, sk), None)
                        self.deleted.add((rid, grp, sk))
        return {"count": len(hit), "dry": dry, "entries": hit[:500]}

    def _state_reset(self, rule):
        n = 0
        for (rid, grp), m in list(self.entries.items()):
            if rule and rid != rule:
                continue
            n += len(m)
            for sk in list(m):
                self.deleted.add((rid, grp, sk))
                self.dirty.pop((rid, grp, sk), None)
            del self.entries[(rid, grp)]
        self.baselines = {b for b in self.baselines if rule and b[0] != rule} if rule else set()
        self.db.x("DELETE FROM baseline" + (" WHERE rule_id=?" if rule else ""), (rule,) if rule else ())
        return {"cleared": n}

    def _alert_reset(self, rule, grp, skey):
        """Forget ONE tracked series (no message, no Resolved). The rule and the (rule, group) baseline stay, so if the metric is still bad
        the series comes back on the next evaluation as a NEW alert (pending, then firing after `for`) and is announced normally."""
        m = self.entries.get((rule, grp))
        if not m or skey not in m:
            return {"cleared": 0}
        del m[skey]
        self.dirty.pop((rule, grp, skey), None)
        self.deleted.add((rule, grp, skey))
        return {"cleared": 1}

    def _rule_purge(self, rule):
        """Delete the history of a rule that no longer exists: its events, baselines and the silences aimed at exactly this rule.

        Refuses while the rule is configured (a re-created rule must keep its history). Pending outbox messages are left alone."""
        import re as _re
        if not rule:
            return {"error": "no rule given"}
        if rule in self.rules_by_id:
            return {"skipped": "rule exists", "events": 0, "silences": 0}
        n_ev = self.db.q1("SELECT COUNT(*) FROM events WHERE rule_id=?", (rule,))[0]
        self.db.x("DELETE FROM events WHERE rule_id=?", (rule,))
        self.db.x("DELETE FROM traces WHERE rule_id=?", (rule,))
        self.db.x("DELETE FROM baseline WHERE rule_id=?", (rule,))
        n_sil = 0
        for s in self.db.silences():
            if s.get("rule") in (rule, _re.escape(rule)):               # never a broad regex such as `.*` or `disk.*`
                n_sil += self.db.delete_silence(s["id"])
        if n_sil:
            self._sil_loaded = 0
        return {"events": n_ev, "silences": n_sil}

    # ------------------------------------------------------------------ silences
    def _silences(self, now):
        if now - self._sil_loaded >= 5 or now < self._sil_loaded:        # a backward clock step must not freeze the cache
            self._sil_loaded = now
            out = []
            try:
                rows = self.db.silences(active_only=True, now=now)
            except sqlite3.Error as e:
                LOG.warning("silences unreadable (%s); keeping the previous list", e)
                return self._sil_cache
            for s in rows:
                try:
                    out.append((s["id"], re.compile(s["rule"] or ".*"), {k: re.compile(v) for k, v in (s["match"] or {}).items()}, s["until"]))
                except re.error:
                    continue
            self._sil_cache = out
        return self._sil_cache

    def _silence_for(self, rule_id, labels, grp, now):
        lab = dict(labels)
        lab.setdefault("group_name", grp)
        lab.setdefault("group", grp)
        for sid, rrx, mrx, until in self._silences(now):
            if until and until <= now:
                continue
            if not rrx.fullmatch(rule_id):
                continue
            if all(rx.fullmatch(str(lab.get(k, ""))) for k, rx in mrx.items()):
                return sid
        return None

    # ------------------------------------------------------------------ helpers
    def _record(self, kind, rule_id, grp, skey, severity, title, message, labels=None, value=None, receivers=None):
        self._pending_events.append((self.clock.now(), kind, rule_id, grp, skey, severity, title, message, json.dumps(labels or {}, sort_keys=True), value,
                                     json.dumps(receivers or [])))

    def _skey(self, rule_id, grp, labels):
        k = (rule_id, grp) + tuple(labels.items())          # Prometheus returns labels in a stable order; a different order only costs a cache miss
        v = self._skey_cache.get(k)
        if v is None:
            if len(self._skey_cache) > 250_000:
                self._skey_cache.clear()
            v = self._skey_cache[k] = make_skey(rule_id, grp, labels)
        return v

    def _route(self, rule, severity):
        try:
            return list(self.notifier.route(rule, severity)) if self.notifier else []
        except Exception:
            LOG.exception("route failed for %s", rule.id)
            return []

    def _probe(self, t0):
        """Probe due endpoints. With the real clock this runs in a worker thread so a slow replica never delays rule evaluation;
        tests (fake clock) run it inline."""
        force = self._force_probe
        if not self.async_probe:
            self._force_probe = False
            try:
                self.ds.probe_all(t0, force=force)
            except Exception:
                LOG.exception("probe failed")
            return
        th = self._probe_thread
        if th is not None and th.is_alive():
            return                                # a forced probe stays queued (_force_probe is kept) for the next tick
        self._force_probe = False

        def run():
            try:
                self.ds.probe_all(self.clock.now(), force=force)
            except Exception:
                LOG.exception("probe failed")
        self._probe_thread = threading.Thread(target=run, name="alm-probe", daemon=True)
        self._probe_thread.start()

    def _refresh_targets(self, now):
        """Cache /api/v1/targets of every group's leader (for `alm target ...` and the web). Off when targets_refresh is 0."""
        every = parse_duration((self.project.settings.get("datasource_policy") or {}).get("targets_refresh", 300), 300)
        if not every or self.ds is None or not hasattr(self.ds, "targets") or now - self._targets_at < every:
            return
        th = self._targets_thread
        if th is not None and th.is_alive():
            return
        self._targets_at = now

        def run():
            keep = ("scrapePool", "scrapeUrl", "health", "lastError", "lastScrape", "labels", "discoveredLabels")
            for g in list(self.project.datasources):
                try:
                    if not self.ds.leader(g):
                        continue
                    lst = self.ds.targets(g)
                    slim = [{k: t.get(k) for k in keep if k in t and k != "discoveredLabels"} for t in lst]
                    self.db.put_targets(g, slim, self.clock.now())
                except Exception:
                    LOG.exception("targets refresh failed for %s", g)
        if self.async_probe:
            self._targets_thread = threading.Thread(target=run, name="alm-targets", daemon=True)
            self._targets_thread.start()
        else:
            run()

    # ------------------------------------------------------------------ one tick
    def tick(self):
        t0 = self.clock.now()
        self.loop_n += 1
        self.handle_control()
        self.reload_if_changed()
        ds = self.ds
        if ds is not None:
            self._probe(t0)
        if t0 < self._last_t0 - 2:                      # the wall clock jumped backwards: never freeze the schedule
            LOG.warning("clock moved back by %.0fs; rescheduling every rule now", self._last_t0 - t0)
            self.next_due = {}
        self._last_t0 = t0
        for r in self.rules:                            # a due time far in the future can only come from a clock step
            if self.next_due.get(r.id, 0) > t0 + 2 * max(r.every_s, self.interval):
                self.next_due[r.id] = 0
        due = [r for r in self.order if self.next_due.get(r.id, 0) <= t0]
        stats = {"rules": len(due), "queries": 0, "series": 0, "failed_q": 0}
        lag = 0.0
        for r in due:
            nd = self.next_due.get(r.id, 0)
            if nd:
                lag = max(lag, t0 - nd)
            self.next_due[r.id] = (nd + r.every_s) if nd and (nd + r.every_s) > t0 else t0 + r.every_s
        groups = list(self.project.datasources.keys())
        usable = [g for g in groups if ds is not None and ds.leader(g) and not ds.in_grace(g)]
        tasks, want = [], {}
        for r in due:
            for g in usable:
                if self._rx[r.id].fullmatch(g):
                    want.setdefault((r.id, g), None)
                    tasks.append((g, r.query))
        tasks = list(dict.fromkeys(tasks))
        results = {}
        if tasks and ds is not None:
            try:
                results = ds.fetch_all(tasks, max_series=int((self.project.settings.get("datasource_policy") or {}).get("max_series", 200000)))
            except Exception:
                LOG.exception("fetch_all failed")
        stats["queries"] = len(tasks)
        usable = [g for g in usable if not ds.in_grace(g)]      # failover can happen INSIDE fetch_all: such a group is in grace now (ARCH rule 8)
        self._parent_idx = {}
        sent_before = self.notifier.stats().get("sent", 0) if self.notifier and hasattr(self.notifier, "stats") else 0
        now = self.clock.now()
        for r in due:
            for g in usable:
                if not self._rx[r.id].fullmatch(g):
                    continue
                res = results.get((g, r.query))
                if res is None:
                    continue
                if res.ok is None:
                    stats["failed_q"] += 1
                    n = self.rule_fail_n[(r.id, g)] = self.rule_fail_n.get((r.id, g), 0) + 1
                    if n in (1, 10, 100) or (n > 100 and n % 100 == 0):
                        self._record("rule_error", r.id, g, "", "warning", r.title, "query rejected (%d in a row): %s" % (n, (res.err or "")[:300]))
                    continue
                if res.ok is False:
                    stats["failed_q"] += 1
                    n = self.rule_fail_n[(r.id, g)] = self.rule_fail_n.get((r.id, g), 0) + 1
                    if n in (1, 10, 100) or (n > 100 and n % 100 == 0):
                        LOG.warning("rule %s on %s: query failed %d time(s) in a row: %s", r.id, g, n, (res.err or "")[:200])
                        self._record("rule_error", r.id, g, "", "warning", r.title,
                                     "query failed (%d in a row): %s" % (n, (res.err or "")[:300]))
                    continue
                self.rule_fail_n.pop((r.id, g), None)
                if getattr(res, "truncated", False):
                    self.rule_capped[(r.id, g)] = now
                else:
                    self.rule_capped.pop((r.id, g), None)
                _t = time.perf_counter()
                try:
                    complete = not getattr(res, "truncated", False) and (not hasattr(ds, "data_ok") or ds.data_ok(g))
                    stats["series"] += self._evaluate(r, g, res, now, complete)
                except Exception:
                    LOG.exception("evaluation of rule %s on %s failed", r.id, g)
                    self._record("rule_error", r.id, g, "", "warning", r.title, "internal error (see log)")
                self.rule_times[r.id] = self.rule_times.get(r.id, 0.0) * 0.7 + (time.perf_counter() - _t) * 0.3
        self._sync_rule_errors()
        self._ds_events()
        self._refresh_targets(now)
        try:                                            # messages are queued (and written to the outbox) BEFORE the state is saved:
            if self.notifier:                           # a crash in between repeats a message instead of losing it
                self.notifier.flush()
        except Exception:
            LOG.exception("notifier flush failed")
        self._persist()
        if ds is not None and hasattr(ds, "end_loop"):
            ds.end_loop()
        self._purge_old(now)
        try:
            self._maybe_healthcheck(now)
        except Exception:
            LOG.exception("healthcheck failed (will retry on the next tick)")
        dur = self.clock.now() - t0
        firing = sum(1 for m in self.entries.values() for e in m.values() if e.state == "firing")
        sent = (self.notifier.stats().get("sent", 0) - sent_before) if self.notifier and hasattr(self.notifier, "stats") else 0
        stats.update(dur=dur, firing=firing, sent=sent, lag=lag)
        self.last_stats = stats
        try:
            self.db.add_loop(t0, dur, stats["rules"], stats["queries"], stats["series"], firing, sent, stats["failed_q"], lag)
            self._publish_status(stats)
        except Exception:
            LOG.exception("loop stats failed")
        return stats

    def _publish_status(self, stats):
        """One JSON blob in meta['status'] for `alm status` / the web console (they never talk to the engine directly)."""
        from . import __version__
        ns = {}
        if self.notifier and hasattr(self.notifier, "stats"):
            try:
                ns = self.notifier.stats()
            except Exception:
                ns = {}
        by = {"firing": 0, "pending": 0, "nodata": 0, "closed": 0, "critical": 0, "warning": 0, "quiet": 0}
        for m in self.entries.values():
            for e in m.values():
                if e.state in by:
                    by[e.state] += 1
                if e.state == "firing" and e.sev in by:
                    by[e.sev] += 1
                if e.quiet:
                    by["quiet"] += 1
        snap = {}
        if self.ds is not None and hasattr(self.ds, "snapshot"):
            try:
                snap = self.ds.snapshot()
            except Exception:
                snap = {}
        doc = {"ts": self.clock.now(), "pid": os.getpid(), "started": self.started, "version": __version__, "project": self.project.name,
               "interval": self.interval, "paused": self.paused, "cfg_error": self.cfg_error, "rules": len(self.rules),
               "rules_total": len(self.project.rules), "loop": stats, "loop_n": self.loop_n, "notifier": ns, "alerts": by,
               "rule_errors": dict(self.rule_errors), "rule_capped": sorted({k[0] for k in self.rule_capped}),
               "rule_times": {k: round(v, 4) for k, v in sorted(self.rule_times.items(), key=lambda kv: -kv[1])[:25]}, "ds": snap}
        self.db.set_meta("status", json.dumps(doc, default=str))
        self.db.set_meta("heartbeat", "%f" % self.clock.now())

    # ------------------------------------------------------------------ evaluation of one (rule, group)
    def _parents_hold(self, rule, grp, labels):
        if not rule.depends_on:
            return None
        vals = tuple(str(labels.get(m, "")) for m in rule.match_on)
        if rule.match_on and not all(vals):
            return None
        best = 0
        for pid in rule.depends_on:
            r = self._parent_index(pid, tuple(rule.match_on)).get((grp, vals), 0)
            if r > best:
                best = r
        return "inhibited" if best == 2 else ("parent_pending" if best == 1 else None)

    def _parent_index(self, pid, match_on):
        """(group, match_on values) -> 2 if a parent series is firing, 1 if pending. Built once per tick per (parent, match_on)."""
        ck = (pid, match_on)
        idx = self._parent_idx.get(ck)
        if idx is None:
            idx = self._parent_idx[ck] = {}
            for (rid, grp), m in self.entries.items():
                if rid != pid:
                    continue
                for e in m.values():
                    rk = _rank_state(e)
                    if rk:
                        vals = tuple(str(e.labels.get(k, "")) for k in match_on)
                        if rk > idx.get((grp, vals), 0):
                            idx[(grp, vals)] = rk
        return idx

    def _evaluate(self, rule, grp, res, now, complete=True):
        key = (rule.id, grp)
        store = self.entries[key]
        drop = self.drop[rule.id]
        loop_s = max(rule.every_s, self.interval, 1)       # samples arrive at most once per engine tick
        baseline = self.silence_existing and key not in self.baselines
        seen = set()
        worst = {}
        is_ge = (rule.when in (">", ">=")) if kind_of(rule) == "levels" else True
        is_levels = kind_of(rule) == "levels"
        cap = getattr(rule, "max_series", None)
        series = res.series
        if cap and len(series) > cap:
            series = series[:cap]
            self.rule_capped[(rule.id, grp)] = now
            complete = False                            # cut-off series are NOT absent
        for labels, value in series:
            lab = {k: v for k, v in labels.items() if k not in drop} if drop else labels
            sk = self._skey(rule.id, grp, lab)
            old = worst.get(sk)
            if old is not None:                         # several series collapsed into one (HA replica labels): keep the worst
                if is_levels:
                    if (is_ge and value <= old[1]) or (not is_ge and value >= old[1]):
                        continue
                else:
                    nb, ob = classify(rule, lab, value), classify(rule, lab, old[1])
                    if (SEV_RANK.get(nb.sev, 0) if nb else -1) <= (SEV_RANK.get(ob.sev, 0) if ob else -1):
                        continue
            worst[sk] = (lab, value)
        n = 0
        bad = 0
        last_exc = ""
        ctx = Ctx(now, loop_s, self.sm_settings, baseline, None, _n_loops(rule, loop_s))
        for sk, (lab, value) in worst.items():
            seen.add(sk)
            try:
                ctx.hold = self._parents_hold(rule, grp, lab) if rule.depends_on else None
                self._step_one(rule, grp, sk, lab, value, ctx, store)
            except Exception as exc:
                bad += 1
                last_exc = type(exc).__name__
                LOG.exception("series %s of rule %s on %s failed (labels=%s)", sk, rule.id, grp, lab)
            n += 1
        for sk in ([k for k in store if k not in seen] if complete else []):    # absence only counts when the answer is complete
            e = store.get(sk)
            if e is None:
                continue
            try:
                ctx.hold = self._parents_hold(rule, grp, e.labels) if rule.depends_on else None
                self._step_one(rule, grp, sk, e.labels, None, ctx, store)
            except Exception as exc:
                bad += 1
                last_exc = type(exc).__name__
                LOG.exception("absent series %s of rule %s on %s failed", sk, rule.id, grp)
        if bad:                                         # throttled like query errors: occurrence 1, 10, 100, then every 100
            ek = (rule.id, grp, last_exc or "Exception")
            c = self._series_errors[ek] = self._series_errors.get(ek, 0) + 1
            if c in (1, 10, 100) or (c > 100 and c % 100 == 0):
                self._record("rule_error", rule.id, grp, "", "warning", rule.title,
                             "internal error in %d series: %s (occurrence %d, see log)" % (bad, ek[2], c))
        elif self._series_errors:
            for ek in [k for k in self._series_errors if k[0] == rule.id and k[1] == grp]:
                del self._series_errors[ek]
        if baseline:
            self.baselines.add(key)
            try:
                self.db.set_baseline(rule.id, grp, now)
            except sqlite3.Error as e:
                LOG.warning("baseline row not saved (%s); the first run of %s/%s will be repeated after a restart", e, rule.id, grp)
        return n

    def _step_one(self, rule, grp, sk, lab, value, ctx, store):
        entry = store.get(sk)
        before = entry.sig() if entry is not None else None
        snap = trace.snapshot(entry)
        new, events = step(rule, entry, value, ctx, lab, grp, sk)
        k3 = (rule.id, grp, sk)
        if new is not None and new.extra.get("swallowed"):
            events = self._unswallow(rule, grp, new, events, ctx, value)
        if new is None or new.state == "gone":
            if entry is not None:
                del store[sk]
                self.dirty.pop(k3, None)
                self.deleted.add(k3)
        else:
            store[sk] = new
            # steady entries (e.g. a long-firing alert) are NOT rewritten every loop; value/last_seen are refreshed every few minutes
            if before is None or new.sig() != before or events or ctx.now - new.persisted_at >= self.value_refresh_s:
                new.persisted_at = ctx.now
                self.dirty[k3] = new
                self.deleted.discard(k3)
        if events and new is not None:
            self._dispatch(rule, grp, new, events, ctx.now)
        elif events:
            self._dispatch(rule, grp, Entry(rule.id, grp, sk, lab), events, ctx.now)
        try:                                       # after _dispatch: silenced events are marked quiet by then
            self._pending_traces.extend(trace.observe(rule.id, grp, sk, snap, new, events, ctx.now, ctx.n))
        except Exception:                          # display only: it must never get in the way of alerting
            LOG.exception("timeline of series %s of rule %s not recorded", sk, rule.id)

    def _unswallow(self, rule, grp, entry, events, ctx, value=None):
        """R8: an alert that silence/pause swallowed (entry.extra['swallowed']) is announced once the mute is over.
        Baseline-quiet entries (entry.quiet) are never marked, so they keep announcing only on escalation."""
        if entry.announced or entry.state in ("closed", "gone"):
            entry.extra.pop("swallowed", None)
            return events
        if entry.quiet or entry.state != "firing" or events or ctx.hold == "inhibited":
            return events
        if entry.rec_n or entry.abs_n or value is None:
            return events           # recovering/absent/not bad now: keep the marker; if it resolves while swallowed it just disappears
        now = ctx.now
        if self.paused or entry.flap_until > now or self._silence_for(rule.id, entry.labels, grp, now):
            return events
        entry.extra.pop("swallowed", None)
        entry.announced = True
        entry.notified_at = now
        v = {"title": rule.title, "unit": getattr(rule, "unit", "") or "", "state": entry.extra.get("name", ""), "rule": rule.id, "group": grp,
             "when": getattr(rule, "when", ">=") or ">="}
        return list(events) + [Event(kind="alert", rule_id=rule.id, grp=grp, skey=entry.skey, severity=entry.sev, value=entry.value,
                                     band=entry.band, labels=dict(entry.labels), vars=v, ts=now)]

    def _dispatch(self, rule, grp, entry, events, now):
        out = []
        for ev in events:
            ev.ts = ev.ts or now
            if ev.kind in ("alert", "band_up", "improving", "flapping", "flap_muted") and not ev.quiet:
                recv = self._route(rule, ev.severity or "warning")
                ev.receivers = recv
                merged = list(entry.receivers)
                for r in recv:
                    if r not in merged:
                        merged.append(r)
                entry.receivers = merged
            elif ev.kind in ("nodata", "resolved", "reminder"):
                ev.receivers = list(entry.receivers) or self._route(rule, ev.severity or "warning")
            if not ev.quiet and ev.kind in SENDABLE_SILENCEABLE:
                sid = self._silence_for(rule.id, ev.labels, grp, now)
                if sid or self.paused:
                    ev.quiet = True
                    if sid:
                        try:
                            self.db.bump_silence(sid)
                        except Exception:
                            pass
                    if ev.kind in REARM:
                        entry.announced = False
                        entry.extra["swallowed"] = 1
                    self._record("silenced", rule.id, grp, ev.skey, ev.severity, rule.title, "%s muted by %s" % (ev.kind, sid or "pause"), ev.labels, ev.value)
            if ev.kind == "resolved" and not getattr(rule, "send_resolved", True):
                ev.quiet, ev.receivers = True, []          # closed and kept in history, nothing sent
            self._record(ev.kind, rule.id, grp, ev.skey, ev.severity, rule.title, self._summary(rule, ev), ev.labels, ev.value, ev.receivers)
            out.append(ev)
        send = [e for e in out if not e.quiet and e.kind not in ("silenced", "nodata_closed")]
        if send and self.notifier:
            try:
                self.notifier.submit(send, rule)
            except Exception:
                LOG.exception("notifier.submit failed")

    def _summary(self, rule, ev):
        v = ev.value
        if v is not None and float(v).is_integer():
            v = int(v)
        unit = getattr(rule, "unit", "") or ""
        base = ("%s%s" % (v, unit)) if kind_of(rule) == "levels" else ev.vars.get("state", "")
        return "%s %s" % (ev.kind, base)

    # ------------------------------------------------------------------ datasource events, persistence, upkeep
    def _sync_rule_errors(self):
        """Published per-rule error counter = MAX over the rule's groups of the consecutive failed loops; counters of rules/groups
        that no longer exist (reload) are dropped."""
        ids = {r.id for r in self.rules}
        groups = set(self.project.datasources.keys())
        for k in [k for k in self.rule_fail_n if k[0] not in ids or k[1] not in groups]:
            del self.rule_fail_n[k]
        now = self.clock.now()
        stale = max(300.0, 10.0 * float(getattr(self, "interval", 30) or 30))
        for k in [k for k in self.rule_capped if k[0] not in ids or k[1] not in groups or now - self.rule_capped[k] > stale]:
            del self.rule_capped[k]                       # removed/disabled rule, moved groups regex: not evaluated any more, so nothing refreshes it
        for rid in [r for r in self.rule_times if r not in ids]:
            del self.rule_times[rid]
        agg: Dict[str, int] = {}
        for (rid, _g), n in self.rule_fail_n.items():
            if n > agg.get(rid, 0):
                agg[rid] = n
        self.rule_errors = agg

    def _ds_events(self):
        if self.ds is None:
            return
        try:
            evs = self.ds.drain_events()
        except Exception:
            LOG.exception("drain_events failed")
            return
        if not evs:
            return
        for e in evs:
            self._record("ds_" + e.kind, "", e.grp, "", "warning" if e.kind != "group_down" else "critical", "Datasource",
                         "%s %s -> %s (%s)" % (e.kind, e.from_ep or "-", e.to_ep or "-", e.reason))
        name = (self.project.settings.get("datasource_notify") or "").strip()
        if name and self.notifier:
            lines = ["---- Datasource ----"]
            for e in evs[:20]:
                icon = {"switch": "🔀", "down": "🔴", "group_down": "🔥", "group_up": "✅", "nodata": "❓"}.get(e.kind, "•")
                lines.append("%s %s: %s -> %s · %s" % (icon, e.grp, e.from_ep or "-", e.to_ep or "-", e.reason + (" (" + e.detail + ")" if getattr(e, "detail", "") else "")))
            if len(evs) > 20:
                lines.append("... and %d more" % (len(evs) - 20))
            try:
                self.notifier.submit_text("\n".join(lines), self.notifier_receivers(name), "datasource")
            except Exception:
                LOG.exception("datasource notice failed")

    def notifier_receivers(self, name):
        try:
            return self.project.notify.resolve(name)
        except Exception:
            return []

    def _persist(self):
        ups = list(self.dirty.values())
        dels = list(self.deleted)
        self.dirty = {}
        self.deleted = set()
        try:
            self.db.flush_series(ups, dels)
            if self._pending_events:
                self.db.add_events(self._pending_events)
                self._pending_events = []
            if self._pending_traces:
                self.db.add_traces(self._pending_traces)
                self._pending_traces = []
        except Exception:
            del self._pending_traces[:-5000]       # bounded while the database refuses writes
            LOG.exception("persist failed (state kept in memory, will retry)")
            for e in ups:
                self.dirty[(e.rule_id, e.grp, e.skey)] = e
            self.deleted |= set(dels)

    def _purge_old(self, now):
        # closed entries are removed by the state machine when stepped; here only the alert timelines age out
        if self.dirty or self.deleted or 0 <= now - self._trace_pruned < 60:      # unsaved state would look like "episode over"
            return
        self._trace_pruned = now
        try:
            self.db.prune_traces(now, self.timeline_keep)
            self._trace_trims += 1
            if self._trace_trims % 10 == 1:
                self.db.trim_traces()
        except Exception:
            LOG.exception("timeline cleanup failed (will retry)")

    def _maybe_healthcheck(self, now):
        hc = self.project.settings.get("healthcheck") or {}
        if not hc.get("enable") or not self.notifier:
            return
        lt = time.localtime(now)
        for sch in hc.get("schedules") or []:
            at = sch if isinstance(sch, str) else (sch.get("at") if isinstance(sch, dict) else None)
            try:
                hh, mm = [int(x) for x in str(at).split(":")]
            except (TypeError, ValueError):
                continue
            try:
                self._healthcheck_one(hc, at, hh, mm, now, lt)
            except Exception:
                LOG.exception("healthcheck schedule %s failed", at)

    def _healthcheck_one(self, hc, at, hh, mm, now, lt):
        if True:
            sched_ts = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1))
            if not (0 <= now - sched_ts < 3600):          # due within the hour after its time (an engine tick may skip the exact minute)
                return
            occ = "%s:%s" % (time.strftime("%Y-%m-%d", lt), at)
            mk = "hc:%s" % at
            if self.db.get_meta(mk) == occ:
                return
            firing = sum(1 for m in self.entries.values() for e in m.values() if e.state == "firing")
            nodata = sum(1 for m in self.entries.values() for e in m.values() if e.state == "nodata")
            leaders = self.ds.leaders() if self.ds else {}
            down = sorted(g for g, l in leaders.items() if not l)
            text = ("---- Alertmanager Health Check ----\nProject: %s\nTime: %s\nRules: %d enabled\nAlerts: %d firing, %d no data\n"
                    "Datasources: %d/%d groups with a leader%s\nStatus: RUNNING ✅" % (self.project.name, fmt_ts(now), len(self.rules), firing, nodata,
                                                                                   len(leaders) - len(down), len(leaders), (" · DOWN: " + ", ".join(down)) if down else ""))
            name = hc.get("notify") or self.project.settings.get("datasource_notify")
            self.db.set_meta(mk, occ)                     # marker first: a lost heartbeat is preferred over a resend on every tick
            if name:
                try:
                    self.notifier.submit_text(text, self.notifier_receivers(name), "healthcheck")
                except Exception:
                    LOG.warning("healthcheck %s not delivered (not retried)", at, exc_info=True)

    # ------------------------------------------------------------------ run loop
    def run_forever(self, sleep=None):
        def stop(signum, frame):
            self.stopping = True
        try:
            signal.signal(signal.SIGTERM, stop)
            signal.signal(signal.SIGINT, stop)
        except ValueError:
            pass                                        # not in the main thread (tests)
        err_streak = 0
        while not self.stopping:
            t0 = self.clock.now()
            m0 = time.monotonic()
            try:
                self.tick()
                err_streak = 0
            except Exception:
                err_streak += 1
                LOG.exception("loop failed (%dx in a row)", err_streak)
            wait = min(max(self.interval, 1) * (1 + min(err_streak, 9)), 300) if err_streak else self.interval
            # R20: durations come from the monotonic clock (a wall-clock step backwards must not stall the loop); a fake clock
            # advances only through sleep(), so the requested sleeps are counted too and tests stay deterministic
            used = max(0.0, self.clock.now() - t0, time.monotonic() - m0)
            remaining = max(0.2, wait - used)
            m1, slept = time.monotonic(), 0.0
            while not self.stopping:
                left = remaining - max(slept, time.monotonic() - m1)
                if left <= 0:
                    break
                s = min(0.5, left)
                self.clock.sleep(s)
                slept += s
        self.shutdown()

    def shutdown(self):
        self._persist()
        if self.notifier and hasattr(self.notifier, "stop"):
            self.notifier.stop()
