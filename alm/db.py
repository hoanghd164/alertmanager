"""SQLite storage (WAL). One writer (the engine); CLI/web open read-only and talk to the engine through the `control` table.

Also implements the duck-typed store used by alm.datasource (endpoint state/events/stats).
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .statemachine import Entry

SCHEMA_VERSION = 5
CONTROL_MAX_AGE_S = 600          # a 'new' control row older than this is never executed (it would run after a restart)
EVENTS_PRUNE_EVERY = 1000        # inserted event rows between two retention checks
LOOPS_PRUNE_EVERY = 100          # add_loop calls between two retention checks
EVENTS_SLACK = 20000             # rows above KEEP tolerated before a prune (same semantics as before)
LOOPS_SLACK = 500
ENDPOINT_EVENTS_KEEP = 50000     # endpoint_events retention (newest rows kept)
ENDPOINT_EVENTS_SLACK = 5000
ENDPOINT_EVENTS_PRUNE_EVERY = 1000

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS series(
  rule_id TEXT NOT NULL, grp TEXT NOT NULL, skey TEXT NOT NULL, labels TEXT, state TEXT, band TEXT, sev TEXT, value REAL,
  since REAL, notified_at REAL, pend_n INT, rec_n INT, abs_n INT, cand TEXT, cand_n INT, quiet INT, announced INT,
  flaps INT, flap_until REAL, closed_at REAL, pending_resolved TEXT, receivers TEXT, last_seen REAL, nodata_since REAL, extra TEXT,
  PRIMARY KEY(rule_id, grp, skey));
CREATE INDEX IF NOT EXISTS series_state ON series(state);
CREATE TABLE IF NOT EXISTS baseline(rule_id TEXT, grp TEXT, ts REAL, PRIMARY KEY(rule_id, grp));
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, kind TEXT, rule_id TEXT, grp TEXT, skey TEXT, severity TEXT, title TEXT,
  message TEXT, labels TEXT, value REAL, receivers TEXT);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS endpoint_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, grp TEXT, from_ep TEXT, to_ep TEXT, reason TEXT, detail TEXT, notified INT);
CREATE INDEX IF NOT EXISTS endpoint_events_grp ON endpoint_events(grp, ts);
CREATE TABLE IF NOT EXISTS endpoint_state(
  grp TEXT, ep TEXT, state TEXT, last_ok REAL, fails INT, latency_ms REAL, ewma_ms REAL, canary_ok INT, canary_total INT,
  disabled_until REAL, ok_streak INT, leader_since REAL, updated REAL, PRIMARY KEY(grp, ep));
CREATE TABLE IF NOT EXISTS endpoint_stats(
  grp TEXT, ep TEXT, day TEXT, probes INT DEFAULT 0, ok INT DEFAULT 0, leader_secs REAL DEFAULT 0, nodata INT DEFAULT 0,
  switches INT DEFAULT 0, lat_sum REAL DEFAULT 0, lat_n INT DEFAULT 0, PRIMARY KEY(grp, ep, day));
CREATE TABLE IF NOT EXISTS silences(
  id TEXT PRIMARY KEY, rule TEXT, match TEXT, until REAL, reason TEXT, created_by TEXT, created REAL, hits INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS acks(
  id TEXT PRIMARY KEY, since REAL, reason TEXT, created_by TEXT, created REAL, until REAL,
  rule_id TEXT, grp TEXT, skey TEXT, sev TEXT);
CREATE TABLE IF NOT EXISTS traces(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, rule_id TEXT, grp TEXT, skey TEXT, episode REAL, kind TEXT, value REAL,
  band TEXT, sev TEXT, n INT, need INT, msg TEXT, ended REAL, labels TEXT);
CREATE INDEX IF NOT EXISTS traces_key ON traces(rule_id, grp, skey, episode);
CREATE INDEX IF NOT EXISTS traces_ended ON traces(ended);
CREATE TABLE IF NOT EXISTS control(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, kind TEXT, args TEXT, status TEXT, result TEXT, done_ts REAL);
CREATE TABLE IF NOT EXISTS loops(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, dur REAL, rules INT, queries INT, series INT, firing INT, sent INT, failed_q INT, lag REAL);
CREATE TABLE IF NOT EXISTS users(
  name TEXT PRIMARY KEY, pw_hash TEXT, role TEXT, must_change INT, locked_until REAL, fails INT, last_login REAL, created REAL);
CREATE TABLE IF NOT EXISTS targets_cache(grp TEXT PRIMARY KEY, ts REAL, data TEXT);
CREATE TABLE IF NOT EXISTS outbox(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, receiver TEXT, text TEXT, kind TEXT, rule_id TEXT, severity TEXT, tag TEXT);
"""



def _add_column(conn, table, column, decl):
    """Idempotent ALTER TABLE ... ADD COLUMN (for use inside migrations)."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()]
    if column not in cols:
        try:
            conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, column, decl))
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():     # another process added it between the check and the ALTER
                raise


def _m3_endpoint_events_ts_index(conn):
    conn.execute("CREATE INDEX IF NOT EXISTS endpoint_events_ts ON endpoint_events(ts)")


def _m4_outbox_sent_parts(conn):
    _add_column(conn, "outbox", "sent_parts", "INTEGER DEFAULT 0")


def _m5_outbox_sent_sig(conn):
    _add_column(conn, "outbox", "sent_sig", "TEXT")


# Ordered (target_version, fn(conn)). Each fn MUST be idempotent. SCHEMA above describes the CURRENT shape for new databases;
# a migration is how an OLD database reaches it. Never reference a migrated column/index from SCHEMA itself (old DBs run SCHEMA first).
_MIGRATIONS = [
    (3, _m3_endpoint_events_ts_index),
    (4, _m4_outbox_sent_parts),
    (5, _m5_outbox_sent_sig),
]

EP_COLS = ("state", "last_ok", "fails", "latency_ms", "ewma_ms", "canary_ok", "canary_total", "disabled_until", "ok_streak",
           "leader_since", "updated")
EVENTS_KEEP = 200000
LOOPS_KEEP = 5000


class Db(object):
    def __init__(self, path, readonly=False):
        self.path = path
        self.readonly = readonly
        self._lock = threading.RLock()
        self._ev_pending = EVENTS_PRUNE_EVERY      # check retention on the first insert after open
        self._loop_calls = LOOPS_PRUNE_EVERY - 1
        self._epev_pending = ENDPOINT_EVENTS_PRUNE_EVERY
        if readonly:
            if not os.path.exists(path):
                raise IOError("database not found: %s (engine never ran, or wrong --project)" % path)
            from urllib.parse import quote
            self.conn = sqlite3.connect("file:%s?mode=ro" % quote(os.path.abspath(path)), uri=True, check_same_thread=False, timeout=5)
        else:
            d = os.path.dirname(os.path.abspath(path))
            os.makedirs(d, exist_ok=True)
            self.conn = sqlite3.connect(path, check_same_thread=False, timeout=5, isolation_level=None)
            for attempt in range(50):               # switching to WAL ignores the busy timeout while another connection opens the same file
                try:
                    self.conn.execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError as e:
                    if "locked" not in str(e).lower() and "busy" not in str(e).lower():
                        raise
                    if attempt == 49:
                        raise
                    time.sleep(0.1)
            self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.row_factory = sqlite3.Row
        if not readonly:
            self.init()

    # ------------------------------------------------------------ basics
    def init(self):
        with self._lock:
            ver = self.conn.execute("PRAGMA user_version").fetchone()[0]
            if ver > SCHEMA_VERSION:
                raise RuntimeError("database schema %d is newer than this program (%d)" % (ver, SCHEMA_VERSION))
            self.conn.executescript(SCHEMA)
            for c in ("rule_id", "grp", "skey", "sev"):                 # an acks table created by an earlier build of this feature
                _add_column(self.conn, "acks", c, "TEXT")               # tolerant to another process adding it first
            for c in Entry.COLUMNS:                                     # a series table from an older build lacks newer Entry columns
                _add_column(self.conn, "series", c, "")                 # (NULLs load as defaults, see Entry.from_row)
            _add_column(self.conn, "traces", "labels", "TEXT")          # same for the first build of the timeline
            for target, fn in sorted(_MIGRATIONS, key=lambda m: m[0]):
                if target <= ver:
                    continue
                # Engine, web and CLI may start together: every migration runs in its own write transaction and re-reads the
                # version inside it, so the loser of the race sees the winner's result and skips.
                self.conn.execute("BEGIN IMMEDIATE")
                try:
                    cur = self.conn.execute("PRAGMA user_version").fetchone()[0]
                    if cur < target:
                        fn(self.conn)
                        self.conn.execute("PRAGMA user_version=%d" % target)
                    self.conn.execute("COMMIT")
                except Exception:
                    self.conn.execute("ROLLBACK")
                    raise
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                if self.conn.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
                    self.conn.execute("PRAGMA user_version=%d" % SCHEMA_VERSION)
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise

    def close(self):
        with self._lock:
            try:
                self.conn.close()
            except Exception:
                pass

    def q(self, sql, args=()):
        with self._lock:
            return self.conn.execute(sql, args).fetchall()

    def q1(self, sql, args=()):
        with self._lock:
            return self.conn.execute(sql, args).fetchone()

    def x(self, sql, args=()):
        with self._lock:
            self.conn.execute(sql, args)

    def _tx(self, fn):
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                r = fn(self.conn)
                self.conn.execute("COMMIT")
                return r
            except Exception:
                self.conn.execute("ROLLBACK")
                raise

    def integrity(self):
        return self.q1("PRAGMA integrity_check")[0]

    def backup(self, dest):
        with self._lock:
            tmp = dest + ".tmp"
            out = sqlite3.connect(tmp)
            try:
                self.conn.backup(out)
            finally:
                out.close()
            os.replace(tmp, dest)

    def vacuum(self):
        with self._lock:
            self.conn.execute("VACUUM")

    # ------------------------------------------------------------ meta
    def get_meta(self, key, default=None):
        r = self.q1("SELECT value FROM meta WHERE key=?", (key,))
        return r[0] if r else default

    def set_meta(self, key, value):
        self.x("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, str(value)))

    # ------------------------------------------------------------ series
    def load_series(self):
        out = {}
        for r in self.q("SELECT %s FROM series" % ",".join(Entry.COLUMNS)):
            e = Entry.from_row(tuple(r))
            out[(e.rule_id, e.grp, e.skey)] = e
        return out

    def flush_series(self, upserts: Iterable[Entry], deletes: Iterable[Tuple[str, str, str]]):
        ups = [e.to_row() for e in upserts]
        dels = list(deletes)
        if not ups and not dels:
            return
        sql = "INSERT OR REPLACE INTO series(%s) VALUES(%s)" % (",".join(Entry.COLUMNS), ",".join("?" * len(Entry.COLUMNS)))

        def run(c):
            if dels:
                c.executemany("DELETE FROM series WHERE rule_id=? AND grp=? AND skey=?", dels)
            if ups:
                c.executemany(sql, ups)
        self._tx(run)
        if dels:
            self.prune_acks()                                          # a forgotten series cannot stay acknowledged

    def delete_series_where(self, rule_id=None, older_than_ts=None, state=None, dry=False):
        """Used by `state prune` / `state reset`. Returns the rows (as dicts) that matched / were deleted."""
        w, a = [], []
        if rule_id:
            w.append("rule_id=?")
            a.append(rule_id)
        if state:
            w.append("state=?")
            a.append(state)
        if older_than_ts is not None:
            w.append("COALESCE(nodata_since, since) < ?")
            a.append(older_than_ts)
        where = (" WHERE " + " AND ".join(w)) if w else ""
        rows = [dict(r) for r in self.q("SELECT rule_id, grp, skey, labels, state, nodata_since, since FROM series" + where, a)]
        if not dry and rows:
            self._tx(lambda c: c.executemany("DELETE FROM series WHERE rule_id=? AND grp=? AND skey=?", [(r["rule_id"], r["grp"], r["skey"]) for r in rows]))
        return rows

    # ------------------------------------------------------------ baseline
    def baselines(self):
        return {(r[0], r[1]) for r in self.q("SELECT rule_id, grp FROM baseline")}

    def set_baseline(self, rule_id, grp, ts):
        self.x("INSERT OR REPLACE INTO baseline(rule_id, grp, ts) VALUES(?,?,?)", (rule_id, grp, ts))

    def prune_baseline(self, valid_rule_ids):
        valid = set(valid_rule_ids)
        for rid, grp in list(self.baselines()):
            if rid not in valid:
                self.x("DELETE FROM baseline WHERE rule_id=? AND grp=?", (rid, grp))

    # ------------------------------------------------------------ events / loops
    def add_events(self, rows):
        rows = list(rows)
        if not rows:
            return
        self._tx(lambda c: c.executemany(
            "INSERT INTO events(ts,kind,rule_id,grp,skey,severity,title,message,labels,value,receivers) VALUES(?,?,?,?,?,?,?,?,?,?,?)", rows))
        self._ev_pending += len(rows)
        if self._ev_pending >= EVENTS_PRUNE_EVERY:      # cheap bound: MAX(id) is O(1), no COUNT(*) scan
            self._ev_pending = 0
            mx = self.q1("SELECT MAX(id) FROM events")[0] or 0
            if mx > EVENTS_KEEP + EVENTS_SLACK:
                self.x("DELETE FROM events WHERE id <= ?", (mx - EVENTS_KEEP,))

    def recent_events(self, limit=100, kind=None, rule_id=None, grp=None, since=None, before_id=None):
        w, a = [], []
        for col, v in (("kind", kind), ("rule_id", rule_id), ("grp", grp)):
            if v:
                w.append(col + "=?")
                a.append(v)
        if since:
            w.append("ts>=?")
            a.append(since)
        if before_id:
            w.append("id<?")
            a.append(before_id)
        sql = "SELECT * FROM events" + ((" WHERE " + " AND ".join(w)) if w else "") + " ORDER BY id DESC LIMIT ?"
        return [dict(r) for r in self.q(sql, a + [int(limit)])]

    def add_loop(self, ts, dur, rules, queries, series, firing, sent, failed_q, lag):
        self.x("INSERT INTO loops(ts,dur,rules,queries,series,firing,sent,failed_q,lag) VALUES(?,?,?,?,?,?,?,?,?)",
               (ts, dur, rules, queries, series, firing, sent, failed_q, lag))
        self._loop_calls += 1
        if self._loop_calls >= LOOPS_PRUNE_EVERY:
            self._loop_calls = 0
            mx = self.q1("SELECT MAX(id) FROM loops")[0] or 0
            if mx > LOOPS_KEEP + LOOPS_SLACK:
                self.x("DELETE FROM loops WHERE id <= ?", (mx - LOOPS_KEEP,))

    def recent_loops(self, limit=100):
        return [dict(r) for r in self.q("SELECT * FROM loops ORDER BY id DESC LIMIT ?", (int(limit),))]

    # ------------------------------------------------------------ datasource store (duck-typed by alm.datasource)
    def load_endpoint_states(self):
        out = {}
        for r in self.q("SELECT grp, ep, %s FROM endpoint_state" % ",".join(EP_COLS)):
            out[(r["grp"], r["ep"])] = {c: r[c] for c in EP_COLS}
        return out

    def save_endpoint_state(self, grp, ep, d):
        vals = [d.get(c) for c in EP_COLS]
        self.x("INSERT OR REPLACE INTO endpoint_state(grp, ep, %s) VALUES(?,?,%s)" % (",".join(EP_COLS), ",".join("?" * len(EP_COLS))), [grp, ep] + vals)

    def forget_endpoint(self, grp, ep=None):
        if ep is None:
            self.x("DELETE FROM endpoint_state WHERE grp=?", (grp,))
        else:
            self.x("DELETE FROM endpoint_state WHERE grp=? AND ep=?", (grp, ep))

    def add_endpoint_event(self, ts, grp, from_ep, to_ep, reason, detail, notified=0):
        with self._lock:
            cur = self.conn.execute("INSERT INTO endpoint_events(ts,grp,from_ep,to_ep,reason,detail,notified) VALUES(?,?,?,?,?,?,?)",
                                    (ts, grp, from_ep, to_ep, reason, detail, int(notified)))
            rid = cur.lastrowid
            self._epev_pending += 1
            if self._epev_pending >= ENDPOINT_EVENTS_PRUNE_EVERY:
                self._epev_pending = 0
                n = self.conn.execute("SELECT COUNT(*) FROM endpoint_events").fetchone()[0]
                if n > ENDPOINT_EVENTS_KEEP + ENDPOINT_EVENTS_SLACK:
                    self.conn.execute("DELETE FROM endpoint_events WHERE id <= (SELECT id FROM endpoint_events ORDER BY id DESC "
                                      "LIMIT 1 OFFSET ?)", (ENDPOINT_EVENTS_KEEP,))
            return rid

    def bump_stats(self, grp, ep, day, probes=0, ok=0, leader_secs=0.0, nodata=0, switches=0, lat_sum=0.0, lat_n=0):
        with self._lock:
            self.conn.execute("INSERT OR IGNORE INTO endpoint_stats(grp, ep, day) VALUES(?,?,?)", (grp, ep, day))
            self.conn.execute(
                "UPDATE endpoint_stats SET probes=probes+?, ok=ok+?, leader_secs=leader_secs+?, nodata=nodata+?, switches=switches+?, "
                "lat_sum=lat_sum+?, lat_n=lat_n+? WHERE grp=? AND ep=? AND day=?",
                (probes, ok, leader_secs, nodata, switches, lat_sum, lat_n, grp, ep, day))

    def endpoint_events(self, since=None, grp=None, limit=500):
        w, a = [], []
        if since:
            w.append("ts>=?")
            a.append(since)
        if grp:
            w.append("grp=?")
            a.append(grp)
        sql = "SELECT * FROM endpoint_events" + ((" WHERE " + " AND ".join(w)) if w else "") + " ORDER BY id DESC LIMIT ?"
        return [dict(r) for r in self.q(sql, a + [int(limit)])]

    def endpoint_stats(self, since_day=None):
        if since_day:
            rows = self.q("SELECT * FROM endpoint_stats WHERE day>=?", (since_day,))
        else:
            rows = self.q("SELECT * FROM endpoint_stats")
        return [dict(r) for r in rows]

    def prune_endpoint_events(self, before_ts):
        with self._lock:
            return self.conn.execute("DELETE FROM endpoint_events WHERE ts<?", (before_ts,)).rowcount

    # ------------------------------------------------------------ silences
    def silences(self, active_only=False, now=None):
        rows = [dict(r) for r in self.q("SELECT * FROM silences ORDER BY created DESC")]
        for r in rows:
            r["match"] = json.loads(r["match"] or "{}")
        if active_only:
            now = now or time.time()
            rows = [r for r in rows if (r["until"] or 0) > now]
        return rows

    def add_silence(self, sid, rule, match, until, reason, by, now=None):
        self.x("INSERT OR REPLACE INTO silences(id, rule, match, until, reason, created_by, created, hits) VALUES(?,?,?,?,?,?,?,COALESCE((SELECT hits FROM silences WHERE id=?),0))",
               (sid, rule, json.dumps(match or {}), until, reason, by, now or time.time(), sid))

    def create_silence(self, rule, match, until, reason, by, now=None):
        """Insert a NEW silence under a fresh `s-N` id. The plain INSERT makes the primary key the arbiter: two processes that
        pick the same number cannot overwrite each other, the loser takes the next number."""
        i = self.q1("SELECT COUNT(*) FROM silences")[0] + 1
        for _ in range(1000):
            sid = "s-%d" % i
            try:
                self.x("INSERT INTO silences(id, rule, match, until, reason, created_by, created, hits) VALUES(?,?,?,?,?,?,?,0)",
                       (sid, rule, json.dumps(match or {}), until, reason, by, now or time.time()))
                return sid
            except sqlite3.IntegrityError:
                i += 1
        raise RuntimeError("no free silence id")

    # ------------------------------------------------------------ acknowledgements (a display mark only: the engine ignores them)
    # ------------------------------------------------------------ alert timelines (see alm/trace.py)
    TRACE_MAX_ROWS = 500                 # per episode: a series that bounces for weeks must not grow without limit

    def add_traces(self, rows):
        rows = list(rows)
        if rows:
            self._tx(lambda c: c.executemany("INSERT INTO traces(ts,rule_id,grp,skey,episode,kind,value,band,sev,n,need,msg,ended,labels) "
                                             "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows))

    def resolved_traces(self, limit=5000):
        """One row per resolved episode that is still kept, newest first."""
        try:
            return [dict(r) for r in self.q("SELECT ts,rule_id,grp,skey,episode,value,sev,labels FROM traces WHERE ended>0 AND kind='resolved' "
                                            "ORDER BY ended DESC LIMIT ?", (limit,))]
        except sqlite3.OperationalError:
            return []

    def traces(self, rule_id, grp, skey):
        try:
            return [dict(r) for r in self.q("SELECT * FROM traces WHERE rule_id=? AND grp=? AND skey=? ORDER BY id", (rule_id, grp, skey))]
        except sqlite3.OperationalError:                      # a read-only open of a database the new code has not upgraded yet
            return []

    def prune_traces(self, now, keep_s):
        """Close the episodes that are over (recovered, reset, rule gone), then drop those that ended more than keep_s ago.
        An open alert is never touched, however old it is."""
        self.x("UPDATE traces SET ended=? WHERE ended=0 AND NOT EXISTS (SELECT 1 FROM series s WHERE s.rule_id=traces.rule_id "
               "AND s.grp=traces.grp AND s.skey=traces.skey AND s.state!='closed' AND ABS(s.since-traces.episode)<0.001)", (now,))
        self.x("DELETE FROM traces WHERE ended>0 AND ended<=?", (now - keep_s,))

    def trim_traces(self):
        """Keep the first rows (how it started) and the newest ones of an oversized episode."""
        for r in self.q("SELECT rule_id,grp,skey,episode FROM traces GROUP BY rule_id,grp,skey,episode HAVING COUNT(*)>?", (self.TRACE_MAX_ROWS,)):
            key = (r["rule_id"], r["grp"], r["skey"], r["episode"])
            where = "rule_id=? AND grp=? AND skey=? AND episode=?"
            self.x("DELETE FROM traces WHERE %s AND kind NOT IN ('start','fired') AND id NOT IN (SELECT id FROM traces WHERE %s ORDER BY id DESC LIMIT ?)"
                   % (where, where), key + key + (self.TRACE_MAX_ROWS,))

    def acks(self):
        try:
            return [dict(r) for r in self.q("SELECT * FROM acks")]
        except sqlite3.OperationalError:                      # a read-only open of a database the new code has not upgraded yet
            return []

    def put_ack(self, aid, since, reason, by, until=0.0, now=None, rule_id="", grp="", skey="", sev=""):
        self.x("INSERT OR REPLACE INTO acks(id, since, reason, created_by, created, until, rule_id, grp, skey, sev) VALUES(?,?,?,?,?,?,?,?,?,?)",
               (aid, float(since or 0), reason, by, now or time.time(), float(until or 0), rule_id, grp, skey, sev))

    def delete_ack(self, aid):
        with self._lock:
            return self.conn.execute("DELETE FROM acks WHERE id=?", (aid,)).rowcount

    def prune_acks(self):
        """Forget acks whose episode is over (series gone / closed / reopened with another `since`) or that expired."""
        with self._lock:
            try:                                                  # joins on the series primary key (rule_id, grp, skey): no scan
                return self.conn.execute(
                    "DELETE FROM acks WHERE (until>0 AND until<?) OR NOT EXISTS (SELECT 1 FROM series s WHERE "
                    "s.rule_id=acks.rule_id AND s.grp=acks.grp AND s.skey=acks.skey AND s.state!='closed' AND ABS(s.since-acks.since)<0.001)",
                    (time.time(),)).rowcount
            except sqlite3.OperationalError:
                return 0

    def delete_silence(self, sid):
        with self._lock:
            return self.conn.execute("DELETE FROM silences WHERE id=?", (sid,)).rowcount

    def bump_silence(self, sid, n=1):
        self.x("UPDATE silences SET hits=hits+? WHERE id=?", (n, sid))

    def next_silence_id(self):
        r = self.q1("SELECT COUNT(*) FROM silences")[0]
        i = r + 1
        while self.q1("SELECT 1 FROM silences WHERE id=?", ("s-%d" % i,)):
            i += 1
        return "s-%d" % i

    # ------------------------------------------------------------ control queue
    def control_post(self, kind, args=None, now=None):
        with self._lock:
            cur = self.conn.execute("INSERT INTO control(ts,kind,args,status) VALUES(?,?,?, 'new')", (now or time.time(), kind, json.dumps(args or {})))
            return cur.lastrowid

    def control_poll(self, now=None):
        """Pending requests. Rows still 'new' after CONTROL_MAX_AGE_S are marked 'expired' and never returned (an engine that was
        down must not replay old state_reset/prune requests when it comes back)."""
        cutoff = (now if now is not None else time.time()) - CONTROL_MAX_AGE_S
        stale = self.q("SELECT id FROM control WHERE status='new' AND ts<?", (cutoff,))
        for r in stale:
            self.control_done(r[0], {"error": "expired: not executed within %ds" % CONTROL_MAX_AGE_S}, status="expired", now=now)
        return [dict(r, args=json.loads(r["args"] or "{}")) for r in self.q("SELECT * FROM control WHERE status='new' ORDER BY id")]

    def control_done(self, cid, result, status="done", now=None):
        self.x("UPDATE control SET status=?, result=?, done_ts=? WHERE id=?", (status, json.dumps(result), now or time.time(), cid))

    def control_get(self, cid):
        r = self.q1("SELECT * FROM control WHERE id=?", (cid,))
        if not r:
            return None
        d = dict(r)
        d["args"] = json.loads(d["args"] or "{}")
        d["result"] = json.loads(d["result"]) if d["result"] else None
        return d

    def control_wait(self, cid, timeout=30, poll=0.5):
        end = time.time() + timeout
        while time.time() < end:
            r = self.control_get(cid)
            if r and r["status"] != "new":
                return r
            time.sleep(poll)
        return self.control_get(cid)

    def control_trim(self, keep=500):
        self.x("DELETE FROM control WHERE id <= (SELECT COALESCE(MAX(id),0) FROM control) - ? AND status != 'new'", (keep,))

    # ------------------------------------------------------------ users
    def users(self):
        return [dict(r) for r in self.q("SELECT * FROM users ORDER BY name")]

    def get_user(self, name):
        r = self.q1("SELECT * FROM users WHERE name=?", (name,))
        return dict(r) if r else None

    def put_user(self, name, pw_hash, role="viewer", must_change=0, now=None):
        self.x("INSERT OR REPLACE INTO users(name, pw_hash, role, must_change, locked_until, fails, last_login, created) VALUES(?,?,?,?,0,0,"
               "COALESCE((SELECT last_login FROM users WHERE name=?),0), COALESCE((SELECT created FROM users WHERE name=?),?))",
               (name, pw_hash, role, int(must_change), name, name, now or time.time()))

    def update_user(self, name, **kw):
        if not kw:
            return
        cols = ",".join("%s=?" % k for k in kw)
        self.x("UPDATE users SET %s WHERE name=?" % cols, list(kw.values()) + [name])

    def delete_user(self, name):
        with self._lock:
            return self.conn.execute("DELETE FROM users WHERE name=?", (name,)).rowcount

    # ------------------------------------------------------------ outbox (messages queued but not yet confirmed delivered)
    def outbox_add(self, item):
        with self._lock:
            cur = self.conn.execute("INSERT INTO outbox(ts,receiver,text,kind,rule_id,severity,tag) VALUES(?,?,?,?,?,?,?)",
                                    (item.ts, item.receiver, item.text, item.kind, item.rule_id, item.severity, item.tag))
            return cur.lastrowid

    def outbox_del(self, oid):
        self.x("DELETE FROM outbox WHERE id=?", (int(oid),))

    def outbox_set_parts(self, oid, parts, sig=None):
        """Record how many chunks of a multi-chunk message were delivered (so a restart resumes after them) and, optionally, a
        signature of the chunking they belong to (`sent_sig`; NULL when the caller passes none)."""
        self.x("UPDATE outbox SET sent_parts=?, sent_sig=? WHERE id=?", (int(parts), sig, int(oid)))

    def outbox_load(self, min_ts):
        self.x("DELETE FROM outbox WHERE ts<?", (min_ts,))             # older than the TTL: stale news
        return [dict(r) for r in self.q("SELECT * FROM outbox ORDER BY id")]

    # ------------------------------------------------------------ targets cache
    def put_targets(self, grp, data, ts=None):
        self.x("INSERT OR REPLACE INTO targets_cache(grp, ts, data) VALUES(?,?,?)", (grp, ts or time.time(), json.dumps(data)))

    def get_targets(self):
        return {r["grp"]: {"ts": r["ts"], "data": json.loads(r["data"])} for r in self.q("SELECT * FROM targets_cache")}
