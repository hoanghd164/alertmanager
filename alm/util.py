"""Small shared helpers: durations, clock, atomic file writes, series keys."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time

_DUR = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhdw]?)\s*$", re.I)
_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_duration(v, default=0):
    """'30s' '2m' '6h' '1d' '1w' or a number of seconds -> int seconds. ''/None/0/off -> default."""
    if v is None or v is False:
        return default
    if isinstance(v, bool):
        return default
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip().lower()
    if s in ("", "0", "off", "none", "no", "never", "false"):
        return default
    m = _DUR.match(s)
    if not m:
        raise ValueError("bad duration %r (use 30s, 2m, 6h, 1d)" % (v,))
    return int(float(m.group(1)) * _UNIT[m.group(2).lower() or "s"])


def fmt_duration(sec):
    sec = int(sec or 0)
    if sec < 60:
        return "%ds" % sec
    parts = []
    for name, size in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if sec >= size:
            n, sec = divmod(sec, size)
            parts.append("%d%s" % (n, name))
    return " ".join(parts[:3])


def fmt_ts(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else "-"


class Clock(object):
    def now(self):
        return time.time()

    def sleep(self, s):
        time.sleep(s)


class FakeClock(Clock):
    def __init__(self, start=1_800_000_000.0):
        self.t = float(start)

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s

    def advance(self, s):
        self.t += s


def skey(rule_id, grp, labels):
    """Stable series key: rule + group + labels (endpoint and value are NOT part of it)."""
    raw = json.dumps([rule_id, grp, sorted((str(k), str(v)) for k, v in labels.items())], separators=(",", ":"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def atomic_write(path, data, backup_dir=None, keep=20):
    """Write text/bytes to path atomically (tmp + fsync + replace). Optionally keep timestamped backups of the old file."""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    if backup_dir and os.path.exists(path):
        os.makedirs(backup_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        base = os.path.basename(path)
        bpath = os.path.join(backup_dir, "%s.%s" % (base, stamp))
        n = 1
        while os.path.exists(bpath):
            bpath = os.path.join(backup_dir, "%s.%s.%d" % (base, stamp, n))
            n += 1
        with open(path, "rb") as src, open(bpath, "wb") as dst:
            dst.write(src.read())
        olds = sorted(f for f in os.listdir(backup_dir) if f.startswith(base + "."))
        for f in olds[:-keep]:
            try:
                os.remove(os.path.join(backup_dir, f))
            except OSError:
                pass
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def mask_secret(s):
    s = str(s or "")
    return s[:6] + "..." + s[-4:] if len(s) > 14 else "***"


_TOKEN_RE = re.compile(r"bot\d{6,}:[A-Za-z0-9_-]{10,}")


def scrub(text):
    """Remove Telegram bot tokens from any string destined for logs."""
    return _TOKEN_RE.sub("bot<token>", str(text))
