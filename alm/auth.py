"""Password hashing, password policy, login throttling (stdlib only).

Hash format: ``scrypt$N$r$p$salt_hex$hash_hex``.  Verification is constant-time.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import threading
import time
from typing import Dict, List, Optional, Tuple

SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1
DKLEN = 32
MIN_LEN = 12
MAX_LEN = 256
MAX_FAILS = 5
LOCK_SECONDS = 60
log = logging.getLogger("alm.auth")
ROLES = ("admin", "viewer")


def clean_for_log(v, n: int = 64) -> str:
    """Printable, bounded repr of a client-supplied string for logs/audit (control characters removed: no log forging)."""
    t = "".join(c if c.isprintable() else "?" for c in str(v))
    if re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}", t):       # an ordinary user name stays readable
        return t
    return repr(t[:n] + ("..." if len(t) > n else ""))
USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@-]{0,63}\Z")


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=DKLEN, maxmem=128 * n * r * 2 + 1024 * 1024)


def hash_password(password: str, n: int = SCRYPT_N, r: int = SCRYPT_R, p: int = SCRYPT_P) -> str:
    salt = os.urandom(16)
    try:
        h = _scrypt(password, salt, n, r, p)
    except UnicodeEncodeError:
        raise ValueError("password contains characters that cannot be encoded")
    return "scrypt$%d$%d$%d$%s$%s" % (n, r, p, salt.hex(), h.hex())


def verify_password(password: str, stored: str) -> bool:
    """True when `password` matches `stored`. Never raises (a malformed hash simply does not match)."""
    try:
        scheme, n, r, p, salt_hex, hash_hex = str(stored).split("$")
        if scheme != "scrypt":
            return False
        n, r, p = int(n), int(r), int(p)
        if n < 2 or n > 2 ** 20 or r < 1 or r > 32 or p < 1 or p > 16:
            return False
        want = bytes.fromhex(hash_hex)
        got = _scrypt(password, bytes.fromhex(salt_hex), n, r, p)
        return hmac.compare_digest(got, want)
    except Exception:
        return False


def fingerprint(pw_hash: str) -> str:
    """Short token bound to a password hash: a session stores it and is revoked when it no longer matches."""
    return hashlib.sha256(("alm-session:" + str(pw_hash)).encode("utf-8")).hexdigest()[:24]


def check_policy(new: str, old: Optional[str] = None, name: Optional[str] = None) -> List[str]:
    """Problems with a candidate password (empty list = acceptable)."""
    out: List[str] = []
    new = new or ""
    try:
        new.encode("utf-8")
    except UnicodeEncodeError:
        return ["password contains characters that cannot be encoded (lone surrogates)"]
    if len(new) < MIN_LEN:
        out.append("password must be at least %d characters" % MIN_LEN)
    if len(new) > MAX_LEN:
        out.append("password must be at most %d characters" % MAX_LEN)
    if not re.search(r"[A-Z]", new):
        out.append("password needs an upper-case letter")
    if not re.search(r"[a-z]", new):
        out.append("password needs a lower-case letter")
    if not re.search(r"[0-9]", new):
        out.append("password needs a digit")
    if new.lower() == "admin" or (name and new.lower() == str(name).lower()):
        out.append("password must not be 'admin' or the user name")
    if old is not None and new == old:
        out.append("new password must differ from the old one")
    return out


def ensure_default_admin(db) -> bool:
    """Create admin/admin (must change at first login) when the users table is empty. Returns True when created."""
    if db.users():
        return False
    db.put_user("admin", hash_password("admin"), "admin", 1)
    return True


class Throttle(object):
    """In-memory login throttling: MAX_FAILS consecutive failures lock a key (pair / user / ip) for LOCK_SECONDS
    (`kind_limits` can give a kind its own threshold, lock time and window; lock time 0 = counting only, never locks).

    Memory is bounded: at most `max_keys` keys PER KIND (user / ip). Expired locks and idle keys are swept at most every `sweep_s`
    seconds (amortised O(1) per failure, never a full scan per request). When a kind is full and nothing could be swept, NEW keys are
    not tracked until space frees up (an attacker flooding distinct names cannot grow memory, and the per-ip counters stay separate
    from the per-user ones). Keys already tracked, including locked ones, are never evicted early."""

    def __init__(self, max_fails: int = MAX_FAILS, lock_s: int = LOCK_SECONDS, clock=time.time, window_s: int = 900,
                 max_keys: int = 50000, sweep_s: float = 30.0, kind_limits: Optional[Dict[str, Tuple[int, float, float]]] = None):
        self.max_fails, self.lock_s, self.clock, self.window_s = max_fails, lock_s, clock, window_s
        self.kind_limits = dict(kind_limits or {})      # kind -> (max_fails, lock_s, window_s) overriding the defaults
        self.max_keys, self.sweep_s = max_keys, sweep_s
        self._lock = threading.Lock()
        self._d: Dict[Tuple[str, str], List[float]] = {}      # (kind, key) -> [fails, locked_until, last_fail_ts]
        self._n: Dict[str, int] = {}                          # kind -> number of tracked keys
        self._last_sweep = 0.0
        self._spray: List[str] = []                           # users whose counter crossed its threshold (counting kinds), not yet reported

    def _drop(self, k) -> None:
        if self._d.pop(k, None) is not None:
            self._n[k[0]] = self._n.get(k[0], 1) - 1

    def _sweep(self, now: float) -> None:
        if now - self._last_sweep < self.sweep_s:
            return
        self._last_sweep = now
        for k in [k for k, v in self._d.items() if (v[1] and v[1] <= now) or (not v[1] and now - v[2] > self._lim(k[0])[2])]:
            self._drop(k)

    def _lim(self, kind: str) -> Tuple[int, float, float]:
        return self.kind_limits.get(kind) or (self.max_fails, self.lock_s, self.window_s)

    def locked(self, kind: str, key: str) -> float:
        """Seconds left on the lock (0 = free)."""
        with self._lock:
            e = self._d.get((kind, key))
            if not e:
                return 0.0
            left = e[1] - self.clock()
            if left <= 0 and e[1]:
                self._drop((kind, key))
                return 0.0
            return max(0.0, left)

    def fail(self, kind: str, key: str) -> None:
        with self._lock:
            now = self.clock()
            self._sweep(now)
            e = self._d.get((kind, key))
            if e is None:
                if self._n.get(kind, 0) >= self.max_keys:
                    self._last_sweep = 0.0                    # full: allow the next call to sweep, but do not admit this key now
                    return
                e = self._d[(kind, key)] = [0, 0.0, now]
                self._n[kind] = self._n.get(kind, 0) + 1
            mx, lock_s, win = self._lim(kind)
            if not e[1] and now - e[2] > win:             # failures older than the window do not add up
                e[0] = 0
            e[2] = now
            e[0] += 1
            if e[0] >= mx:
                e[0] = 0
                if lock_s > 0:
                    e[1] = now + lock_s
                else:                                         # counting kind: never locks, only reports
                    if len(self._spray) < 1000:
                        self._spray.append(key)
                    log.warning("possible password spraying on %s (%d failed logins in %ds from many sources)", clean_for_log(key), mx, int(win))

    def pop_spray(self) -> List[str]:
        """Users that reached the spraying threshold since the last call (the caller records an audit event)."""
        with self._lock:
            out, self._spray = self._spray, []
        return out

    def ok(self, kind: str, key: str) -> None:
        with self._lock:
            self._drop((kind, key))

    def ok_user(self, name: str) -> None:
        """Forget every counter of a user (the global one and all (user, ip) pairs): admin unlock."""
        with self._lock:
            for k in [k for k in self._d if (k[0] == "user" and k[1] == name) or (k[0] == "pair" and k[1].split("\0", 1)[0] == name)]:
                self._drop(k)

    def reset(self) -> None:
        with self._lock:
            self._d.clear()
            self._n.clear()
            self._spray = []
            self._last_sweep = 0.0


# "pair" = (user, ip): 5 failures lock only that pair, so a remote attacker cannot lock the real admin out from his own address.
# "user" = per-user failure COUNTER only (lock time 0): crossing 50 failures in 10 minutes logs a warning and queues an audit entry
# ("possible password spraying"), but never locks, so a remote attacker cannot lock the real admin out from many addresses.
# "ip" = one address spraying many users.
THROTTLE = Throttle(kind_limits={"user": (50, 0.0, 600.0)})


def pair_key(name: str, ip: Optional[str]) -> str:
    return "%s\0%s" % (name, ip or "")
