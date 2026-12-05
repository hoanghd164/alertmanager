import os
import math
import sys
import yaml
import json
import time
import datetime
import socket
import base64
import random
import logging
from logging.handlers import RotatingFileHandler, TimedRotatingFileHandler
import argparse
import requests
import traceback
import urllib.parse
import re
import queue
import threading
import rulefmt
import store
import projects
import signal
import subprocess
from pymongo import MongoClient
from concurrent.futures import ThreadPoolExecutor, as_completed


# Proxy toggles (set from config at runtime)
telegram_proxy_enable = False
telegram_proxies = None
datasource_proxy_enable = False
datasource_proxies = None

# Mongo state storage
MONGO_STATE_COLLECTION = "alert_state"
MONGO_STATE_DOC_ID = "state"

# Mongo datasource health storage
MONGO_HEALTH_COLLECTION = "datasource_health"
MONGO_HEALTH_DOC_ID = "health"

# Mongo meta storage (heartbeat etc.)
MONGO_META_COLLECTION = "alert_meta"
MONGO_META_DOC_ID = "heartbeat"

# Lines the alert message writes itself; metric labels with these names are
# rendered as "<Name> (label):" so they cannot be confused with them.
RESERVED_MESSAGE_LINES = {"severity", "message", "duration", "contacts", "query"}

# Rendered in place of {{ value }} when a series is no longer returned by the datasource
ABSENT_VALUE = "n/a"

# ------------------------------------------------------------------ anti-spam settings
# All of these come from main.yml (hot reloaded) through apply_antispam_config():
#   default.digest:   threshold (messages of one rule in one loop above which they are merged
#                     into ONE Telegram message; 0 = off), max_items (lines listed in a digest)
#   default.flapping: window_seconds (a series that fails again within this time after RESOLVED
#                     is "flapping"), max_reopens (after this many reopens in the window the
#                     series is muted), mute_seconds (how long)
#   default.silences: [{id, match: {label: regex}, rule: regex on title, until: ISO date or
#                     epoch, reason}]  -> matching alerts are tracked but not sent
#   default.msg.queue_max_size / queue_max_age_seconds: Telegram queue bound; a message that
#                     waited longer than max_age (Telegram outage) is dropped instead of sent late
DIGEST_THRESHOLD = 5
DIGEST_MAX_ITEMS = 20
FLAP_WINDOW = 600
FLAP_MAX = 3
FLAP_MUTE = 1800
SILENCES = []
TG_MAX_SIZE = 1000
TG_MAX_AGE = 900
SENT_COUNT = 0            # messages handed to the Telegram queue (loop summary)
OUTBOX = None             # list while a loop runs: messages are sent at the end (digest)


def apply_antispam_config(d):
    """d = config['default']. Called at start, on hot reload, and by the test harness."""
    global DIGEST_THRESHOLD, DIGEST_MAX_ITEMS, FLAP_WINDOW, FLAP_MAX, FLAP_MUTE, SILENCES, TG_MAX_SIZE, TG_MAX_AGE
    dig = d.get("digest") or {}
    DIGEST_THRESHOLD = int(dig.get("threshold", 5))
    DIGEST_MAX_ITEMS = int(dig.get("max_items", 20))
    fl = d.get("flapping") or {}
    FLAP_WINDOW = int(fl.get("window_seconds", 600))
    FLAP_MAX = int(fl.get("max_reopens", 3))
    FLAP_MUTE = int(fl.get("mute_seconds", 1800))
    msg = d.get("msg") or {}
    TG_MAX_SIZE = int(msg.get("queue_max_size", 1000))
    TG_MAX_AGE = int(msg.get("queue_max_age_seconds", 900))
    SILENCES = []
    for sil in d.get("silences") or []:
        if not isinstance(sil, dict):
            continue
        until = sil.get("until")
        try:
            if isinstance(until, str):
                until = datetime.datetime.fromisoformat(until).timestamp()
            until = float(until) if until is not None else None
        except (TypeError, ValueError):
            until = None
        SILENCES.append({
            "id": str(sil.get("id") or ""), "match": {str(k): str(v) for k, v in (sil.get("match") or {}).items()},
            "rule": sil.get("rule"), "until": until, "reason": sil.get("reason") or "",
        })


def active_silence(entry, now=None):
    """The first active silence matching this entry's labels/rule title, else None."""
    if not SILENCES or not entry:
        return None
    now = now or time.time()
    d = entry.get("data") or {}
    title = (entry.get("static_msg") or "").split("\n", 1)[0].strip("- ").strip()
    for sil in SILENCES:
        if sil["until"] is not None and sil["until"] <= now:
            continue
        if sil.get("rule") and not re.search(str(sil["rule"]), title):
            continue
        if sil["match"] and not all(re.fullmatch(rx, str(d.get(k, ""))) for k, rx in sil["match"].items()):
            continue
        return sil
    return None


def _log(level, msg):
    """Log through the project logger when it exists (worker threads, early start-up)."""
    lg = globals().get("logger")
    if lg is None:
        print(msg)
    elif level == "error":
        lg.log_error(msg)
    else:
        lg.log_info(msg)

# (rule query, group) pairs that have had their first successful evaluation since this
# process started. Conditions that are already bad at that first evaluation are recorded
# silently when startup.silence_existing is on (no WARNING storm for 46 unused switch ports).
BASELINE_DONE = set()


def band_is_worse(rule_compare, old_band, new_band):
    """True if moving from old_band to new_band is an escalation for this operator."""
    try:
        if rule_compare in ('>', '>='):
            return float(new_band) > float(old_band)
        if rule_compare in ('<', '<='):
            return float(new_band) < float(old_band)
    except (TypeError, ValueError):
        pass
    return True  # ==, != : any other state is a new event


def _level_for(levels_map, band):
    """Severity key ('warning', 'critical', ...) of the band a v2 rule is in, else None."""
    if not levels_map or band is None:
        return None
    try:
        b = float(band)
        b = int(b) if b.is_integer() else b
    except (TypeError, ValueError):
        b = band
    return levels_map.get(b)


def _series_selected(labels, rule_opts):
    """Apply a v2 rule's series_match / series_exclude (label -> regex, full match)."""
    if not rule_opts:
        return True
    match = rule_opts.get("series_match")
    if match and not all(re.fullmatch(rx, str(labels.get(k, ""))) for k, rx in match.items()):
        return False
    for ex in rule_opts.get("series_exclude") or []:
        if all(re.fullmatch(rx, str(labels.get(k, ""))) for k, rx in ex.items()):
            return False
    return True

# ------------------------------------------------------------------ logging
# main.yml -> default.logging (all optional; hot reloaded like the rest of the config):
#   dir: log            # relative to the project root, or an absolute path
#   level: info         # debug | info | warning | error   (app log; error.log is always ERROR+)
#   rotate: size        # size | daily | none
#   max_mb: 10          # rotate=size: rotate when a file reaches this size
#   backups: 7          # rotated files kept (info.log.1 ... / info.log.2026-10-07 ...)
#   console: true       # also print to stdout (journald under systemd); false avoids duplicates
LOG_CFG = {}
LOG_ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_DEFAULTS = {"dir": "log", "level": "info", "rotate": "size", "max_mb": 10, "backups": 7, "console": True}


def log_settings(cfg=None):
    out = dict(LOG_DEFAULTS)
    out.update({k: v for k, v in (cfg if cfg is not None else LOG_CFG).items() if v is not None})
    out["rotate"] = str(out["rotate"]).lower()
    if out["rotate"] not in ("size", "daily", "none"):
        out["rotate"] = "size"
    return out


def log_dir(cfg=None):
    d = log_settings(cfg)["dir"]
    return d if os.path.isabs(d) else os.path.join(LOG_ROOT, d)


def _file_handler(path, s):
    if s["rotate"] == "daily":
        return TimedRotatingFileHandler(path, when="midnight", backupCount=int(s["backups"]), encoding="utf-8")
    if s["rotate"] == "none":
        return logging.FileHandler(path, encoding="utf-8")
    return RotatingFileHandler(path, maxBytes=int(float(s["max_mb"]) * 1024 * 1024),
                               backupCount=int(s["backups"]), encoding="utf-8")


# Logger class
class Logger:
    """info.log + error.log with rotation from default.logging.

    Handlers are (re)built only when the settings or paths change, so creating Logger()
    every loop is cheap and a hot reload of `logging:` takes effect on the next loop.
    """
    def __init__(self, app_log_file=None, error_log_file=None):
        self.hostname = socket.gethostname()
        s = log_settings()
        app_log_file = app_log_file or os.path.join(log_dir(), "info.log")
        error_log_file = error_log_file or os.path.join(log_dir(), "error.log")
        os.makedirs(os.path.dirname(app_log_file), exist_ok=True)
        os.makedirs(os.path.dirname(error_log_file), exist_ok=True)
        level = getattr(logging, str(s["level"]).upper(), logging.INFO)
        self.app_logger = self.create_logger('app', level, app_log_file, s)
        self.error_logger = self.create_logger('error', logging.ERROR, error_log_file, s)

    # Create logger (rebuild handlers only if something changed)
    def create_logger(self, name, level, log_file, s=None):
        s = s or log_settings()
        logger = logging.getLogger(name)
        sig = (os.path.abspath(log_file), level, s["rotate"], float(s["max_mb"]), int(s["backups"]), bool(s["console"]))
        if getattr(logger, "_am_sig", None) == sig and logger.handlers:
            return logger
        for h in list(logger.handlers):
            logger.removeHandler(h)
            try:
                h.close()
            except Exception:
                pass
        logger.setLevel(level)
        logger.propagate = False
        formatter = logging.Formatter(
            fmt='%(asctime)s {} python[%(process)d]: %(message)s'.format(self.hostname),
            datefmt='%b %d %H:%M:%S'
        )
        fh = _file_handler(log_file, s)
        fh.setFormatter(formatter)
        logger.addHandler(fh)
        if s["console"]:
            ch = logging.StreamHandler()
            ch.setFormatter(formatter)
            logger.addHandler(ch)
        logger._am_sig = sig
        return logger

    # Log info message
    def log_info(self, message):
        self.app_logger.info(message)

    # Log error message (traceback only when an exception is being handled)
    def log_error(self, e):
        self.error_logger.error(str(e))
        if sys.exc_info()[0] is not None:
            self.error_logger.error(traceback.format_exc())

def duration_calculator(old_timestamp):
    current_timestamp = time.time()
    duration_seconds = current_timestamp - old_timestamp

    # Constants for time units
    SECONDS_PER_MINUTE = 60
    MINUTES_PER_HOUR = 60
    HOURS_PER_DAY = 24

    # Calculate days, hours, minutes, and seconds
    days = int(duration_seconds / (SECONDS_PER_MINUTE * MINUTES_PER_HOUR * HOURS_PER_DAY))
    duration_seconds %= SECONDS_PER_MINUTE * MINUTES_PER_HOUR * HOURS_PER_DAY

    hours = int(duration_seconds / (SECONDS_PER_MINUTE * MINUTES_PER_HOUR))
    duration_seconds %= SECONDS_PER_MINUTE * MINUTES_PER_HOUR

    minutes = int(duration_seconds / SECONDS_PER_MINUTE)
    seconds = round(duration_seconds % SECONDS_PER_MINUTE, 2)

    # Build the result string using list comprehension
    return ", ".join(
        f"{value} {name}"
        for value, name in [(days, "days"), (hours, "hours"), (minutes, "minutes"), (seconds, "seconds")]
        if value > 0
    )

# Load config file
def load_config(filename):
    with open(filename, 'r') as stream:
        try:
            return yaml.safe_load(stream)
        except yaml.YAMLError as exc:
            print(exc)
            return None

# Function to check and initialize file
def check_and_initialize_file(file_path, initial_content):
    if not os.path.exists(file_path):
        with open(file_path, 'w') as file:
            json.dump(initial_content, file)
    else:
        with open(file_path, 'r+') as file:
            content = file.read().strip()
            if not content:
                file.seek(0)
                json.dump(initial_content, file)
                file.truncate()

# Function to create table (same look as PrettyTable: +---+ borders, left aligned, Field/Value header)
def create_table(msg):
    rows = []
    for line in msg.split("\n"):
        if ": " in line:
            key, value = line.split(": ", 1)
            rows.append((key, value))
        elif "---" not in line:
            rows.append((line, ""))

    header = ("Field", "Value")
    w1 = max([len(header[0])] + [len(r[0]) for r in rows])
    w2 = max([len(header[1])] + [len(r[1]) for r in rows])
    sep = f"+-{'-' * w1}-+-{'-' * w2}-+"
    fmt = lambda a, b: f"| {a.ljust(w1)} | {b.ljust(w2)} |"
    out = [sep, fmt(*header), sep] + [fmt(*r) for r in rows] + [sep]
    return "\n".join(out)

# Function to send message to Telegram
def telegram(msg, verify, send_msg, botid, chatid, topicid=None):
    """
    Send alert to Telegram.
    Notes:
    - `verify` is kept in the signature for compatibility but no longer gates sending.
      The old warm-up gate (verify < loop count) silently dropped the first WARNING after
      a restart while still sending the later RESOLVED. Restart protection is now done by
      persisting state across restarts (database.reset_on_start: false).
    - Uses default bot if configured.
    - Messages are sent directly over HTTP (RabbitMQ queue support removed).
    """
    # Use default bot if enabled
    if config.get('default', {}).get('msg', {}).get('default_bot', {}).get('enable') is True:
        botid = config['default']['msg']['default_bot']['bot_id']
        chatid = config['default']['msg']['default_bot']['chat_id']
        topicid = config['default']['msg']['default_bot'].get('topic_id')

    # Do nothing if sending is disabled
    if not (send_msg and default_send_msg):
        return

    # Build Telegram API URL based on message format
    if form_send_msg == 'text':
        # It's safer to URL-encode text to avoid breaking on spaces/special chars
        safe_msg = urllib.parse.quote_plus(str(msg))
        url = f"https://api.telegram.org/bot{botid}/sendMessage?chat_id={chatid}&text={safe_msg}"

    elif form_send_msg == 'markdown':
        # Wrap in code block and URL-encode
        wrapped = f"```\n{msg}\n```"
        safe_msg = urllib.parse.quote_plus(wrapped)
        url = f"https://api.telegram.org/bot{botid}/sendMessage?chat_id={chatid}&text={safe_msg}&parse_mode=Markdown"

    elif form_send_msg == 'html':
        # Render as HTML <pre><code>...</code></pre> and URL-encode
        table_msg = create_table(str(msg))
        wrapped = f"<pre><code>{table_msg}</code></pre>"
        safe_msg = urllib.parse.quote_plus(wrapped)
        url = f"https://api.telegram.org/bot{botid}/sendMessage?chat_id={chatid}&text={safe_msg}&parse_mode=HTML"

    else:
        # Fallback to plain text if misconfigured
        safe_msg = urllib.parse.quote_plus(str(msg))
        url = f"https://api.telegram.org/bot{botid}/sendMessage?chat_id={chatid}&text={safe_msg}"

    # Telegram forum topic (message_thread_id), optional
    if topicid is not None and str(topicid).strip() != "":
        url += f"&message_thread_id={urllib.parse.quote_plus(str(topicid))}"

    # Hand over to the sender threads (never blocks the evaluation loop)
    _telegram_dispatch(url, telegram_proxies if telegram_proxy_enable else None)


# ------------------------------------------------------------------ Telegram sender threads
# Sending used to happen inline with 3 retries x 5s sleep: one Telegram hiccup during an
# alert storm stalled the whole evaluation loop. Messages are now queued and sent by
# `telegram_workers` background threads (datasource_policy.telegram_workers, default 4).
_TG_QUEUE = None


def telegram_workers_start(n_workers=4):
    global _TG_QUEUE
    if _TG_QUEUE is not None:
        return
    _TG_QUEUE = queue.Queue(maxsize=max(10, int(TG_MAX_SIZE)))
    for i in range(max(1, int(n_workers))):
        threading.Thread(target=_telegram_worker, name=f"telegram-{i}", daemon=True).start()


def _telegram_worker():
    while True:
        url, proxies, queued_at = _TG_QUEUE.get()
        try:
            age = time.time() - queued_at
            if TG_MAX_AGE and age > TG_MAX_AGE:
                # Telegram was unreachable for a long time: a stale alert is noise, not news
                _log("error", f"Telegram: dropped a message that waited {int(age)}s (> queue_max_age_seconds={TG_MAX_AGE})")
            else:
                send_request_with_retry(url, proxies)
        except Exception as e:
            _log("error", f"Telegram worker error: {e}")
        finally:
            _TG_QUEUE.task_done()


def _telegram_dispatch(url, proxies):
    """Queue when workers are running, otherwise send inline (tests, one-off scripts)."""
    global SENT_COUNT
    SENT_COUNT += 1
    if _TG_QUEUE is not None:
        try:
            _TG_QUEUE.put_nowait((url, proxies, time.time()))
        except queue.Full:
            _log("error", f"Telegram: queue full ({TG_MAX_SIZE}), message dropped")
    else:
        send_request_with_retry(url, proxies)


def telegram_queue_join():
    if _TG_QUEUE is not None:
        _TG_QUEUE.join()

def send_request_with_retry(url, proxies=None, max_retries=3, retry_delay=5):
    retries = 0
    while retries < max_retries:
        try:

            if proxies:
                response = requests.get(url, proxies=proxies)
            else:
                response = requests.get(url)
            
            # If the request was successful, return the response
            if response.status_code == 200:
                return response

            # Telegram rate limit: it tells us how long to wait (parameters.retry_after)
            if response.status_code == 429:
                try:
                    wait = int(response.json().get("parameters", {}).get("retry_after", retry_delay))
                except Exception:
                    wait = retry_delay
                _log("info", f"Telegram rate limited (429), waiting {wait}s")
                retries += 1
                time.sleep(max(1, wait))
                continue

            # If the request failed, log the status code and retry
            _log("error", f"Telegram answered HTTP {response.status_code}: {response.text[:200]} (retry {retries + 1}/{max_retries})")
            retries += 1
            time.sleep(retry_delay)  # Wait before retrying
        except requests.RequestException as e:
            _log("error", f"Telegram request failed: {e} (retry {retries + 1}/{max_retries})")
            retries += 1
            time.sleep(retry_delay)

    # If we reach this point, we have failed to get a successful response
    _log("error", f"Telegram: giving up after {max_retries} retries")
    return None

# Function to convert text to base64
def text_to_base64(text):
    bytes_obj = text.encode("utf-8")
    base64_str = base64.b64encode(bytes_obj).decode("utf-8")
    return base64_str

# Function to convert base64 to text
def base64_to_text(base64_string):
    base64_bytes = base64.b64decode(base64_string)
    message = base64_bytes.decode('utf-8')
    return message

# Function to compare values
def compare_values(value_metric, value_alert, compare):
    """Compare metric value against alert threshold with tolerant float equality."""
    try:
        vm = float(value_metric)
        va = float(value_alert)
    except Exception:
        return False

    # Use tolerant equality for float comparisons
    if compare == '==':
        return math.isclose(vm, va, rel_tol=1e-9, abs_tol=1e-6)
    if compare == '!=':
        return not math.isclose(vm, va, rel_tol=1e-9, abs_tol=1e-6)

    if compare == '>=':
        return vm >= va
    if compare == '<=':
        return vm <= va
    if compare == '<':
        return vm < va
    if compare == '>':
        return vm > va

    return False

# Function to format metric labels
def format_metric_labels(metric_labels):
    """Format labels into a stable multi-line string (sorted keys) for deterministic alert IDs.

    Labels whose name collides with a line the alert message itself writes
    (e.g. ceph_health_detail has a `severity` label) are marked as labels so the
    message never shows two different "Severity:" lines.
    """
    metric_labels.pop('__name__', None)
    lines = []
    for key in sorted(metric_labels.keys()):
        name = key.capitalize()
        if key.lower() in RESERVED_MESSAGE_LINES:
            name = f"{name} (label)"
        lines.append(f"{name}: {metric_labels[key]}")
    return "\n".join(lines)

def reset_db_mongodb(dbname: str, drop_db: bool = False):
    """
    Clear runtime state on startup (same behavior as file mode deleting db.<project>.json).

    - drop_db=False: delete only the fixed docs (safe)
      * alert_state/_id=state
      * datasource_health/_id=health
    - drop_db=True : drop entire database (dangerous)
    """
    if database_type != "mongodb":
        return

    if drop_db:
        client.drop_database(dbname)
        return

    db = client[dbname]
    db[MONGO_STATE_COLLECTION].delete_one({"_id": MONGO_STATE_DOC_ID})
    db[MONGO_HEALTH_COLLECTION].delete_one({"_id": MONGO_HEALTH_DOC_ID})

def sanitize_dbname(name: str) -> str:
    """
    MongoDB database name must not contain: / \\ . " $ space and null char.
    Replace invalid chars with underscore so project like 'stg.nt1' becomes 'stg_nt1'.
    """
    if not name:
        return name
    return re.sub(r'[\/\\\.\s"\$]', "_", name)

def read_db(dbname):
    if database_type == 'mongodb':
        col = client[dbname][MONGO_STATE_COLLECTION]
        doc = col.find_one({"_id": MONGO_STATE_DOC_ID}, {"data": 1})
        if doc and "data" in doc:
            return doc["data"]
        return []
    elif database_type == 'file':
        if os.path.exists(dbname):
            with open(dbname, 'r') as file:
                return json.load(file)
        return []



def _hc_load_state():
    """Load heartbeat/healthcheck scheduler state."""
    try:
        if database_type == 'mongodb':
            col = client[DB_FILE_PATH][MONGO_META_COLLECTION]
            doc = col.find_one({"_id": MONGO_META_DOC_ID}, {"schedules": 1})
            if doc and "schedules" in doc:
                return doc["schedules"]
            return {}
        else:
            fn = f"{DB_FILE_PATH}.heartbeat.json"
            if os.path.exists(fn):
                with open(fn, "r") as f:
                    return json.load(f) or {}
            return {}
    except Exception:
        return {}

def _hc_save_state(state: dict):
    """Persist heartbeat/healthcheck scheduler state."""
    try:
        if database_type == 'mongodb':
            col = client[DB_FILE_PATH][MONGO_META_COLLECTION]
            col.update_one(
                {"_id": MONGO_META_DOC_ID},
                {"$set": {"schedules": state, "updated_at": time.time()}},
                upsert=True
            )
        else:
            fn = f"{DB_FILE_PATH}.heartbeat.json"
            with open(fn, "w") as f:
                json.dump(state, f, indent=2)
    except Exception:
        pass

def _hc_parse_schedules(hc_cfg):
    """Normalize schedules config into a list of dicts."""
    schedules = hc_cfg.get("schedules") or hc_cfg.get("times") or []
    norm = []
    for s in schedules:
        if isinstance(s, str):
            # "08:00" => daily at 08:00
            norm.append({"type": "daily", "at": s})
        elif isinstance(s, dict):
            # accept both {type, at, ...} and shorthand keys like {"daily":"08:00"}
            if "type" in s:
                norm.append(s)
            elif "daily" in s:
                norm.append({"type": "daily", "at": s["daily"]})
            elif "weekly" in s:
                # "Mon 08:00"
                parts=str(s["weekly"]).split()
                if len(parts)==2:
                    norm.append({"type":"weekly","weekday":parts[0],"at":parts[1]})
            elif "monthly" in s:
                # "1 08:00"
                parts=str(s["monthly"]).split()
                if len(parts)==2:
                    norm.append({"type":"monthly","day":int(parts[0]),"at":parts[1]})
    # basic sanitize
    for item in norm:
        item.setdefault("type", "daily")
        item.setdefault("at", "08:00")
    return norm

def _hc_occurrence_id(sched: dict, now: datetime.datetime) -> str:
    t = (sched.get("type") or "daily").lower()
    at = sched.get("at", "08:00")
    if t == "daily":
        return f"daily:{now.date().isoformat()}:{at}"
    if t == "weekly":
        wd = str(sched.get("weekday") or "Mon")[:3].title()
        # occurrence keyed by actual date (only fires on matching weekday)
        return f"weekly:{wd}:{now.date().isoformat()}:{at}"
    if t == "monthly":
        day = int(sched.get("day") or 1)
        return f"monthly:{now.year:04d}-{now.month:02d}-{day:02d}:{at}"
    return f"{t}:{now.date().isoformat()}:{at}"

def _hc_match_now(sched: dict, now: datetime.datetime) -> bool:
    """Return True if now matches this schedule."""
    t = (sched.get("type") or "daily").lower()
    at = str(sched.get("at") or "08:00").strip()
    try:
        hh, mm = at.split(":")
        hh = int(hh); mm = int(mm)
    except Exception:
        return False

    if not (now.hour == hh and now.minute == mm):
        return False

    if t == "weekly":
        wd = str(sched.get("weekday") or "Mon")[:3].title()
        return now.strftime("%a") == wd
    if t == "monthly":
        day = int(sched.get("day") or 1)
        return now.day == day
    return True

def _hc_build_message(project: str) -> str:
    """Build a heartbeat/healthcheck message."""
    data = read_db(DB_FILE_PATH)
    total = len(data)
    alerting = sum(1 for e in data if e.get("alert") is True)
    pending = sum(1 for e in data if e.get("alert") is False)
    # Updated time (best effort)
    updated = None
    if database_type == "file":
        try:
            updated = datetime.datetime.fromtimestamp(os.path.getmtime(DB_FILE_PATH)).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            updated = None
    else:
        try:
            col = client[DB_FILE_PATH][MONGO_STATE_COLLECTION]
            doc = col.find_one({"_id": MONGO_STATE_DOC_ID}, {"updated_at": 1})
            if doc and "updated_at" in doc:
                updated = datetime.datetime.fromtimestamp(doc["updated_at"]).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            updated = None

    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    msg = (
        f"---- Alertmanager Health Check ----\n"
        f"Project: {project}\n"
        f"Time: {now_str}\n"
        f"DB: {DB_FILE_PATH}\n"
        f"State: total_entries={total}  alerting={alerting}  pending={pending}\n"
    )
    if updated:
        msg += f"State updated_at: {updated}\n"
    msg += "Status: RUNNING ✅\n"
    return msg

def maybe_send_healthcheck(project: str):
    """Send a periodic heartbeat to confirm the alertmanager is alive."""
    try:
        hc_cfg = (config.get("default", {}) or {}).get("healthcheck", {}) or {}
        if not hc_cfg.get("enable", False):
            return

        schedules = _hc_parse_schedules(hc_cfg)
        if not schedules:
            return

        now = datetime.datetime.now()
        state = _hc_load_state()

        for idx, sched in enumerate(schedules):
            if not _hc_match_now(sched, now):
                continue

            occ_id = _hc_occurrence_id(sched, now)
            key = f"{idx}:{sched.get('type','daily')}:{sched.get('at','')}"

            if state.get(key) == occ_id:
                # already sent for this occurrence
                continue

            # mark sent first to avoid duplicates if send blocks
            state[key] = occ_id
            _hc_save_state(state)

            # send
            botid = hc_cfg.get("telegram", {}).get("bot_id", config.get('default', {}).get('msg', {}).get('default_bot', {}).get('bot_id'))
            chatid = hc_cfg.get("telegram", {}).get("chat_id", config.get('default', {}).get('msg', {}).get('default_bot', {}).get('chat_id'))
            send_msg_flag = hc_cfg.get("send_msg", True)
            msg = _hc_build_message(project)
            telegram(msg, verify=0, send_msg=send_msg_flag, botid=botid, chatid=chatid,
                     topicid=hc_cfg.get("telegram", {}).get("topic_id"))
    except Exception:
        pass


def write_db(dbname, data, expire=0):
    if database_type == 'mongodb':
        col = client[dbname][MONGO_STATE_COLLECTION]
        col.update_one(
            {"_id": MONGO_STATE_DOC_ID},
            {"$set": {"data": data, "updated_at": time.time()}},
            upsert=True
        )
    elif database_type == 'file':
        with open(dbname, 'w') as file:
            json.dump(data, file, indent=4)


# ------------------------------
# Datasource health cache (MongoDB)
# Used to avoid querying dead endpoints repeatedly.
# ------------------------------

def _health_file(dbname):
    """db/db.<project>.json -> db/health.<project>.json (file backend)."""
    d, b = os.path.split(dbname)
    return os.path.join(d, "health." + (b[3:] if b.startswith("db.") else b))


def read_health(dbname):
    """Load datasource health states (MongoDB doc, or a JSON file next to the state file)."""
    if database_type != "mongodb":
        try:
            with open(_health_file(dbname)) as f:
                return json.load(f) or {}
        except (OSError, ValueError):
            return {}
    col = client[dbname][MONGO_HEALTH_COLLECTION]
    doc = col.find_one({"_id": MONGO_HEALTH_DOC_ID}, {"groups": 1})
    return (doc or {}).get("groups", {})


def write_health(dbname, groups_health):
    """Persist datasource health states (cooldown survives loops and restarts)."""
    if database_type != "mongodb":
        try:
            tmp = _health_file(dbname) + ".tmp"
            with open(tmp, "w") as f:
                json.dump(groups_health, f)
            os.replace(tmp, _health_file(dbname))
        except OSError as e:
            _log("error", f"health write failed: {e}")
        return
    col = client[dbname][MONGO_HEALTH_COLLECTION]
    col.update_one(
        {"_id": MONGO_HEALTH_DOC_ID},
        {"$set": {"groups": groups_health, "updated_at": time.time()}},
        upsert=True
    )


def _ensure_group_health(groups_health, group_name, endpoints):
    """Ensure health dict has entries for all endpoints in a group."""
    groups_health.setdefault(group_name, {})
    g = groups_health[group_name]

    # Add missing endpoints
    for ep in endpoints:
        g.setdefault(ep, {"last_ok": 0, "fail_count": 0, "disabled_until": 0})

    # Remove endpoints no longer in config
    for ep in list(g.keys()):
        if ep not in endpoints:
            del g[ep]


def endpoint_candidates(groups_health, group_name, specs, now):
    """Usable endpoints of a group, best first (endpoints in maintenance are excluded).

    Order: not in cooldown first; then higher `priority`; then the one that answered most
    recently; then config order. With equal priorities this keeps the old behaviour (stay on
    the endpoint that works). A preferred endpoint that comes back after its cooldown is used
    again automatically (fail-back). Endpoints in cooldown stay at the end as a last resort.
    """
    g = groups_health.get(group_name, {})
    cands = []
    for sp in specs:
        if sp["maintenance"]:
            continue
        st = g.get(sp["endpoint"], {})
        cooling = st.get("disabled_until", 0) > now
        cands.append((cooling, -sp["priority"], -(st.get("last_ok") or 0), sp["order"],
                      st.get("disabled_until", 0), sp["endpoint"]))
    cands.sort(key=lambda c: (c[0], c[1], c[4] if c[0] else 0, c[2], c[3]))
    return [c[-1] for c in cands]


def select_endpoints_for_group(groups_health, group_name, endpoints, now, active_per_group):
    """Kept for compatibility: plain list of endpoint names, first `active_per_group` usable."""
    specs = endpoints if endpoints and isinstance(endpoints[0], dict) else rulefmt.endpoint_specs(endpoints, now)
    return endpoint_candidates(groups_health, group_name, specs, now)[:max(1, active_per_group)]


def update_health_after_fetch(groups_health, group_name, endpoint, ok, now, fail_threshold, cooldown_seconds):
    """Update endpoint health after a fetch attempt."""
    st = groups_health.setdefault(group_name, {}).setdefault(
        endpoint, {"last_ok": 0, "fail_count": 0, "disabled_until": 0}
    )

    if ok:
        st["last_ok"] = now
        st["fail_count"] = 0
        st["disabled_until"] = 0
    else:
        st["fail_count"] = int(st.get("fail_count", 0)) + 1
        if st["fail_count"] >= fail_threshold:
            st["disabled_until"] = now + cooldown_seconds

def check_value_in_threshold_warn(rule_values, value_metric):
    threshold_warn = rule_values.get('threshold_warn', [])
    for item in threshold_warn:
        if value_metric in item:
            return False
    return True

def msg_render(alerts, value_metric, unit, static_msg):
    final_msgs = []
    for alert in alerts:
        severity = alert['severity']
        if "{{ unit }}" in severity:
            severity = severity.replace("{{ unit }}", str(unit))
        send_msg = alert['send_msg']
        telegram_bot_id = alert['telegram']['bot_id']
        telegram_chat_id = alert['telegram']['chat_id']
        telegram_topic_id = (alert.get('telegram') or {}).get('topic_id')

        if 'message' in alert:
            message = alert['message']
            if isinstance(message, list):
                if len(message) > 1:
                    message = 'Message:\n' + '\n'.join([f" - {desc}" for desc in message])
                else:
                    message = f"Message: {message[0]}"
            elif isinstance(message, dict):
                if len(message) > 1:
                    message = 'Message:\n' + '\n'.join([f" - {key.capitalize()}: {value}" for key, value in message.items()])
                else:
                    key, value = next(iter(message.items()))
                    message = f"Message: {value}"
            else:
                message = False
        else:
            message = False

        if message:
            msg = f"\n{message}"
        else:
            msg = ""

        if "{{ value }}" in msg or "{{ unit }}" in msg:
            msg = msg.replace("{{ value }}", str(value_metric)).replace("{{ unit }}", str(unit))
        
        final_msg = f"{static_msg}Severity: {severity}{msg}"
        final_msgs.append((final_msg, send_msg, telegram_bot_id, telegram_chat_id, telegram_topic_id))
    return final_msgs

# ------------------------------------------------------------------ alert state, in memory per loop
# The state is ONE document holding every entry. It used to be read and written back for every
# single series (2000 series => ~3000 full reads + 3000 full writes per loop, 100s on a laptop,
# far worse against a remote MongoDB). run_alertmanager() now loads it once (state_begin) and
# writes it once at the end (state_end); everything in between works on the dict below.
_STATE = {"active": False, "data": [], "index": {}, "dirty": False}


def state_begin():
    data = read_db(DB_FILE_PATH) or []
    _STATE.update(active=True, data=data, index={e["id"]: e for e in data}, dirty=False)


def state_end():
    """Persist once. Removed entries were dropped from the index only; filter them out here."""
    if _STATE["active"] and _STATE["dirty"]:
        write_db(DB_FILE_PATH, [e for e in _STATE["data"] if e["id"] in _STATE["index"]])
    _STATE.update(active=False, data=[], index={}, dirty=False)


def _state_check():
    if not _STATE["active"]:
        raise RuntimeError("alert state is not loaded; call state_begin() first")


def state_entries():
    _state_check()
    return [e for e in _STATE["data"] if e["id"] in _STATE["index"]]


def state_get(entry_id):
    _state_check()
    return _STATE["index"].get(entry_id)


def state_add(entry):
    _state_check()
    _STATE["data"].append(entry)
    _STATE["index"][entry["id"]] = entry
    _STATE["dirty"] = True


def state_remove(entry):
    _state_check()
    _STATE["index"].pop(entry["id"], None)
    _STATE["dirty"] = True


def state_touch():
    _STATE["dirty"] = True


def update_db(data_json, key, id, value_resend, value, rule_compare, static_msg=None, baseline=False):
    """Create or update the entry for this series; returns the previously stored band."""
    entry = state_get(id)
    get_entry_value = None

    if entry is not None:
        # Return previous stored band/value for this entry
        get_entry_value = entry.get('value')

        entry['key'] = key
        # Header used to render messages later (needed when the series disappears)
        if static_msg:
            entry['static_msg'] = static_msg

        # IMPORTANT:
        # - Before the first alert fires (entry['alert']==False), we can overwrite 'value' freely.
        # - After alerting (entry['alert']==True), 'value' represents the currently NOTIFIED band.
        #   Do NOT overwrite it when a new band appears; store candidate in 'pending_band' instead.
        if not entry.get('alert', False):
            # State changed while still counting towards verify => count again from scratch
            if value != entry.get('value'):
                entry['verify'] = 0
            entry['value'] = value
        else:
            if value == entry.get('value'):
                # stable on current band
                entry['value'] = value
            else:
                entry['pending_band'] = value

        # Resend counter increments only while alerting.
        if entry.get('resend', 1) == value_resend:
            entry['resend'] = 1
        else:
            if entry.get('alert', False):
                entry['resend'] = int(entry.get('resend', 1)) + 1
        state_touch()
    else:
        state_add({
            "key": key,
            "id": id,
            "data": data_json,
            "static_msg": static_msg,
            # Already bad at the first evaluation after startup: track it, never notify
            # unless it escalates to a worse band.
            "silenced": bool(baseline),
            "verify": 0,
            "resend": 1,
            "value": value,
            "old_value": [],
            "change": False,
            "compare": True,
            "alert": False,
            "count": 0,
            "timestamp": time.time(),
            # band-change verification fields
            "pending_band": None,
            "band_verify": 0,
            "recover_verify": 0,
            "recover_value": None
        })

    return get_entry_value


# Runtime store (events + loop heartbeat) for the web UI; set in __main__
STORE = None


def record_event(kind, entry, text):
    """Append one event (every message sent, plus silenced firings) for the web UI."""
    if STORE is None:
        return
    try:
        lines = text.splitlines()
        sev = next((l[len("Severity: "):] for l in lines if l.startswith("Severity: ")), "")
        msg = next((l[len("Message: "):] for l in lines if l.startswith("Message: ")), "")
        d = (entry or {}).get("data") or {}
        labels = {k: v for k, v in d.items() if k not in ("metric_name", "rule_key", "__name__")}
        STORE.append_event({
            "kind": kind, "severity": sev, "message": msg,
            "title": lines[0].strip("- ").strip() if lines else "",
            "rule_key": d.get("rule_key") or d.get("metric_name"), "group": d.get("group_name"),
            "labels": labels, "id": (entry or {}).get("id"), "value": (entry or {}).get("value"),
            "since": (entry or {}).get("timestamp"),
        })
    except Exception as e:
        _log("error", f"event record error: {e}")


def _msg_parts(text):
    """(title, severity, message, labels-as-one-line) from a rendered Telegram text."""
    lines = text.splitlines()
    title = lines[0].strip("- ").strip() if lines else ""
    sev = next((l[len("Severity: "):] for l in lines if l.startswith("Severity: ")), "")
    msg = next((l[len("Message: "):] for l in lines if l.startswith("Message: ")), "")
    skip = ("Severity: ", "Message: ", "Contacts: ", "Duration: ", "Note: ")
    labels = ", ".join(l.split(": ", 1)[1] if ": " in l else l for l in lines[1:] if not l.startswith(skip))
    return title, sev, msg, labels


def _send_all(final_msgs, value_contacts, value_verify, what, log_msg, entry=None, decorate=None):
    """Send every rendered message of an alert event (or hand it to the loop outbox)."""
    for final_msg, send_msg, telegram_bot_id, telegram_chat_id, telegram_topic_id in final_msgs:
        if not send_msg:
            continue
        if decorate:
            final_msg = decorate(final_msg, entry)
        if value_contacts:
            final_msg = f"{final_msg}\nContacts: {value_contacts}"
        title, sev, msg, labels = _msg_parts(final_msg)

        # Silences: tracked, not sent. A RESOLVED is also withheld when the alert itself was
        # never announced (quiet), so nobody gets a "resolved" for a problem they never saw.
        # Pairing rule: a RESOLVED is only sent for an alert that was announced, and an alert
        # is only announced once per episode. `announced` tracks the first message of the
        # episode (alert / flapping / flap-muted); band changes and reminders never set it.
        sil = active_silence(entry) if what != "RESOLVED" else None
        if (not sil and entry is not None and what in ("band-change", "improving", "resend", "reminder")
                and entry.get("announced") is False):
            # nothing was announced for this episode yet (startup silence, or a silence that has
            # just ended): this message opens it, so it counts as the alert
            what = "alert"
        initial = what in ("alert", "flapping", "flap-muted")
        unannounced = (what == "RESOLVED" and entry is not None
                       and not entry.get("announced", not entry.get("quiet")))
        if sil or unannounced:
            if entry is not None and initial:
                entry["announced"] = False
                entry["quiet"] = True
                state_touch()
            why = f"silence '{sil['id']}' {sil['reason']}".strip() if sil else "alert was never announced"
            logger.log_info(f"[muted] {what} {title} [{labels}] {sev}: {msg} — {why}")
            record_event("muted", entry, final_msg)
            continue
        if entry is not None:
            if initial:
                entry["announced"] = True
                entry["quiet"] = False
            if what != "RESOLVED":
                entry["notified_at"] = time.time()
            state_touch()

        logger.log_info(f"[send] {what} {title} [{labels}] {sev}: {msg}")
        if debug:
            logger.log_info(f"[{DB_FILE_PATH}] {final_msg}")
        record_event(what, entry, final_msg)
        item = {"what": what, "title": title, "severity": sev, "message": msg, "labels": labels,
                "text": final_msg, "bot": telegram_bot_id, "chat": telegram_chat_id, "topic": telegram_topic_id,
                "verify": value_verify, "rule_key": rule_key_of((entry or {}).get("data") or {}) or title}
        if OUTBOX is not None:
            OUTBOX.append(item)
        else:
            telegram(final_msg, value_verify, True, telegram_bot_id, telegram_chat_id, telegram_topic_id)


DIGEST_LABEL = {"alert": "alerting", "RESOLVED": "resolved", "band-change": "changed band",
                "improving": "improving", "flapping": "flapping", "resend": "still alerting"}


def flush_outbox():
    """Send the loop's messages; a rule that produced more than DIGEST_THRESHOLD messages of the
    same kind/severity gets ONE digest instead of a message per series (46 ports down = 1 msg)."""
    global OUTBOX
    items, OUTBOX = (OUTBOX or []), None
    groups = {}
    for it in items:
        groups.setdefault((it["rule_key"], it["what"], it["severity"], it["bot"], it["chat"], it["topic"]), []).append(it)
    for (rule_key, what, sev, bot, chat, topic), lst in groups.items():
        if DIGEST_THRESHOLD and len(lst) > DIGEST_THRESHOLD:
            title = lst[0]["title"]
            body = [f"---- {title} ----", f"Severity: {sev}",
                    f"Message: {len(lst)} series {DIGEST_LABEL.get(what, what)} (digest, one message instead of {len(lst)})"]
            for it in lst[:DIGEST_MAX_ITEMS]:
                body.append(f" - {it['labels']} · {it['message']}" if it["labels"] else f" - {it['message']}")
            if len(lst) > DIGEST_MAX_ITEMS:
                body.append(f" … and {len(lst) - DIGEST_MAX_ITEMS} more")
            contacts = next((l for l in lst[0]["text"].splitlines() if l.startswith("Contacts: ")), None)
            if contacts:
                body.append(contacts)
            logger.log_info(f"[digest] {what} {title}: {len(lst)} messages merged into one")
            telegram("\n".join(body), lst[0]["verify"], True, bot, chat, topic)
        else:
            for it in lst:
                telegram(it["text"], it["verify"], True, bot, chat, topic)


def main(data_json, key, id, value_metric, value_resend, get_value_of_compare, compare, value_verify, rule_compare, static_msg, value_alerts, value_contacts, unit, duration, absent=False, baseline=False, notify_band_change="up_only", repeat_seconds=0):
    """Evaluate one metric sample against the stored alert state.

    absent=True means the datasource answered but no longer returns this series
    (e.g. the query has a threshold filter, a target was removed). It is handled as a
    recovered sample: RESOLVED is sent after `verify` consecutive absences.
    """
    global debug
    log_msg = static_msg.replace("\n", " ") + f'[{value_metric}]'

    def add_duration_and_contacts(final_msg, entry):
        if duration:
            final_msg = f"{final_msg}\nDuration: {duration_calculator(entry['timestamp'])}"
        if absent:
            final_msg = f"{final_msg}\nNote: metric is no longer returned by the datasource"
        return final_msg

    now = time.time()
    if compare:
        # A series that fails again shortly after RESOLVED is reopened, not created: the
        # closed entry (kept for flapping.window_seconds) carries the reopen counter.
        entry = state_get(id)
        if entry is not None and entry.get('closed'):
            muted_until = entry.get('flap_muted_until') or 0
            within = (now - (entry.get('closed_at') or 0)) <= FLAP_WINDOW
            if muted_until and now > muted_until:
                flaps, muted_until = 0, 0          # mute period over: start counting afresh
            else:
                flaps = (entry.get('flaps') or 0) + 1 if within else 0
            had_pending = bool(entry.get('pending_resolved'))
            entry.update(closed=False, closed_at=None, alert=False, verify=0, count=0, compare=True,
                         old_value=[], pending_band=None, band_verify=0, recover_verify=0, recover_value=None,
                         resend=1, silenced=False, timestamp=now, flaps=flaps, flap_muted_until=muted_until,
                         value=get_value_of_compare, pending_resolved=None, pending_resolved_ctx=None,
                         announced=had_pending)   # deferred resolve never sent = episode still announced
            if debug:
                logger.log_info(f"[{DB_FILE_PATH}] Reopened after close ({'flap ' + str(flaps) if flaps else 'new episode'}). [{log_msg}]")
        update_db(data_json, key, id, value_resend, get_value_of_compare, rule_compare, static_msg, baseline)
        alerts = [alert for alert in value_alerts if alert['compare']]
        final_msgs = msg_render(alerts, value_metric, unit, static_msg)
        entry = state_get(id)
        if entry is None:
            return
        state_touch()
        muted = (entry.get('flap_muted_until') or 0) > now

        entry['count'] += 1
        entry['verify'] += 1

        # Case 1: verify reached => first notification
        if entry['compare'] and entry['verify'] == value_verify and not entry['alert']:
            if debug:
                logger.log_info(f"[{DB_FILE_PATH}] Case 1: [{log_msg}], verify {entry['verify']}/{value_verify}")
            entry['alert'] = True
            entry['old_value'] = [get_value_of_compare]
            if entry.get('silenced'):
                if debug:
                    logger.log_info(f"[{DB_FILE_PATH}] Silenced (already bad at startup), no message. [{log_msg}]")
                record_event("silenced", entry, final_msgs[0][0] if final_msgs else static_msg)
                return
            if entry.get('announced') and entry.get('flaps'):
                # reopened while its previous RESOLVED was still deferred: for the receiver the
                # episode never ended, so no new alert (pairing rule)
                logger.log_info(f"[flap-muted] still the same episode, no new alert. [{log_msg}]")
                return
            flaps = entry.get('flaps') or 0
            if flaps and FLAP_WINDOW:
                if muted:
                    logger.log_info(f"[flap-muted] {log_msg} (reopen {flaps}, muted until {time.strftime('%H:%M:%S', time.localtime(entry['flap_muted_until']))})")
                    return
                if flaps >= FLAP_MAX:
                    # Too many reopens inside the window: one notice, then quiet for FLAP_MUTE
                    entry['flap_muted_until'] = now + FLAP_MUTE

                    def mute_label(msg, e, n=flaps):
                        lines = msg.split("\n")
                        for i in range(len(lines) - 1, -1, -1):
                            if lines[i].startswith("Severity: "):
                                lines[i] = f"Severity: Flapping ⏸ muted for {FLAP_MUTE // 60} min ({n} reopens in {FLAP_WINDOW // 60} min)"
                                break
                        return "\n".join(lines)
                    _send_all(final_msgs, value_contacts, value_verify, "flap-muted", log_msg, entry=entry, decorate=mute_label)
                    return

                def flap_label(msg, e, n=flaps):
                    lines = msg.split("\n")
                    for i in range(len(lines) - 1, -1, -1):
                        if lines[i].startswith("Severity: "):
                            lines[i] = f"Severity: Flapping 🔁 ({n} reopens in {FLAP_WINDOW // 60} min) · {lines[i][len('Severity: '):]}"
                            break
                    return "\n".join(lines)
                _send_all(final_msgs, value_contacts, value_verify, "flapping", log_msg, entry=entry, decorate=flap_label)
                return
            _send_all(final_msgs, value_contacts, value_verify, "alert", log_msg, entry=entry)
            return

        # Reminder (repeat: 6h / 1d ...): an alert still open and unchanged is re-announced, labelled
        # as a reminder. Not while silenced, muted for flapping, or never announced.
        if (repeat_seconds and entry.get('alert') and entry.get('compare', True) and not entry.get('silenced')
                and entry.get('announced', not entry.get('quiet')) and not muted
                and now - (entry.get('notified_at') or entry.get('timestamp') or now) >= repeat_seconds):
            since = entry.get('timestamp') or now

            def reminder_label(msg, e, since=since):
                lines = msg.split("\n")
                for i in range(len(lines) - 1, -1, -1):
                    if lines[i].startswith("Severity: "):
                        lines[i] = f"Severity: Reminder 🔔 (still alerting after {duration_calculator(since)}) · {lines[i][len('Severity: '):]}"
                        break
                return "\n".join(lines)
            _send_all(final_msgs, value_contacts, value_verify, "reminder", log_msg, entry=entry, decorate=reminder_label)
            return

        # Case 2: periodic resend while alerting (resend > 0, counted in loops; `repeat` is preferred)
        if entry['compare'] and entry['resend'] == value_resend and not entry.get('silenced') and not muted:
            if debug:
                logger.log_info(f"[{DB_FILE_PATH}] Case 2: [{log_msg}], resend {entry['resend']}")
            entry['resend'] = 1
            entry['old_value'] = [get_value_of_compare]
            _send_all(final_msgs, value_contacts, value_verify, "resend", log_msg, entry=entry)
            return

        # If we were in recovery verification (compare=False) but metric is alerting again,
        # cancel recovery state to avoid duplicate alerts when it returns to the same band.
        if entry.get('alert', False) and entry.get('compare', True) is False:
            entry['compare'] = True
            entry['recover_verify'] = 0
            entry['recover_value'] = None
            # If it's back to the current notified band, drop any pending band and do not notify again.
            if get_value_of_compare == entry.get('value'):
                entry['pending_band'] = None
                entry['band_verify'] = 0
                return

        # Band change handling. entry['value'] is the currently NOTIFIED band; a new band must be
        # stable for value_verify consecutive loops before anything happens.
        if entry.get('compare', True) and entry.get('alert', False):
            current_band = entry.get('value')
            new_band = get_value_of_compare

            # If we reverted back to current band, drop any pending candidate (treat as never existed)
            if entry.get('pending_band') is not None and new_band == current_band:
                if debug:
                    logger.log_info(f"[{DB_FILE_PATH}] Drop pending band (revert). [{log_msg}] pending={entry.get('pending_band')} current={current_band}")
                entry['pending_band'] = None
                entry['band_verify'] = 0

            if new_band != current_band:
                # Candidate changed mid-way => reset verification
                if entry.get('pending_band') != new_band:
                    entry['pending_band'] = new_band
                    entry['band_verify'] = 1
                else:
                    entry['band_verify'] = int(entry.get('band_verify', 0)) + 1

                if debug:
                    logger.log_info(f"[{DB_FILE_PATH}] Band verify {entry['band_verify']}/{value_verify}. [{log_msg}] current={current_band} candidate={entry.get('pending_band')}")

                if entry['band_verify'] >= value_verify:
                    # Confirm band change => promote candidate to current band
                    entry['value'] = entry.get('pending_band')
                    entry['pending_band'] = None
                    entry['band_verify'] = 0
                    entry['resend'] = 1

                    worse = band_is_worse(rule_compare, current_band, entry['value'])
                    if entry.get('silenced'):
                        # A silenced condition only becomes visible when it gets WORSE.
                        if not worse:
                            if debug:
                                logger.log_info(f"[{DB_FILE_PATH}] Silenced band change (not worse), no message. [{log_msg}]")
                            return
                        entry['silenced'] = False
                        entry['announced'] = False   # this escalation is the first message of the episode
                    elif not worse and notify_band_change not in ("both", "improving"):
                        # De-escalation (86% -> 76% with bands 75/80/90): the situation is
                        # improving, a "Warning: 76%" would read as a new problem. Track the
                        # new band silently; RESOLVED still goes out when it leaves all bands.
                        if debug:
                            logger.log_info(f"[{DB_FILE_PATH}] Band de-escalation, no message (notify_band_change=up_only). [{log_msg}]")
                        return

                    if debug:
                        logger.log_info(f"[{DB_FILE_PATH}] Band change confirmed -> notify. [{log_msg}] new_band={entry['value']}")
                    if muted:
                        logger.log_info(f"[flap-muted] band change not sent. [{log_msg}]")
                        return
                    if not worse and notify_band_change == "improving":
                        # notify_band_change=improving: de-escalation is sent, but labelled as an
                        # improvement so "Warning: 76%" is not read as a new problem.
                        def improving_label(msg, e, old=current_band, new=entry['value']):
                            sym = {">=": "≥", "<=": "≤"}.get(rule_compare, rule_compare)
                            arrow = "⬇️" if rule_compare in (">", ">=") else "⬆️"
                            lines = msg.split("\n")
                            for i in range(len(lines) - 1, -1, -1):
                                if lines[i].startswith("Severity: "):
                                    lines[i] = f"Severity: Improving {arrow} (was {sym} {old} → now {sym} {new})"
                                    break
                            return "\n".join(lines)
                        _send_all(final_msgs, value_contacts, value_verify, "improving", log_msg,
                                  entry=entry, decorate=improving_label)
                        return
                    _send_all(final_msgs, value_contacts, value_verify, "band-change", log_msg, entry=entry)
                    return
            else:
                # stable on current band
                entry['pending_band'] = None
                entry['band_verify'] = 0

        if not entry['compare']:
            if debug:
                logger.log_info(f"[{DB_FILE_PATH}] Case 5: [{log_msg}]")
            entry['compare'] = True
            entry['verify'] = 1
            entry['change'] = value_metric not in entry['old_value']
        return

    # compare == False path (recovered/normal):
    # IMPORTANT invariant:
    #   - If WARNING/ERROR was never fired (entry['alert']==False) => do NOT send RESOLVED.
    #   - RESOLVED is only sent after an ALERT has been fired before.
    entry = state_get(id)
    if entry is None:
        return
    if entry.get('closed'):
        return          # already resolved; kept only for the flapping window

    # No previous WARNING/ERROR fired => remove state and exit silently
    if not entry.get('alert', False):
        if debug:
            logger.log_info(f"[{DB_FILE_PATH}] Recover without prior alert -> drop state. [{log_msg}]")
        state_remove(entry)
        return

    # We had an alert before; now start/continue recovery verification.
    # The first recovered sample counts as 1, so verify=1 resolves immediately.
    if entry.get('compare', True) is True:
        entry['compare'] = False
        entry['recover_verify'] = 1
    else:
        entry['recover_verify'] = int(entry.get('recover_verify', 0)) + 1
    entry['recover_value'] = value_metric
    state_touch()

    if debug:
        logger.log_info(f"[{DB_FILE_PATH}] Recovery verify={entry['recover_verify']}/{value_verify}. [{log_msg}]")

    if entry['recover_verify'] >= value_verify:
        # Recovery confirmed => send RESOLVED. The entry is kept as "closed" for the flapping
        # window so a quick re-failure is recognised as a reopen (purged after the window).
        if entry.get('silenced') or not FLAP_WINDOW:
            state_remove(entry)
        else:
            entry.update(closed=True, closed_at=now, alert=False, compare=True, recover_verify=0,
                         pending_band=None, band_verify=0, verify=0)
            state_touch()
        if entry.get('silenced'):
            # Nobody was told about it, so there is nothing to resolve
            if debug:
                logger.log_info(f"[{DB_FILE_PATH}] Silenced entry recovered, no RESOLVED. [{log_msg}]")
            return
        alerts = [alert for alert in value_alerts if not alert['compare']]
        final_msgs = msg_render(alerts, value_metric, unit, static_msg)
        if (entry.get('flap_muted_until') or 0) > now:
            # Muted for flapping: the RESOLVED is DEFERRED (sent when the mute ends if the series
            # is still fine), never dropped - otherwise the next failure would be a 2nd Warning.
            entry['pending_resolved'] = [[add_duration_and_contacts(m[0], entry), m[1], m[2], m[3], m[4]] for m in final_msgs]
            entry['pending_resolved_ctx'] = [value_contacts, value_verify, log_msg]
            state_touch()
            logger.log_info(f"[flap-muted] RESOLVED deferred until the mute ends. [{log_msg}]")
            return
        _send_all(final_msgs, value_contacts, value_verify, "RESOLVED", log_msg,
                  entry=entry, decorate=add_duration_and_contacts)


def find_nearest_numbers(lst, value):
    greater = None
    greater_equal = None
    smaller = None
    smaller_equal = None

    for num in lst:
        if num > value and (greater is None or num < greater):
            greater = num
        if num >= value and (greater_equal is None or num < greater_equal):
            greater_equal = num
        if num < value and (smaller is None or num > smaller):
            smaller = num
        if num <= value and (smaller_equal is None or num > smaller_equal):
            smaller_equal = num

    return greater, greater_equal, smaller, smaller_equal

def get_threshold_values(data, value_metric, rule_compare, rule_metricname, metric_labels_output, metric_labels_id, value_resend, value_verify, value_contacts, value_get_unit, get_value_of_compare, rule_title, rule_values, value_alerts, rule_values_threshold_info, duration, unit=None, baseline=False, notify_band_change="up_only", rule_opts=None):
    rule_opts = rule_opts or {}
    if get_value_of_compare is not None:
        if rule_compare in ["<", "<=", ">", ">="]:
            compare = compare_values(value_metric, get_value_of_compare, rule_compare)
            # Look up the unit for the matched threshold band.
            # Guard against a missing match so a malformed config cannot crash the loop.
            _unit_item = next((item for item in value_get_unit if get_value_of_compare in item), None)
            unit = _unit_item[get_value_of_compare] if _unit_item else None

        if rule_compare in ["!="]:
                # NOTE:
                #   For '!=' we treat threshold_warn as the set of "bad" states that should raise alerts.
                #   Any other value is considered OK/Resolved.
                #   This keeps existing '==' behavior untouched and only fixes '!=' unit/compare mapping.
                def _to_value_key(x):
                    try:
                        if isinstance(x, (int, float)):
                            if abs(x - round(x)) < 1e-9:
                                return int(round(x))
                            return float(x)
                    except Exception:
                        pass
                    return x

                v_key = _to_value_key(value_metric)

                warn_map = {}
                for d in (rule_values.get('threshold_warn', []) or []):
                    if isinstance(d, dict):
                        for k, v in d.items():
                            warn_map[_to_value_key(k)] = v

                info_map = {}
                for d in (rule_values.get('threshold_info', []) or []):
                    if isinstance(d, dict):
                        for k, v in d.items():
                            info_map[_to_value_key(k)] = v

                if v_key in warn_map:
                    compare = True
                    get_value_of_compare = v_key
                    unit = warn_map[v_key]
                else:
                    compare = False
                    get_value_of_compare = v_key
                    if v_key in info_map:
                        unit = info_map[v_key]
                    else:
                        if 'threshold_unit' in rule_values and rule_values['threshold_unit']:
                            unit = rule_values['threshold_unit'][0].get('unit')
                        else:
                            unit = "Null"

        if rule_compare in ["=="]:
            found = False
            for num in get_value_of_compare:
                if num == value_metric:
                    found = True
                    break
            if found:
                compare = True
                get_value_of_compare = value_metric
            else:
                compare = False
                get_value_of_compare = None

            for threshold in rule_values.values():
                if not isinstance(threshold, list):
                    continue          # flags such as state_fallback
                for item in threshold:
                    if value_metric in item:
                        unit = item[value_metric]
                        break
                else:
                    get_value_of_compare = value_metric
                    if rule_values_threshold_info is not None:
                        for item in rule_values_threshold_info:
                            if value_metric in item:
                                unit = item[value_metric]
                                if unit == None:
                                    if 'threshold_unit' in rule_values:
                                        unit = rule_values['threshold_unit'][0]['unit']
                                    else:
                                        unit = "Null"
                                    break
                                break
                    else:
                        if 'threshold_unit' in rule_values:
                            unit = rule_values['threshold_unit'][0]['unit']
                        else:
                            unit = "Null"

                if unit:
                    break
    else:
        compare = False
        if 'threshold_unit' in rule_values:
            unit = rule_values['threshold_unit'][0]['unit']
        else:
            unit = "Null"

    if unit == None:
        if 'threshold_unit' in rule_values:
            unit = rule_values['threshold_unit'][0]['unit']
        else:
            unit = "Null"

    # v2 state rules: a value without a name (e.g. HTTP 302 not listed in `states`) shows the
    # value itself instead of "Null"
    if unit in (None, "Null") and rule_values.get("state_fallback"):
        unit = str(int(value_metric)) if float(value_metric).is_integer() else str(value_metric)

    if metric_labels_output == "":
        static_msg = f"{rule_title}\n"
        id_static_msg = f"{rule_title}\nQuery: {rule_metricname}\n"
    else:
        static_msg = f"{rule_title}\n{metric_labels_output}\n"
        id_static_msg = f"{rule_title}\nQuery: {rule_metricname}\n{metric_labels_id}\n"

    rule_opts = rule_opts or {}
    json_metric_name = {
        "metric_name": rule_metricname,
        # v2 rules: "<title>#<n>" (overrides split one rule into several internal ones)
        "rule_key": rule_opts.get("rule_key") or rule_metricname,
    }

    # v2 rules carry one firing alert per severity; keep the one for the current band
    # (plus the resolved alert, which has no level).
    levels_map = rule_opts.get("levels_map") or {}
    if levels_map:
        level = _level_for(levels_map, get_value_of_compare)
        value_alerts = [a for a in value_alerts if a.get("level") in (None, level)]

    data.update(json_metric_name)
    id = text_to_base64(f"{id_static_msg}\n")
    key = text_to_base64(f"{id}{get_value_of_compare}")
    main(data, key, id, round(value_metric), value_resend, get_value_of_compare, compare, value_verify, rule_compare, static_msg, value_alerts, value_contacts, unit, duration, baseline=baseline, notify_band_change=notify_band_change, repeat_seconds=int(rule_opts.get("repeat") or 0))
    return id


def rule_key_of(entry_data):
    """Key that ties a stored entry to its rule (v2: title#n, old format: the query)."""
    return entry_data.get("rule_key") or entry_data.get("metric_name")


def absent_unit(rule_values):
    """Unit shown in a RESOLVED message when the series itself is gone."""
    tu = rule_values.get('threshold_unit') or []
    if tu and isinstance(tu[0], dict) and tu[0].get('unit') is not None:
        return tu[0]['unit']
    return ABSENT_VALUE


def process_absent_entries(rule_metricname, group_name, seen_ids, rule_compare, rule_values,
                           value_resend, value_verify, value_contacts, value_alerts, duration,
                           rule_key=None):
    """Handle stored entries of this rule/group whose series was NOT in the last answer.

    Only called when the datasource answered successfully, so "missing" really means
    the query no longer returns that series (threshold filter in the query, target or
    OSD removed...). Each missing loop counts as a recovered sample, so RESOLVED goes
    out after `verify` loops and pending (never alerted) entries are dropped.
    """
    unit = absent_unit(rule_values)
    # Resolved alerts carry no level; a v2 rule's firing alerts do and are not needed here.
    value_alerts = [a for a in value_alerts if a.get("level") is None]
    rule_key = rule_key or rule_metricname
    for entry in state_entries():
        d = entry.get('data') or {}
        if rule_key_of(d) != rule_key or str(d.get('group_name')) != str(group_name):
            continue
        if entry['id'] in seen_ids or entry.get('closed'):
            continue
        static_msg = entry.get('static_msg')
        if not static_msg:
            labels = {k: v for k, v in d.items() if k != 'metric_name'}
            static_msg = f"---- {entry.get('title', 'Alert')} ----\n{format_metric_labels(labels)}\n"
        if debug:
            logger.log_info(f"[{DB_FILE_PATH}] Series absent for [{static_msg.replace(chr(10), ' ')}]")
        main(d, entry['key'], entry['id'], ABSENT_VALUE, value_resend, None, False, value_verify,
             rule_compare, static_msg, value_alerts, value_contacts, unit, duration, absent=True)

def process_rule_for_datasource(
    datasource_url,
    final_results,
    rule_datasource,
    rule_metricname,
    rule_compare,
    rule_title,
    rule_values,
    rule_values_threshold_warn,
    rule_values_threshold_info,
    value_remove_label,
    value_resend,
    value_verify,
    value_contacts,
    value_alerts,
    duration,
    logger,
    group_name=None,
    value_rename_label=None,
    debug=False,
    baseline=False,
    notify_band_change="up_only",
    rule_opts=None,
):
    seen_ids = set()
    try:
        any_processed = False
        for metric_result in final_results:
            # Build internal metric labels used for DB key/id (ensures uniqueness across datasource groups)
            raw_metric = metric_result.get("metric", {}) or {}
            # v2 overrides: this internal rule only owns the series its match/exclude selects
            if raw_metric.get("__name__") != "datasource_status" and not _series_selected(raw_metric, rule_opts):
                continue
            metric_for_id = dict(raw_metric)

            # Inject datasource group name for uniqueness across clusters/groups
            if group_name is not None and "group_name" not in metric_for_id:
                metric_for_id["group_name"] = str(group_name)

            # Apply remove_label for evaluation/key/id (but always keep group_name for uniqueness).
            # Labels listed in remove_label that are absent are simply ignored (no error).
            metric_for_id = {k: v for k, v in metric_for_id.items() if k not in value_remove_label}
            if group_name is not None:
                metric_for_id["group_name"] = str(group_name)

            # Output labels (apply rename_label mapping AFTER key/id is built)
            output_labels = dict(metric_for_id)
            if isinstance(value_rename_label, dict) and value_rename_label:
                for src, dst in value_rename_label.items():
                    if not isinstance(src, str) or not isinstance(dst, str):
                        continue
                    if src in output_labels:
                        if dst not in output_labels:
                            output_labels[dst] = output_labels[src]
                        output_labels.pop(src, None)

            # Persisted data and matching should use metric_for_id (includes group_name)
            data = metric_for_id

            metric_labels_output = format_metric_labels(dict(output_labels))  # for telegram/display
            metric_labels_id = format_metric_labels(dict(metric_for_id))      # for id/key uniqueness
            # Skip synthetic reachability metric for non-datasource_status rules.
            # Otherwise every rule would evaluate datasource_status and may create noisy alerts.
            if data.get("__name__") == "datasource_status" and rule_metricname != "datasource_status":
                continue

            any_processed = True

            # NOTE: metric_labels_output is already built above from output_labels
            # (which has rename_label applied). Do NOT overwrite it from metric_for_id,
            # otherwise rename_label would never reach the displayed message.
            value_metric = float(metric_result["value"][1])

            # ✅ FIX: threshold_info should come from rule_values_threshold_info
            value_threshold_info = rule_values_threshold_info or []

            value_get_unit = rule_values_threshold_warn + value_threshold_info

            get_threshold_warn = [list(threshold.keys())[0] for threshold in rule_values_threshold_warn]
            greater, greater_equal, smaller, smaller_equal = find_nearest_numbers(get_threshold_warn, value_metric)

            if rule_compare == ">":
                get_value_of_compare = smaller
            elif rule_compare == ">=":
                get_value_of_compare = smaller_equal
            elif rule_compare == "<":
                get_value_of_compare = greater
            elif rule_compare == "<=":
                get_value_of_compare = greater_equal
            elif rule_compare in ("==", "!="):
                get_value_of_compare = get_threshold_warn
            else:
                get_value_of_compare = []

            seen_ids.add(get_threshold_values(
                data,
                value_metric,
                rule_compare,
                rule_metricname,
                metric_labels_output,
                metric_labels_id,
                value_resend,
                value_verify,
                value_contacts,
                value_get_unit,
                get_value_of_compare,
                rule_title,
                rule_values,
                value_alerts,
                rule_values_threshold_info,
                duration,
                baseline=baseline,
                notify_band_change=notify_band_change,
                rule_opts=rule_opts
            ))

        if (not any_processed) and rule_metricname != "datasource_status":
            if debug:
                logger.log_info(
                    f"Datasource [{rule_datasource}] no series for '{rule_title.strip('- ')}' from {datasource_url}"
                )

    except requests.exceptions.Timeout:
        if debug:
            logger.log_error(f"Timeout error fetching metrics from {datasource_url} for {rule_metricname}")
    return seen_ids

def prune_stale_entries(rules, datasources):
    """Drop persisted entries that belong to rules/groups no longer in the config.

    State now survives restarts (so existing alerts are not re-sent after every
    restart). An entry's id embeds the rule query, so a changed query, a removed rule
    or a removed datasource group would otherwise leave it in the DB forever.
    """
    queries = {r.get("_key") or r["query"] for r in rules if r.get("enable", False)}
    prom_cfg = (datasources.get("prometheus") if isinstance(datasources, dict) else None)
    if isinstance(prom_cfg, list):
        groups = {"DEFAULT"}
    elif isinstance(prom_cfg, dict):
        groups = {str(g) for g in prom_cfg.keys()}
    else:
        groups = set()

    data = read_db(DB_FILE_PATH)
    keep = []
    for entry in data:
        d = entry.get("data") or {}
        if rule_key_of(d) in queries and str(d.get("group_name")) in groups:
            keep.append(entry)
    if len(keep) != len(data):
        write_db(DB_FILE_PATH, keep)
    return len(data) - len(keep)


def make_default_result(
    value="0",
    description="Datasource status",
    extra_labels=None
):
    ts = time.time()  # float giây từ epoch
    metric = {
        "__name__": "datasource_status",
        "description": description,
    }
    if extra_labels:
        metric.update(extra_labels)
    return [{
        "metric": metric,
        "value": [ts, str(value)]
    }]


def _fetch_prometheus_once(group_name, endpoint, query, timeout=5):
    """Fetch data from a Prometheus datasource endpoint.

    Safe for worker threads (no DB access).
    Adds a synthetic 'datasource_status' metric for reachability checks.

    Returns (ok, group, endpoint, url, results):
      ok=True  -> answered, results = series + datasource_status=1
      ok=False -> unreachable/5xx,   results = datasource_status=0
      ok=None  -> datasource is fine but REJECTED the query (bad PromQL, 4xx);
                  results = error text. Must not be counted as datasource down.
    """
    datasource_url = f"http://{endpoint}/api/v1/query"
    try:
        resp = requests.get(
            datasource_url,
            params={"query": query},
            timeout=timeout,
            proxies=(datasource_proxies if datasource_proxy_enable else None),
        )

        if 400 <= resp.status_code < 500:
            try:
                err = resp.json().get("error", resp.text)
            except Exception:
                err = resp.text
            return None, group_name, endpoint, datasource_url, f"HTTP {resp.status_code}: {err}"

        resp.raise_for_status()
        payload = resp.json()
        results = payload.get("data", {}).get("result", [])

        # Mark datasource as reachable
        results.extend(make_default_result(
            value="1",
            extra_labels={"datasource": endpoint, "group": group_name}
        ))
        return True, group_name, endpoint, datasource_url, results

    except Exception:
        # Mark datasource as unreachable
        results = make_default_result(
            value="0",
            extra_labels={"datasource": endpoint, "group": group_name}
        )
        return False, group_name, endpoint, datasource_url, results


def _prepare_rule(rule, silence_default, band_change_default):
    """Flatten one (internal) rule into the values the evaluation needs."""
    rp = {
        "rule": rule,
        "query": rule["query"],
        "title": f"---- {rule['title']} ----",
        "compare": rule["compare"],
        "values": rule["values"],
        "verify": rule["msg"]["verify"],
        "resend": rule["msg"]["resend"],
        "alerts": rule["alerts"],
        "silence_existing": bool(rule["msg"].get("silence_existing", silence_default)),
        "notify_band_change": str(rule["msg"].get("notify_band_change", band_change_default)).lower(),
        "key": rule.get("_key") or rule["query"],
    }
    # v2 rule extras (empty for old-format rules)
    try:
        repeat = rulefmt.parse_duration(rule["msg"].get("repeat"))
    except rulefmt.RuleError:
        repeat = 0
    rp["opts"] = {
        "repeat": repeat,
        "rule_key": rp["key"],
        "levels_map": rule.get("levels_map") or {},
        "series_match": rule.get("series_match"),
        "series_exclude": rule.get("series_exclude"),
    }
    try:
        rp["contacts"] = ", ".join(rule["msg"]["contacts"])
    except Exception:
        rp["contacts"] = None

    # Labels to remove from the metric before building key/id and display.
    # Preferred key: 'remove_label'. Legacy alias 'exclude' is still accepted.
    remove = rule.get("msg", {}).get("remove_label", None)
    if remove is None:
        remove = rule.get("msg", {}).get("exclude", [])
    rp["remove_label"] = remove if isinstance(remove, list) else []

    # rename_label: mapping {src: dst} or list of single-key mappings; display only.
    rename = rule.get("msg", {}).get("rename_label", None)
    if rename is None:
        rename = rule.get("msg", {}).get("rename_lable", None)  # legacy typo alias
    rename_map = {}
    if isinstance(rename, dict):
        rename_map = rename
    elif isinstance(rename, list):
        for it in rename:
            if isinstance(it, dict):
                rename_map.update(it)
    rp["rename_label"] = rename_map

    rp["threshold_warn"] = rp["values"].get("threshold_warn", [])
    rp["threshold_info"] = rp["values"].get("threshold_info", None)
    return rp


def run_alertmanager(datasources, rules, duration):
    """Run one evaluation loop.

    1. Pick the active endpoint(s) of every datasource group (health cache).
    2. Fetch EVERY (endpoint, query) pair of every rule in one thread pool, deduplicated.
    3. Load the alert state once, evaluate all rules on the in-memory state, write it once.
    Telegram messages are queued to sender threads; nothing here waits on the network
    except the fetches themselves.
    """
    logger = Logger()

    # Policy defaults (override via YAML: default.datasource_policy)
    policy = (config.get("default", {}) or {}).get("datasource_policy", {}) or {}
    active_per_group = int(policy.get("active_per_group", 1))
    timeout_seconds = int(policy.get("timeout_seconds", 2))
    fail_threshold = int(policy.get("fail_threshold", 1))
    cooldown_seconds = int(policy.get("cooldown_seconds", 300))
    max_workers = int(policy.get("max_workers", 16))

    # Startup policy: silence conditions that are already bad at the first evaluation
    # (global default, per-rule override in rule.msg.silence_existing)
    startup_cfg = (config.get("default", {}) or {}).get("startup", {}) or {}
    silence_default = bool(startup_cfg.get("silence_existing", True))

    # Band-change policy for multi-threshold rules: "up_only" (default) notifies only when the
    # band gets worse, "both" also notifies de-escalations. Per-rule: rule.msg.notify_band_change
    band_change_default = str((config.get("default", {}) or {}).get("notify_band_change", "up_only")).lower()

    prepared = [_prepare_rule(r, silence_default, band_change_default) for r in rules if r.get("enable", False)]
    if not prepared:
        return

    # Datasource groups: list [host:port, ...] or dict {GROUP: [host:port, ...]}
    prom_cfg = (datasources.get("prometheus") if isinstance(datasources, dict) else None)
    if isinstance(prom_cfg, list):
        prom_groups = {"DEFAULT": prom_cfg}
    elif isinstance(prom_cfg, dict):
        prom_groups = prom_cfg
    else:
        prom_groups = {}
    if not prom_groups:
        if debug:
            logger.log_info(f"Datasource [prometheus] not defined in config file {CONFIG_FILENAME}")
        return

    # ---- 1. endpoints to use this loop (health cache, priority, maintenance)
    groups_health = read_health(DB_FILE_PATH)
    now = time.time()
    candidates = {}        # group -> ordered usable endpoints
    in_maintenance = []    # (group, endpoint)
    for group_name, endpoints in prom_groups.items():
        if not isinstance(endpoints, list) or not endpoints:
            continue
        specs = rulefmt.endpoint_specs(endpoints, now)
        _ensure_group_health(groups_health, group_name, [sp["endpoint"] for sp in specs])
        in_maintenance += [(group_name, sp["endpoint"]) for sp in specs if sp["maintenance"]]
        cands = endpoint_candidates(groups_health, group_name, specs, now)
        if debug:
            logger.log_info(f"[HEALTH] group={group_name} order={cands} maintenance={[sp['endpoint'] for sp in specs if sp['maintenance']]}")
        if cands:
            candidates[group_name] = cands
    if not candidates:
        return

    # ---- 2. fetch all (endpoint, query) pairs at once; same query twice = one fetch.
    # An endpoint that fails every query is replaced by the next candidate of its group in the
    # SAME loop, so one dead Prometheus no longer costs a loop of data for the whole group.
    queries = []
    for rp in prepared:
        if rp["query"] not in queries:
            queries.append(rp["query"])
    titles = {}
    for rp in prepared:
        titles.setdefault(rp["query"], rp["rule"]["title"])
    want = {g: min(max(1, active_per_group), len(c)) for g, c in candidates.items()}
    tried = {g: [] for g in candidates}
    fetch_jobs = []        # (group, endpoint) used for evaluation
    fetch_cache, endpoint_ok = {}, {}
    pending = {g: list(c[:want[g]]) for g, c in candidates.items()}
    while any(pending.values()):
        batch = [(g, ep) for g, eps in pending.items() for ep in eps]
        tasks = [(g, ep, q) for g, ep in batch for q in queries]
        workers = min(max_workers, max(1, len(tasks)))
        fc, eo = _fetch_all(tasks, timeout_seconds, workers, logger, titles)
        fetch_cache.update(fc)
        endpoint_ok.update(eo)
        nxt = {}
        for g, eps in pending.items():
            for ep in eps:
                tried[g].append(ep)
                if eo.get((g, ep)) is False:
                    rest = [c for c in candidates[g] if c not in tried[g] and c not in nxt.get(g, [])]
                    if rest:
                        logger.log_info(f"[failover] group {g}: {ep} unreachable, using {rest[0]} for this loop")
                        nxt.setdefault(g, []).append(rest[0])
                    else:
                        fetch_jobs.append((g, ep))   # nothing left: keep it (datasource alert)
                else:
                    fetch_jobs.append((g, ep))
        pending = nxt
    tasks = list(fetch_cache.keys())
    failed_endpoints = [(g, ep) for g, eps in tried.items() for ep in eps if endpoint_ok.get((g, ep)) is False]

    health_dirty = False
    for (g, ep), ok in endpoint_ok.items():
        update_health_after_fetch(groups_health, g, ep, ok, now, fail_threshold, cooldown_seconds)
        health_dirty = True
    if health_dirty:
        write_health(DB_FILE_PATH, groups_health)

    # ---- 3. evaluate on the in-memory state, persist once; messages go out at the end (digest)
    global OUTBOX
    stats = {"rules": len(prepared), "endpoints": len(fetch_jobs), "queries": len(tasks),
             "failed_queries": sum(1 for v in fetch_cache.values() if not v[0]), "series": 0,
             "open": 0, "closed": 0, "sent": 0}
    sent_before = SENT_COUNT
    OUTBOX = []
    state_begin()
    try:
        # endpoints put in maintenance: their availability alerts are dropped silently
        if in_maintenance:
            mset = {(str(g), ep) for g, ep in in_maintenance}
            for e in state_entries():
                d = e.get("data") or {}
                if d.get("metric_name") == "datasource_status" and (str(d.get("group")), d.get("datasource")) in mset:
                    logger.log_info(f"[maintenance] {d.get('datasource')} ({d.get('group')}): availability alert dropped")
                    state_remove(e)
        for rp in prepared:
            jobs = fetch_jobs
            if rp["query"] == "datasource_status":
                # every endpoint tried this loop reports its availability (failover included)
                jobs = fetch_jobs + [j for j in failed_endpoints if j not in fetch_jobs]
            for group_name, endpoint in jobs:
                if (group_name, endpoint, rp["query"]) not in fetch_cache:
                    continue
                ok, datasource_url, final_results = fetch_cache[(group_name, endpoint, rp["query"])]
                if ok is None:
                    continue   # query rejected (already logged), nothing to evaluate

                baseline_key = (rp["key"], str(group_name))
                baseline = rp["silence_existing"] and baseline_key not in BASELINE_DONE
                BASELINE_DONE.add(baseline_key)

                stats_seen = seen_ids = process_rule_for_datasource(
                    datasource_url=datasource_url,
                    final_results=final_results,
                    rule_datasource="prometheus",
                    group_name=group_name,
                    value_rename_label=rp["rename_label"],
                    rule_metricname=rp["query"],
                    rule_compare=rp["compare"],
                    rule_title=rp["title"],
                    rule_values=rp["values"],
                    rule_values_threshold_warn=rp["threshold_warn"],
                    rule_values_threshold_info=rp["threshold_info"],
                    value_remove_label=rp["remove_label"],
                    value_resend=rp["resend"],
                    value_verify=rp["verify"],
                    value_contacts=rp["contacts"],
                    value_alerts=rp["alerts"],
                    duration=duration,
                    logger=logger,
                    debug=debug,
                    baseline=baseline,
                    notify_band_change=rp["notify_band_change"],
                    rule_opts=rp["opts"]
                )

                stats["series"] += len(seen_ids)
                # Datasource answered: entries of this rule/group that were not in the
                # answer are recovering (series gone). Never for datasource_status: with
                # active_per_group=1 a down endpoint is simply not probed during cooldown.
                if ok and rp["query"] != "datasource_status":
                    process_absent_entries(
                        rp["query"], group_name, seen_ids, rp["compare"], rp["values"],
                        rp["resend"], rp["verify"], rp["contacts"], rp["alerts"], duration,
                        rule_key=rp["key"]
                    )
        # deferred RESOLVED (flap mute over, series still fine) -> send now
        for e in state_entries():
            if e.get("closed") and e.get("pending_resolved") and (e.get("flap_muted_until") or 0) <= now:
                contacts_, verify_, log_msg_ = e.get("pending_resolved_ctx") or [None, 1, ""]
                msgs = [tuple(m) for m in e["pending_resolved"]]
                e["pending_resolved"] = None
                _send_all(msgs, None, verify_, "RESOLVED", log_msg_, entry=e)
                state_touch()
        # closed entries past the flapping window are forgotten (unless a resolve is still owed)
        for e in state_entries():
            if e.get("closed") and not e.get("pending_resolved") and (now - (e.get("closed_at") or 0)) > FLAP_WINDOW:
                state_remove(e)
        stats["open"] = sum(1 for e in state_entries() if e.get("alert") and not e.get("closed"))
        stats["closed"] = sum(1 for e in state_entries() if e.get("closed"))
    finally:
        state_end()
        try:
            flush_outbox()
        finally:
            OUTBOX = None
    stats["sent"] = SENT_COUNT - sent_before
    return stats


def _fetch_all(tasks, timeout_seconds, workers, logger, titles=None):
    """Run every (group, endpoint, query) fetch concurrently.

    Returns (fetch_cache, endpoint_ok):
      fetch_cache[(g, ep, q)] = (ok, url, results)
      endpoint_ok[(g, ep)]    = True if any query on that endpoint answered, False if all failed.
                                Endpoints whose only outcomes were rejected queries are left out.
    """
    fetch_cache = {}
    endpoint_ok = {}

    def one(task):
        g, ep, q = task
        return task, _fetch_prometheus_once(g, ep, q, timeout_seconds)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for task, (ok, g, ep, url, results) in pool.map(one, tasks):
            fetch_cache[task] = (ok, url, results)
            if ok is None:
                logger.log_error(f"[{g}] {ep} rejected the query of '{(titles or {}).get(task[2], task[2][:60])}': {results}")
                continue
            endpoint_ok[(g, ep)] = endpoint_ok.get((g, ep), False) or bool(ok)
    return fetch_cache, endpoint_ok


def supervise(projects_file, heartbeat_path):
    """Run one engine process per enabled project in config/projects.yml.

    The file is hot reloaded: enabling a project starts its process, disabling stops it, a
    process that dies is restarted with a growing delay (5s .. 60s). SIGTERM/SIGINT stops
    every child and exits. Children inherit stdout/stderr (journald under systemd) and keep
    their own log files (default.logging of each project).
    """
    here = os.path.dirname(os.path.abspath(__file__))
    LOG_CFG.update({"dir": os.path.join(here, "log")})
    lg = Logger(os.path.join(here, "log", "supervisor.log"), os.path.join(here, "log", "supervisor.error.log"))
    children = {}         # name -> {"proc", "started", "restarts", "next_try"}
    stopping = []

    def start(name):
        proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--project", name], cwd=here)
        rec = children.setdefault(name, {"restarts": 0})
        rec.update(proc=proc, started=time.time(), next_try=0)
        lg.log_info(f"[supervisor] started project '{name}' (pid {proc.pid})")

    def stop(name, why):
        rec = children.pop(name, None)
        proc = rec and rec.get("proc")
        if proc and proc.poll() is None:
            lg.log_info(f"[supervisor] stopping project '{name}' (pid {proc.pid}): {why}")
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()

    def heartbeat():
        try:
            os.makedirs(os.path.dirname(heartbeat_path), exist_ok=True)
            doc = {"ts": time.time(), "pid": os.getpid(), "projects_file": projects_file, "children": {
                n: {"pid": r["proc"].pid if r.get("proc") else None, "started": r.get("started"),
                    "restarts": r.get("restarts", 0),
                    "state": "running" if r.get("proc") and r["proc"].poll() is None else "down"}
                for n, r in children.items()}}
            with open(heartbeat_path + ".tmp", "w") as f:
                json.dump(doc, f)
            os.replace(heartbeat_path + ".tmp", heartbeat_path)
        except OSError as e:
            lg.log_error(f"[supervisor] heartbeat write failed: {e}")

    def on_signal(signum, frame):
        stopping.append(signum)
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    lg.log_info(f"[supervisor] pid {os.getpid()}, watching {projects_file}")
    while not stopping:
        try:
            wanted = projects.enabled(projects_file)
        except Exception as e:
            lg.log_error(f"[supervisor] cannot read {projects_file}: {e}")
            wanted = list(children.keys())
        for name in list(children):
            if name not in wanted:
                stop(name, "disabled in projects.yml")
        now = time.time()
        for name in wanted:
            rec = children.get(name)
            if rec is None:
                start(name)
                continue
            proc = rec.get("proc")
            if proc is not None and proc.poll() is not None:
                rec["restarts"] += 1
                delay = min(5 * rec["restarts"], 60)
                if rec.get("next_try", 0) == 0:
                    lg.log_error(f"[supervisor] project '{name}' exited with code {proc.returncode}; restart in {delay}s "
                                 f"(restart #{rec['restarts']})")
                    rec["next_try"] = now + delay
                    rec["proc"] = None
            elif proc is None and now >= rec.get("next_try", 0):
                start(name)
            elif proc is not None and now - rec.get("started", now) > 600 and rec.get("restarts"):
                rec["restarts"] = 0     # stable for 10 minutes: forget the restart streak
        heartbeat()
        for _ in range(20):          # 2 s between checks, responsive to signals
            if stopping:
                break
            time.sleep(0.1)
    lg.log_info("[supervisor] shutting down")
    for name in list(children):
        stop(name, "supervisor shutdown")
    heartbeat()


if __name__ == '__main__':
    # Argument parser
    parser = argparse.ArgumentParser(description='Alert engine. Without --project: supervisor mode, one engine per enabled project in config/projects.yml.')
    parser.add_argument('--project', type=str, help='Run ONE project (engine mode)')
    parser.add_argument('--projects-file', type=str, default=projects.FILE, help='Registry for supervisor mode')
    parser.add_argument('--rm', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()

    if not args.project:
        supervise(args.projects_file, os.path.join(os.path.dirname(os.path.abspath(__file__)), "db", "supervisor.json"))
        sys.exit(0)

    # Clear console (engine mode only when attached to a terminal)
    if sys.stdout.isatty():
        os.system('clear')

    # Init logger
    logger = Logger()

    # Get current directory
    current_directory = os.path.dirname(os.path.abspath(__file__)) # /etc/alertmanager/source

    # Create db directory
    db_directory = os.path.join(current_directory, 'db')
    if not os.path.exists(db_directory):
        os.makedirs(db_directory)

    # Load config filename
    CONFIG_PATH = f"{current_directory}/config/{args.project}" # /etc/alertmanager/source/config/stg
    CONFIG_FILENAME = f"{CONFIG_PATH}/main.yml"

    def load_project(config_path):
        """main.yml + config_files -> (config, normalized rules, config_files). Raises on error."""
        cfg = load_config(os.path.join(config_path, "main.yml"))
        if not cfg:
            raise RuntimeError("main.yml is empty or invalid")
        rls = list(cfg.get('rules') or [])
        files = cfg['default'].get('config_files') or []
        if not files:
            raise RuntimeError("'config_files' is empty. Please declare at least one configuration file in YAML.")
        for f in files:
            full = os.path.join(config_path, f)
            if not os.path.isfile(full):
                raise RuntimeError(f"File not found: {full}")
            rls.extend((load_config(full) or {}).get('rules') or [])
        # Rule format v2 -> internal structure (old-format rules pass through).
        # Invalid rules stop the start / are refused on reload; style warnings are only printed.
        defaults = cfg['default'].get('rule_defaults') or {}
        errors, warnings = rulefmt.lint(rls, defaults)
        for w in warnings:
            print(f"[WARNING] {w}")
        if errors:
            raise RuntimeError("invalid rules:\n" + "\n".join(errors))
        return cfg, rulefmt.normalize_rules(rls, defaults), files

    def config_signature(config_path, files):
        sig = []
        for f in ["main.yml"] + list(files):
            try:
                sig.append((f, os.path.getmtime(os.path.join(config_path, f))))
            except OSError:
                sig.append((f, None))
        return tuple(sig)

    def apply_runtime(cfg):
        """Set the module globals the loop reads from the config (startup and hot reload)."""
        global config, interval, datasources, debug, duration, banner, default_send_msg, form_send_msg
        global telegram_proxy_enable, telegram_proxies, datasource_proxy_enable, datasource_proxies
        global LOG_CFG, logger
        config = cfg
        d = cfg['default']
        LOG_CFG = d.get('logging') or {}
        logger = Logger()          # rebuilds handlers only when default.logging changed
        apply_antispam_config(d)
        interval = d['interval']
        datasources = d['datasources']
        debug = d['debug']
        duration = d['duration']
        banner = d.get('banner', False)
        default_send_msg = d['msg']['send_msg']
        form_send_msg = d['msg']['form_msg']
        # --- Telegram proxy (outbound only) ---
        tp = d['msg'].get('telegram_proxies', {}) or {}
        telegram_proxy_enable = bool(tp.get('enable', False))
        telegram_proxies = None
        if telegram_proxy_enable:
            telegram_proxies = {"http": f"http://{tp['ipaddr']}:{tp['port']}", "https": f"http://{tp['ipaddr']}:{tp['port']}"}
        # --- Datasource proxy (optional, usually disabled) ---
        dp = (d.get('datasource_policy') or {}).get('proxies', {}) or {}
        datasource_proxy_enable = bool(dp.get('enable', False))
        datasource_proxies = None
        if datasource_proxy_enable:
            datasource_proxies = {"http": f"http://{dp['ipaddr']}:{dp['port']}", "https": f"http://{dp['ipaddr']}:{dp['port']}"}

    try:
        config, rules, sub_config_files = load_project(CONFIG_PATH)
    except Exception as e:
        print(f"[ERROR] {e}")
        sys.exit(1)
    apply_runtime(config)
    config_sig = config_signature(CONFIG_PATH, sub_config_files)

    # Database connection parameters (a change here needs a restart, not a hot reload)
    database_type = config['default']['database']['type']
    database_mongodb_host = config['default']['database']['host']
    database_mongodb_port = config['default']['database']['port']
    database_mongodb_username = config['default']['database']['username']
    database_mongodb_password = config['default']['database']['password']
    reset_on_start = bool(config['default']['database'].get('reset_on_start', False))

    # Connect to DB is MongoDB
    if database_type == "mongodb":
        mongo_uri = (
            f"mongodb://{database_mongodb_username}:{database_mongodb_password}"
            f"@{database_mongodb_host}:{database_mongodb_port}/?authSource=admin"
        )
        client = MongoClient(mongo_uri, serverSelectionTimeoutMS=2000)

        # IMPORTANT: project like "stg.nt1" => db "stg_nt1"
        DB_FILE_PATH = sanitize_dbname(args.project)

        # State survives restarts unless database.reset_on_start is true, so a restart
        # does not re-send every alert that is still active.
        if reset_on_start:
            reset_db_mongodb(DB_FILE_PATH, drop_db=False)

    # Connect to DB is file
    if database_type == "file":
        DB_FILE_PATH = f"{db_directory}/db.{args.project}.json"
        if reset_on_start and os.path.exists(DB_FILE_PATH):
            os.remove(DB_FILE_PATH)
        check_and_initialize_file(DB_FILE_PATH, [])

    # Events + loop heartbeat for the web UI
    STORE = store.Store(config, args.project, current_directory)

    # Entries of rules/groups that were removed or whose query changed since last run
    pruned = prune_stale_entries(rules, datasources)
    if pruned:
        logger.log_info(f"-> [{DB_FILE_PATH}] Dropped {pruned} stale entries (rule/group no longer in config)")

    # Set banner for tool
    base64_message = 'CiAgICAgICAgKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioKICAgICAgICAqICAgICAgICAgICAgICBXRUxDT01FIFRPIFRIRSBDTEkgVE9PTCAgICAgICAgICAgKgogICAgICAgICoqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqCiAgICAgICAgKiAgVGhpcyB0b29sIGhlbHBzIHlvdSBtYW5hZ2UgYW5kIG1vbml0b3IgeW91ciAgICoKICAgICAgICAqICBwcm9qZWN0cyB3aXRoIGVhc2UuICAgICAgICAgICAgICAgICAgICAgICAgICAgKgogICAgICAgICogICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAqCiAgICAgICAgKiAgRmVhdHVyZXM6ICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICoKICAgICAgICAqICAtIExvYWQgYW5kIHBhcnNlIGNvbmZpZ3VyYXRpb24gZmlsZXMgICAgICAgICAgKgogICAgICAgICogIC0gTW9uaXRvciBtZXRyaWNzIGFuZCBzZW5kIGFsZXJ0cyAgICAgICAgICAgICAqCiAgICAgICAgKiAgLSBMb2cgaW5mb3JtYXRpb24gYW5kIGVycm9ycyAgICAgICAgICAgICAgICAgICoKICAgICAgICAqICAtIFNlbmQgbm90aWZpY2F0aW9ucyB0byBUZWxlZ3JhbSAgICAgICAgICAgICAgKgogICAgICAgICogICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAqCiAgICAgICAgKiAgQ29udGFjdDogICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICoKICAgICAgICAqICAtIEF1dGhvcjogSMOgIMSQxINuZyBIb8OgbmcgICAgICAgICAgICAgICAgICAgICAgICoKICAgICAgICAqICAtIEVtYWlsOiBob2FuZ2hkM0B2bmcuY29tLnZuICAgICAgICAgICAgICAgICAgKgogICAgICAgICogIC0gTW9iaWxlOiAwOTYyMjc3NTU2ICAgICAgICAgICAgICAgICAgICAgICAgICAqCiAgICAgICAgKiAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICoKICAgICAgICAqICBQbGVhc2Ugd2FpdCB3aGlsZSB3ZSBsb2FkIHlvdXIgY29uZmlndXJhdGlvbi4gKgogICAgICAgICoqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqKioqCg=='
    welcome_message = f"""{base64_to_text(base64_message)}
        Project information:
        - Using project: {args.project}
        - Using database file: {DB_FILE_PATH}
        - Using configuration file: {CONFIG_FILENAME}"""
    
    # If banner enable in config file
    if banner:
        print(f"{welcome_message}\n\n------------> Start running the script <------------")

    # Telegram sender threads (datasource_policy.telegram_workers, default 4)
    telegram_workers_start(int((config['default'].get('datasource_policy') or {}).get('telegram_workers', 4)))

    # Run alertmanager (count is only a loop counter for the log line)
    count = 0
    error_streak = 0
    while True:
        time_start = time.time()
        if database_type == 'file':
            check_and_initialize_file(DB_FILE_PATH, [])

        # Hot reload: config files changed on disk (web UI or a manual edit). A broken
        # config is refused and the previous one stays active.
        new_sig = config_signature(CONFIG_PATH, sub_config_files)
        if new_sig != config_sig:
            try:
                new_config, new_rules, new_files = load_project(CONFIG_PATH)
                apply_runtime(new_config)
                rules, sub_config_files = new_rules, new_files
                config_sig = config_signature(CONFIG_PATH, sub_config_files)
                pruned = prune_stale_entries(rules, datasources)
                logger.log_info(f"-> [{DB_FILE_PATH}] Config reloaded: {len(rules)} rules, {pruned} stale entries dropped")
                STORE.append_event({"kind": "config", "severity": "", "title": "Config reloaded",
                                    "message": f"{len(rules)} rules, {pruned} stale entries dropped"})
            except Exception as e:
                config_sig = new_sig  # retry only when the files change again
                logger.log_error(f"Config reload failed, keeping the previous config: {e}")
                STORE.append_event({"kind": "config_error", "severity": "", "title": "Config reload failed",
                                    "message": str(e)})

        try:
            st = run_alertmanager(datasources, rules, duration) or {}
            maybe_send_healthcheck(args.project)
            time_end = time.time()
            count += 1
            error_streak = 0
            logger.log_info(
                f"-> Finished loop {count} ({time_end - time_start:.2f}s): {st.get('rules', 0)} rules, "
                f"{st.get('endpoints', 0)} endpoints, {st.get('queries', 0)} queries"
                f"{' (' + str(st['failed_queries']) + ' failed)' if st.get('failed_queries') else ''}, "
                f"{st.get('series', 0)} series, {st.get('open', 0)} open alerts, {st.get('sent', 0)} msgs sent"
            )
            try:
                STORE.write_loop_meta({"count": count, "duration": time_end - time_start, "interval": interval,
                                       "rules": len(rules), "pid": os.getpid(), "project": args.project, **st})
            except Exception as e:
                logger.log_error(f"loop meta write failed: {e}")
            time.sleep(interval)
        except Exception as e:
            # Keep running, but never spin: back off up to 5 minutes while the error persists
            # (a MongoDB outage used to produce a 100% CPU loop and a runaway error.log).
            error_streak += 1
            logger.log_error(f"loop failed ({error_streak}x in a row): {e}")
            wait = min(max(interval, 1) * error_streak, 300)
            logger.log_info(f"-> loop failed, next try in {wait}s")
            time.sleep(wait)