"""Shared HTTP client for history providers."""

from __future__ import annotations

import httpx

USER_AGENT = (
    "TrustNewsBot/1.0 (https://github.com/mohmedi-reza/telegram-news-bot; "
    "country-history; contact via GitHub issues)"
)

DEFAULT_TIMEOUT = httpx.Timeout(45.0, connect=15.0)


def client(**kwargs: object) -> httpx.Client:
    headers = {"User-Agent": USER_AGENT, **(kwargs.pop("headers", {}) or {})}  # type: ignore[arg-type]
    return httpx.Client(
        timeout=kwargs.pop("timeout", DEFAULT_TIMEOUT),  # type: ignore[arg-type]
        headers=headers,
        follow_redirects=True,
        **kwargs,  # type: ignore[arg-type]
    )
