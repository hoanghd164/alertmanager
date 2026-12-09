"""Telegram channel: POST JSON to <api_base>/bot<token>/sendMessage. The token is never logged or returned."""
from __future__ import annotations

import html
import logging
import threading
from typing import Any, Dict, List, Optional

import requests
from urllib.parse import urlsplit

from ..util import _SECRETS, ScrubFilter, register_secret, scrub
from .base import Channel, SendResult, register, split_text

log = logging.getLogger("alm.channels.telegram")

_KNOWN_TOKENS = _SECRETS          # tokens seen at runtime; util.scrub() also removes them from any log line

for _name in ("urllib3", "urllib3.connectionpool", "requests"):
    logging.getLogger(_name).addFilter(ScrubFilter())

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
        try:
            sp = urlsplit(url)
            if sp.password:
                register_secret(sp.password)
                register_secret(url)
        except ValueError:
            pass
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
            register_secret(token)
        url = "%s/bot%s/%s" % (self._api_base(), token, method)
        sess = self._session()
        if body is None:
            return sess.get(url, timeout=timeout, proxies=self._proxies(cfg))
        return sess.post(url, json=body, timeout=timeout, proxies=self._proxies(cfg))

    def send(self, receiver_cfg: Dict[str, Any], text: str, timeout=(5, 10), max_wait: Optional[float] = None) -> SendResult:
        """Send one message. `max_wait` (seconds) caps any inline 429 sleep: a longer retry_after is returned as a failure at once."""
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
        plain_done = False
        last = SendResult(False, "no attempt", retryable=True)
        attempt = 0
        while attempt < MAX_TRIES:
            attempt += 1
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
                    data = None
                params = data.get("parameters") if isinstance(data, dict) else None
                params = params if isinstance(params, dict) else {}
                desc = self._clean(data.get("description", "") if isinstance(data, dict) else "", token)
                if code == 200 and isinstance(data, dict) and data.get("ok") is True:
                    return SendResult(True, "ok", rate_limited=limited)
                if code == 200 and not isinstance(data, dict):
                    # proxy / captive portal / HTML page: not a Telegram answer, so the message was NOT delivered
                    last = SendResult(False, "HTTP 200: unexpected non-JSON response body", retryable=True, rate_limited=limited)
                    wait = 1.0 * (2 ** (attempt - 1))
                    log.warning("telegram 200 for %s but the body is not a JSON object (try %d/%d)", name, attempt, MAX_TRIES)
                elif code == 429:
                    limited += 1
                    try:
                        ra = max(float(params.get("retry_after", 1)), 0.0)
                    except (TypeError, ValueError):
                        ra = 1.0
                    last = SendResult(False, "HTTP 429: %s" % (desc or "Too Many Requests"), retry_after=ra,
                                      retryable=True, rate_limited=limited)
                    log.warning("telegram 429 for %s, retry_after=%ss (try %d/%d)", name, ra, attempt, MAX_TRIES)
                    if (max_wait is not None and ra > max_wait) or ra > RETRY_AFTER_CAP:         # sleeping a shorter time and retrying only re-triggers the flood wait
                        last.detail += " (retry_after %ss)" % ra
                        return last
                    wait = min(ra, RETRY_AFTER_CAP)           # only the inline sleep is capped; callers schedule with retry_after
                elif code >= 500 or code in (407, 408):
                    last = SendResult(False, "HTTP %d: %s" % (code, desc or "server error"), retryable=True,
                                      rate_limited=limited)
                    wait = 1.0 * (2 ** (attempt - 1))
                    log.warning("telegram %d for %s (try %d/%d)", code, name, attempt, MAX_TRIES)
                elif code == 400 and "can't parse entities" in desc.lower() and not plain_done and "parse_mode" in body:
                    plain_done = True                          # one more try as plain text before giving up
                    body = dict(body)
                    body.pop("parse_mode", None)
                    body["text"] = text
                    attempt -= 1
                    log.warning("telegram 400 for %s (%s): retrying once as plain text", name, desc)
                    continue
                else:
                    # 400/401/403/404 and anything else: retrying will not help
                    if code == 400 and "migrate_to_chat_id" in (desc + str(params)):
                        new_id = params.get("migrate_to_chat_id", "?")
                        log.error("telegram chat for %s was upgraded to a supergroup: set chat_id to %s", name, new_id)
                        return SendResult(False, "HTTP 400: chat migrated to a supergroup, set chat_id to %s" % new_id,
                                          retryable=False, rate_limited=limited)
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
            try:
                data = r.json()
            except ValueError:
                data = None
        except Exception as e:
            return SendResult(False, ("%s: %s" % (type(e).__name__, self._clean(e, token)))[:300], retryable=True)
        if not isinstance(data, dict):
            return SendResult(False, "HTTP %d: unexpected non-JSON response body" % r.status_code, retryable=True)
        if r.status_code == 200 and data.get("ok") is True:
            res = data.get("result")
            return SendResult(True, "bot @%s" % (res.get("username", "?") if isinstance(res, dict) else "?"))
        return SendResult(False, "HTTP %d: %s" % (r.status_code, self._clean(data.get("description", ""), token)))


def getMe(channel_cfg: Dict[str, Any], settings: Optional[Dict[str, Any]] = None) -> SendResult:
    """Helper for `alm notify test`: validate a bot token via getMe."""
    return TelegramChannel(settings).get_me(channel_cfg)


register("telegram", TelegramChannel)
