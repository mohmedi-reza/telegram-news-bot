from __future__ import annotations

import logging
import os
import re
import time
from typing import Iterable

logger = logging.getLogger(__name__)

_SPLIT = re.compile(r"[\s,;|]+")


def split_keys(*values: str | None) -> list[str]:
    """Parse one-or-many keys from comma/newline/semicolon-separated strings."""
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not value:
            continue
        for part in _SPLIT.split(str(value).strip()):
            key = part.strip().strip('"').strip("'")
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(key)
    return out


def collect_env_keys(base: str, *, env: dict[str, str] | None = None) -> list[str]:
    """
    Collect API keys from env in any of these forms:
      GROQ_API_KEY=...
      GROQ_API_KEY_2=...
      GROQ_API_KEYS=key1,key2,key3
    `base` example: GROQ_API_KEY
    """
    env = env if env is not None else dict(os.environ)
    parts: list[str] = []
    for name in (base, f"{base}_1"):
        parts.append(env.get(name, ""))
    for i in range(2, 21):
        parts.append(env.get(f"{base}_{i}", ""))
    parts.append(env.get(f"{base}S", ""))  # GROQ_API_KEYS
    return split_keys(*parts)


def key_label(key: str) -> str:
    if len(key) <= 8:
        return "***"
    return f"...{key[-4:]}"


def is_quota_or_auth_error(
    exc: BaseException,
    *,
    status_code: int | None = None,
    body: str = "",
) -> bool:
    """True when we should rotate to the next API key."""
    text = f"{exc} {body}".lower()
    code = status_code
    if code is None:
        resp = getattr(exc, "response", None)
        if resp is not None:
            code = getattr(resp, "status_code", None)
            try:
                text += " " + (resp.text or "")[:500].lower()
            except Exception:
                pass

    if code in {401, 403, 429}:
        return True
    needles = (
        "rate limit",
        "rate_limit",
        "too many requests",
        "quota",
        "insufficient",
        "exceeded",
        "credit",
        "billing",
        "payment",
        "invalid api key",
        "invalid_api_key",
        "unauthorized",
        "forbidden",
        "tokens per day",
        "tpm",
        "rpm",
        "resource_exhausted",
    )
    return any(n in text for n in needles)


def cooldown_minutes_for_error(exc: BaseException) -> float:
    text = str(exc).lower()
    resp = getattr(exc, "response", None)
    code = getattr(resp, "status_code", None) if resp is not None else None
    if code == 429 or "rate" in text:
        return 20.0
    if code in {401, 403} or "invalid" in text:
        return 24 * 60.0
    if "quota" in text or "credit" in text or "billing" in text:
        return 6 * 60.0
    return 45.0


class KeyPool:
    """In-process key rotation with temporary cooldown for exhausted keys."""

    def __init__(self, keys: Iterable[str], *, name: str = "ai") -> None:
        self.name = name
        self.keys = split_keys(*list(keys))
        self._cooldown_until: dict[str, float] = {}

    def available(self) -> list[str]:
        now = time.time()
        return [k for k in self.keys if self._cooldown_until.get(k, 0) <= now]

    def mark_exhausted(self, key: str, *, minutes: float = 45.0, reason: str = "") -> None:
        until = time.time() + max(1.0, minutes) * 60.0
        self._cooldown_until[key] = until
        logger.warning(
            "%s key %s exhausted (%s) — cooldown %.0fm",
            self.name,
            key_label(key),
            reason or "quota/rate",
            minutes,
        )

    def __len__(self) -> int:
        return len(self.keys)
