from __future__ import annotations

from typing import Any

from src.db import get_db
from src.models import NewsPost


class QueueStore:
    """
    Persistent work queue for news posts (SQLite).
    Items stay until successfully resolved (or explicitly dropped).
    Failures (no tokens, search errors, publish errors) remain retryable.
    """

    @staticmethod
    def key(source_id: str, post_id: int) -> str:
        return f"{source_id}:{post_id}"

    def enqueue(self, post: NewsPost) -> bool:
        return get_db().enqueue(post)

    def get_open(self, *, limit: int | None = None) -> list[tuple[str, NewsPost, dict[str, Any]]]:
        return get_db().get_open_jobs(limit=limit)

    def mark_failed(self, key: str, error: str) -> None:
        get_db().mark_job_failed(key, error)

    def mark_done(self, key: str, *, result_status: str) -> None:
        get_db().mark_job_done(key, result_status=result_status)

    def reopen_failed(self) -> int:
        return get_db().reopen_failed()

    def reopen_post(self, source_id: str, post_id: int) -> bool:
        return get_db().reopen_post_for_analysis(source_id, post_id)

    def heal_status_desync(self) -> dict[str, int]:
        return get_db().heal_status_desync()

    def prune_done(self, *, keep: int = 200) -> int:
        return get_db().prune_done_jobs(keep=keep)

    def stats(self) -> dict[str, int]:
        return get_db().queue_stats()

    def summary_lines(self, *, limit: int = 20) -> list[str]:
        return get_db().queue_summary_lines(limit=limit)
