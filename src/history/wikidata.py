"""Wikidata: country meta, history article sitelinks, rulers with FA labels."""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from src.history.http import USER_AGENT, client

logger = logging.getLogger(__name__)

SPARQL_ENDPOINTS = (
    "https://query.wikidata.org/sparql",
    "https://query-next.wikidata.org/sparql",
)
WD_API = "https://www.wikidata.org/w/api.php"
SPARQL_TIMEOUT = httpx.Timeout(25.0, connect=10.0)

# Common ISO → QID (avoids SPARQL for the hot path)
ISO_QID: dict[str, str] = {
    "US": "Q30",
    "IR": "Q794",
    "GB": "Q145",
    "UK": "Q145",
    "RU": "Q159",
    "CN": "Q148",
    "JP": "Q17",
    "FR": "Q142",
    "DE": "Q183",
    "IT": "Q38",
    "ES": "Q29",
    "TR": "Q43",
    "EG": "Q79",
    "IN": "Q668",
    "BR": "Q155",
    "CA": "Q16",
    "AU": "Q408",
    "MX": "Q96",
    "KR": "Q884",
    "KP": "Q423",
    "SA": "Q851",
    "IQ": "Q796",
    "SY": "Q858",
    "AF": "Q889",
    "PK": "Q843",
    "IL": "Q801",
    "PS": "Q219060",
    "LB": "Q822",
    "JO": "Q810",
    "YE": "Q805",
    "AE": "Q878",
    "QA": "Q846",
    "KW": "Q817",
    "OM": "Q842",
    "BH": "Q398",
    "AZ": "Q227",
    "AM": "Q399",
    "GE": "Q230",
    "UA": "Q212",
    "PL": "Q36",
    "NL": "Q55",
    "BE": "Q31",
    "SE": "Q34",
    "NO": "Q20",
    "FI": "Q33",
    "DK": "Q35",
    "GR": "Q41",
    "PT": "Q45",
    "AT": "Q40",
    "CH": "Q39",
    "CZ": "Q213",
    "RO": "Q218",
    "HU": "Q28",
    "BG": "Q219",
    "IE": "Q27",
    "NZ": "Q664",
    "ZA": "Q258",
    "AR": "Q414",
    "CL": "Q298",
    "CO": "Q739",
    "PE": "Q419",
    "VE": "Q717",
    "CU": "Q241",
    "TH": "Q869",
    "VN": "Q881",
    "ID": "Q252",
    "MY": "Q833",
    "PH": "Q928",
    "SG": "Q334",
    "BD": "Q902",
    "TW": "Q865",
}


def _sparql(query: str) -> list[dict[str, Any]]:
    last_err: Exception | None = None
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/sparql-results+json",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    for endpoint in SPARQL_ENDPOINTS:
        try:
            with httpx.Client(timeout=SPARQL_TIMEOUT, follow_redirects=True, headers=headers) as http:
                r = http.post(endpoint, data={"query": query, "format": "json"})
                r.raise_for_status()
                data = r.json()
            return data.get("results", {}).get("bindings", [])
        except Exception as exc:
            last_err = exc
            logger.warning("SPARQL failed on %s: %s", endpoint, exc)
    if last_err:
        raise last_err
    return []


def _lit(binding: dict[str, Any], key: str) -> str | None:
    v = binding.get(key)
    if not v:
        return None
    return v.get("value")


def _year_from_xsd(value: str | None) -> int | None:
    if not value:
        return None
    m = re.match(r"^(-?\d{1,6})", value)
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


def _normalize_iso(iso: str) -> str:
    iso_u = iso.strip().upper()
    return "GB" if iso_u == "UK" else iso_u


def resolve_qid(iso: str) -> str | None:
    iso_u = _normalize_iso(iso)
    if iso_u in ISO_QID:
        return ISO_QID[iso_u]
    # Action API search by P297 statement (no SPARQL)
    with client() as http:
        r = http.get(
            WD_API,
            params={
                "action": "query",
                "list": "search",
                "srsearch": f"haswbstatement:P297={iso_u}",
                "srnamespace": "0",
                "srlimit": "1",
                "format": "json",
            },
        )
        r.raise_for_status()
        hits = (r.json().get("query") or {}).get("search") or []
        if not hits:
            return None
        title = hits[0].get("title")  # e.g. "Q30"
        if title and title.startswith("Q"):
            return title
    return None


def _entity_labels(qid: str) -> dict[str, Any]:
    with client() as http:
        r = http.get(
            WD_API,
            params={
                "action": "wbgetentities",
                "ids": qid,
                "props": "labels|claims",
                "languages": "fa|en",
                "format": "json",
            },
        )
        r.raise_for_status()
        return (r.json().get("entities") or {}).get(qid) or {}


def _claim_target_qid(entity: dict[str, Any], prop: str) -> str | None:
    claims = (entity.get("claims") or {}).get(prop) or []
    if not claims:
        return None
    mainsnak = claims[0].get("mainsnak") or {}
    datavalue = mainsnak.get("datavalue") or {}
    value = datavalue.get("value") or {}
    if isinstance(value, dict) and value.get("id"):
        return value["id"]
    return None


def country_meta(iso: str) -> dict[str, Any] | None:
    iso_u = _normalize_iso(iso)
    qid = resolve_qid(iso_u)
    if not qid:
        return None
    ent = _entity_labels(qid)
    labels = ent.get("labels") or {}
    name_en = (labels.get("en") or {}).get("value") or iso_u
    name_fa = (labels.get("fa") or {}).get("value") or name_en
    capital_fa = None
    cap_qid = _claim_target_qid(ent, "P36")
    if cap_qid:
        cap = _entity_labels(cap_qid)
        cl = cap.get("labels") or {}
        capital_fa = (cl.get("fa") or {}).get("value") or (cl.get("en") or {}).get("value")
    return {
        "iso": iso_u,
        "qid": qid,
        "name_fa": name_fa,
        "name_en": name_en,
        "capital_fa": capital_fa,
        "head_of_state_office": _claim_target_qid(ent, "P1906"),
        "head_of_government_office": _claim_target_qid(ent, "P1313"),
    }


def history_article_titles(iso: str, *, country_qid: str | None = None) -> dict[str, str | None]:
    """Resolve FA/EN Wikipedia titles for history-of-country items."""
    qid = country_qid or resolve_qid(iso)
    if not qid:
        return {"fa": None, "en": None}
    # Prefer Action API: search history items linked to country via sitelinks later
    q = f"""
    SELECT ?faTitle ?enTitle WHERE {{
      BIND(wd:{qid} AS ?country)
      ?hist wdt:P31 wd:Q17524420 ;
            wdt:P1269 ?country .
      OPTIONAL {{
        ?fa schema:about ?hist ;
            schema:isPartOf <https://fa.wikipedia.org/> ;
            schema:name ?faTitle .
      }}
      OPTIONAL {{
        ?en schema:about ?hist ;
            schema:isPartOf <https://en.wikipedia.org/> ;
            schema:name ?enTitle .
      }}
    }}
    LIMIT 3
    """
    try:
        rows = _sparql(q)
    except Exception as exc:
        logger.warning("history sitelinks SPARQL failed: %s", exc)
        return {"fa": None, "en": None}
    fa = en = None
    for b in rows:
        fa = fa or _lit(b, "faTitle")
        en = en or _lit(b, "enTitle")
    return {"fa": fa, "en": en}


def rulers_for_country(
    iso: str,
    *,
    offices: list[str] | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """
    Holders of head-of-state / head-of-government offices with FA labels.

    Uses concrete office QIDs (from country claims) — avoids heavy P279* scans.
    """
    iso_u = _normalize_iso(iso)
    office_ids = [o for o in (offices or []) if o]
    if not office_ids:
        meta = country_meta(iso_u)
        if meta:
            for key in ("head_of_state_office", "head_of_government_office"):
                if meta.get(key):
                    office_ids.append(meta[key])
    office_ids = list(dict.fromkeys(office_ids))
    if not office_ids:
        return []

    values = " ".join(f"wd:{o}" for o in office_ids)
    q = f"""
    SELECT DISTINCT ?person ?personLabel ?start ?end ?positionLabel ?dynastyLabel WHERE {{
      VALUES ?office {{ {values} }}
      ?person wdt:P31 wd:Q5 ;
              p:P39 ?stmt .
      ?stmt ps:P39 ?office ;
            pq:P580 ?start .
      OPTIONAL {{ ?stmt pq:P582 ?end }}
      OPTIONAL {{ ?person wdt:P53 ?dynasty }}
      BIND(?office AS ?position)
      FILTER NOT EXISTS {{ ?person wdt:P31 wd:Q95074 }}
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "fa,en". }}
    }}
    ORDER BY ?start
    LIMIT {int(limit)}
    """
    try:
        rows = _sparql(q)
    except Exception as exc:
        logger.warning("Wikidata rulers query failed for %s: %s", iso_u, exc)
        return []

    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str | None]] = set()
    for b in rows:
        qid = (_lit(b, "person") or "").rsplit("/", 1)[-1]
        start_raw = _lit(b, "start")
        key = (qid, start_raw)
        if key in seen:
            continue
        seen.add(key)
        start_y = _year_from_xsd(start_raw)
        end_y = _year_from_xsd(_lit(b, "end"))
        # Drop incomplete ancient tenures (no end date): they otherwise attach to
        # every later polity when treated as open-ended.
        if end_y is None and start_y is not None and start_y < 1800:
            continue
        duration = None
        if start_y is not None and end_y is not None:
            duration = abs(end_y - start_y)
        out.append(
            {
                "qid": qid,
                "name_fa": _lit(b, "personLabel") or qid,
                "position_fa": _lit(b, "positionLabel") or "",
                "dynasty_fa": _lit(b, "dynastyLabel") or "",
                "start": start_raw,
                "end": _lit(b, "end"),
                "start_year": start_y,
                "end_year": end_y,
                "duration_years": duration,
                "source": "wikidata",
            }
        )
    return out


def fa_labels_for_english_names(names: list[str], *, limit: int = 40) -> dict[str, str]:
    """Best-effort FA labels via wbsearchentities."""
    result: dict[str, str] = {}
    with client() as http:
        for name in names[:limit]:
            name = (name or "").strip()
            if not name or name in result:
                continue
            try:
                r = http.get(
                    WD_API,
                    params={
                        "action": "wbsearchentities",
                        "search": name,
                        "language": "en",
                        "uselang": "fa",
                        "type": "item",
                        "limit": 1,
                        "format": "json",
                    },
                )
                r.raise_for_status()
                hits = r.json().get("search") or []
                if not hits:
                    continue
                qid = hits[0].get("id")
                if not qid:
                    continue
                er = http.get(
                    WD_API,
                    params={
                        "action": "wbgetentities",
                        "ids": qid,
                        "props": "labels",
                        "languages": "fa|en",
                        "format": "json",
                    },
                )
                er.raise_for_status()
                labels = (er.json().get("entities") or {}).get(qid, {}).get("labels") or {}
                fa = (labels.get("fa") or {}).get("value")
                if fa:
                    result[name] = fa
            except Exception as exc:
                logger.debug("label lookup failed for %s: %s", name, exc)
    return result


def guess_history_titles(name_fa: str, name_en: str) -> dict[str, str]:
    return {
        "fa": f"تاریخ {name_fa}".strip(),
        "en": f"History of {name_en}".strip(),
    }


# Extra offices when P1906/P1313 miss key historical roles
EXTRA_OFFICES: dict[str, list[str]] = {
    "IR": [
        "Q332486",  # Supreme Leader of Iran
        "Q1073636",  # Supreme Leader (alt)
        "Q838380",  # President of Iran
        "Q13561063",  # Prime Minister of Iran
        "Q184299",  # Shah (used for Qajar/Pahlavi/Zand/Afshar…)
    ],
    "US": [
        "Q11696",  # President of the United States
    ],
    "TR": [
        "Q1922067",  # President of Turkey
        "Q15120934",  # Prime Minister of Turkey (historical)
        "Q848328",  # Sultan of the Ottoman Empire
    ],
    "RU": [
        "Q218144",  # President of Russia
        "Q4482010",  # Premier of the Soviet Union
        "Q211782",  # Emperor of Russia
    ],
    "GB": [
        "Q14211",  # Prime Minister of the UK
        "Q268804",  # Monarch of the UK
    ],
    "FR": [
        "Q191954",  # President of France
        "Q15112700",  # King of France
    ],
    "EG": [
        "Q1589504",  # President of Egypt
        "Q15112838",  # King of Egypt
        "Q116",  # Pharaoh (generic — holders still sparse; Wikipedia fills)
    ],
    "SA": [
        "Q39047",  # King of Saudi Arabia
    ],
    "CN": [
        "Q6551411",  # President of the PRC
        "Q1147065",  # Emperor of China (historic)
    ],
    "JP": [
        "Q208980",  # Emperor of Japan
        "Q274598",  # Prime Minister of Japan
    ],
    "DE": [
        "Q25223",  # President of Germany
        "Q567",  # Chancellor of Germany
        "Q268971",  # German Emperor (historic)
    ],
    "IN": [
        "Q313383",  # President of India
        "Q1050793",  # Prime Minister of India
    ],
    "IQ": [
        "Q878246",  # President of Iraq
        "Q3109109",  # King of Iraq
    ],
    "AF": [
        "Q166027",  # President of Afghanistan
        "Q1078477",  # King of Afghanistan
    ],
    "SY": [
        "Q878249",  # President of Syria
    ],
    "YE": [
        "Q878255",  # President of Yemen
    ],
    "AE": [
        "Q878223",  # President of the UAE
    ],
    "QA": [
        "Q878245",  # Emir of Qatar
    ],
    "LB": [
        "Q878240",  # President of Lebanon
    ],
    "PK": [
        "Q839698",  # President of Pakistan
        "Q833955",  # Prime Minister of Pakistan
    ],
    "PS": [
        "Q878244",  # President of the State of Palestine
    ],
    "IL": [
        "Q3270313",  # President of Israel
        "Q3465315",  # Prime Minister of Israel
    ],
    "UA": [
        "Q4376682",  # President of Ukraine
    ],
}
