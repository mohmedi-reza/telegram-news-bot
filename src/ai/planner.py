from __future__ import annotations

import logging
import re
from typing import Any

from pydantic import BaseModel, Field

from src.ai.client import LLMClient
from src.config import Settings
from src.search.web_search import build_search_queries

logger = logging.getLogger(__name__)

PLANNER_SYSTEM = """You are a multilingual news claim extractor for fact-checking.
Return ONLY compact JSON. No markdown.
Goals: minimize tokens, maximize searchable signal across languages.
Always produce English search queries even if the source text is Persian/Arabic/Hebrew.
"""


class PersonPlan(BaseModel):
    name_fa: str = ""
    name_en: str = ""
    country: str = ""
    role_fa: str = ""


class ClaimPlan(BaseModel):
    core_claim_fa: str = ""
    core_claim_en: str = ""
    claim_atoms: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    people: list[PersonPlan] = Field(default_factory=list)
    queries: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)


def _clean_source_text(text: str, *, limit: int = 700) -> str:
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


def _heuristic_plan(text: str) -> ClaimPlan:
    cleaned = _clean_source_text(text, limit=500)
    queries = build_search_queries(text)
    return ClaimPlan(
        core_claim_fa=cleaned[:220],
        core_claim_en=cleaned[:220],
        claim_atoms=[cleaned[:180]] if cleaned else [],
        entities=[],
        queries=queries,
        languages=["en", "fa"],
    )


def plan_claims(
    text: str,
    *,
    settings: Settings | None = None,
    client: LLMClient | None = None,
) -> tuple[ClaimPlan, str]:
    """Stage-1 tiny AI call: extract atoms + multilingual search queries."""
    settings = settings or Settings()
    cleaned = _clean_source_text(text)
    if not cleaned:
        return ClaimPlan(), "none"

    user = f"""Source news text:
{cleaned}

Extract a fact-check search plan as JSON:
{{
  "core_claim_fa": "1 Persian sentence: main claim",
  "core_claim_en": "1 English sentence: same claim",
  "claim_atoms": ["atomic checkable facts, max 5, short"],
  "entities": ["orgs/places (NOT people), original + English forms"],
  "people": [
    {{
      "name_fa": "Persian person name if present",
      "name_en": "English / Latin form of the same person",
      "country": "actor slug e.g. usa|iran|israel|russia|ukraine",
      "role_fa": "short role e.g. رئیس‌جمهور"
    }}
  ],
  "languages": ["en","fa","ar","he","... only useful ones"],
  "queries": [
    "3-8 SHORT web search queries",
    "MUST include English queries for international wires",
    "include Arabic/Hebrew only if relevant to Middle East actors",
    "do NOT paste the whole Persian paragraph as a query"
  ]
}}
people rules (strict):
- ONLY real individual humans whose personal name appears VERBATIM in the source text.
- NEVER invent a name for an unnamed office (e.g. if text says «نخست‌وزیر عراق» with no person name, omit people).
- Copy the name spelling from the source (do not "correct" OCR into a different person).
- role_fa = concrete office/title from the text when present (وزیر دفاع، سخنگوی دولت، …).
- Skip countries, armies, parties, orgs, and anonymous groups (مقامات، تحلیلگران).
- Max 6 people. Keep every string short.
"""

    try:
        client = client or LLMClient(settings)
        data, model = client.chat_json(
            system=PLANNER_SYSTEM,
            user=user,
            temperature=0.0,
            max_tokens=800,
        )
        queries = _as_str_list(data.get("queries"), limit=8)
        # Always ensure at least some English keyword query from core claim
        core_en = str(data.get("core_claim_en") or "").strip()
        if core_en:
            # compress to keywords-ish
            words = [w for w in re.split(r"\s+", core_en) if len(w) > 2][:10]
            if words:
                queries.insert(0, " ".join(words))
        # Merge heuristic EN/FA queries as fallback diversity
        for q in build_search_queries(text):
            if q.lower() not in {x.lower() for x in queries}:
                queries.append(q)
            if len(queries) >= 8:
                break

        plan = ClaimPlan(
            core_claim_fa=str(data.get("core_claim_fa") or "").strip() or cleaned[:220],
            core_claim_en=core_en or cleaned[:220],
            claim_atoms=_as_str_list(data.get("claim_atoms"), limit=5),
            entities=_as_str_list(data.get("entities"), limit=10),
            people=_as_people_list(data.get("people"), limit=6),
            queries=queries[:8],
            languages=_as_str_list(data.get("languages"), limit=6) or ["en", "fa"],
        )
        if not plan.claim_atoms:
            plan.claim_atoms = [plan.core_claim_en or plan.core_claim_fa]
        return plan, model
    except Exception:
        logger.exception("Claim planner failed; using heuristic queries")
        return _heuristic_plan(text), "heuristic"
