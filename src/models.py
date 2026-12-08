from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class NewsPost(BaseModel):
    source_id: str
    source_handle: str
    post_id: int
    text: str
    url: str
    published_at: datetime | None = None
    views: str | None = None
    image_url: str | None = None


class EvidenceItem(BaseModel):
    title: str
    url: str
    snippet: str = ""
    provider: str = ""
    lang: str = ""


class Verdict(BaseModel):
    label: Literal["verified", "likely_true", "unverified", "likely_false", "false", "opinion"]
    confidence: int = Field(ge=0, le=100)
    # Overall truth score for the source claim (0-100)
    score: int = Field(default=0, ge=0, le=100)
    verdict_fa: str = ""
    summary_fa: str
    context_fa: str = ""
    quotes_fa: list[str] = Field(default_factory=list)
    rewritten_fa: str
    # What is correct / wrong / still unclear in the source claim
    correct_points_fa: list[str] = Field(default_factory=list)
    incorrect_points_fa: list[str] = Field(default_factory=list)
    unverified_points_fa: list[str] = Field(default_factory=list)
    reasons_fa: list[str] = Field(default_factory=list)
    source_notes_fa: list[str] = Field(default_factory=list)
    caveats_fa: list[str] = Field(default_factory=list)
    evidence_used: list[str] = Field(default_factory=list)


class PersonMention(BaseModel):
    name_fa: str = ""
    name_en: str = ""
    country: str = ""
    role_fa: str = ""


class AnalysisResult(BaseModel):
    post: NewsPost
    evidence: list[EvidenceItem]
    verdict: Verdict
    model_used: str
    should_publish: bool
    search_queries: list[str] = Field(default_factory=list)
    core_claim_en: str = ""
    claim_atoms: list[str] = Field(default_factory=list)
    people: list[PersonMention] = Field(default_factory=list)
