"""Read-only views of the state database for the debug API (tokens of scope `debug`).

Every call opens its OWN connection: `mode=ro`, `query_only`, and an SQLite authorizer that allows nothing but SELECT. Tables that
hold credentials (`users`: password hashes; `meta`: token hashes, bell marks, status blobs) cannot be read at all: their useful parts
are served by the status/health endpoints instead. A statement that runs longer than MAX_SECONDS is aborted, and the answer is cut at
`limit` rows, so one call can neither stall the console nor drain the database."""
from __future__ import annotations

import re
import sqlite3
import time
from typing import Any, Dict, List
from urllib.parse import quote

BLOCKED_TABLES = ("users", "meta")
MAX_SECONDS = 5.0
MAX_ROWS = 2000
MAX_CELL = 20000                      # characters of one text cell; longer values are cut and marked
MAX_TOTAL = 4 * 1024 * 1024           # summed length of all cells; collecting stops above this and the answer is marked truncated
MAX_SQL = 4000
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


class DbReadError(Exception):
    def __init__(self, code: str, message: str):
        Exception.__init__(self, message)
        self.code, self.message = code, message


def _authorizer(action, arg1, arg2, dbname, source):
    if action == sqlite3.SQLITE_SELECT or action == sqlite3.SQLITE_RECURSIVE:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION:
        f = str(arg2).lower()
        if f in ("load_extension", "readfile", "writefile", "edit", "zeroblob", "randomblob") or f.startswith("pragma_"):
            return sqlite3.SQLITE_DENY                  # pragma_database_list & co would reveal the install path
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ:
        if str(arg1).lower() in BLOCKED_TABLES or str(arg1).lower().startswith("pragma_"):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY                       # insert, update, delete, attach, pragma, create, transaction control...


def _connect(path: str):
    conn = sqlite3.connect("file:%s?mode=ro" % quote(path), uri=True, timeout=5)
    conn.execute("PRAGMA query_only=ON")
    conn.set_authorizer(_authorizer)
    deadline = time.monotonic() + MAX_SECONDS
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 20000)
    return conn


def _cell(v):
    if isinstance(v, bytes):
        return "<%d bytes>" % len(v)
    if isinstance(v, str) and len(v) > MAX_CELL:
        return v[:MAX_CELL] + "...[cut, %d chars]" % len(v)
    return v


def _limit(limit) -> int:
    try:
        n = int(limit)
    except (TypeError, ValueError):
        raise DbReadError("invalid", "limit must be an integer")
    return max(1, min(n, MAX_ROWS))


def select(path: str, sql: str, limit=500) -> Dict[str, Any]:
    """Run ONE read-only statement. -> {columns, rows, truncated}."""
    if not isinstance(sql, str) or not sql.strip():
        raise DbReadError("invalid", "sql is required")
    if len(sql) > MAX_SQL:
        raise DbReadError("invalid", "sql is longer than %d characters" % MAX_SQL)
    if not re.match(r"\s*(select|with)\b", sql, re.I):
        raise DbReadError("invalid", "only SELECT statements are allowed")
    n = _limit(limit)
    conn = _connect(path)
    try:
        cur = conn.execute(sql)
        cols = [d[0] for d in (cur.description or [])]
        rows = []
        total = 0
        byte_cut = False
        while len(rows) < n + 1:
            r = cur.fetchone()
            if r is None:
                break
            rows.append(r)
            total += sum(len(v) if isinstance(v, str) else 8 for v in r)
            if total > MAX_TOTAL:
                byte_cut = True
                break
    except (sqlite3.DatabaseError, sqlite3.Warning) as e:        # Python < 3.11 raises sqlite3.Warning (not an Error) for a second statement
        msg = str(e)
        if "not authorized" in msg or "prohibited" in msg or "authorization denied" in msg:        # the wording differs between SQLite versions
            raise DbReadError("forbidden", "not allowed: only SELECT on tables other than %s" % ", ".join(BLOCKED_TABLES))
        if "interrupted" in msg:
            raise DbReadError("invalid", "the statement ran longer than %d seconds and was stopped" % MAX_SECONDS)
        raise DbReadError("invalid", "sql: %s" % msg)
    finally:
        conn.close()
    return {"columns": cols, "rows": [[_cell(v) for v in r] for r in rows[:n]], "truncated": len(rows) > n or byte_cut}


def tables(path: str) -> List[Dict[str, Any]]:
    """Readable tables with their columns and row counts."""
    conn = _connect(path)
    try:
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        out = []
        for t in names:
            if t in BLOCKED_TABLES:
                out.append({"table": t, "readable": False, "columns": [], "rows": None})
                continue
            cols = [d[0] for d in conn.execute('SELECT * FROM "%s" LIMIT 0' % t).description]       # PRAGMA is not allowed here
            out.append({"table": t, "readable": True, "columns": cols, "rows": conn.execute('SELECT COUNT(*) FROM "%s"' % t).fetchone()[0]})
        return out
    finally:
        conn.close()
