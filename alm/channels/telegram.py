"""Telegram channel: POST JSON to <api_base>/bot<token>/sendMessage. The token is never logged or returned."""
from __future__ import annotations

import html
import logging
import threading
from typing import Any, Dict, List, Optional

import requests

from ..util import scrub
from .base import Channel, SendResult, register, split_text

log = logging.getLogger("alm.channels.telegram")

_KNOWN_TOKENS = set()


class _ScrubFilter(logging.Filter):
    """urllib3 logs request URLs (which contain the token) at DEBUG; scrub them."""

    def filter(self, record):
        try:
            msg = record.getMessage()
        except Exception:
            return True
        for t in list(_KNOWN_TOKENS):
            msg = msg.replace(t, "<token>")
        record.msg = scrub(msg)
        record.args = ()
        return True


for _name in ("urllib3", "urllib3.connectionpool", "requests"):
    logging.getLogger(_name).addFilter(_ScrubFilter())

MAX_TRIES = 3
RETRY_AFTER_CAP = 60.0


def format_text(text: str, form: str) -> str:
    """Wrap plain text for the given parse mode (markdown -> ``` block, html -> <pre>)."""
    if form == "html":
        return "<pre>" + html.escape(text, quote=False) + "</pre>"
    if form == "markdown":
        # backticks would terminate the code block; swap them for a lookalike
        return "```\n" + text.replace("`", "ˋ") + "\n```"
    return text


class TelegramChannel(Channel):
    type = "telegram"
    max_len = 4096

    def __init__(self, settings=None, sleep=None):
        super().__init__(settings, sleep)
        self._local = threading.local()

    # ---- config -------------------------------------------------------
    def validate(self, cfg: Dict[str, Any]) -> List[str]:
        errs = []
        if not cfg.get("bot_token"):
            errs.append("bot_token is required")
        chat = cfg.get("chat_id")
        if chat in (None, ""):
            errs.append("chat_id is required")
        else:
            s = str(chat).lstrip("-")
            if not s.isdigit() and not str(chat).startswith("@"):
                errs.append("chat_id must be numeric or @channelname")
        t = cfg.get("topic_id")
        if t not in (None, ""):
            if not str(t).isdigit() or int(t) <= 0:
                errs.append("topic_id must be a positive integer")
        return errs

    def rate_key(self, receiver_cfg: Dict[str, Any]) -> str:
        return str(receiver_cfg.get("chat_id", ""))

    def _form(self) -> str:
        f = str((self.settings.get("msg") or {}).get("form_msg", "markdown")).lower()
        return f if f in ("markdown", "html", "text") else "markdown"

    def split(self, text: str, form: Optional[str] = None) -> List[str]:
        form = form or self._form()
        # Telegram counts message length in UTF-16 code units (an emoji is 2): measure that, not Python characters
        return split_text(text, self.max_len, lambda s: len(format_text(s, form).encode("utf-16-le")) // 2)

    # ---- http ---------------------------------------------------------
    def _api_base(self) -> str:
        return str(self.settings.get("telegram_api_base") or "https://api.telegram.org").rstrip("/")

    def _proxies(self, cfg: Dict[str, Any]) -> Optional[Dict[str, str]]:
        p = cfg.get("proxy", "default")
        if p in (None, "", "none", False):
            return None
        if p == "default" or p is True:
            tp = self.settings.get("telegram_proxies") or {}
            if not tp.get("enable"):
                return None
            url = "http://%s:%s" % (tp.get("ipaddr"), tp.get("port"))
        else:
            url = str(p)
        return {"http": url, "https": url}

    def _session(self) -> requests.Session:
        s = getattr(self._local, "s", None)
        if s is None:
            s = requests.Session()
            s.trust_env = False
            self._local.s = s
        return s

    @staticmethod
    def _clean(text: Any, token: str) -> str:
        t = str(text)
        if token:
            t = t.replace(token, "<token>")
        return scrub(t)

    def _post(self, cfg: Dict[str, Any], method: str, body: Optional[Dict[str, Any]], timeout):
        token = str(cfg.get("bot_token", ""))
        if token:
            _KNOWN_TOKENS.add(token)
        url = "%s/bot%s/%s" % (self._api_base(), token, method)
        sess = self._session()
        if body is None:
            return sess.get(url, timeout=timeout, proxies=self._proxies(cfg))
        return sess.post(url, json=body, timeout=timeout, proxies=self._proxies(cfg))

    def send(self, receiver_cfg: Dict[str, Any], text: str, timeout=(5, 10)) -> SendResult:
        token = str(receiver_cfg.get("bot_token", ""))
        errs = self.validate(receiver_cfg)
        if errs:
            return SendResult(False, "invalid config: " + "; ".join(errs), retryable=False)
        form = self._form()
        chat = receiver_cfg["chat_id"]
        try:
            chat = int(chat)
        except (TypeError, ValueError):
            pass
        body: Dict[str, Any] = {"chat_id": chat, "text": format_text(text, form), "disable_web_page_preview": True}
        if form == "markdown":
            body["parse_mode"] = "Markdown"
        elif form == "html":
            body["parse_mode"] = "HTML"
        if receiver_cfg.get("topic_id") not in (None, ""):
            body["message_thread_id"] = int(receiver_cfg["topic_id"])
        name = receiver_cfg.get("name", "?")
        limited = 0
        last = SendResult(False, "no attempt", retryable=True)
        for attempt in range(1, MAX_TRIES + 1):
            wait = 0.0
            try:
                r = self._post(receiver_cfg, "sendMessage", body, timeout)
            except Exception as e:  # network, timeout, proxy ...
                detail = "%s: %s" % (type(e).__name__, self._clean(e, token))
                last = SendResult(False, detail[:300], retryable=True, rate_limited=limited)
                wait = 1.0 * (2 ** (attempt - 1))
                log.warning("telegram send to %s failed (try %d/%d): %s", name, attempt, MAX_TRIES, detail[:200])
            else:
                code = r.status_code
                try:
                    data = r.json()
                except ValueError:
                    data = {}
                desc = self._clean(data.get("description", "") if isinstance(data, dict) else "", token)
                if code == 200 and isinstance(data, dict) and data.get("ok", True):
                    return SendResult(True, "ok", rate_limited=limited)
                if code == 429:
                    limited += 1
                    ra = float(((data.get("parameters") or {}).get("retry_after", 1)) if isinstance(data, dict) else 1)
                    ra = min(max(ra, 0.0), RETRY_AFTER_CAP)
                    last = SendResult(False, "HTTP 429: %s" % (desc or "Too Many Requests"), retry_after=ra,
                                      retryable=True, rate_limited=limited)
                    wait = ra
                    log.warning("telegram 429 for %s, retry_after=%ss (try %d/%d)", name, ra, attempt, MAX_TRIES)
                elif code >= 500:
                    last = SendResult(False, "HTTP %d: %s" % (code, desc or "server error"), retryable=True,
                                      rate_limited=limited)
                    wait = 1.0 * (2 ** (attempt - 1))
                    log.warning("telegram %d for %s (try %d/%d)", code, name, attempt, MAX_TRIES)
                else:
                    # 400/401/403/404 and anything else: retrying will not help
                    log.error("telegram %d for %s: %s", code, name, desc)
                    return SendResult(False, "HTTP %d: %s" % (code, desc or "rejected"), retryable=False,
                                      rate_limited=limited)
            if attempt < MAX_TRIES:
                self.sleep(wait)
        return last

    def get_me(self, channel_cfg: Dict[str, Any], timeout=(5, 10)) -> SendResult:
        token = str(channel_cfg.get("bot_token", ""))
        if not token:
            return SendResult(False, "bot_token is required")
        try:
            r = self._post(channel_cfg, "getMe", None, timeout)
            data = r.json()
        except Exception as e:
            return SendResult(False, ("%s: %s" % (type(e).__name__, self._clean(e, token)))[:300], retryable=True)
        if r.status_code == 200 and data.get("ok"):
            return SendResult(True, "bot @%s" % (data.get("result") or {}).get("username", "?"))
        return SendResult(False, "HTTP %d: %s" % (r.status_code, self._clean(data.get("description", ""), token)))


def getMe(channel_cfg: Dict[str, Any], settings: Optional[Dict[str, Any]] = None) -> SendResult:
    """Helper for `alm notify test`: validate a bot token via getMe."""
    return TelegramChannel(settings).get_me(channel_cfg)


register("telegram", TelegramChannel)
