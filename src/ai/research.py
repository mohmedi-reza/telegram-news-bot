"""Low-cost research planning: claim typing + must-match anchors for evidence.

DB reality (215 analyses): ~54% quote, ~25% technical, ~16% event.
Failures cluster on (1) aggregator junk (msn/yahoo), (2) keyword soup without
unique IDs, (3) verbose repeated JSON fields. This module keeps search sharp
without a second LLM call.
"""

from __future__ import annotations

import re
from typing import Literal

from src.search.web_search import extract_aircraft_regs, is_flight_claim

ClaimType = Literal["quote", "event", "technical", "flight", "kinetic", "opinion"]

_TECH_RE = re.compile(
    r"(?:"
    r"سامانه|موشک|راکت|پهپاد|جنگنده|ناو|تانک|پدافند|مهمات|تسلیح|"
    r"APKWS|Hydra|AMRAAM|Patriot|Iron\s*Dome|F-?\d{2}|BBJ|"
    r"missile|rocket|drone|fighter|warship|munition|laser\s*guidance"
    r")",
    re.I,
)
_KINETIC_RE = re.compile(
    r"(?:"
    r"کشته|زخمی|انفجار|بمباران|شلیک|حمله\s*ور[د]|سرنگون|منهدم|"
    r"killed|wounded|airstrike|explosion|shot\s+down"
    r")",
    re.I,
)
_QUOTE_RE = re.compile(
    r"(?:"
    r"گفت|اعلام\s*کرد|به\s*نقل\s*از|نقل\s*قول|خاطرنشان|افزود|"
    r"said|stated|announced|told|according\s+to|quoted"
    r"|:\s*|«|»)",
    re.I,
)
_OPINION_RE = re.compile(
    r"(?:"
    r"به\s*نظر|تحلیل\s*من|باید|احتمالاً|گمان\s*می‌رود|"
    r"in\s+my\s+view|probably|might|could\s+mean"
    r")",
    re.I,
)

# Distinctive EN/FA tokens worth requiring in evidence blobs
_STOP_ANCHOR = {
    "the", "and", "for", "with", "from", "that", "this", "will", "have", "has",
    "was", "were", "are", "its", "his", "her", "their", "iran", "israel",
    "gaza", "war", "new", "said", "after", "over", "into", "about",
    "که", "در", "از", "به", "با", "برای", "این", "آن", "را", "یک", "هم",
    "یا", "تا", "بعد", "ایران", "اسرائیل", "غزه", "جنگ",
}


def detect_claim_type(text: str) -> ClaimType:
    t = text or ""
    if extract_aircraft_regs(t) or (
        is_flight_claim(t) and re.search(r"رجیستر|پرواز|Tel\s*Aviv|تهران|ابوظبی", t, re.I)
    ):
        return "flight"
    if _TECH_RE.search(t) and not _KINETIC_RE.search(t[:200]):
        # weapon/system explainers often lack kinetic verbs in the lead
        if re.search(r"مشخصات|عملکرد|ورود\s*به\s*خدمت|تجهیز|integration|deploy", t, re.I):
            return "technical"
    if _TECH_RE.search(t) and re.search(r"APKWS|Hydra\s*70|سامانه|جنگنده", t, re.I):
        return "technical"
    if _KINETIC_RE.search(t):
        return "kinetic"
    if _OPINION_RE.search(t) and not _QUOTE_RE.search(t):
        return "opinion"
    if _QUOTE_RE.search(t):
        return "quote"
    return "event"


def extract_must_match(text: str, *, claim_type: ClaimType | None = None) -> list[str]:
    """Tokens that relevant evidence should hit (regs, proper nouns, model names)."""
    t = text or ""
    ctype = claim_type or detect_claim_type(t)
    out: list[str] = []
    seen: set[str] = set()

    def add(tok: str) -> None:
        s = (tok or "").strip()
        if len(s) < 3:
            return
        key = s.lower()
        if key in seen or key in _STOP_ANCHOR:
            return
        seen.add(key)
        out.append(s)

    for reg in extract_aircraft_regs(t):
        add(reg)

    # Latin proper nouns (skip ALL-CAPS noise like RJF fragments)
    for m in re.finditer(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2}\b", t):
        add(m.group(0))
    for m in re.finditer(
        r"\b(?:APKWS(?:\s*II)?|Hydra\s*70|AGR-?\d+[A-Z]?|BBJ|CENTCOM|IAEA|UNSC|"
        r"Royal\s*Jet|Typhoon|Eurofighter)\b",
        t,
        re.I,
    ):
        add(m.group(0))

    # High-signal FA entities (short list; planner also returns must_match)
    for fa in (
        "نتانیاهو", "آیزنکوت", "سنتکام", "موساد", "شین‌بت", "حزب‌الله",
        "رویل جت", "ابوظبی", "تل‌آویو", "باکو", "بسنت", "لاندو",
        "آیزنکوت", "نتانیاهو",
    ):
        if fa in t:
            add(fa)

    for fa, en in (
        ("اسکات بسنت", "Scott Bessent"),
        ("بسنت", "Bessent"),
        ("آیزنکوت", "Eisenkot"),
        ("نتانیاهو", "Netanyahu"),
    ):
        if fa in t:
            add(en)

    if ctype == "technical":
        # Prefer model tokens; drop ultra-generic place-only anchors later in filter
        out = [x for x in out if not re.fullmatch(r"(Middle East|Iran|Israel)", x, re.I)] or out

    return out[:12]


def type_query_hints(claim_type: ClaimType) -> list[str]:
    """Optional site:/keyword suffixes the planner/heuristics can append."""
    if claim_type == "flight":
        return ["Flightradar24", "flight tracker"]
    if claim_type == "technical":
        return ["BAE Systems OR RAF OR defense.gov", "APKWS BAE Typhoon"]
    if claim_type == "quote":
        return []  # wires already preferred in ranking
    return []
