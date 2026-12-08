"""Persian (fallback English) Wikipedia narrative for country history pages.

Wikipedia 'History of X' articles are organized chronologically as top-level
sections (toclevel=1): prehistoric → ancient → medieval → modern, etc.
We expose that TOC as `periods` and the lead extract as `summary`.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote

from src.history.http import client

logger = logging.getLogger(__name__)

_SKIP = re.compile(
    r"(جستارهای وابسته|یادداشت|پانویس|منابع|پیوند به بیرون|برای مطالعه|"
    r"see also|notes|references|external links|bibliography|further reading|"
    r"citations|sources|galley|gallery|navbox)",
    re.I,
)

# Years often appear in FA section titles like «دوره مدرن اولیه (۱۵۰۱–۱۹۲۵)»
_YEAR_SPAN = re.compile(
    r"[\(\[（]\s*([۰-۹0-9\-–−]+)\s*[–\-−]\s*([۰-۹0-9\-–−]+|اکنون|now|present)\s*[\)\]）]",
    re.I,
)
_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")


def _to_ascii_digits(s: str) -> str:
    return s.translate(_FA_DIGITS)


def _parse_span_years(title: str) -> tuple[int | None, int | None]:
    m = _YEAR_SPAN.search(title)
    if not m:
        return None, None
    a = _to_ascii_digits(m.group(1)).replace("−", "-").strip()
    b = _to_ascii_digits(m.group(2)).replace("−", "-").strip().lower()
    try:
        start = int(a)
    except ValueError:
        start = None
    if b in {"اکنون", "now", "present", "today"}:
        end = None
    else:
        try:
            end = int(b)
        except ValueError:
            end = None
    return start, end


def _get_json(url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    with client() as http:
        r = http.get(url, params=params)
        r.raise_for_status()
        return r.json()


def page_exists(lang: str, title: str) -> bool:
    data = _get_json(
        f"https://{lang}.wikipedia.org/w/api.php",
        {
            "action": "query",
            "titles": title,
            "format": "json",
            "formatversion": "2",
            "redirects": "1",
        },
    )
    pages = data.get("query", {}).get("pages") or []
    if not pages:
        return False
    return not pages[0].get("missing")


def resolve_history_page(
    *,
    fa_title: str | None,
    en_title: str | None,
    guess_fa: str,
    guess_en: str,
) -> dict[str, Any]:
    """Pick best available history article (prefer FA)."""
    candidates_fa = [t for t in (fa_title, guess_fa) if t]
    for title in candidates_fa:
        if page_exists("fa", title):
            return {"lang": "fa", "title": title, "fallback": False}

    candidates_en = [t for t in (en_title, guess_en) if t]
    for title in candidates_en:
        if page_exists("en", title):
            # Try langlinks to FA
            fa_via = langlink_title("en", title, "fa")
            if fa_via and page_exists("fa", fa_via):
                return {"lang": "fa", "title": fa_via, "fallback": False}
            return {"lang": "en", "title": title, "fallback": True}

    return {"lang": None, "title": None, "fallback": True}


def langlink_title(from_lang: str, title: str, to_lang: str) -> str | None:
    data = _get_json(
        f"https://{from_lang}.wikipedia.org/w/api.php",
        {
            "action": "query",
            "titles": title,
            "prop": "langlinks",
            "lllang": to_lang,
            "format": "json",
            "formatversion": "2",
            "redirects": "1",
        },
    )
    pages = data.get("query", {}).get("pages") or []
    if not pages:
        return None
    links = pages[0].get("langlinks") or []
    if not links:
        return None
    return links[0].get("title")


def summary(lang: str, title: str) -> dict[str, Any]:
    encoded = quote(title.replace(" ", "_"), safe="")
    data = _get_json(
        f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{encoded}",
    )
    return {
        "title": data.get("title") or title,
        "extract": data.get("extract") or "",
        "description": data.get("description") or "",
        "url": (data.get("content_urls") or {}).get("desktop", {}).get("page")
        or f"https://{lang}.wikipedia.org/wiki/{encoded}",
        "thumbnail": ((data.get("thumbnail") or {}).get("source")),
        "qid": data.get("wikibase_item"),
        "lang": lang,
    }


def periods(lang: str, title: str) -> list[dict[str, Any]]:
    """Top-level chronological sections from the history article TOC."""
    data = _get_json(
        f"https://{lang}.wikipedia.org/w/api.php",
        {
            "action": "parse",
            "page": title,
            "prop": "sections",
            "format": "json",
            "formatversion": "2",
            "redirects": "1",
        },
    )
    sections = (data.get("parse") or {}).get("sections") or []
    out: list[dict[str, Any]] = []
    for s in sections:
        if int(s.get("toclevel") or 99) != 1:
            continue
        line = (s.get("line") or "").strip()
        if not line or _SKIP.search(line):
            continue
        start_y, end_y = _parse_span_years(line)
        out.append(
            {
                "index": s.get("index"),
                "number": s.get("number"),
                "title": line,
                "anchor": s.get("anchor") or "",
                "start_year": start_y,
                "end_year": end_y,
                "source": f"wikipedia:{lang}",
            }
        )
    return out


def _html_to_text(html: str) -> str:
    """Rough HTML → readable plain text for mobile history cards."""
    from html import unescape

    if not html:
        return ""
    html = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", html, flags=re.I | re.S)
    # Drop in-section TOC / edit links / tables (navboxes)
    html = re.sub(
        r'<div[^>]*(?:id=["\']toc["\']|class=["\'][^"\']*\btoc\b)[^>]*>.*?</div>',
        "",
        html,
        flags=re.I | re.S,
    )
    html = re.sub(
        r'<div[^>]*class=["\'][^"\']*mw-editsection[^"\']*["\'][^>]*>.*?</div>',
        "",
        html,
        flags=re.I | re.S,
    )
    html = re.sub(r"<table\b[^>]*>.*?</table>", "", html, flags=re.I | re.S)
    html = re.sub(r"<br\s*/?>", "\n", html, flags=re.I)
    html = re.sub(r"</p\s*>", "\n\n", html, flags=re.I)
    html = re.sub(r"</(div|h[1-6]|li|tr|blockquote)\s*>", "\n", html, flags=re.I)
    text = re.sub(r"<[^>]+>", "", html)
    text = unescape(text)
    text = text.replace("\xa0", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return _strip_section_chrome(text)


def _strip_section_chrome(text: str, title: str | None = None) -> str:
    """Drop TOC outlines, hatnotes, and repeated section titles from the top."""
    if not text:
        return ""
    lines = text.splitlines()
    outline = re.compile(
        r"^\s*(?:\d+(?:[.\-–]\d+)*|[۰-۹]+(?:[.\-–][۰-۹]+)*)\s+\S+"
    )
    hat = re.compile(
        r"^(?:فهرست|Contents|TOC|مقالهٔ?\s*اصلی|مقاله‌های\s*اصلی|همچنین\s*ببینید|"
        r"Main article|See also|Further information)\b",
        re.I,
    )
    i = 0
    title_n = (title or "").strip()
    while i < len(lines):
        line = lines[i].strip()
        if not line:
            i += 1
            continue
        if hat.match(line) or outline.match(line):
            i += 1
            continue
        if title_n and (line == title_n or line.rstrip(":") == title_n):
            i += 1
            continue
        break
    return "\n".join(lines[i:]).strip()


def section_plain(
    lang: str,
    title: str,
    section_index: str | int,
    *,
    max_chars: int = 1400,
) -> str:
    """Fetch one wiki section (incl. subsections) as plain text via parse API."""
    data = _get_json(
        f"https://{lang}.wikipedia.org/w/api.php",
        {
            "action": "parse",
            "page": title,
            "prop": "text",
            "section": str(section_index),
            "disableeditsection": "1",
            "format": "json",
            "formatversion": "2",
            "redirects": "1",
        },
    )
    raw = (data.get("parse") or {}).get("text") or ""
    if isinstance(raw, dict):
        raw = raw.get("*") or ""
    text = _html_to_text(str(raw))
    # Caller may pass title via closure; strip generic chrome here
    text = _strip_section_chrome(text)
    if len(text) > max_chars:
        cut = text[: max_chars - 1]
        # Prefer ending on a paragraph/sentence boundary
        for sep in ("\n\n", "۔", ".", "!", "?", "\n"):
            pos = cut.rfind(sep)
            if pos >= int(max_chars * 0.55):
                cut = cut[: pos + (0 if sep == "\n\n" else len(sep))]
                break
        text = cut.rstrip() + "…"
    return text


def section_extracts(
    lang: str,
    title: str,
    *,
    period_rows: list[dict[str, Any]] | None = None,
    max_sections: int = 14,
    max_chars: int = 1400,
) -> list[dict[str, Any]]:
    """
    Plain-text extracts aligned to TOC periods.

    Uses parse?section=N (reliable) instead of splitting the full-page extract
    (which breaks on nested headings and mismatches TOC titles).
    """
    rows = period_rows if period_rows is not None else periods(lang, title)
    items: list[dict[str, Any]] = []
    for p in rows[:max_sections]:
        idx = p.get("index")
        heading = (p.get("title") or "").strip()
        if idx is None or not heading:
            continue
        if _SKIP.search(heading):
            continue
        try:
            body = section_plain(lang, title, idx, max_chars=max_chars)
            body = _strip_section_chrome(body, heading)
        except Exception as exc:
            logger.warning("section %s/%s#%s failed: %s", lang, title, idx, exc)
            body = ""
        items.append(
            {
                "title": heading,
                "text": body,
                "index": str(idx),
                "start_year": p.get("start_year"),
                "end_year": p.get("end_year"),
            }
        )
    return items
