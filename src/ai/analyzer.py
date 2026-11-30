from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urlparse

from src.ai.client import LLMClient
from src.ai.planner import ClaimPlan, plan_claims
from src.config import Settings
from src.models import EvidenceItem, NewsPost, Verdict
from src.search.web_search import gather_evidence

logger = logging.getLogger(__name__)

FACTCHECK_SYSTEM = """You are a rigorous multilingual news fact-checker.
Use ONLY the provided evidence cards. Do not invent sources, quotes, or facts.
If evidence is weak/conflicting → lower score and mark unverified points.
Always separate: what is correct, what is wrong/misleading, what is unproven.
Output compact Persian JSON only.
"""


def _host(url: str) -> str:
    try:
        return urlparse(url).netloc.lower().removeprefix("www.")
    except Exception:
        return url


def _compress_evidence(evidence: list[EvidenceItem], *, limit: int = 8, snip: int = 420) -> str:
    """Keep tokens low: short cards with host + claim-relevant excerpt."""
    lines: list[str] = []
    for i, e in enumerate(evidence[:limit], 1):
        snippet = re.sub(r"\s+", " ", (e.snippet or "").strip())
        if len(snippet) > snip:
            snippet = snippet[:snip] + "…"
        lines.append(
            f"[{i}] {_host(e.url)} | {e.title[:110]}\n"
            f"URL: {e.url}\n"
            f"{snippet or '(no excerpt)'}"
        )
    return "\n\n".join(lines) if lines else "(no evidence)"


def _as_list(value: Any, *, limit: int) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value.strip()][:limit] if value.strip() else []
    return [str(x).strip() for x in value if str(x).strip()][:limit]


def _clamp(n: Any, default: int = 0) -> int:
    try:
        return max(0, min(100, int(n)))
    except Exception:
        return default


def _label_from_score(score: int, raw_label: str) -> str:
    allowed = {"verified", "likely_true", "unverified", "likely_false", "false", "opinion"}
    label = (raw_label or "").lower().strip()
    if label in allowed:
        return label
    if score >= 85:
        return "verified"
    if score >= 70:
        return "likely_true"
    if score >= 45:
        return "unverified"
    if score >= 25:
        return "likely_false"
    return "false"


def _to_verdict(data: dict[str, Any]) -> Verdict:
    score = _clamp(data.get("score"), 0)
    confidence = _clamp(data.get("confidence"), score)
    label = _label_from_score(score, str(data.get("label", "")))

    summary = str(data.get("summary_fa") or "").strip() or "تحلیل موجود نیست."
    rewritten = str(data.get("rewritten_fa") or "").strip() or summary
    verdict_fa = str(data.get("verdict_fa") or "").strip() or summary

    return Verdict(
        label=label,  # type: ignore[arg-type]
        confidence=confidence,
        score=score,
        verdict_fa=verdict_fa,
        summary_fa=summary,
        context_fa=str(data.get("context_fa") or "").strip(),
        quotes_fa=_as_list(data.get("quotes_fa"), limit=5),
        rewritten_fa=rewritten,
        correct_points_fa=_as_list(data.get("correct_points_fa"), limit=6),
        incorrect_points_fa=_as_list(data.get("incorrect_points_fa"), limit=6),
        unverified_points_fa=_as_list(data.get("unverified_points_fa"), limit=6),
        reasons_fa=_as_list(data.get("reasons_fa"), limit=6),
        source_notes_fa=_as_list(data.get("source_notes_fa"), limit=6),
        caveats_fa=_as_list(data.get("caveats_fa"), limit=5),
        evidence_used=_as_list(data.get("evidence_used"), limit=8),
    )


class AIAnalyzer:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.llm = LLMClient(settings)

    def plan_and_gather(self, post: NewsPost) -> tuple[ClaimPlan, list[EvidenceItem], list[str], str]:
        plan, planner_model = plan_claims(post.text, settings=self.settings, client=self.llm)
        evidence, queries = gather_evidence(
            post.text,
            queries=plan.queries or None,
            max_per_provider=5,
        )
        return plan, evidence, queries, planner_model

    def analyze(
        self,
        post: NewsPost,
        evidence: list[EvidenceItem],
        *,
        plan: ClaimPlan | None = None,
    ) -> tuple[Verdict, str]:
        plan = plan or ClaimPlan(
            core_claim_fa=post.text[:220],
            core_claim_en=post.text[:220],
            claim_atoms=[post.text[:180]],
        )
        atoms = plan.claim_atoms or [plan.core_claim_en or plan.core_claim_fa]
        atoms_block = "\n".join(f"- {a}" for a in atoms[:5])
        evidence_block = _compress_evidence(evidence, limit=8, snip=420)

        user = f"""Claim intake (INTERNAL — never cite this Telegram channel in the JSON):
Handle: @{post.source_handle} (do NOT mention, link, or name this channel in any field)
Post URL: {post.url} (do NOT include in evidence_used or public text)

Core claim (FA): {plan.core_claim_fa}
Core claim (EN): {plan.core_claim_en}

Atomic claims to check:
{atoms_block}

Evidence cards (multi-language web/news):
{evidence_block}

Return JSON:
{{
  "label": "verified|likely_true|unverified|likely_false|false|opinion",
  "score": 0-100,
  "confidence": 0-100,
  "verdict_fa": "1-2 sentences: overall judgment + key nuance",
  "summary_fa": "neutral 1-sentence claim restatement",
  "context_fa": "what happened, where, who, when (3-6 sentences)",
  "quotes_fa": ["only quotes supported by evidence"],
  "rewritten_fa": "2-4 neutral Persian sentences for photo caption",
  "correct_points_fa": ["what in the source claim is supported"],
  "incorrect_points_fa": ["what is false/misleading/wrong detail"],
  "unverified_points_fa": ["what remains unproven"],
  "source_notes_fa": ["Outlet — what it reported (independent outlets only)"],
  "caveats_fa": ["important caveats"],
  "evidence_used": ["only URLs from cards above — never the intake Telegram URL"],
  "reasons_fa": ["short scoring rationale"]
}}

Scoring guide:
- 90-100: core claim confirmed by multiple independent reputable outlets
- 70-89: mostly true, minor wrong/unverified details
- 40-69: mixed / insufficient / conflicting
- 20-39: mostly false or heavily misleading
- 0-19: false
Prefer international + local sources together. Persian-only evidence is NOT enough when the story is international.
CRITICAL: Never write @{post.source_handle}, t.me/{post.source_handle}, or «کانال منبع» in any output field.
"""

        data, model = self.llm.chat_json(
            system=FACTCHECK_SYSTEM,
            user=user,
            temperature=0.1,
            max_tokens=1200,
        )
        return _to_verdict(data), model
