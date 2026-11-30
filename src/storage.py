from __future__ import annotations

from src.db import get_db


class StateStore:
    """Tracks processed posts in SQLite so we only analyze new items."""

    @staticmethod
    def key(source_id: str, post_id: int) -> str:
        return f"{source_id}:{post_id}"

    def seen(self, source_id: str, post_id: int) -> bool:
        return get_db().is_seen(source_id, post_id)

    def mark(
        self,
        source_id: str,
        post_id: int,
        *,
        status: str,
        confidence: int | None = None,
    ) -> None:
        get_db().mark_post_status(
            source_id, post_id, status=status, confidence=confidence
        )

    def is_empty(self) -> bool:
        return not get_db().has_any_posts()
