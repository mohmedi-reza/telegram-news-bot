from __future__ import annotations

import logging
import re
from typing import Any

from pydantic import BaseModel, Field

from src.ai.client import LLMClient
from src.ai.research import ClaimType, detect_claim_type, extract_must_match
from src.config import Settings
from src.search.web_search import build_search_queries, extract_aircraft_regs

logger = logging.getLogger(__name__)

PLANNER_SYSTEM = """You plan web searches for fact-checks. Topic is unknown — read the claim.
Return ONLY compact JSON. No markdown. No fluff.
Minimize tokens. Maximize unique searchable signal FROM THE TEXT.
English queries always. Distinctive strings first (names, dates, codes, numbers).
Never build queries from only generic words.
"""


class PersonPlan(BaseModel):
    name_fa: str = ""
    name_en: str = ""
    country: str = ""
    role_fa: str = ""


class ClaimPlan(BaseModel):
    claim_type: ClaimType = "event"
    core_claim_fa: str = ""
    core_claim_en: str = ""
    claim_atoms: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    people: list[PersonPlan] = Field(default_factory=list)
    must_match: list[str] = Field(default_factory=list)
    queries: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)


def _clean_source_text(text: str, *, limit: int = 650) -> str:
    text = re.sub(
        "["
        "\U0001F300-\U0001F9FF"
        "\U00002600-\U000027BF"
        "\U0001FA00-\U0001FAFF"
        "\U0000200D"
        "\U0000FE0F"
        "]+",
        " ",
        text or "",
    )
    text = re.sub(r"@\w+|https?://\S+|HIMARS|Leopard|✍", " ", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def _as_str_list(value: Any, *, limit: int) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value.strip()][:limit] if value.strip() else []
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        s = str(item).strip()
        key = s.lower()
        if not s or key in seen:
            continue
        seen.add(key)
        out.append(s)
        if len(out) >= limit:
            break
    return out


_ORG_BLOCK = re.compile(
    r"^(nato|eu|hamas|hezbollah|irgc|idf|un|who|imf|world bank|"
    r"ناتو|اتحادیه اروپا|حماس|حزب.?الله|سپاه|ارتش|پنتاگون)$",
    re.I,
)

_VALID_TYPES = {"quote", "event", "technical", "flight", "kinetic", "opinion"}


def _as_people_list(value: Any, *, limit: int = 8) -> list[PersonPlan]:
    if not value or not isinstance(value, list):
        return []
    out: list[PersonPlan] = []
    seen: set[str] = set()
    for item in value:
        if isinstance(item, str):
            name = item.strip()
            if not name or _ORG_BLOCK.match(name):
                continue
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(PersonPlan(name_fa=name, name_en=name if name.isascii() else ""))
        elif isinstance(item, dict):
            name_fa = str(item.get("name_fa") or "").strip()
            name_en = str(item.get("name_en") or "").strip()
            if not name_fa and not name_en:
                continue
            label = (name_en or name_fa).lower()
            if _ORG_BLOCK.match(name_fa) or _ORG_BLOCK.match(name_en):
                continue
            if label in seen:
                continue
            seen.add(label)
            out.append(
                PersonPlan(
                    name_fa=name_fa or name_en,
                    name_en=name_en,
                    country=str(item.get("country") or "").strip(),
                    role_fa=str(item.get("role_fa") or item.get("role") or "").strip(),
                )
            )
        if len(out) >= limit:
            break
    return out


def _merge_queries(*groups: list[str], limit: int = 8) -> list[str]:
    merged: list[str] = []
    for group in groups:
        for q in group:
            qs = (q or "").strip()
            if not qs:
                continue
            if len(qs.split()) > 12:
                qs = " ".join(qs.split()[:10])
            min_len = 5 if extract_aircraft_regs(qs) and len(qs) < 12 else 8
            if len(qs) < min_len:
                continue
            if qs.lower() in {x.lower() for x in merged}:
                continue
            merged.append(qs)
            if len(merged) >= limit:
                return merged
    return merged


def _heuristic_plan(text: str) -> ClaimPlan:
    cleaned = _clean_source_text(text, limit=500)
    ctype = detect_claim_type(text)
    return ClaimPlan(
        claim_type=ctype,
        core_claim_fa=cleaned[:220],
        core_claim_en=cleaned[:220],
        claim_atoms=[cleaned[:180]] if cleaned else [],
        entities=[],
        must_match=extract_must_match(text, claim_type=ctype),
        queries=build_search_queries(text),
        languages=["en", "fa"],
    )


def plan_claims(
    text: str,
    *,
    settings: Settings | None = None,
    client: LLMClient | None = None,
) -> tuple[ClaimPlan, str]:
    """Stage-1 tiny AI call: claim type + atoms + multilingual search queries."""
    settings = settings or Settings()
    cleaned = _clean_source_text(text)
    if not cleaned:
        return ClaimPlan(), "none"

    hint_type = detect_claim_type(text)
    user = f"""Source:
{cleaned}

Heuristic claim_type hint: {hint_type}

JSON schema:
{{
  "claim_type": "quote|event|technical|flight|kinetic|opinion",
  "core_claim_fa": "1 short Persian sentence",
  "core_claim_en": "1 short English sentence",
  "claim_atoms": ["max 4 atomic checkable facts — split attribution vs prediction vs numbers"],
  "must_match": ["3-8 distinctive tokens evidence MUST mention (names, models, regs, outlets)"],
  "entities": ["orgs/places EN"],
  "people": [{{"name_fa":"","name_en":"","country":"","role_fa":""}}],
  "languages": ["en","fa"],
  "queries": ["4-6 SHORT search queries, keywords not sentences"]
}}

Rules:
- claim_type=quote when someone said X (score attribution separately from whether X is true).
- claim_type=technical for weapons/systems/specs (query OEM/MoD/model codes, not sports).
- claim_type=flight when aircraft registration/route tracking is the claim.
- Queries: max ~8 words. Put unique IDs first (A6-RJF, APKWS II, Bessent).
- must_match: include registration / weapon model / speaker surname when present.
- people: only named individuals verbatim in source. Max 4.
- Do NOT paste Persian paragraphs as queries.
"""

    try:
        client = client or LLMClient(settings)
        data, model = client.chat_json(
            system=PLANNER_SYSTEM,
            user=user,
            temperature=0.0,
            max_tokens=550,
        )
        raw_type = str(data.get("claim_type") or hint_type).lower().strip()
        ctype: ClaimType = raw_type if raw_type in _VALID_TYPES else hint_type  # type: ignore[assignment]

        ai_queries = _as_str_list(data.get("queries"), limit=6)
        heuristic = build_search_queries(text)
        queries = _merge_queries(heuristic, ai_queries, limit=8)

        must = _as_str_list(data.get("must_match"), limit=10)
        for m in extract_must_match(text, claim_type=ctype):
            if m.lower() not in {x.lower() for x in must}:
                must.append(m)
        must = must[:10]

        core_en = str(data.get("core_claim_en") or "").strip()
        plan = ClaimPlan(
            claim_type=ctype,
            core_claim_fa=str(data.get("core_claim_fa") or "").strip() or cleaned[:220],
            core_claim_en=core_en or cleaned[:220],
            claim_atoms=_as_str_list(data.get("claim_atoms"), limit=4),
            entities=_as_str_list(data.get("entities"), limit=8),
            people=_as_people_list(data.get("people"), limit=4),
            must_match=must,
            queries=queries,
            languages=_as_str_list(data.get("languages"), limit=4) or ["en", "fa"],
        )
        if not plan.claim_atoms:
            plan.claim_atoms = [plan.core_claim_en or plan.core_claim_fa]
        return plan, model
    except Exception:
        logger.exception("Claim planner failed; using heuristic queries")
        return _heuristic_plan(text), "heuristic"
