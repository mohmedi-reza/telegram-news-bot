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


class Verdict(BaseModel):
    label: Literal["verified", "likely_true", "unverified", "likely_false", "false", "opinion"]
    confidence: int = Field(ge=0, le=100)
    summary_fa: str
    rewritten_fa: str
    reasons_fa: list[str] = Field(default_factory=list)
    caveats_fa: list[str] = Field(default_factory=list)
    evidence_used: list[str] = Field(default_factory=list)


class AnalysisResult(BaseModel):
    post: NewsPost
    evidence: list[EvidenceItem]
    verdict: Verdict
    model_used: str
    should_publish: bool
    search_queries: list[str] = Field(default_factory=list)
