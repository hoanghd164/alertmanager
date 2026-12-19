"""Small shared helpers: durations, clock, atomic file writes, series keys."""
from __future__ import annotations

import hashlib
import json
import os
import logging
import re
import stat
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
        return _to_seconds(v, v)
    s = str(v).strip().lower()
    if s in ("", "0", "off", "none", "no", "never", "false"):
        return default
    m = _DUR.match(s)
    if not m:
        raise ValueError("bad duration %r (use 30s, 2m, 6h, 1d)" % (v,))
    return _to_seconds(float(m.group(1)) * _UNIT[m.group(2).lower() or "s"], v)


def _to_seconds(x, orig):
    """float seconds -> int. A positive sub-second value rounds UP to 1 (0 would silently mean 'off'); inf/nan raise ValueError."""
    if x != x or x in (float("inf"), float("-inf")):
        raise ValueError("bad duration %r (must be finite)" % (orig,))
    n = int(x)
    if n == 0 and x > 0:
        return 1
    return n


_NEVER_WORDS = ("", "0", "off", "none", "no", "never", "false")


def parse_age(v):
    """A duration that means "older than this": never/off/none/0 are refused (they read as "do not prune" but would mean zero seconds)."""
    if v is None or isinstance(v, bool) or str(v).strip().lower() in _NEVER_WORDS:
        raise ValueError("bad age %r: give a real duration such as 24h or 90d" % (v,))
    n = parse_duration(v)
    if n <= 0:
        raise ValueError("bad age %r: must be longer than zero" % (v,))
    return n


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


SECRET_FILES = ("notify.yml", ".web_secret")
_STAMP_RE = re.compile(r"(\d{8}-\d{6})")


def backup_stamp(existing_stamps):
    """Timestamp for a new backup name that never sorts BEFORE an existing one (the wall clock may have gone back)."""
    now = time.strftime("%Y%m%d-%H%M%S")
    return max([now] + [s for s in existing_stamps if s])


def backup_sort_key(stamp, n):
    return (stamp, int(n or 0))


def _fsync_dir(d):
    try:
        fd = os.open(d, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write(path, data, backup_dir=None, keep=20, mode=None):
    """Write text/bytes to path atomically (tmp + fsync + replace). Optionally keep timestamped backups of the old file.

    An existing file keeps its mode (and owner/group when running as root); a new file gets `mode`, else 0600 for
    SECRET_FILES (notify.yml ...) and 0644 for the rest."""
    orig_name = os.path.basename(path)     # SECRET_FILES is checked on the name as given AND on the resolved one
    path = os.path.realpath(path)          # a symlink is updated in place; the tmp file lives next to the target
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    if backup_dir and os.path.exists(path):
        if not os.path.isdir(backup_dir):
            os.makedirs(backup_dir, mode=0o700, exist_ok=True)
        try:                                   # also an EXISTING backup dir (it holds copies of secret files): best effort
            if stat.S_IMODE(os.stat(backup_dir).st_mode) != 0o700:
                os.chmod(backup_dir, 0o700)
        except OSError:
            pass
        base = os.path.basename(path)
        brx = re.compile(r"^%s\.%s(?:\.(\d+))?$" % (re.escape(base), _STAMP_RE.pattern))
        have = [(m.group(1), m.group(2)) for m in (brx.match(f) for f in os.listdir(backup_dir)) if m]
        stamp = backup_stamp([h[0] for h in have])
        bpath = os.path.join(backup_dir, "%s.%s" % (base, stamp))
        n = 1
        while os.path.exists(bpath):
            bpath = os.path.join(backup_dir, "%s.%s.%d" % (base, stamp, n))
            n += 1
        try:
            smode = stat.S_IMODE(os.stat(path).st_mode)
        except OSError:
            smode = 0o600
        bmode = 0o600 if (base in SECRET_FILES or orig_name in SECRET_FILES or not smode & 0o077) else smode
        with open(path, "rb") as src:
            bfd = os.open(bpath, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(bfd, "wb") as dst:
                dst.write(src.read())
                try:
                    os.fchmod(dst.fileno(), bmode)
                except OSError:
                    pass
        olds = []
        for f in os.listdir(backup_dir):
            m = brx.match(f)
            if m:
                olds.append((backup_sort_key(m.group(1), m.group(2)), f))
        for _k, f in sorted(olds)[:-keep]:
            try:
                os.remove(os.path.join(backup_dir, f))
            except OSError:
                pass
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
            f.flush()
            try:
                st = os.stat(path)
            except OSError:
                st = None
            secret = os.path.basename(path) in SECRET_FILES or orig_name in SECRET_FILES
            if st is not None:
                m = stat.S_IMODE(st.st_mode) if mode is None else mode      # an explicit mode wins over the old one
                if secret:
                    m &= 0o600                                              # tighten files an older version created 0644
                os.fchmod(f.fileno(), m)
                if hasattr(os, "geteuid") and os.geteuid() == 0:
                    try:
                        os.fchown(f.fileno(), st.st_uid, st.st_gid)
                    except OSError:
                        pass
            else:
                if mode is None:
                    mode = 0o600 if secret else 0o644
                if secret:
                    mode &= 0o600
                os.fchmod(f.fileno(), mode)
                if hasattr(os, "geteuid") and os.geteuid() == 0:            # root creates it: hand it to the directory owner
                    try:
                        dst = os.stat(d)
                        os.fchown(f.fileno(), dst.st_uid, dst.st_gid)
                    except OSError:
                        pass
            os.fsync(f.fileno())
        os.replace(tmp, path)
        _fsync_dir(d)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def mask_secret(s):
    s = str(s or "")
    return s[:6] + "..." + s[-4:] if len(s) >= 30 else "***"          # a short secret would leak most of itself


_TOKEN_RE = re.compile(r"bot\d{6,}:[A-Za-z0-9_-]{10,}")
_URL_CRED_RE = re.compile(r"(://[^/\s:@]+:)(?!\d+[/?#])\S*@")   # scheme://user:pass@host (the password may hold @ or /: mask up to the LAST @)
_SECRETS = set()                 # exact secrets seen at runtime (tokens that do not match the regex)


def register_secret(value):
    if value and len(str(value)) >= 8:
        _SECRETS.add(str(value))


def scrub(text):
    """Remove Telegram bot tokens (and registered secrets) from any string destined for logs."""
    t = str(text)
    for sct in list(_SECRETS):
        t = t.replace(sct, "<token>")
    t = _URL_CRED_RE.sub(r"\1***@", t)
    return _TOKEN_RE.sub("bot<token>", t)


class ScrubFilter(logging.Filter):
    """Scrub the message and the formatted traceback of every record that passes through a handler."""

    _fmt = logging.Formatter()

    def filter(self, record):
        try:
            record.msg = scrub(record.getMessage())
            record.args = ()
            if record.exc_info and not record.exc_text:
                record.exc_text = self._fmt.formatException(record.exc_info)
            if record.exc_text:
                record.exc_text = scrub(record.exc_text)
            if record.stack_info:
                record.stack_info = scrub(record.stack_info)
        except Exception:
            pass
        return True


_SCRUB = ScrubFilter()


def attach_scrub(handler):
    if _SCRUB not in handler.filters:
        handler.addFilter(_SCRUB)
    return handler


def _install_log_scrub():
    """Every logging handler (existing root handlers and any created later) scrubs tokens, incl. urllib3/requests and tracebacks."""
    for h in list(logging.getLogger().handlers) + [logging.lastResort]:
        if h is not None:
            attach_scrub(h)
    if getattr(logging.Handler, "_alm_scrub", False):
        return
    orig = logging.Handler.__init__

    def init(self, *a, **kw):
        orig(self, *a, **kw)
        attach_scrub(self)
    logging.Handler.__init__ = init
    logging.Handler._alm_scrub = True


_install_log_scrub()
