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

# Aggregators / SEO mirrors that dominated DB evidence with low signal
BLOCKED_HOSTS = (
    "msn.com",
    "www.msn.com",
    "yahoo.com",
    "finance.yahoo.com",
    "news.yahoo.com",
    "bing.com",
    "news.google.com",
)

DEFENSE_HOSTS = (
    "defense.gov",
    "raf.mod.uk",
    "gov.uk",
    "baesystems.com",
    "janes.com",
    "defensenews.com",
    "thedrive.com",
    "twz.com",
    "navalnews.com",
    "airforce-technology.com",
    "armyrecognition.com",
)

# Flight / ADS-B / charter OSINT — often stronger than news wires for tail claims
AVIATION_HOSTS = (
    "flightradar24.com",
    "flightaware.com",
    "planefinder.net",
    "radarbox.com",
    "adsbexchange.com",
    "globe.adsbexchange.com",
    "skymeter.io",
    "map.flights",
    "airportia.com",
    "airframes.org",
    "jetphotos.com",
    "planespotters.net",
    "airfleets.net",
    "aeroin.net",
    "royaljetgroup.com",
)

# ICAO-style civil regs: A6-RJF, 4X-EKO, EP-IBB, 9H-VCA, G-ZBJA, N12345
# Prefix may include a digit (A6-, 4X-, 9H-). Require 3+ chars after hyphen
# so F-16 / B-52 style military designations rarely match.
AIRCRAFT_REG_RE = re.compile(
    r"\b(?:[A-Z0-9]{1,2}-[A-Z0-9]{3,5}|N\d{1,5}[A-Z]{0,2})\b",
    re.I,
)
# Avoid treating transport/fighter designations (C-130, KC-135, …) as civil regs
_MIL_DESIGNATION_RE = re.compile(
    r"^(?:[FCB]|KC|RC|EC|MC|AC|HC|UH|AH|CH|MH|SH|VC)-\d{2,4}[A-Z]{0,2}$",
    re.I,
)
FLIGHT_CLAIM_RE = re.compile(
    r"(?:"
    r"پرواز|هواپیما|رجیستر|رهگیری|بوئینگ|ایرباس|تشریفاتی|"
    r"flight|aircraft|tail\s*number|registration|ADS-?B|"
    r"Flightradar|Royal\s*Jet|BBJ|charter"
    r")",
    re.I,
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
    "ابوظبی": "Abu Dhabi",
    "تهران": "Tehran",
    "تل‌آویو": "Tel Aviv",
    "تل اویو": "Tel Aviv",
    "امارات": "UAE",
    "رویل جت": "Royal Jet",
    "رویال جت": "Royal Jet",
    "بسنت": "Bessent",
    "اسکات بسنت": "Scott Bessent",
    "آیزنکوت": "Eisenkot",
    "نتانیاهو": "Netanyahu",
    "سنتکام": "CENTCOM",
    "تایفون": "Typhoon",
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


def extract_aircraft_regs(text: str) -> list[str]:
    """Unique ICAO-style aircraft registrations from claim text."""
    seen: set[str] = set()
    out: list[str] = []
    for m in AIRCRAFT_REG_RE.finditer(text or ""):
        reg = m.group(0).upper()
        if reg in seen or _MIL_DESIGNATION_RE.match(reg):
            continue
        seen.add(reg)
        out.append(reg)
    return out


def is_flight_claim(text: str) -> bool:
    if extract_aircraft_regs(text):
        return True
    return bool(FLIGHT_CLAIM_RE.search(text or ""))


def _english_entity_query(text: str) -> str | None:
    found: list[str] = []
    for fa, en in ENTITY_EN.items():
        if fa in text and en not in found:
            found.append(en)
    if len(found) < 2:
        return None
    # Keep most relevant first few
    return " ".join(found[:5])


def _flight_search_queries(text: str) -> list[str]:
    """ID-first queries so ADS-B / tracker pages beat vague Emirates/Boeing news."""
    cleaned = _clean_text(text)
    regs = extract_aircraft_regs(cleaned)
    if not regs and not is_flight_claim(cleaned):
        return []

    queries: list[str] = []
    places: list[str] = []
    for fa, en in (
        ("ابوظبی", "Abu Dhabi"),
        ("تهران", "Tehran"),
        ("تل‌آویو", "Tel Aviv"),
        ("تل اویو", "Tel Aviv"),
    ):
        if fa in cleaned and en not in places:
            places.append(en)
    for en in ("Abu Dhabi", "Tehran", "Tel Aviv", "Ben Gurion"):
        if re.search(rf"\b{re.escape(en)}\b", cleaned, re.I) and en not in places:
            places.append(en)

    operator = ""
    if re.search(r"Royal\s*Jet|رویل\s*جت|رویال\s*جت", cleaned, re.I):
        operator = "Royal Jet"

    for reg in regs[:2]:
        queries.append(reg)
        queries.append(f"{reg} Flightradar24")
        queries.append(f"{reg} aircraft")
        if operator:
            queries.append(f"{reg} {operator}")
        if places:
            queries.append(f"{reg} {' '.join(places[:3])}")
        # Direct tracker lookups (DDG often surfaces these)
        queries.append(f"site:flightradar24.com {reg}")
        queries.append(f"site:planefinder.net {reg}")

    if operator and places:
        queries.append(f"{operator} {' '.join(places[:3])} flight")
    if operator and regs:
        queries.append(f"{operator} {regs[0]} Boeing BBJ")

    return queries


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
    has_reg = bool(extract_aircraft_regs(cleaned))
    technical = bool(re.search(r"APKWS|Hydra\s*70|سامانه\s*ضد|یوروفایتر|Eurofighter", cleaned, re.I))

    # Unique IDs first (tail numbers beat keyword soup)
    queries.extend(_flight_search_queries(cleaned))
    if technical:
        queries.extend(_technical_search_queries(cleaned))

    # EN entity anchors — longer FA keys first to prefer "Scott Bessent" over fragments
    found_en: list[str] = []
    for fa, en in sorted(ENTITY_EN.items(), key=lambda kv: -len(kv[0])):
        if fa in cleaned and en not in found_en:
            found_en.append(en)

    # Compact FA keyword query — skip when we already have strong EN/ID anchors
    if not has_reg and not technical and not found_en:
        tokens = [t for t in re.split(r"\s+", primary) if len(t) > 2 and t not in FA_STOP][:8]
        if tokens:
            queries.append(" ".join(tokens[:7]))

    if found_en and not has_reg:
        peopleish = [e for e in found_en if e not in {"Iran", "Israel", "United States", "UAE", "Gaza", "Hamas", "Hezbollah"}]
        head = peopleish[0] if peopleish else found_en[0]
        if "درآمد نفتی" in cleaned or re.search(r"\boil\b", cleaned, re.I):
            queries.append(f"{head} Iran oil revenue")
        elif technical:
            pass  # technical queries already added
        else:
            queries.append(" ".join((peopleish or found_en)[:3]))

    en = _english_entity_query(cleaned)
    if en and not has_reg and not technical:
        extra = []
        if "تروریست" in cleaned:
            extra.append("terrorist organization")
        if "مصاحبه" in cleaned:
            extra.append("interview")
        q = (en + " " + " ".join(extra)).strip()
        if q.lower() not in {x.lower() for x in queries}:
            queries.append(q)
        if "منصور عباس" in cleaned and "حماس" in cleaned:
            queries.append("Mansour Abbas Hamas terrorist organization")
            if "12" in cleaned or "۱۲" in cleaned:
                queries.append("Mansour Abbas Channel 12 Hamas OR N12")
            queries.append("Mansour Abbas Hamas Times of Israel OR Ynet OR Jerusalem Post")

    seen: set[str] = set()
    out: list[str] = []
    for q in queries:
        key = q.lower()
        # Allow short reg-only queries (e.g. "A6-RJF")
        min_len = 5 if AIRCRAFT_REG_RE.fullmatch(q.strip()) else 8
        if key in seen or len(q) < min_len:
            continue
        seen.add(key)
        out.append(q)
    return out[:8]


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


def _is_aviation_host(host: str) -> bool:
    for pref in AVIATION_HOSTS:
        if host == pref or host.endswith("." + pref):
            return True
    return False


def _is_defense_host(host: str) -> bool:
    for pref in DEFENSE_HOSTS:
        if host == pref or host.endswith("." + pref):
            return True
    return False


def _is_blocked_host(host: str) -> bool:
    for pref in BLOCKED_HOSTS:
        p = pref.removeprefix("www.")
        if host == p or host.endswith("." + p) or host == pref:
            return True
    return False


def _score(
    item: EvidenceItem,
    *,
    flight_mode: bool = False,
    technical_mode: bool = False,
) -> int:
    host = _host(item.url)
    if _is_blocked_host(host):
        return -100
    score = 0
    if flight_mode and _is_aviation_host(host):
        score += 140
    if technical_mode and _is_defense_host(host):
        score += 120
    for i, pref in enumerate(PREFERRED_HOSTS):
        if host == pref or host.endswith("." + pref):
            # Soften news-wire bias when verifying tail numbers / tech sheets
            score += (40 - i) if (flight_mode or technical_mode) else (100 - i)
            break
    if item.provider in {"news", "google-news"}:
        score += 2 if (flight_mode or technical_mode) else 5
    if item.provider == "web" and (flight_mode or technical_mode):
        score += 6
    if len(item.snippet or "") > 200:
        score += 8
    blob = f"{item.title} {item.url} {item.snippet}".upper()
    has_reg = bool(extract_aircraft_regs(blob))
    if has_reg:
        score += 35
    # Social is usually noise, but OSINT posts that cite the same tail are useful
    if "facebook.com" in host or "twitter.com" in host or "x.com" in host:
        score -= 10 if (flight_mode and has_reg) else 40
    return score


def _evidence_blob(item: EvidenceItem) -> str:
    return f"{item.title} {item.url} {item.snippet}"


def _filter_relevant_evidence(
    items: list[EvidenceItem],
    claim: str,
    *,
    must_match: list[str] | None = None,
) -> list[EvidenceItem]:
    """Drop keyword-soup hits that never mention claim anchors (esp. tail numbers)."""
    # Always drop blocked aggregators
    items = [e for e in items if not _is_blocked_host(_host(e.url))]

    regs = {r.upper() for r in extract_aircraft_regs(claim)}
    anchors = [a.strip() for a in (must_match or []) if a and len(a.strip()) >= 3]
    flightish = bool(regs) or is_flight_claim(claim)

    if not regs and not anchors and not flightish:
        return items

    # Soft place/operator anchors for flight claims without a hard ID match
    soft: list[str] = []
    cleaned = _clean_text(claim)
    for fa, en in ENTITY_EN.items():
        if fa in cleaned or re.search(rf"\b{re.escape(en)}\b", cleaned, re.I):
            soft.append(en.lower())
    if re.search(r"Royal\s*Jet|رویل\s*جت|رویال\s*جت", cleaned, re.I):
        soft.append("royal jet")

    kept: list[EvidenceItem] = []
    for item in items:
        blob = _evidence_blob(item)
        blob_u = blob.upper()
        blob_l = blob.lower()
        host = _host(item.url)

        if regs:
            if any(reg in blob_u for reg in regs):
                kept.append(item)
                continue
            # Tracker aircraft pages sometimes bury the reg only in path
            if _is_aviation_host(host) and any(
                reg.lower().replace("-", "") in host + item.url.lower()
                or reg.lower() in item.url.lower()
                for reg in regs
            ):
                kept.append(item)
                continue
            # No ID → discard (prevents Boeing stock / Emirates sports noise)
            continue

        if anchors:
            hits = sum(1 for a in anchors if a.lower() in blob_l)
            need = 1 if len(anchors) <= 2 else 2
            if hits >= need or _is_defense_host(host) or _is_aviation_host(host):
                kept.append(item)
            continue

        # Flight claim without parsed reg: require aviation host or 2 soft anchors
        soft_hits = sum(1 for s in soft if s and s in blob_l)
        if _is_aviation_host(host) or soft_hits >= 2:
            kept.append(item)

    # Hard ID / anchors with zero matches → empty is honest
    if regs or anchors:
        return kept
    return kept or items


def search_ddgs(
    query: str,
    *,
    max_results: int = 6,
    prefer_web: bool = False,
    timelimit: str | None = "m",
) -> list[EvidenceItem]:
    try:
        from ddgs import DDGS
    except ImportError:
        return []

    items: list[EvidenceItem] = []
    # Tail / tracker lookups: skip news-first (stocks, sports, unrelated Emirates)
    run_news = not prefer_web
    try:
        with DDGS(timeout=25) as client:
            if run_news:
                try:
                    news_kwargs: dict = {"max_results": max_results}
                    if timelimit:
                        news_kwargs["timelimit"] = timelimit
                    for row in client.news(query, **news_kwargs) or []:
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
                text_kwargs: dict = {
                    "region": "wt-wt",
                    "max_results": max_results + (2 if prefer_web else 0),
                    "backend": "auto",
                }
                if timelimit:
                    text_kwargs["timelimit"] = timelimit
                for row in client.text(query, **text_kwargs) or []:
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


def _query_is_id_or_tracker(q: str) -> bool:
    qs = q.strip()
    if AIRCRAFT_REG_RE.fullmatch(qs):
        return True
    if AIRCRAFT_REG_RE.search(qs) and re.search(
        r"flightradar|planefinder|aircraft|site:", qs, re.I
    ):
        return True
    return bool(re.search(r"site:(flightradar24|planefinder|radarbox|skymeter)", qs, re.I))


def _technical_search_queries(text: str) -> list[str]:
    """Weapon/system claims need OEM / MoD pages, not sports Hydra noise."""
    cleaned = _clean_text(text)
    q: list[str] = []
    if re.search(r"APKWS", cleaned, re.I):
        q.extend(
            [
                "APKWS II Typhoon RAF",
                "APKWS II BAE Systems",
                "AGR-20 APKWS Hydra 70",
                "site:gov.uk APKWS Typhoon",
            ]
        )
    if re.search(r"Hydra\s*70", cleaned, re.I):
        q.append("Hydra 70 rocket APKWS laser guidance")
    if re.search(r"تایفون|Typhoon", cleaned, re.I):
        q.append("Eurofighter Typhoon APKWS Middle East")
    return q


def gather_evidence(
    claim: str,
    *,
    queries: list[str] | None = None,
    must_match: list[str] | None = None,
    claim_type: str | None = None,
    max_per_provider: int = 5,
) -> tuple[list[EvidenceItem], list[str]]:
    """Wide multilingual search. Prefer caller-provided AI queries; fallback to heuristics."""
    ctype = (claim_type or "").lower().strip()
    flight_mode = ctype == "flight" or is_flight_claim(claim) or bool(extract_aircraft_regs(claim))
    technical_mode = ctype == "technical" or bool(
        re.search(r"APKWS|Hydra\s*70|سامانه\s*ضد", claim or "", re.I)
    )

    qlist = []
    for q in queries or []:
        qs = (q or "").strip()
        # Drop truncated/garbage AI queries ("the end the")
        if re.search(r"\bthe end the\b|\bprepare various\b$", qs, re.I):
            continue
        if len(qs.split()) > 14:
            qs = " ".join(qs.split()[:10])
        min_len = 5 if AIRCRAFT_REG_RE.fullmatch(qs) else 8
        if qs and len(qs) >= min_len:
            qlist.append(qs)

    heuristic = build_search_queries(claim)
    if technical_mode:
        heuristic = _technical_search_queries(claim) + heuristic

    if flight_mode or technical_mode:
        for q in heuristic:
            if q.lower() not in {x.lower() for x in qlist}:
                qlist.insert(0, q)
    elif not qlist:
        qlist = heuristic
    else:
        # Still merge a couple of heuristics for diversity
        for q in heuristic[:3]:
            if q.lower() not in {x.lower() for x in qlist}:
                qlist.append(q)

    if not qlist:
        return [], []

    # Cap queries for latency/token budget; keep ID / tech queries first
    if flight_mode:
        id_first = [q for q in qlist if _query_is_id_or_tracker(q) or extract_aircraft_regs(q)]
        rest = [q for q in qlist if q not in id_first]
        qlist = (id_first + rest)[:8]
    elif technical_mode:
        qlist = qlist[:7]
    else:
        qlist = qlist[:6]

    evidence: list[EvidenceItem] = []
    for q in qlist:
        prefer_web = (flight_mode and _query_is_id_or_tracker(q)) or (
            technical_mode and bool(re.search(r"site:|BAE|APKWS|gov\.uk", q, re.I))
        )
        # Aircraft / tech sheets are evergreen; don't time-box those lookups
        tl = None if prefer_web else "m"
        evidence.extend(
            search_ddgs(
                q,
                max_results=max_per_provider + (1 if prefer_web else 0),
                prefer_web=prefer_web,
                timelimit=tl,
            )
        )
        if not prefer_web:
            evidence.extend(search_google_news_rss(q, max_results=max_per_provider))

    deduped = _dedupe(evidence)
    filtered = _filter_relevant_evidence(deduped, claim, must_match=must_match)
    ranked = sorted(
        filtered,
        key=lambda e: _score(e, flight_mode=flight_mode, technical_mode=technical_mode),
        reverse=True,
    )[:16]
    ranked = enrich_evidence_with_pages(ranked, limit=5)
    ranked = sorted(
        ranked,
        key=lambda e: _score(e, flight_mode=flight_mode, technical_mode=technical_mode),
        reverse=True,
    )[:10]
    return ranked, qlist
