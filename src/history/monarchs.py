"""Historical monarch lists from Wikipedia tables + Wikidata dynasties.

Office-based Wikidata queries miss most ancient rulers (e.g. Achaemenids).
This module fills that gap with dynasty membership and curated FA/EN list pages.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from src.history.http import client
from src.history.wikidata import _lit, _sparql, _year_from_xsd

logger = logging.getLogger(__name__)

_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")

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


def rulers_from_wikipedia_lists(
    list_specs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for spec in list_specs:
        lang = spec.get("lang") or "fa"
        title = spec.get("title") or ""
        if not title:
            continue
        try:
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
            if data.get("error"):
                logger.info("monarch list missing: %s (%s)", title, data["error"].get("code"))
                continue
            wt = ((data.get("parse") or {}).get("wikitext") or {}).get("*") or ""
            parsed = _parse_fa_monarch_wikitable(
                wt,
                bce=bool(spec.get("bce")),
                position_fa=str(spec.get("position_fa") or "شاه"),
            )
            dynasty_fa = str(spec.get("dynasty_fa") or "")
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


def historical_rulers_for_country(iso: str) -> list[dict[str, Any]]:
    iso_u = iso.strip().upper()
    if iso_u == "UK":
        iso_u = "GB"
    dyn = rulers_from_dynasties(COUNTRY_DYNASTIES.get(iso_u, []))
    wiki = rulers_from_wikipedia_lists(COUNTRY_MONARCH_LISTS.get(iso_u, []))
    return merge_rulers(dyn, wiki)
