"""Channel plugin base: validate config, send one text, expose a rate-limit key."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional


@dataclass
class SendResult:
    ok: bool
    detail: str = ""
    retry_after: Optional[float] = None   # seconds the remote asked us to wait (429)
    retryable: bool = False                # worth retrying later (transient failure)
    rate_limited: int = 0                  # number of 429 answers seen while sending


def split_text(text: str, limit: int, measure: Optional[Callable[[str], int]] = None) -> List[str]:
    """Split text on line boundaries so measure(chunk) <= limit; over-long lines are hard-split."""
    measure = measure or len
    if measure(text) <= limit:
        return [text]
    chunks: List[str] = []
    cur: List[str] = []
    for line in text.split("\n"):
        cand = "\n".join(cur + [line])
        if cur and measure(cand) > limit:
            chunks.append("\n".join(cur))
            cur = []
            cand = line
        if measure(cand) > limit:
            # a single line is too long: cut it in pieces
            rest = line
            while rest:
                cut = min(len(rest), limit)
                while cut > 1 and measure(rest[:cut]) > limit:
                    cut = max(1, int(cut * 0.8))
                chunks.append(rest[:cut])
                rest = rest[cut:]
            cur = []
        else:
            cur.append(line)
    if cur:
        chunks.append("\n".join(cur))
    kept = [c for c in chunks if c.strip()]                 # a run of blank lines must not become a message Telegram rejects as empty
    return kept or chunks[:1] or [""]


class Channel(object):
    """Base class. `cfg` passed to validate/send is the receiver config merged with its channel config."""
    type = "base"
    max_len = 4096

    def __init__(self, settings: Optional[Dict[str, Any]] = None, sleep: Optional[Callable[[float], None]] = None):
        self.settings = settings or {}
        self.sleep = sleep or time.sleep

    def validate(self, cfg: Dict[str, Any]) -> List[str]:
        return []

    def send(self, receiver_cfg: Dict[str, Any], text: str, timeout=(5, 10), max_wait: Optional[float] = None) -> SendResult:
        raise NotImplementedError

    def rate_key(self, receiver_cfg: Dict[str, Any]) -> str:
        return str(receiver_cfg.get("chat_id", ""))

    def split(self, text: str, form: str = "text") -> List[str]:
        return split_text(text, self.max_len)


_REGISTRY: Dict[str, type] = {}


def register(type_name: str, cls: type) -> None:
    _REGISTRY[type_name] = cls


def get_channel(type_name: str, settings=None, sleep=None) -> Channel:
    if type_name == "telegram" and "telegram" not in _REGISTRY:
        from . import telegram  # noqa: F401  (registers itself)
    cls = _REGISTRY.get(type_name)
    if cls is None:
        raise KeyError("unknown channel type %r" % (type_name,))
    return cls(settings, sleep)
