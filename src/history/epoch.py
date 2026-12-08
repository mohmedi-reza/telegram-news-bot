"""Epoch Institute States Register — polities mapped to present-day countries."""

from __future__ import annotations

import csv
import logging
import threading
from pathlib import Path
from typing import Any

from src.config import ROOT
from src.history.http import USER_AGENT, client

logger = logging.getLogger(__name__)

EPOCH_STATES_URL = "https://the-epoch-institute.org/epoch-institute-states.csv"
EPOCH_RELATIONS_URL = "https://the-epoch-institute.org/epoch-institute-state-relations.csv"
CACHE_DIR = ROOT / "data" / "history"
STATES_CACHE = CACHE_DIR / "epoch-states.csv"

# Epoch uses English short names in present_day_countries
# Great empires often leave present_day_countries empty in Epoch — pin them by id.
EPOCH_ALWAYS_INCLUDE: dict[str, set[str]] = {
    "IR": {
        "elamite-confederation",
        "median-empire",
        "achaemenid-empire",
        "seleucid-empire",
        "parthian-empire",
        "sasanian-empire",
        "safavid-empire",
        "afsharid-empire",
        "zand-empire",
        "buyid-dynasty",
        "samanid-empire",
        "seljuk-empire",
        "khwarazmian-empire",
        "ilkhanate",
        "timurid-empire",
    },
    "CN": {
        "qin-dynasty",
        "han-dynasty",
        "tang-dynasty",
        "song-dynasty",
        "yuan-dynasty",
        "ming-dynasty",
        "qing-dynasty",
    },
    "EG": {
        "old-kingdom-of-egypt",
        "middle-kingdom-of-egypt",
        "new-kingdom-of-egypt",
        "ptolemaic-kingdom",
    },
    "TR": {
        "ottoman-empire",
        "byzantine-empire",
        "seljuk-empire",
        "roman-empire",
    },
    "IT": {"roman-empire", "roman-republic", "papal-states"},
    "GR": {"macedonian-empire", "athenian-empire"},
    "IQ": {"assyrian-empire", "babylonian-empire", "akkadian-empire", "abbasid-caliphate"},
    "SA": {"rashidun-caliphate", "umayyad-caliphate", "abbasid-caliphate"},
}

ISO_TO_EPOCH_COUNTRY: dict[str, str] = {
    "US": "United States",
    "IR": "Iran",
    "GB": "United Kingdom",
    "UK": "United Kingdom",
    "RU": "Russia",
    "CN": "China",
    "JP": "Japan",
    "FR": "France",
    "DE": "Germany",
    "IT": "Italy",
    "ES": "Spain",
    "TR": "Turkey",
    "EG": "Egypt",
    "IN": "India",
    "BR": "Brazil",
    "CA": "Canada",
    "AU": "Australia",
    "MX": "Mexico",
    "KR": "South Korea",
    "KP": "North Korea",
    "SA": "Saudi Arabia",
    "IQ": "Iraq",
    "SY": "Syria",
    "AF": "Afghanistan",
    "PK": "Pakistan",
    "IL": "Israel",
    "PS": "Palestine",
    "LB": "Lebanon",
    "JO": "Jordan",
    "YE": "Yemen",
    "AE": "United Arab Emirates",
    "QA": "Qatar",
    "KW": "Kuwait",
    "OM": "Oman",
    "BH": "Bahrain",
    "AZ": "Azerbaijan",
    "AM": "Armenia",
    "GE": "Georgia",
    "UA": "Ukraine",
    "PL": "Poland",
    "NL": "Netherlands",
    "BE": "Belgium",
    "SE": "Sweden",
    "NO": "Norway",
    "FI": "Finland",
    "DK": "Denmark",
    "GR": "Greece",
    "PT": "Portugal",
    "AT": "Austria",
    "CH": "Switzerland",
    "CZ": "Czechia",
    "RO": "Romania",
    "HU": "Hungary",
    "BG": "Bulgaria",
    "RS": "Serbia",
    "HR": "Croatia",
    "BA": "Bosnia and Herzegovina",
    "AL": "Albania",
    "MK": "North Macedonia",
    "XK": "Kosovo",
    "IE": "Ireland",
    "IS": "Iceland",
    "NZ": "New Zealand",
    "ZA": "South Africa",
    "NG": "Nigeria",
    "ET": "Ethiopia",
    "KE": "Kenya",
    "MA": "Morocco",
    "DZ": "Algeria",
    "TN": "Tunisia",
    "LY": "Libya",
    "SD": "Sudan",
    "GH": "Ghana",
    "AR": "Argentina",
    "CL": "Chile",
    "CO": "Colombia",
    "PE": "Peru",
    "VE": "Venezuela",
    "CU": "Cuba",
    "TH": "Thailand",
    "VN": "Vietnam",
    "ID": "Indonesia",
    "MY": "Malaysia",
    "PH": "Philippines",
    "SG": "Singapore",
    "BD": "Bangladesh",
    "LK": "Sri Lanka",
    "MM": "Myanmar",
    "KH": "Cambodia",
    "LA": "Laos",
    "MN": "Mongolia",
    "KZ": "Kazakhstan",
    "UZ": "Uzbekistan",
    "TM": "Turkmenistan",
    "TJ": "Tajikistan",
    "KG": "Kyrgyzstan",
    "TW": "Taiwan",
    "HK": "Hong Kong",
}

_lock = threading.Lock()
_rows: list[dict[str, str]] | None = None


def _ensure_cache(force: bool = False) -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    if STATES_CACHE.exists() and STATES_CACHE.stat().st_size > 1000 and not force:
        return STATES_CACHE
    logger.info("Downloading Epoch states CSV…")
    with client() as http:
        r = http.get(EPOCH_STATES_URL, headers={"User-Agent": USER_AGENT, "Accept": "text/csv,*/*"})
        r.raise_for_status()
        STATES_CACHE.write_bytes(r.content)
    return STATES_CACHE


def load_states(force_refresh: bool = False) -> list[dict[str, str]]:
    global _rows
    with _lock:
        if _rows is not None and not force_refresh:
            return _rows
        path = _ensure_cache(force=force_refresh)
        with path.open(newline="", encoding="utf-8") as f:
            _rows = list(csv.DictReader(f))
        return _rows


def epoch_country_name(iso: str, fallback_en: str | None = None) -> str:
    iso_u = iso.strip().upper()
    if iso_u in ISO_TO_EPOCH_COUNTRY:
        return ISO_TO_EPOCH_COUNTRY[iso_u]
    if fallback_en:
        return fallback_en
    return iso_u


def _parse_year(raw: str | None) -> int | None:
    if raw is None or str(raw).strip() == "":
        return None
    try:
        return int(str(raw).strip())
    except ValueError:
        return None


def _row_to_polity(r: dict[str, str], *, pinned: bool = False) -> dict[str, Any]:
    start = _parse_year(r.get("start_year"))
    end = _parse_year(r.get("end_year"))
    duration = None
    if start is not None and end is not None:
        duration = abs(end - start)
    return {
        "id": r.get("id") or "",
        "name_en": r.get("name") or "",
        "name_fa": "",  # filled later via Wikidata when possible
        "type": r.get("type") or "",
        "region": r.get("region") or "",
        "start_year": start,
        "end_year": end,
        "approximate": (r.get("approximate_dates") or "").lower() in {"yes", "true", "1"},
        "duration_years": duration,
        "capital": r.get("capital") or "",
        "lat": _float_or_none(r.get("latitude")),
        "lon": _float_or_none(r.get("longitude")),
        "url": r.get("page_url") or r.get("profile_url") or "",
        "pinned": pinned,
        "source": "epoch",
    }


def polities_for_country(
    iso: str,
    *,
    country_en: str | None = None,
    limit: int = 400,
) -> list[dict[str, Any]]:
    """Return Epoch polities whose soil maps to this present-day country."""
    iso_u = iso.strip().upper()
    if iso_u == "UK":
        iso_u = "GB"
    name = epoch_country_name(iso_u, country_en)
    always = EPOCH_ALWAYS_INCLUDE.get(iso_u, set())
    rows = load_states()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for r in rows:
        rid = r.get("id") or ""
        countries = (r.get("present_day_countries") or "").split(";")
        countries = [c.strip() for c in countries if c.strip()]
        pinned = rid in always
        if name not in countries and not pinned:
            continue
        if rid in seen:
            continue
        seen.add(rid)
        out.append(_row_to_polity(r, pinned=pinned))

    out.sort(key=lambda x: (x["start_year"] is None, x["start_year"] or 0, x["name_en"]))
    if limit and len(out) > limit:
        out = out[:limit]
    return out


def _float_or_none(raw: str | None) -> float | None:
    if raw is None or str(raw).strip() == "":
        return None
    try:
        return float(raw)
    except ValueError:
        return None
