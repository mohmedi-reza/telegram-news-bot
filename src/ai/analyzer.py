from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import urlparse

from src.ai.client import LLMClient, groq_model_supports_browser_search
from src.ai.planner import ClaimPlan, PersonPlan, plan_claims
from src.config import Settings
from src.models import EvidenceItem, NewsPost, Verdict
from src.search.web_search import gather_evidence

logger = logging.getLogger(__name__)

RESEARCH_SYSTEM = """You are Trust News — a terse Persian fact-checker with live web search.
You do NOT know the topic in advance. Read the claim, extract what is distinctive,
then browser-search those specifics yourself (names, dates, places, codes, numbers, quotes).
Never invent URLs, quotes, or facts. If search finds nothing solid → unverified + low score.
Separate: attribution (did X say Y?) vs whether Y is true vs exact numbers.
Primary sources may be wires, officials, trackers, OEM/MoD, courts — whatever fits THIS claim.
Be short. Do not repeat the same idea across fields.
Final answer MUST be a single minified JSON object (no markdown).
"""

FACTCHECK_SYSTEM = """You are a terse Persian fact-checker for Trust News.
Use ONLY evidence cards. Never invent sources or facts.
Be short. Never repeat the same idea across fields.
If cards are irrelevant to the claim's unique IDs/names → unverified, low score.
Separate: attribution (did X say Y?) vs prediction (is Y true?) vs numbers.
Flight trackers / OEM / MoD pages count as primary evidence for those claim types.
Output compact Persian JSON only.
"""

_URL_RE = re.compile(r"https?://[^\s\"'<>\]]+", re.I)
_JUNK_URL_RE = re.compile(
    r"(?:"
    r"schema\.org|example\.com|localhost|"
    r"exa\.ai/search|#website|#main|#content|"
    r"google\.com/search|bing\.com/search"
    r")",
    re.I,
)


def _host(url: str) -> str:
    try:
        return urlparse(url).netloc.lower().removeprefix("www.")
    except Exception:
        return url


def _clean_source_text(text: str, *, limit: int = 900) -> str:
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


def _compress_evidence(evidence: list[EvidenceItem], *, limit: int = 7, snip: int = 280) -> str:
    lines: list[str] = []
    for i, e in enumerate(evidence[:limit], 1):
        snippet = re.sub(r"\s+", " ", (e.snippet or "").strip())
        if len(snippet) > snip:
            snippet = snippet[:snip] + "…"
        lines.append(
            f"[{i}] {_host(e.url)} | {e.title[:90]}\n"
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


def _reconcile_label(score: int, label: str, *, n_bad: int = 0) -> str:
    label = (label or "").lower().strip()
    if label == "opinion":
        return "opinion"
    if n_bad >= 2 and label in {"verified", "likely_true"}:
        label = "unverified"
    if score >= 88 and label in {"unverified", "likely_false", "false"}:
        return "likely_true"
    if score >= 85:
        return "verified" if label == "verified" else "likely_true"
    if score <= 18:
        return "false"
    if score <= 35 and label in {"verified", "likely_true"}:
        return "likely_false"
    if score <= 55 and label == "verified":
        return "likely_true" if score >= 45 else "unverified"
    if 40 <= score <= 69 and label in {"verified", "false"}:
        return "unverified"
    return label if label in {
        "verified", "likely_true", "unverified", "likely_false", "false", "opinion"
    } else _label_from_score(score, label)


def _calibrate_truth(
    *,
    score: int,
    confidence: int,
    label: str,
    evidence_used: list[str],
    correct: list[str],
    incorrect: list[str],
    unverified: list[str],
) -> tuple[int, int, str]:
    n_ev = len(evidence_used)
    n_ok = len(correct)
    n_bad = len(incorrect)
    n_open = len(unverified)

    if n_ev == 0:
        score = min(score, 40)
        confidence = min(confidence, 35)
        if label in {"verified", "likely_true"}:
            label = "unverified"
    elif n_ev == 1:
        score = min(score, 74)
        confidence = min(confidence, 68)
        if label == "verified":
            label = "likely_true"

    if n_bad >= 2:
        score = min(score, 52)
    elif n_bad >= 1 and n_ok == 0:
        score = min(score, 48)

    if n_ok == 0 and n_bad == 0 and n_open >= 1:
        score = min(score, 58)
        if label in {"verified", "likely_true"}:
            label = "unverified"

    if n_ok >= 2 and n_bad == 0 and n_ev >= 2 and score < 55:
        score = max(score, 62)

    if n_ok >= 1 and n_bad == 0 and n_ev >= 2 and score < 60:
        score = max(score, 65)

    ev_ceiling = {0: 40, 1: 70, 2: 82}.get(n_ev, 92)
    confidence = min(confidence, ev_ceiling)
    if n_bad:
        confidence = min(confidence, score + 12)
    if abs(confidence - score) > 22:
        confidence = int(round(0.4 * confidence + 0.6 * score))

    score = _clamp(score)
    confidence = _clamp(confidence)
    label = _reconcile_label(score, label, n_bad=n_bad)
    return score, confidence, label


def _norm_key(s: str) -> str:
    s = re.sub(r"\s+", " ", (s or "").strip())
    return s[:48].lower()


def _dedupe_bullets(*groups: list[str], limit_each: int = 4) -> tuple[list[str], ...]:
    seen: set[str] = set()
    out_groups: list[list[str]] = []
    for group in groups:
        kept: list[str] = []
        for item in group:
            key = _norm_key(item)
            if not key or key in seen:
                continue
            if any(key in s or s in key for s in seen if min(len(s), len(key)) >= 20):
                continue
            seen.add(key)
            kept.append(item)
            if len(kept) >= limit_each:
                break
        out_groups.append(kept)
    return tuple(out_groups)  # type: ignore[return-value]


def _trim(s: str, *, max_chars: int) -> str:
    s = re.sub(r"\s+", " ", (s or "").strip())
    if len(s) <= max_chars:
        return s
    cut = s[: max_chars - 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut + "…"


def _to_verdict(data: dict[str, Any]) -> Verdict:
    score = _clamp(data.get("score"), 0)
    confidence = _clamp(data.get("confidence"), score)
    label = _label_from_score(score, str(data.get("label", "")))

    summary = _trim(str(data.get("summary_fa") or "").strip() or "تحلیل موجود نیست.", max_chars=160)
    rewritten = _trim(str(data.get("rewritten_fa") or "").strip() or summary, max_chars=220)
    verdict_fa = _trim(str(data.get("verdict_fa") or "").strip() or summary, max_chars=220)
    context = _trim(str(data.get("context_fa") or "").strip(), max_chars=420)

    correct = _as_list(data.get("correct_points_fa"), limit=4)
    incorrect = _as_list(data.get("incorrect_points_fa"), limit=3)
    unverified = _as_list(data.get("unverified_points_fa"), limit=3)
    reasons = _as_list(data.get("reasons_fa"), limit=2)
    notes = _as_list(data.get("source_notes_fa"), limit=3)
    caveats = _as_list(data.get("caveats_fa"), limit=2)
    evidence_used = [
        u for u in _as_list(data.get("evidence_used"), limit=8)
        if u.startswith("http") and not _JUNK_URL_RE.search(u)
    ][:6]

    correct, incorrect, unverified, reasons, notes, caveats = _dedupe_bullets(
        correct, incorrect, unverified, reasons, notes, caveats,
        limit_each=4,
    )

    if context and (
        _norm_key(context) == _norm_key(verdict_fa)
        or _norm_key(context) == _norm_key(summary)
        or context.startswith(verdict_fa[:40])
    ):
        context = ""

    score, confidence, label = _calibrate_truth(
        score=score,
        confidence=confidence,
        label=label,
        evidence_used=evidence_used,
        correct=correct,
        incorrect=incorrect,
        unverified=unverified,
    )

    return Verdict(
        label=label,  # type: ignore[arg-type]
        confidence=confidence,
        score=score,
        verdict_fa=verdict_fa,
        summary_fa=summary,
        context_fa=context,
        quotes_fa=_as_list(data.get("quotes_fa"), limit=2),
        rewritten_fa=rewritten,
        correct_points_fa=correct,
        incorrect_points_fa=incorrect,
        unverified_points_fa=unverified,
        reasons_fa=reasons,
        source_notes_fa=notes,
        caveats_fa=caveats,
        evidence_used=evidence_used,
    )


def _people_from_data(value: Any) -> list[PersonPlan]:
    if not value or not isinstance(value, list):
        return []
    out: list[PersonPlan] = []
    for item in value[:6]:
        if isinstance(item, dict):
            name_fa = str(item.get("name_fa") or "").strip()
            name_en = str(item.get("name_en") or "").strip()
            if not name_fa and not name_en:
                continue
            out.append(
                PersonPlan(
                    name_fa=name_fa or name_en,
                    name_en=name_en,
                    country=str(item.get("country") or "").strip(),
                    role_fa=str(item.get("role_fa") or item.get("role") or "").strip(),
                )
            )
        elif isinstance(item, str) and item.strip():
            out.append(PersonPlan(name_fa=item.strip()))
    return out


def _evidence_from_executed_tools(tools: list[dict[str, Any]]) -> tuple[list[EvidenceItem], list[str]]:
    """Parse Groq browser_search executed_tools → evidence cards + query list."""
    evidence: list[EvidenceItem] = []
    queries: list[str] = []
    seen_url: set[str] = set()

    for tool in tools:
        args_raw = tool.get("arguments") or ""
        try:
            args = json.loads(args_raw) if isinstance(args_raw, str) else (args_raw or {})
        except Exception:
            args = {}
        if isinstance(args, dict):
            q = str(args.get("query") or "").strip()
            if q and q.lower() not in {x.lower() for x in queries}:
                queries.append(q)

        output = str(tool.get("output") or "")
        # Lines like: URL: https://...
        urls = []
        for m in re.finditer(r"(?im)^(?:L\d+:\s*)?URL:\s*(\S+)", output):
            urls.append(m.group(1).rstrip(").,]"))
        urls.extend(_URL_RE.findall(output))

        # Titles near URLs (best-effort)
        for url in urls:
            url = url.rstrip(").,]\"'")
            if not url.startswith("http") or url in seen_url:
                continue
            if _JUNK_URL_RE.search(url):
                continue
            seen_url.add(url)
            # grab a nearby snippet
            idx = output.find(url)
            snip = re.sub(r"\s+", " ", output[max(0, idx - 80) : idx + 220]).strip()
            evidence.append(
                EvidenceItem(
                    title=_host(url),
                    url=url,
                    snippet=snip[:400],
                    provider="groq-browser",
                )
            )
            if len(evidence) >= 12:
                break
        if len(evidence) >= 12:
            break

    return evidence, queries


def _merge_evidence(
    from_tools: list[EvidenceItem],
    used_urls: list[str],
) -> list[EvidenceItem]:
    by_url = {e.url: e for e in from_tools if e.url}
    out: list[EvidenceItem] = []
    for u in used_urls:
        if not u or not u.startswith("http") or _JUNK_URL_RE.search(u):
            continue
        if u in by_url:
            out.append(by_url[u])
        else:
            out.append(
                EvidenceItem(title=_host(u), url=u, snippet="", provider="model-cited")
            )
    for e in from_tools:
        if _JUNK_URL_RE.search(e.url or ""):
            continue
        if e.url not in {x.url for x in out}:
            out.append(e)
        if len(out) >= 12:
            break
    return out


def _research_user_prompt(post: NewsPost) -> str:
    cleaned = _clean_source_text(post.text)
    return f"""INTERNAL intake (never cite this Telegram channel in JSON):
@{post.source_handle} | {post.url}

Claim text:
{cleaned}

How to research (you choose the queries — no fixed topic list):
1) Pull 2–5 distinctive strings FROM THIS TEXT (person+role, outlet, date, place, code/ID, number).
2) browser_search those strings in English and/or original language as needed.
3) Judge only what the evidence supports. Do not assume the story is military/aviation/etc.

Return ONLY this JSON:
{{
  "label": "verified|likely_true|unverified|likely_false|false|opinion",
  "score": 0-100,
  "confidence": 0-100,
  "core_claim_fa": "1 short Persian sentence",
  "core_claim_en": "1 short English sentence",
  "claim_atoms": ["max 4 atomic facts"],
  "verdict_fa": "max 2 short sentences — judgment only",
  "summary_fa": "1 neutral sentence restating the claim",
  "context_fa": "max 2 sentences OR empty",
  "quotes_fa": [],
  "rewritten_fa": "1-2 sentences caption",
  "correct_points_fa": ["max 3"],
  "incorrect_points_fa": ["max 2"],
  "unverified_points_fa": ["max 3"],
  "source_notes_fa": ["Outlet — one fact (max 3)"],
  "caveats_fa": ["max 2 or []"],
  "evidence_used": ["real https URLs you relied on"],
  "reasons_fa": ["1 short scoring reason"],
  "people": [{{"name_fa":"","name_en":"","country":"","role_fa":""}}]
}}

Scoring: 90-100 multi-source core confirmed | 70-89 mostly true | 40-69 thin/mixed | 20-39 mostly false | 0-19 false
If X said Y: score attribution from outlets; leave prediction/intent unverified unless proven.
people: only names that appear in the source text (max 4).
"""


class AIAnalyzer:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.llm = LLMClient(settings)

    def research_with_browser(
        self, post: NewsPost
    ) -> tuple[ClaimPlan, list[EvidenceItem], list[str], Verdict, str]:
        """One Groq call: live browser_search + verdict JSON."""
        data, model, tools = self.llm.chat_json_with_browser_search(
            system=RESEARCH_SYSTEM,
            user=_research_user_prompt(post),
            temperature=0.1,
            max_tokens=1800,
            tool_choice="required",
            reasoning_effort="low",
        )
        tool_evidence, queries = _evidence_from_executed_tools(tools)
        verdict = _to_verdict(data)
        evidence = _merge_evidence(tool_evidence, verdict.evidence_used)
        # Prefer model-cited URLs first for publisher links
        if verdict.evidence_used:
            evidence = _merge_evidence(evidence, verdict.evidence_used)

        plan = ClaimPlan(
            core_claim_fa=str(data.get("core_claim_fa") or "").strip() or _clean_source_text(post.text, limit=220),
            core_claim_en=str(data.get("core_claim_en") or "").strip(),
            claim_atoms=_as_list(data.get("claim_atoms"), limit=4),
            people=_people_from_data(data.get("people")),
            queries=queries,
        )
        if not plan.claim_atoms:
            plan.claim_atoms = [plan.core_claim_en or plan.core_claim_fa]
        if not queries:
            queries = [f"factcheck {_clean_source_text(post.text, limit=80)}"]
        return plan, evidence, queries, verdict, model

    def plan_and_gather(self, post: NewsPost) -> tuple[ClaimPlan, list[EvidenceItem], list[str], str]:
        """Legacy path: planner + DuckDuckGo/news RSS (fallback when browse unavailable)."""
        plan, planner_model = plan_claims(post.text, settings=self.settings, client=self.llm)
        evidence, queries = gather_evidence(
            post.text,
            queries=plan.queries or None,
            must_match=plan.must_match or None,
            claim_type=plan.claim_type,
            max_per_provider=4,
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
        atoms_block = "\n".join(f"- {a}" for a in atoms[:4])
        evidence_block = _compress_evidence(evidence, limit=7, snip=280)
        must = ", ".join(plan.must_match[:8]) if plan.must_match else "(none)"

        user = f"""INTERNAL intake (never cite this channel):
@{post.source_handle} | {post.url}

claim_type: {plan.claim_type}
must_match: {must}
FA: {plan.core_claim_fa}
EN: {plan.core_claim_en}
atoms:
{atoms_block}

evidence:
{evidence_block}

Return JSON ONLY:
{{
  "label": "verified|likely_true|unverified|likely_false|false|opinion",
  "score": 0-100,
  "confidence": 0-100,
  "verdict_fa": "max 2 short sentences — judgment only",
  "summary_fa": "1 neutral sentence restating the claim",
  "context_fa": "max 2 sentences OR empty if nothing new beyond verdict",
  "quotes_fa": [],
  "rewritten_fa": "1-2 sentences caption (no repeat of verdict wording)",
  "correct_points_fa": ["max 3; only supported atoms"],
  "incorrect_points_fa": ["max 2"],
  "unverified_points_fa": ["max 3"],
  "source_notes_fa": ["Outlet — one fact (max 3)"],
  "caveats_fa": ["max 2 if needed else []"],
  "evidence_used": ["URLs from cards only"],
  "reasons_fa": ["1 short scoring reason"]
}}

Scoring:
- quote claims: if outlets confirm X said Y → score attribution high; put prediction truth in unverified if unproven
- 90-100 multi-source core confirmed | 70-89 mostly true | 40-69 thin/mixed | 20-39 mostly false | 0-19 false
- irrelevant cards (no must_match hits) = no evidence
- no fluff, no repeated bullets, no «کانال منبع»
"""

        data, model = self.llm.chat_json(
            system=FACTCHECK_SYSTEM,
            user=user,
            temperature=0.05,
            max_tokens=700,
        )
        return _to_verdict(data), model

    def analyze_post_full(
        self, post: NewsPost
    ) -> tuple[ClaimPlan, list[EvidenceItem], list[str], Verdict, str]:
        """
        Preferred: AI browser_search on the claim itself.
        Fallback: planner + web scrape + offline judge.
        """
        can_browse = bool(self.settings.groq_key_list) and groq_model_supports_browser_search(
            self.settings.groq_model
        )
        if can_browse:
            try:
                return self.research_with_browser(post)
            except Exception:
                logger.exception("AI browser_search failed; falling back to DDG evidence path")

        plan, evidence, queries, planner_model = self.plan_and_gather(post)
        verdict, checker_model = self.analyze(post, evidence, plan=plan)
        return plan, evidence, queries, verdict, f"{planner_model}|{checker_model}"
