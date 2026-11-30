from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote_plus, unquote, urlparse, parse_qs

import feedparser
import httpx
from bs4 import BeautifulSoup

from src.models import EvidenceItem

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Broad emoji / channel noise strip
EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F9FF"
    "\U00002600-\U000027BF"
    "\U0001FA00-\U0001FAFF"
    "\U0000200D"
    "\U0000FE0F"
    "]+",
    re.UNICODE,
)
NOISE_LINE = re.compile(
    r"HIMARS|Leopard|✍|@\w+|https?://\S+|منبع?[:：].*$|کانال[:：].*$",
    re.I | re.M,
)

# Prefer these outlets when ranking evidence
PREFERRED_HOSTS = (
    "timesofisrael.com",
    "ynetnews.com",
    "ynet.co.il",
    "jpost.com",
    "haaretz.com",
    "reuters.com",
    "apnews.com",
    "bbc.com",
    "bbc.co.uk",
    "aljazeera.com",
    "alarabiya.net",
    "independentarabia.com",
    "i24news.tv",
    "axios.com",
    "nytimes.com",
    "washingtonpost.com",
    "theguardian.com",
    "france24.com",
    "dw.com",
)

FA_STOP = {
    "که", "در", "از", "به", "با", "برای", "این", "آن", "را", "یک", "هم",
    "یا", "تا", "بعد", "پس", "اگر", "اما", "چون", "روی", "بود", "شد",
    "است", "هست", "کرد", "گفت", "می‌شود", "ميشود",
}

# Common FA→EN entity hints for better international search
ENTITY_EN = {
    "منصور عباس": "Mansour Abbas",
    "حماس": "Hamas",
    "رعم": "Raam",
    "رعام": "Raam",
    "اسرائیل": "Israel",
    "غزه": "Gaza",
    "نتانیاهو": "Netanyahu",
    "حزب‌الله": "Hezbollah",
    "حزب الله": "Hezbollah",
    "ایران": "Iran",
    "آمریکا": "United States",
    "کانال 12": "Channel 12",
    "کانال ۱۲": "Channel 12",
    "شبکه 12": "Channel 12 N12",
    "شبکه ۱۲": "Channel 12 N12",
}


def _clean_text(text: str) -> str:
    cleaned = EMOJI_RE.sub(" ", text or "")
    cleaned = NOISE_LINE.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—|")
    return cleaned


def _english_entity_query(text: str) -> str | None:
    found: list[str] = []
    for fa, en in ENTITY_EN.items():
        if fa in text and en not in found:
            found.append(en)
    if len(found) < 2:
        return None
    # Keep most relevant first few
    return " ".join(found[:5])


def build_search_queries(text: str) -> list[str]:
    """Build short FA + EN searchable queries (not the whole noisy post)."""
    cleaned = _clean_text(text)
    if not cleaned:
        return []

    parts = re.split(r"[.\n!?؟]+", cleaned)
    parts = [p.strip(" -–—|") for p in parts if len(p.strip()) >= 16]
    primary = parts[0] if parts else cleaned
    primary = primary[:120].strip()

    queries: list[str] = []

    # Compact FA keyword query
    tokens = [t for t in re.split(r"\s+", primary) if len(t) > 2 and t not in FA_STOP][:10]
    if tokens:
        queries.append(" ".join(tokens[:8]))

    if primary and primary not in queries:
        queries.append(primary)

    en = _english_entity_query(cleaned)
    if en:
        extra = []
        if "تروریست" in cleaned:
            extra.append("terrorist organization")
        if "مصاحبه" in cleaned:
            extra.append("interview")
        queries.append((en + " " + " ".join(extra)).strip())
        # Targeted English headlines for major outlets
        if "منصور عباس" in cleaned and "حماس" in cleaned:
            queries.append("Mansour Abbas Hamas terrorist organization")
            if "12" in cleaned or "۱۲" in cleaned:
                queries.append("Mansour Abbas Channel 12 Hamas OR N12")
            queries.append("Mansour Abbas Hamas Times of Israel OR Ynet OR Jerusalem Post")

    # Second sentence if useful
    if len(parts) > 1 and len(parts[1]) >= 24:
        queries.append(parts[1][:100].strip())

    seen: set[str] = set()
    out: list[str] = []
    for q in queries:
        key = q.lower()
        if key in seen or len(q) < 10:
            continue
        seen.add(key)
        out.append(q)
    return out[:5]


def _unwrap_google_news_url(url: str) -> str:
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


def _host(url: str) -> str:
    try:
        return urlparse(url).netloc.lower().removeprefix("www.")
    except Exception:
        return ""


def _score(item: EvidenceItem) -> int:
    host = _host(item.url)
    score = 0
    for i, pref in enumerate(PREFERRED_HOSTS):
        if host == pref or host.endswith("." + pref):
            score += 100 - i
            break
    if item.provider in {"news", "google-news"}:
        score += 5
    if len(item.snippet or "") > 200:
        score += 8
    if "facebook.com" in host or "twitter.com" in host or "x.com" in host:
        score -= 40
    return score


def search_ddgs(query: str, *, max_results: int = 6) -> list[EvidenceItem]:
    try:
        from ddgs import DDGS
    except ImportError:
        return []

    items: list[EvidenceItem] = []
    try:
        with DDGS(timeout=25) as client:
            try:
                for row in client.news(query, max_results=max_results, timelimit="m") or []:
                    url = row.get("url") or row.get("href") or ""
                    items.append(
                        EvidenceItem(
                            title=(row.get("title") or "").strip() or url,
                            url=url,
                            snippet=(row.get("body") or row.get("excerpt") or "").strip(),
                            provider="news",
                        )
                    )
            except Exception:
                pass
            try:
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
                pass
    except Exception:
        return items
    return _dedupe(items)


def search_google_news_rss(query: str, *, max_results: int = 6) -> list[EvidenceItem]:
    q = quote_plus(query)
    urls = [
        f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en",
        f"https://news.google.com/rss/search?q={q}&hl=fa&gl=IR&ceid=IR:fa",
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
                items.append(
                    EvidenceItem(
                        title=title.strip() or link,
                        url=link,
                        snippet=re.sub("<[^<]+?>", "", getattr(entry, "summary", "") or ""),
                        provider="google-news",
                    )
                )
    return _dedupe(items)


def _extract_article_text(html: str) -> str:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "aside", "form"]):
        tag.decompose()

    # Prefer article / main blocks
    blocks = []
    for sel in ("article", "main", "[role=main]", ".article-body", ".story-body"):
        for node in soup.select(sel):
            blocks.append(node.get_text(" ", strip=True))
    if not blocks:
        blocks = [soup.get_text(" ", strip=True)]

    text = max(blocks, key=len) if blocks else ""
    text = re.sub(r"\s+", " ", text).strip()
    return text[:1800]


def enrich_evidence_with_pages(items: list[EvidenceItem], *, limit: int = 5) -> list[EvidenceItem]:
    """Fetch top pages and replace thin snippets with article excerpts."""
    targets = [e for e in items if e.url.startswith("http")][:limit]
    if not targets:
        return items

    headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9,fa;q=0.8"}
    enriched: dict[str, str] = {}

    def fetch_one(url: str) -> tuple[str, str]:
        try:
            with httpx.Client(timeout=18.0, follow_redirects=True, headers=headers) as client:
                resp = client.get(url)
                if resp.status_code >= 400:
                    return url, ""
                ctype = resp.headers.get("content-type", "")
                if "html" not in ctype and "text" not in ctype:
                    return url, ""
                return url, _extract_article_text(resp.text)
        except Exception:
            return url, ""

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(fetch_one, e.url) for e in targets]
        for fut in as_completed(futs):
            url, text = fut.result()
            if text and len(text) > 120:
                enriched[url] = text

    out: list[EvidenceItem] = []
    for e in items:
        snippet = enriched.get(e.url) or e.snippet
        out.append(e.model_copy(update={"snippet": snippet}))
    return out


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


def gather_evidence(
    claim: str,
    *,
    queries: list[str] | None = None,
    max_per_provider: int = 5,
) -> tuple[list[EvidenceItem], list[str]]:
    """Wide multilingual search. Prefer caller-provided AI queries; fallback to heuristics."""
    qlist = [q.strip() for q in (queries or []) if q and len(q.strip()) >= 8]
    if not qlist:
        qlist = build_search_queries(claim)
    if not qlist:
        return [], []

    # Cap queries for latency/token budget while keeping language diversity
    qlist = qlist[:6]

    evidence: list[EvidenceItem] = []
    for q in qlist:
        evidence.extend(search_ddgs(q, max_results=max_per_provider))
        evidence.extend(search_google_news_rss(q, max_results=max_per_provider))

    ranked = sorted(_dedupe(evidence), key=_score, reverse=True)[:16]
    ranked = enrich_evidence_with_pages(ranked, limit=6)
    ranked = sorted(ranked, key=_score, reverse=True)[:12]
    return ranked, qlist
