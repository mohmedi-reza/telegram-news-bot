"""Historical monarch lists from Wikipedia tables + Wikidata dynasties.

Office-based Wikidata queries miss most ancient rulers (e.g. Achaemenids).
This module fills that gap with dynasty membership and curated FA/EN list pages.
"""

from __future__ import annotations

import logging
import re
from html.parser import HTMLParser
from typing import Any

from src.history.http import client
from src.history.wikidata import _lit, _sparql, _year_from_xsd

logger = logging.getLogger(__name__)

_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")

# Soft name hints used when auto-discovering Wikipedia list pages
COUNTRY_NAME_HINTS: dict[str, tuple[str, str]] = {
    "AE": ("United Arab Emirates", "امارات متحده عربی"),
    "AF": ("Afghanistan", "افغانستان"),
    "CN": ("China", "چین"),
    "DE": ("Germany", "آلمان"),
    "EG": ("Egypt", "مصر"),
    "FR": ("France", "فرانسه"),
    "GB": ("United Kingdom", "بریتانیا"),
    "IL": ("Israel", "اسرائیل"),
    "IN": ("India", "هند"),
    "IQ": ("Iraq", "عراق"),
    "IR": ("Iran", "ایران"),
    "JP": ("Japan", "ژاپن"),
    "LB": ("Lebanon", "لبنان"),
    "PK": ("Pakistan", "پاکستان"),
    "PS": ("Palestine", "فلسطین"),
    "QA": ("Qatar", "قطر"),
    "RU": ("Russia", "روسیه"),
    "SA": ("Saudi Arabia", "عربستان سعودی"),
    "SY": ("Syria", "سوریه"),
    "TR": ("Turkey", "ترکیه"),
    "UA": ("Ukraine", "اوکراین"),
    "US": ("United States", "ایالات متحده آمریکا"),
    "YE": ("Yemen", "یمن"),
}

# Preferred Wikipedia list pages (verified titles). Discovery fills gaps.
COUNTRY_LIST_ALIASES: dict[str, list[dict[str, Any]]] = {
    "AE": [
        {"lang": "en", "title": "List of rulers of the United Arab Emirates", "position_fa": "حاکم"},
        {"lang": "en", "title": "President of the United Arab Emirates", "position_fa": "رئیس‌جمهور"},
    ],
    "AF": [
        {"lang": "en", "title": "List of heads of state of Afghanistan", "position_fa": "رئیس کشور"},
        {"lang": "en", "title": "List of monarchs of Afghanistan", "position_fa": "پادشاه"},
        {"lang": "fa", "title": "فهرست سران کشور افغانستان", "position_fa": "رئیس کشور"},
    ],
    "CN": [
        {"lang": "en", "title": "List of Chinese monarchs", "position_fa": "امپراتور"},
        {"lang": "en", "title": "List of presidents of the People's Republic of China", "position_fa": "رئیس‌جمهور"},
        {"lang": "fa", "title": "فهرست امپراتورهای چین", "position_fa": "امپراتور"},
    ],
    "DE": [
        {"lang": "en", "title": "List of German monarchs", "position_fa": "پادشاه"},
        {"lang": "en", "title": "List of presidents of Germany", "position_fa": "رئیس‌جمهور"},
        {"lang": "en", "title": "List of chancellors of Germany", "position_fa": "صدراعظم"},
        {"lang": "fa", "title": "فهرست فرمانروایان آلمان", "position_fa": "فرمانروا"},
    ],
    "EG": [
        {"lang": "en", "title": "List of pharaohs", "bce": True, "position_fa": "فرعون"},
        {"lang": "en", "title": "List of presidents of Egypt", "position_fa": "رئیس‌جمهور"},
        {"lang": "en", "title": "List of kings of Egypt", "position_fa": "پادشاه"},
        {"lang": "fa", "title": "فهرست رئیس‌جمهورهای مصر", "position_fa": "رئیس‌جمهور"},
    ],
    "FR": [
        {"lang": "en", "title": "List of French monarchs", "position_fa": "پادشاه"},
        {"lang": "en", "title": "List of presidents of France", "position_fa": "رئیس‌جمهور"},
        {"lang": "fa", "title": "فهرست فرمانروایان فرانسه", "position_fa": "فرمانروا"},
        {"lang": "fa", "title": "فهرست رئیس‌جمهورهای فرانسه", "position_fa": "رئیس‌جمهور"},
    ],
    "GB": [
        {"lang": "en", "title": "List of English monarchs", "position_fa": "پادشاه"},
        {"lang": "en", "title": "List of British monarchs", "position_fa": "پادشاه"},
        {"lang": "en", "title": "List of prime ministers of the United Kingdom", "position_fa": "نخست‌وزیر"},
        {"lang": "fa", "title": "فهرست فرمانروایان بریتانیا", "position_fa": "فرمانروا"},
    ],
    "IL": [
        {"lang": "en", "title": "List of presidents of Israel", "position_fa": "رئیس‌جمهور"},
        {"lang": "en", "title": "List of prime ministers of Israel", "position_fa": "نخست‌وزیر"},
        {"lang": "fa", "title": "فهرست رئیس‌جمهورهای اسرائیل", "position_fa": "رئیس‌جمهور"},
    ],
    "IN": [
        {"lang": "en", "title": "List of Indian monarchs", "position_fa": "پادشاه"},
        {"lang": "en", "title": "List of emperors of the Mughal Empire", "position_fa": "امپراتور"},
        {"lang": "en", "title": "List of presidents of India", "position_fa": "رئیس‌جمهور"},
        {"lang": "fa", "title": "فهرست رئیس‌جمهورهای هند", "position_fa": "رئیس‌جمهور"},
    ],
    "IQ": [
        {"lang": "en", "title": "List of kings of Iraq", "position_fa": "پادشاه"},
        {"lang": "en", "title": "List of presidents of Iraq", "position_fa": "رئیس‌جمهور"},
        {"lang": "fa", "title": "فهرست پادشاهان عراق", "position_fa": "پادشاه"},
        {"lang": "fa", "title": "فهرست رئیس‌جمهورهای عراق", "position_fa": "رئیس‌جمهور"},
    ],
    "JP": [
        {"lang": "en", "title": "List of emperors of Japan", "bce": True, "position_fa": "امپراتور"},
        {"lang": "en", "title": "List of prime ministers of Japan", "position_fa": "نخست‌وزیر"},
        {"lang": "fa", "title": "فهرست امپراتورهای ژاپن", "position_fa": "امپراتور"},
    ],
    "LB": [
        {"lang": "en", "title": "List of presidents of Lebanon", "position_fa": "رئیس‌جمهور"},
    ],
    "PK": [
        {"lang": "en", "title": "List of presidents of Pakistan", "position_fa": "رئیس‌جمهور"},
        {"lang": "en", "title": "List of prime ministers of Pakistan", "position_fa": "نخست‌وزیر"},
        {"lang": "fa", "title": "فهرست رئیس‌جمهورهای پاکستان", "position_fa": "رئیس‌جمهور"},
    ],
    "PS": [
        {"lang": "en", "title": "President of the Palestinian National Authority", "position_fa": "رئیس"},
        {"lang": "en", "title": "List of presidents of the State of Palestine", "position_fa": "رئیس"},
    ],
    "QA": [
        {"lang": "en", "title": "Emir of Qatar", "position_fa": "امیر"},
        {"lang": "en", "title": "List of emirs of Qatar", "position_fa": "امیر"},
    ],
    "RU": [
        {"lang": "en", "title": "List of Russian monarchs", "position_fa": "تزار"},
        {"lang": "en", "title": "List of presidents of Russia", "position_fa": "رئیس‌جمهور"},
        {"lang": "en", "title": "List of leaders of the Soviet Union", "position_fa": "رهبر"},
        {"lang": "fa", "title": "فهرست فرمانروایان روسیه", "position_fa": "فرمانروا"},
        {"lang": "fa", "title": "فهرست رئیس‌جمهورهای روسیه", "position_fa": "رئیس‌جمهور"},
    ],
    "SA": [
        {"lang": "en", "title": "List of rulers of Saudi Arabia", "position_fa": "پادشاه"},
        {"lang": "en", "title": "King of Saudi Arabia", "position_fa": "پادشاه"},
        {"lang": "fa", "title": "فهرست پادشاهان عربستان سعودی", "position_fa": "پادشاه"},
    ],
    "SY": [
        {"lang": "en", "title": "List of presidents of Syria", "position_fa": "رئیس‌جمهور"},
        {"lang": "en", "title": "List of Syrian monarchs", "position_fa": "پادشاه"},
        {"lang": "fa", "title": "فهرست رئیس‌جمهورهای سوریه", "position_fa": "رئیس‌جمهور"},
    ],
    "TR": [
        {"lang": "en", "title": "List of sultans of the Ottoman Empire", "position_fa": "سلطان"},
        {"lang": "en", "title": "List of presidents of Turkey", "position_fa": "رئیس‌جمهور"},
        {"lang": "fa", "title": "فهرست سلاطین امپراتوری عثمانی", "position_fa": "سلطان"},
        {"lang": "fa", "title": "فهرست رئیس‌جمهورهای ترکیه", "position_fa": "رئیس‌جمهور"},
    ],
    "UA": [
        {"lang": "en", "title": "List of presidents of Ukraine", "position_fa": "رئیس‌جمهور"},
        {"lang": "en", "title": "List of rulers of Ukraine", "position_fa": "فرمانروا"},
        {"lang": "fa", "title": "فهرست رئیس‌جمهورهای اوکراین", "position_fa": "رئیس‌جمهور"},
    ],
    "US": [
        {"lang": "en", "title": "List of presidents of the United States", "position_fa": "رئیس‌جمهور"},
        {"lang": "fa", "title": "فهرست رئیس‌جمهورهای ایالات متحده آمریکا", "position_fa": "رئیس‌جمهور"},
    ],
    "YE": [
        {"lang": "en", "title": "List of heads of state of Yemen", "position_fa": "رئیس کشور"},
        {"lang": "en", "title": "Imams of Yemen", "position_fa": "امام"},
        {"lang": "en", "title": "List of presidents of Yemen", "position_fa": "رئیس‌جمهور"},
    ],
}

# Wikidata dynasty QIDs used to pull P39 reigns for a country
COUNTRY_DYNASTIES: dict[str, list[str]] = {
    "IR": [
        "Q13527812",  # Achaemenid dynasty
        "Q705904",  # Seleucid dynasty
        "Q12818551",  # Arsacid dynasty of Parthia
        "Q15955102",  # Sasanian dynasty
        "Q486181",  # Samanid dynasty
        "Q273874",  # Buyid dynasty
        "Q3708255",  # Seljuk dynasty
        "Q486918",  # Anushtegin / Khwarazmian
        "Q178084",  # Ilkhanate (entity; some rulers linked via P53/P39)
        "Q20737645",  # Timurid dynasty
        "Q161205",  # Safavid dynasty
        "Q388739",  # Afsharid dynasty
        "Q97629053",  # Zand dynasty
        "Q189326",  # Qajar dynasty
        "Q207991",  # Pahlavi dynasty
    ],
}

# Curated Wikipedia monarch tables (FA preferred)
COUNTRY_MONARCH_LISTS: dict[str, list[dict[str, Any]]] = {
    "IR": [
        {
            "lang": "fa",
            "title": "فهرست شاهنشاهان هخامنشی",
            "bce": True,
            "position_fa": "شاهنشاه",
            "dynasty_fa": "دودمان هخامنشی",
        },
        {
            "lang": "fa",
            "title": "فهرست شاهان ماد",
            "bce": True,
            "position_fa": "شاه",
            "dynasty_fa": "ماد",
        },
        {
            "lang": "fa",
            "title": "فهرست شاهان ایلام",
            "bce": True,
            "position_fa": "شاه",
            "dynasty_fa": "ایلام",
        },
        {
            "lang": "fa",
            "title": "فهرست شاهان سلوکی",
            "bce": True,
            "position_fa": "شاه",
            "dynasty_fa": "دودمان سلوکی",
        },
        {
            "lang": "fa",
            "title": "فهرست شاهان اشکانی",
            "bce": True,
            "position_fa": "شاه",
            "dynasty_fa": "اشکانیان",
        },
        {
            "lang": "fa",
            "title": "فهرست شاهنشاهان ساسانی",
            "bce": False,
            "position_fa": "شاهنشاه",
            "dynasty_fa": "خاندان ساسان",
        },
        {
            "lang": "en",
            "title": "List of Samanid amirs",
            "bce": False,
            "position_fa": "امیر",
            "dynasty_fa": "سامانیان",
        },
        {
            "lang": "en",
            "title": "Ilkhanate",
            "bce": False,
            "position_fa": "ایلخان",
            "dynasty_fa": "ایلخانان",
        },
        {
            "lang": "fa",
            "title": "فهرست شاهان صفوی",
            "bce": False,
            "position_fa": "شاه",
            "dynasty_fa": "دودمان صفوی",
        },
        {
            "lang": "fa",
            "title": "فهرست شاهان قاجار",
            "bce": False,
            "position_fa": "شاه",
            "dynasty_fa": "دودمان قاجار",
        },
    ],
}

_HEAD_OFFICE = re.compile(
    r"(شاهنشاه|پادشاه بزرگ|پادشاه|شاه|سلطان|امپراتوری?|خلیفه|رهبر|امیر|خان|"
    r"رئیس.?جمهور|تزار|ملکه|ولیعهد|king of kings|great king|shah|sultan|"
    r"emperor|pharaoh|seleucid ruler|timurid sultan|\bruler\b|\bking\b|"
    r"basileus|\bemir\b|\bamir\b|\bkhan\b|ilkhan|padishah)",
    re.I,
)
_SKIP_OFFICE = re.compile(
    r"(فرعون|شهبانو|ملکه همسر|ملکه ایران|ولیعهد|consort|queen consort|"
    r"padshah begum|governor|mughal emperor)",
    re.I,
)


def _ascii_digits(s: str) -> str:
    return str(s or "").translate(_FA_DIGITS)


def _clean_wiki_name(name: str) -> str:
    s = str(name or "").strip()
    s = re.sub(r"\{\{درشت\|([^}]+)\}\}", r"\1", s)
    s = re.sub(r"\[\[([^\]|]+)\|([^\]]+)\]\]", r"\2", s)
    s = re.sub(r"\[\[([^\]]+)\]\]", r"\1", s)
    s = re.sub(r"'+", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _ruler_row(
    *,
    qid: str | None,
    name_fa: str,
    position_fa: str,
    start_year: int | None,
    end_year: int | None,
    source: str,
    dynasty_fa: str = "",
) -> dict[str, Any]:
    duration = None
    if start_year is not None and end_year is not None:
        duration = abs(end_year - start_year)
    return {
        "qid": qid or "",
        "name_fa": name_fa,
        "position_fa": position_fa,
        "dynasty_fa": dynasty_fa,
        "start": None,
        "end": None,
        "start_year": start_year,
        "end_year": end_year,
        "duration_years": duration,
        "source": source,
    }


def _fill_open_ends(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """For sorted reigns missing an end, borrow next start when the gap is small."""
    ordered = sorted(
        rows,
        key=lambda r: (
            r.get("start_year") is None,
            r.get("start_year") if r.get("start_year") is not None else 0,
            r.get("name_fa") or "",
        ),
    )
    for i, row in enumerate(ordered):
        if row.get("end_year") is not None:
            continue
        rs = row.get("start_year")
        for nxt in ordered[i + 1 :]:
            ns = nxt.get("start_year")
            if ns is None or rs is None:
                continue
            if ns <= rs:
                continue
            # Avoid bridging multi-decade gaps with a guessed end date
            if abs(ns - rs) > 45:
                break
            row["end_year"] = ns
            row["duration_years"] = abs(ns - rs)
            break
    return ordered


def _dynasty_query_batch(ids: list[str], *, limit: int) -> list[dict[str, Any]]:
    values = " ".join(f"wd:{d}" for d in ids)
    q = f"""
    SELECT DISTINCT ?person ?personLabel ?start ?end ?positionLabel ?dynastyLabel WHERE {{
      VALUES ?dynasty {{ {values} }}
      ?person wdt:P31 wd:Q5 ;
              wdt:P53 ?dynasty ;
              p:P39 ?stmt .
      ?stmt ps:P39 ?office ;
            pq:P580 ?start .
      OPTIONAL {{ ?stmt pq:P582 ?end }}
      BIND(?office AS ?position)
      FILTER NOT EXISTS {{ ?person wdt:P31 wd:Q95074 }}
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "fa,en". }}
    }}
    ORDER BY ?start
    LIMIT {int(limit)}
    """
    try:
        return _sparql(q)
    except Exception as exc:
        logger.warning("dynasty rulers SPARQL failed for %s: %s", ids, exc)
        return []


def rulers_from_dynasties(
    dynasty_qids: list[str],
    *,
    limit: int = 400,
) -> list[dict[str, Any]]:
    ids = [d for d in dynasty_qids if d and d.startswith("Q")]
    if not ids:
        return []

    # Batch to avoid Wikidata timeouts on large VALUES lists
    bindings: list[dict[str, Any]] = []
    batch_size = 4
    per_batch_limit = max(80, limit // max(1, (len(ids) + batch_size - 1) // batch_size))
    for i in range(0, len(ids), batch_size):
        chunk = ids[i : i + batch_size]
        bindings.extend(_dynasty_query_batch(chunk, limit=per_batch_limit))

    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str | None, str | None]] = set()
    for b in bindings:
        qid = (_lit(b, "person") or "").rsplit("/", 1)[-1]
        start_raw = _lit(b, "start")
        end_raw = _lit(b, "end")
        pos = _lit(b, "positionLabel") or ""
        # Prefer monarch-like offices; always drop consorts / Egypt-only roles
        if pos and _SKIP_OFFICE.search(pos):
            continue
        if pos and not _HEAD_OFFICE.search(pos):
            # keep unknowns with empty labels; skip clear non-heads
            if pos.strip():
                continue
        key = (qid, start_raw, pos)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            _ruler_row(
                qid=qid,
                name_fa=_clean_wiki_name(_lit(b, "personLabel") or qid),
                position_fa=pos or "شاه",
                start_year=_year_from_xsd(start_raw),
                end_year=_year_from_xsd(end_raw),
                source="wikidata_dynasty",
                dynasty_fa=_lit(b, "dynastyLabel") or "",
            )
        )
    return _fill_open_ends(out)


def _first_year(cell: str) -> int | None:
    ascii_cell = _ascii_digits(cell or "")
    m = re.search(r"(?<!\d)(\d{3,4})(?!\d)", ascii_cell)
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


def _apply_bce(start: int | None, end: int | None, *, bce: bool, blob: str) -> tuple[int | None, int | None]:
    if bce or "پ.م" in blob or "پ. م" in blob:
        if start is not None and start > 0:
            start = -start
        if end is not None and end > 0:
            end = -end
    if start is not None and end is not None and start > end:
        start, end = end, start
    return start, end


def _parse_fa_monarch_wikitable(
    wikitext: str,
    *,
    bce: bool,
    position_fa: str,
) -> list[dict[str, Any]]:
    """Parse FA monarch wikitable rows (Achaemenid hr-style or Sasanian !N style)."""
    rows: list[dict[str, Any]] = []
    chunks = re.split(r"\n\|-", wikitext)
    for ch in chunks:
        name = None
        start = end = None

        # Style A: |'''N''' … {{درشت|Name}} … START <hr> END <hr> '''years'''
        if re.search(r"\|'''[\d۰-۹]+'''", ch):
            m = re.search(r"\{\{درشت\|([^}]+)\}\}", ch)
            if m:
                name = re.sub(r"'+", "", m.group(1)).strip()
            if not name:
                for link in re.finditer(r"\[\[([^\]|#]+)(?:\|([^\]]*))?\]\]", ch):
                    cand = (link.group(2) or link.group(1)).strip()
                    target = link.group(1).strip()
                    if target.startswith("پرونده:") or target.startswith("File:"):
                        continue
                    if target.startswith("رده:"):
                        continue
                    name = cand
                    break
            ascii_ch = _ascii_digits(ch)
            m = re.search(
                r"(?<!\d)(\d{3,4})\s*<hr>[^|]*?(?<!\d)(\d{3,4})\s*<hr>\s*'''\d+\s*سال",
                ascii_ch,
                re.I | re.S,
            )
            if m:
                start, end = int(m.group(1)), int(m.group(2))

        # Style B: !N / !۱ then name, coin, start, end cells (Sasanian lists)
        if name is None:
            m = re.match(
                r"!(?P<num>[\d۰-۹]+)\s*\n\|(?P<name>[^\n]+)\n\|(?P<coin>[^\n]*)\n\|(?P<start>[^\n]+)\n\|(?P<end>[^\n]+)",
                ch.strip(),
            )
            if m:
                name = m.group("name")
                start = _first_year(m.group("start"))
                end = _first_year(m.group("end"))

        # Style C: |[[Name]] | N سال | حدود ۷۰۰ تا ۶۴۷ پیش از میلاد (Median lists)
        if name is None and "File:" not in ch and "پرونده:" not in ch:
            m = re.match(
                r"\|(?P<name>\[\[[^\]]+\]\]|[^\n|]+)\s*\n\|(?P<dur>[^\n]*)\n\|(?P<span>[^\n]+)",
                ch.strip(),
            )
            if m and re.search(r"(پیش از میلاد|پ\.?\s*م|تا)", m.group("span")):
                name = m.group("name")
                ascii_span = _ascii_digits(m.group("span"))
                years = [int(x) for x in re.findall(r"(?<!\d)(\d{3,4})(?!\d)", ascii_span)]
                if len(years) >= 2:
                    start, end = years[0], years[1]
                elif len(years) == 1:
                    start, end = years[0], None

        # Style D: |N||[[File…]]\n|[[Name]] || ۲۶۱–۲۴۶ پ.م. || … (Seleucid lists)
        if name is None:
            m = re.search(
                r"\|[\d۰-۹]+\|\|[^\n]*\n\|(?P<name>\[\[[^\]]+\]\])\s*\|\|\s*(?P<span>[^|]+)",
                ch.strip(),
            )
            if m and re.search(r"پ\.?\s*م", m.group("span")):
                name = m.group("name")
                span = m.group("span")
                ascii_span = _ascii_digits(span)
                pairs = re.findall(r"(\d{3,4})\s*[–\-−]\s*(\d{3,4})", ascii_span)
                if pairs:
                    m2 = re.search(
                        r"(?:شاهی|پادشاهی)[^\d]*(\d{3,4})\s*[–\-−]\s*(\d{3,4})",
                        ascii_span,
                    )
                    if m2:
                        start, end = int(m2.group(1)), int(m2.group(2))
                    else:
                        start, end = int(pairs[0][0]), int(pairs[0][1])

        # Style E: Parthian — File portrait then '''[[Name]]''' and پ.م year spans
        if name is None:
            m = re.search(
                r"\[\[(?:File|پرونده):[^\]]+\]\]\s*\n\|'''\[\[([^\]|]+)(?:\|[^\]]*)?\]\]'''",
                ch,
            )
            if m:
                name = m.group(1)
                ascii_ch = _ascii_digits(ch)
                pairs = re.findall(
                    r"(\d{3,4})\s*[–\-−]\s*(\d{3,4})\s*پ\.?\s*م",
                    ascii_ch,
                )
                if pairs:
                    start, end = int(pairs[0][0]), int(pairs[0][1])
                    bce = True

        # Style F: Elam/EN-like — first person link + circa/plain year spans
        if name is None and re.search(r"شاه|king|amir|emir|sultan|khan|ilkhan", ch, re.I):
            for link in re.finditer(r"\[\[([^\]|#]+)(?:\|([^\]]*))?\]\]", ch):
                target = link.group(1).strip()
                cand = (link.group(2) or link.group(1)).strip()
                if target.startswith(("File:", "پرونده:", "رده:", "en:", "Category:")):
                    continue
                if re.search(r"\.(jpg|png|svg|gif)\b", target, re.I):
                    continue
                if re.fullmatch(r"[\d۰-۹x×px\s]+", cand, re.I):
                    continue
                name = cand
                break
            if name:
                ascii_ch = _ascii_digits(ch)
                pairs = re.findall(
                    r"(?:ح|c\.?|circa)?\s*(\d{3,4})\s*[–\-−تا]+\s*(?:ح|c\.?|circa)?\s*(\d{3,4})\s*(?:پ\.?\s*م|BCE|BC)?",
                    ascii_ch,
                    re.I,
                )
                singles = re.findall(
                    r"(?:ح|c\.?)\s*(\d{3,4})\s*(?:پ\.?\s*م|BCE|BC)",
                    ascii_ch,
                    re.I,
                )
                if pairs:
                    start, end = int(pairs[0][0]), int(pairs[0][1])
                elif singles:
                    start, end = int(singles[0]), None
                else:
                    # EN reign templates / plain year ranges
                    pairs2 = re.findall(r"(\d{3,4})\s*[–\-−]\s*(\d{3,4})", ascii_ch)
                    if pairs2:
                        # Prefer historically plausible political spans (< 80y)
                        for a, b in pairs2:
                            a_i, b_i = int(a), int(b)
                            if 0 < abs(b_i - a_i) <= 80:
                                start, end = a_i, b_i
                                break

        if not name:
            continue
        name = _clean_wiki_name(name)
        if not name or name.startswith("پرونده:") or name.startswith("File:"):
            continue
        if re.fullmatch(r"[\d۰-۹]+", name):
            continue
        if re.search(r"\d+x\d+px|\.jpg|\.png|\.svg", name, re.I):
            continue
        if re.fullmatch(
            r"(middle ages|persian|timurid empire|elam|awan|hamazi|persianate|"
            r"history|dynasty|empire|civilization|تمدن.*|خاندان.*)",
            name,
            re.I,
        ):
            continue
        if len(name) < 2:
            continue
        if start is None:
            continue
        start, end = _apply_bce(start, end, bce=bce, blob=ch)
        rows.append(
            _ruler_row(
                qid=None,
                name_fa=name,
                position_fa=position_fa,
                start_year=start,
                end_year=end,
                source="wikipedia_list",
            )
        )
    return _fill_open_ends(rows)


_NAME_HEADER = re.compile(
    r"(name|monarch|sultan|emperor|king|queen|pharaoh|president|ruler|"
    r"emir|amir|caliph|chancellor|prime\s*minister|leader|imam|posthumous|"
    r"نام|پادشاه|سلطان|امپراتور|رئیس|فرمانروا|خلیفه|امیر)",
    re.I,
)
_REIGN_HEADER = re.compile(
    r"(reign|term|office|years?|period|dates?|"
    r"دوران|سلطنت|مدت|سال|دوره)",
    re.I,
)
_JUNK_NAME = re.compile(
    r"(wp:sdnone|coat of arms|imperial coat|tughra|portrait|n/?a|"
    r"name destroyed|finger snail|\bfish\b|double falcon|manetho|saqqara|"
    r"short description|see also|references|notes\b|life details|"
    r"^\s*living\b|^\s*born\b|total of years|\d+\+\s*years|"
    r"\d+\s*(year|years|day|days|month|months)\b|"
    r"liberation rally|election|^party\b|"
    r"^(military|republican|democratic|democrat|independent|none|vacant|"
    r"acting|interim|federalist|whig|national|labour|labor|conservative|"
    r"liberal|baath|ba'ath)\b)",
    re.I,
)


class _WikiTableParser(HTMLParser):
    """Extract text cells from rendered Wikipedia wikitable/sortable tables."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._table: list[list[str]] | None = None
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = {k: (v or "") for k, v in attrs}
        if tag == "table":
            cls = ad.get("class", "")
            if "wikitable" in cls or "sortable" in cls:
                self._table = []
                self.tables.append(self._table)
            else:
                self._table = None
        elif self._table is not None and tag == "tr":
            self._row = []
            self._table.append(self._row)
        elif self._table is not None and tag in ("td", "th") and self._row is not None:
            self._cell = []
        elif tag in ("style", "script", "sup"):
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("style", "script", "sup") and self._skip:
            self._skip -= 1
        elif self._cell is not None and tag in ("td", "th") and self._row is not None:
            text = re.sub(r"\s+", " ", "".join(self._cell)).strip()
            self._row.append(text)
            self._cell = None
        elif tag == "tr":
            self._row = None
        elif tag == "table":
            self._table = None

    def handle_data(self, data: str) -> None:
        if self._skip or self._cell is None:
            return
        self._cell.append(data)


def _clean_html_person_name(raw: str) -> str:
    s = re.sub(r"\[[^\]]*\]", "", raw or "")
    s = re.sub(r"\s+", " ", s).strip()
    # Drop trailing birth–death / life span in parentheses when after a name
    s = re.sub(r"\([^)]*\d{3,4}[^)]*\)\s*$", "", s).strip()
    # Prefer Latin / digit segment before Arabic / Cyrillic / CJK run
    m = re.match(
        r"^((?:(?:Emperor|Empress|King|Queen|Sultan|Caliph|Imam|Prince|Tsar)\s+)?"
        r"[A-Za-z][A-Za-z0-9\s'\"\-\.\,]*)",
        s,
    )
    if m:
        cand = re.sub(r"\s+", " ", m.group(1)).strip(" ,.-")
        if len(cand) >= 2 and not _JUNK_NAME.search(cand):
            return cand
    # FA / other scripts
    s = re.sub(r"\([^)]*\)", "", s).strip()
    if len(s) >= 2 and not _JUNK_NAME.search(s):
        return s[:80]
    return ""


def _years_from_reign_blob(blob: str, *, bce_hint: bool) -> tuple[int | None, int | None]:
    ascii_blob = _ascii_digits(blob or "")
    # Only flip on explicit BCE markers in the cell — never force whole-page bce
    # (Japan emperors lists mix legendary BCE rows with modern CE reigns).
    is_bce = bool(re.search(r"\bBCE\b|\bBC\b|پ\.?\s*م|قبل از میلاد", ascii_blob, re.I))
    _ = bce_hint  # kept for call-site compatibility / future section-aware BCE
    # Explicit date ranges with months: 18 June 1953–14 November 1954
    dated = re.findall(
        r"(?:\d{1,2}\s+)?(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
        r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?|"
        r"ژانویه|فوریه|مارس|آوریل|مه|ژوئن|ژوئیه|اوت|سپتامبر|اکتبر|نوامبر|دسامبر)?\s*"
        r"(c\.?\s*)?(\d{3,4})\s*(?:BCE|BC|CE|AD|پ\.?\s*م)?\s*[–\-−—تا]+\s*"
        r"(?:\d{1,2}\s+)?(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
        r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?|"
        r"ژانویه|فوریه|مارس|آوریل|مه|ژوئن|ژوئیه|اوت|سپتامبر|اکتبر|نوامبر|دسامبر)?\s*"
        r"(c\.?\s*)?(\d{3,4})\s*(?:BCE|BC|CE|AD|پ\.?\s*م)?",
        ascii_blob,
        re.I,
    )
    start = end = None
    if dated:
        # Prefer political spans under ~90y (skip lifespan 1800–1880 style when reign present)
        for _c1, a, _c2, b in dated:
            a_i, b_i = int(a), int(b)
            if 0 <= abs(b_i - a_i) <= 90:
                start, end = a_i, b_i
                break
        if start is None:
            a_i, b_i = int(dated[0][1]), int(dated[0][3])
            start, end = a_i, b_i
    else:
        pairs = re.findall(r"(c\.?\s*)?(\d{3,4})\s*[–\-−—تا]+\s*(c\.?\s*)?(\d{3,4})", ascii_blob)
        for _c1, a, _c2, b in pairs:
            a_i, b_i = int(a), int(b)
            if 0 <= abs(b_i - a_i) <= 90:
                start, end = a_i, b_i
                break
        if start is None:
            # Single accession year: "since 2014" / "from 2014"
            m = re.search(r"(?:since|from|از)\s+(\d{3,4})", ascii_blob, re.I)
            if m:
                start = int(m.group(1))
            else:
                ys = re.findall(r"(?<!\d)(\d{3,4})(?!\d)", ascii_blob)
                if ys:
                    start = int(ys[0])
                    if len(ys) >= 2 and abs(int(ys[1]) - start) <= 90:
                        end = int(ys[1])
    return _apply_bce(start, end, bce=is_bce, blob=ascii_blob)


def _header_indices(row: list[str]) -> tuple[int | None, int | None]:
    name_i = reign_i = None
    for i, cell in enumerate(row):
        if name_i is None and _NAME_HEADER.search(cell or ""):
            # Prefer "Name" / "Monarch" over "Personal name" when Posthumous also matches
            if re.search(r"(posthumous|personal name|life details|notes|succession)", cell or "", re.I):
                if "posthumous" in (cell or "").lower() or re.search(r"^name$", cell or "", re.I):
                    name_i = i
                continue
            name_i = i
        if reign_i is None and _REIGN_HEADER.search(cell or ""):
            reign_i = i
    return name_i, reign_i


def _parse_html_monarch_tables(
    html: str,
    *,
    bce: bool,
    position_fa: str,
) -> list[dict[str, Any]]:
    parser = _WikiTableParser()
    try:
        parser.feed(html or "")
    except Exception as exc:
        logger.debug("HTML table parse failed: %s", exc)
        return []

    rows_out: list[dict[str, Any]] = []
    seen: set[tuple[str, int | None]] = set()
    for table in parser.tables:
        if len(table) < 2:
            continue
        name_i = reign_i = None
        # Scan first few rows for a header
        body_start = 0
        for hi in range(min(3, len(table))):
            ni, ri = _header_indices(table[hi])
            if ni is not None or ri is not None:
                name_i, reign_i = ni, ri
                body_start = hi + 1
                break
        if name_i is None and reign_i is None:
            # Heuristic: col0=no, col1=name, later=reign
            name_i, reign_i = 1, 3
            body_start = 1
        if name_i is None:
            name_i = 0
        if reign_i is None:
            reign_i = min(name_i + 1, max(0, len(table[body_start]) - 1)) if body_start < len(table) else name_i

        for row in table[body_start:]:
            if len(row) <= name_i:
                continue
            # Section banner rows span one cell
            if len(row) == 1:
                continue
            raw_name = row[name_i] if name_i < len(row) else ""

            def _looks_like_person(cell: str) -> bool:
                if not cell or _JUNK_NAME.search(cell):
                    return False
                if re.search(r"^\d+\s*(year|years|day|days|month|months)\b", cell, re.I):
                    return False
                # Date / lifespan blobs mistaken for names
                if re.match(
                    r"^(\d{1,2}\s+)?(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)",
                    cell,
                    re.I,
                ):
                    return False
                if re.match(r"^\d{3,4}\s*[–\-−—]", cell):
                    return False
                if not re.search(
                    r"[A-Za-z\u0600-\u06FF\u0400-\u04FF\u3040-\u30FF\u4e00-\u9fff]{2,}",
                    cell,
                ):
                    return False
                # Prefer cells that are not pure date ranges
                if re.fullmatch(r"[\d\s.c\-–−—تاBCEADceadپمم/]+", cell):
                    return False
                return True

            if not _looks_like_person(raw_name):
                raw_name = next((c for c in row if _looks_like_person(c)), raw_name)
            name = _clean_html_person_name(raw_name)
            if not name:
                continue
            if _JUNK_NAME.search(name):
                continue
            if re.fullmatch(r"[\d۰-۹]+", name):
                continue
            if not re.search(r"[A-Za-z\u0600-\u06FF\u0400-\u04FF\u3040-\u30FF\u4e00-\u9fff]", name):
                continue
            reign_blob = row[reign_i] if reign_i < len(row) else ""
            # Sometimes reign is split; also scan whole row for years
            if not re.search(r"\d{3,4}", reign_blob or ""):
                reign_blob = " ".join(row)
            start, end = _years_from_reign_blob(reign_blob, bce_hint=bce)
            if start is None:
                continue
            # Drop absurd reign lengths (usually lifespan mis-parse)
            if end is not None and abs(end - start) > 80:
                continue
            key = (name.lower(), start)
            if key in seen:
                continue
            seen.add(key)
            rows_out.append(
                _ruler_row(
                    qid=None,
                    name_fa=name,
                    position_fa=position_fa,
                    start_year=start,
                    end_year=end,
                    source="wikipedia_list",
                )
            )
    return _fill_open_ends(rows_out)


def _position_from_title(title: str, fallback: str = "فرمانروا") -> str:
    t = (title or "").lower()
    rules = [
        (r"pharaoh|فرعون", "فرعون"),
        (r"president|رئیس.?جمهور", "رئیس‌جمهور"),
        (r"prime\s*minister|نخست.?وزیر", "نخست‌وزیر"),
        (r"chancellor|صدر.?اعظم", "صدراعظم"),
        (r"sultan|سلطان", "سلطان"),
        (r"caliph|خلیف", "خلیفه"),
        (r"emperor|امپراتور", "امپراتور"),
        (r"tsar|تزار", "تزار"),
        (r"emir|amir|امیر", "امیر"),
        (r"imam|امام", "امام"),
        (r"king|queen|monarch|پادشاه", "پادشاه"),
        (r"leader|رهبر", "رهبر"),
        (r"head of state|سران کشور", "رئیس کشور"),
    ]
    for rx, pos in rules:
        if re.search(rx, t, re.I):
            return pos
    return fallback


def _wiki_page_exists(http: Any, lang: str, title: str) -> str | None:
    try:
        r = http.get(
            f"https://{lang}.wikipedia.org/w/api.php",
            params={"action": "query", "titles": title, "format": "json", "redirects": 1},
        )
        r.raise_for_status()
        pages = (r.json().get("query") or {}).get("pages") or {}
        for p in pages.values():
            if "missing" in p:
                return None
            resolved = p.get("title") or title
            # Skip disambiguation / meta hubs
            if re.match(r"(?i)^lists?\s+of\s+", resolved) and "lists of" in resolved.lower():
                if resolved.lower().startswith("lists of"):
                    return None
            return resolved
    except Exception as exc:
        logger.debug("wiki exists check failed %s:%s %s", lang, title, exc)
    return None


def discover_monarch_lists(
    iso: str,
    *,
    name_en: str | None = None,
    name_fa: str | None = None,
) -> list[dict[str, Any]]:
    """Build Wikipedia list specs for a country (aliases + title guesses)."""
    iso_u = iso.strip().upper()
    if iso_u == "UK":
        iso_u = "GB"
    hint_en, hint_fa = COUNTRY_NAME_HINTS.get(iso_u, (iso_u, iso_u))
    en = (name_en or hint_en or iso_u).strip()
    fa = (name_fa or hint_fa or en).strip()
    # Prefer short China over PRC for title guesses
    if iso_u == "CN":
        en = "China"
        fa = "چین"
    if iso_u == "US":
        en = "the United States"
    if iso_u == "GB":
        en = "the United Kingdom"

    specs: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(spec: dict[str, Any]) -> None:
        lang = str(spec.get("lang") or "en")
        title = str(spec.get("title") or "").strip()
        if not title:
            return
        key = (lang, title.lower())
        if key in seen:
            return
        seen.add(key)
        row = dict(spec)
        row.setdefault("position_fa", _position_from_title(title))
        row.setdefault("bce", bool(re.search(r"pharaoh|فرعون", title, re.I)))
        specs.append(row)

    for spec in COUNTRY_LIST_ALIASES.get(iso_u, []):
        add(spec)

    guesses: list[tuple[str, str]] = [
        ("en", f"List of monarchs of {en}"),
        ("en", f"List of rulers of {en}"),
        ("en", f"List of kings of {en}"),
        ("en", f"List of presidents of {en}"),
        ("en", f"List of emperors of {en}"),
        ("en", f"List of heads of state of {en}"),
        ("fa", f"فهرست پادشاهان {fa}"),
        ("fa", f"فهرست فرمانروایان {fa}"),
        ("fa", f"فهرست رؤسای جمهور {fa}"),
        ("fa", f"فهرست رئیس‌جمهورهای {fa}"),
    ]
    # Existence check only for guesses not already aliased
    with client() as http:
        for lang, title in guesses:
            if (lang, title.lower()) in seen:
                continue
            hit = _wiki_page_exists(http, lang, title)
            if hit:
                add({"lang": lang, "title": hit})

    return specs


def rulers_from_wikipedia_lists(
    list_specs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for spec in list_specs:
        lang = spec.get("lang") or "fa"
        title = spec.get("title") or ""
        if not title:
            continue
        # Skip pure disambiguation hubs
        if re.match(r"(?i)^lists of\b", title):
            continue
        try:
            position_fa = str(spec.get("position_fa") or _position_from_title(title))
            bce = bool(spec.get("bce"))
            dynasty_fa = str(spec.get("dynasty_fa") or "")
            parsed: list[dict[str, Any]] = []

            with client() as http:
                # Prefer rendered HTML tables (EN pages use complex templates)
                r_html = http.get(
                    f"https://{lang}.wikipedia.org/w/api.php",
                    params={
                        "action": "parse",
                        "page": title,
                        "prop": "text",
                        "format": "json",
                        "redirects": 1,
                    },
                )
                r_html.raise_for_status()
                data_html = r_html.json()
            if data_html.get("error"):
                logger.info("monarch list missing: %s (%s)", title, data_html["error"].get("code"))
                continue
            html = ((data_html.get("parse") or {}).get("text") or {}).get("*") or ""
            parsed = _parse_html_monarch_tables(html, bce=bce, position_fa=position_fa)

            # Fallback: FA-style wikitext tables (curated IR lists)
            if len(parsed) < 3:
                with client() as http:
                    r = http.get(
                        f"https://{lang}.wikipedia.org/w/api.php",
                        params={
                            "action": "parse",
                            "page": title,
                            "prop": "wikitext",
                            "format": "json",
                            "redirects": 1,
                        },
                    )
                    r.raise_for_status()
                    data = r.json()
                wt = ((data.get("parse") or {}).get("wikitext") or {}).get("*") or ""
                wt_rows = _parse_fa_monarch_wikitable(
                    wt,
                    bce=bce,
                    position_fa=position_fa,
                )
                if len(wt_rows) > len(parsed):
                    parsed = wt_rows

            if dynasty_fa:
                for row in parsed:
                    if not row.get("dynasty_fa"):
                        row["dynasty_fa"] = dynasty_fa
            # Ilkhanate pages may include broader Mongol lists — keep Ilkhan era only
            if dynasty_fa == "ایلخانان":
                parsed = [
                    r
                    for r in parsed
                    if r.get("start_year") is not None
                    and 1256 <= int(r["start_year"]) <= 1355
                ]
            if dynasty_fa == "تیموریان":
                parsed = [
                    r
                    for r in parsed
                    if r.get("start_year") is not None
                    and 1350 <= int(r["start_year"]) <= 1600
                ]
            if dynasty_fa == "سامانیان":
                parsed = [
                    r
                    for r in parsed
                    if r.get("start_year") is not None
                    and 750 <= int(r["start_year"]) <= 1050
                ]
            if dynasty_fa == "آل بویه":
                parsed = [
                    r
                    for r in parsed
                    if r.get("start_year") is not None
                    and 900 <= int(r["start_year"]) <= 1100
                ]
            logger.info("monarch list %s → %s rows", title, len(parsed))
            out.extend(parsed)
        except Exception as exc:
            logger.warning("monarch list failed %s: %s", title, exc)
    return out


def _name_key(name: str) -> str:
    """Soft identity for duplicate rows of the same monarch (not different ordinals)."""
    s = _clean_wiki_name(name).replace("‌", "").replace(" ", "")
    s = s.replace("بزرگ", "")
    s = re.sub(r"ی$", "", s)
    return s


def _ranges_overlap(a0: int | None, a1: int | None, b0: int | None, b1: int | None) -> bool:
    A0 = a0 if a0 is not None else -999999
    A1 = a1 if a1 is not None else 999999
    B0 = b0 if b0 is not None else -999999
    B1 = b1 if b1 is not None else 999999
    return A0 <= B1 and B0 <= A1


def _prefer_ruler(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Prefer Wikipedia table rows and rows with both start/end."""
    score = lambda r: (
        2 if r.get("source") == "wikipedia_list" else 1 if r.get("source") == "wikidata_dynasty" else 0,
        1 if r.get("end_year") is not None else 0,
        1 if r.get("qid") else 0,
        abs((r.get("end_year") or 0) - (r.get("start_year") or 0)),
    )
    return a if score(a) >= score(b) else b


def merge_rulers(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Dedupe by qid/start, then collapse overlapping same-person reigns."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for group in groups:
        for r in group or []:
            r = {**r, "name_fa": _clean_wiki_name(r.get("name_fa") or "")}
            qid = r.get("qid") or ""
            start = r.get("start_year")
            name = r.get("name_fa") or ""
            key = (qid, start, r.get("position_fa") or "") if qid else (name, start, r.get("position_fa") or "")
            if key in seen:
                continue
            seen.add(key)
            out.append(r)

    collapsed: list[dict[str, Any]] = []
    for r in sorted(
        out,
        key=lambda x: (
            x.get("start_year") is None,
            x.get("start_year") if x.get("start_year") is not None else 0,
            x.get("name_fa") or "",
        ),
    ):
        nk = _name_key(r.get("name_fa") or "")
        hit = None
        rs = r.get("start_year")
        for i, e in enumerate(collapsed):
            ek = _name_key(e.get("name_fa") or "")
            # Same soft key, or one name is a prefix of the other (خشایارشا / خشایارشا یکم)
            if not (nk == ek or (nk and ek and (nk in ek or ek in nk))):
                continue
            # Different ordinals of the same stem must stay distinct
            # (اردشیر سوم vs اردشیر چهارم share prefix "اردشیر")
            ordinals = ("یکم", "دوم", "سوم", "چهارم", "پنجم", "ششم")
            rn = r.get("name_fa") or ""
            en = e.get("name_fa") or ""
            r_ord = next((o for o in ordinals if o in rn), "")
            e_ord = next((o for o in ordinals if o in en), "")
            if r_ord and e_ord and r_ord != e_ord:
                continue
            es = e.get("start_year")
            # Only collapse near-duplicate rows of the same accession
            if rs is None or es is None or abs(rs - es) > 3:
                continue
            if _ranges_overlap(e.get("start_year"), e.get("end_year"), r.get("start_year"), r.get("end_year")):
                hit = i
                break
        if hit is None:
            collapsed.append(r)
        else:
            collapsed[hit] = _prefer_ruler(collapsed[hit], r)
    return collapsed


def historical_rulers_for_country(
    iso: str,
    *,
    name_en: str | None = None,
    name_fa: str | None = None,
) -> list[dict[str, Any]]:
    """Dynasty SPARQL (when mapped) + curated/auto Wikipedia monarch lists."""
    iso_u = iso.strip().upper()
    if iso_u == "UK":
        iso_u = "GB"

    dyn = rulers_from_dynasties(COUNTRY_DYNASTIES.get(iso_u, []))

    curated = list(COUNTRY_MONARCH_LISTS.get(iso_u, []))
    # Auto-discover for every country; curated IR titles stay first via merge order
    auto = discover_monarch_lists(iso_u, name_en=name_en, name_fa=name_fa)
    seen_titles: set[tuple[str, str]] = {
        (str(s.get("lang") or ""), str(s.get("title") or "").lower()) for s in curated
    }
    specs = list(curated)
    for s in auto:
        key = (str(s.get("lang") or ""), str(s.get("title") or "").lower())
        if key in seen_titles:
            continue
        seen_titles.add(key)
        specs.append(s)

    wiki = rulers_from_wikipedia_lists(specs)
    return merge_rulers(dyn, wiki)
