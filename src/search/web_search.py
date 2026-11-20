from __future__ import annotations

import re
from urllib.parse import quote_plus, unquote, urlparse, parse_qs

import feedparser
import httpx

from src.models import EvidenceItem

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

NOISE = re.compile(
    r"[🚨⚡️❌🔴‼️🔻🇺🇸🇮🇷🇬🇧🇮🇱🇵🇸⚔️🛡🕊]+|"
    r"HIMARS|Leopard|✍|@\w+|https?://\S+|"
    r"منبع[:：].*$|کانال[:：].*$",
    re.I | re.M,
)


def build_search_queries(text: str) -> list[str]:
    """Build short, searchable queries instead of dumping the whole post."""
    cleaned = NOISE.sub(" ", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return []

    # Prefer first meaningful sentence / line
    parts = re.split(r"[.\n!?؟]+", cleaned)
    parts = [p.strip(" -–—|") for p in parts if len(p.strip()) >= 18]
    primary = parts[0] if parts else cleaned
    primary = primary[:110].strip()

    queries = [primary]

    # Compact keyword query (drop very short stop-ish tokens)
    tokens = [t for t in re.split(r"\s+", primary) if len(t) > 2][:10]
    if tokens:
        compact = " ".join(tokens[:8])
        if compact != primary:
            queries.append(compact)

    # Second sentence if useful
    if len(parts) > 1 and len(parts[1]) >= 24:
        queries.append(parts[1][:100].strip())

    # Dedup preserve order
    seen: set[str] = set()
    out: list[str] = []
    for q in queries:
        key = q.lower()
        if key in seen or len(q) < 12:
            continue
        seen.add(key)
        out.append(q)
    return out[:3]


def _unwrap_google_news_url(url: str) -> str:
    """Best-effort unwrap of Google News redirect URLs."""
    if "news.google.com" not in url:
        return url
    try:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        if "url" in qs and qs["url"]:
            return unquote(qs["url"][0])
    except Exception:
        pass
    return url


def search_ddgs(query: str, *, max_results: int = 5) -> list[EvidenceItem]:
    try:
        from ddgs import DDGS
    except ImportError:
        return []

    items: list[EvidenceItem] = []
    try:
        with DDGS(timeout=20) as client:
            for row in client.news(query, max_results=max_results, timelimit="w") or []:
                url = row.get("url") or row.get("href") or ""
                items.append(
                    EvidenceItem(
                        title=(row.get("title") or "").strip() or url,
                        url=url,
                        snippet=(row.get("body") or row.get("excerpt") or "").strip(),
                        provider="news",
                    )
                )
            for row in client.text(
                query,
                region="wt-wt",
                max_results=max_results,
                backend="auto",
                timelimit="m",
            ) or []:
                url = row.get("href") or ""
                items.append(
                    EvidenceItem(
                        title=(row.get("title") or "").strip() or url,
                        url=url,
                        snippet=(row.get("body") or "").strip(),
                        provider="web",
                    )
                )
    except Exception:
        return items
    return _dedupe(items)


def search_google_news_rss(query: str, *, max_results: int = 6) -> list[EvidenceItem]:
    q = quote_plus(query)
    urls = [
        f"https://news.google.com/rss/search?q={q}&hl=fa&gl=IR&ceid=IR:fa",
        f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en",
    ]
    items: list[EvidenceItem] = []
    headers = {"User-Agent": USER_AGENT}
    with httpx.Client(timeout=20.0, follow_redirects=True, headers=headers) as client:
        for url in urls:
            try:
                resp = client.get(url)
                resp.raise_for_status()
            except Exception:
                continue
            feed = feedparser.parse(resp.text)
            for entry in feed.entries[:max_results]:
                link = _unwrap_google_news_url(getattr(entry, "link", "") or "")
                title = getattr(entry, "title", "") or ""
                # Prefer publisher name in title if present ("Title - Source")
                items.append(
                    EvidenceItem(
                        title=title.strip() or link,
                        url=link,
                        snippet=re.sub("<[^<]+?>", "", getattr(entry, "summary", "") or ""),
                        provider="google-news",
                    )
                )
    return _dedupe(items)


def _dedupe(items: list[EvidenceItem]) -> list[EvidenceItem]:
    seen: set[str] = set()
    out: list[EvidenceItem] = []
    for item in items:
        if not item.url and not item.title:
            continue
        key = (item.url or item.title).strip().lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def gather_evidence(claim: str, *, max_per_provider: int = 5) -> tuple[list[EvidenceItem], list[str]]:
    queries = build_search_queries(claim)
    if not queries:
        return [], []

    evidence: list[EvidenceItem] = []
    for q in queries:
        evidence.extend(search_ddgs(q, max_results=max_per_provider))
        evidence.extend(search_google_news_rss(q, max_results=max_per_provider))

    return _dedupe(evidence)[:12], queries
