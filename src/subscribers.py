from __future__ import annotations

from typing import Any, Literal

from src.db import get_db
from src.models import AnalysisResult

Pref = Literal["new_only", "with_history"]


class SubscriberStore:
    def upsert(self, chat_id: str, *, preference: Pref, name: str = "") -> None:
        get_db().upsert_subscriber(
            str(chat_id), preference=preference, name=name, active=True
        )

    def active_chat_ids(self) -> list[str]:
        return get_db().active_chat_ids()

    def get(self, chat_id: str) -> dict[str, Any] | None:
        return get_db().get_subscriber(str(chat_id))


class ArchiveStore:
    """Persists fact-check analyses in SQLite for /start history replay."""

    def __init__(self, *, keep: int = 40) -> None:
        self.keep = keep

    def add(self, result: AnalysisResult) -> None:
        from src.telegram.publisher import format_main_caption, format_trustnews_reply

        get_db().save_analysis(
            result,
            caption_html=format_main_caption(result),
            analysis_html=format_trustnews_reply(result),
        )

    def latest(self, *, limit: int = 5) -> list[dict[str, Any]]:
        return get_db().latest_archive(limit=limit)
