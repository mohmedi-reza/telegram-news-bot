from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from src.config import QUEUE_PATH
from src.models import NewsPost

QueueStatus = Literal["pending", "failed", "done"]


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class QueueStore:
    """
    Persistent work queue for news posts.
    Items stay until successfully resolved (or explicitly dropped).
    Failures (no tokens, search errors, publish errors) remain retryable.
    """

    def __init__(self, path: Path = QUEUE_PATH) -> None:
        self.path = path
        self._lock = Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._data = self._load()

    def _load(self) -> dict:
        if not self.path.exists():
            return {"items": {}}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return {"items": {}}
            raw.setdefault("items", {})
            return raw
        except json.JSONDecodeError:
            return {"items": {}}

    def _save(self) -> None:
        self.path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @staticmethod
    def key(source_id: str, post_id: int) -> str:
        return f"{source_id}:{post_id}"

    def enqueue(self, post: NewsPost) -> bool:
        """Add post if not already queued (pending/failed) or already done in queue."""
        k = self.key(post.source_id, post.post_id)
        with self._lock:
            items: dict[str, Any] = self._data.setdefault("items", {})
            existing = items.get(k)
            if existing and existing.get("status") in {"pending", "failed", "done"}:
                return False
            items[k] = {
                "status": "pending",
                "attempts": 0,
                "last_error": None,
                "created_at": _utcnow(),
                "updated_at": _utcnow(),
                "post": post.model_dump(mode="json"),
            }
            self._save()
            return True

    def get_open(self, *, limit: int | None = None) -> list[tuple[str, NewsPost, dict]]:
        """Return pending + failed items, oldest first (FIFO), failed after pending."""
        with self._lock:
            items: dict[str, Any] = self._data.get("items", {})
            pending: list[tuple[str, dict]] = []
            failed: list[tuple[str, dict]] = []
            for k, row in items.items():
                st = row.get("status")
                if st == "pending":
                    pending.append((k, row))
                elif st == "failed":
                    failed.append((k, row))

            def sort_key(pair: tuple[str, dict]) -> str:
                return str(pair[1].get("created_at") or pair[1].get("updated_at") or "")

            pending.sort(key=sort_key)
            failed.sort(key=sort_key)
            ordered = pending + failed
            if limit is not None:
                ordered = ordered[:limit]

            out: list[tuple[str, NewsPost, dict]] = []
            for k, row in ordered:
                try:
                    post = NewsPost.model_validate(row["post"])
                except Exception:
                    continue
                out.append((k, post, row))
            return out

    def mark_failed(self, key: str, error: str) -> None:
        with self._lock:
            items = self._data.setdefault("items", {})
            row = items.get(key)
            if not row:
                return
            row["status"] = "failed"
            row["attempts"] = int(row.get("attempts") or 0) + 1
            row["last_error"] = (error or "")[:500]
            row["updated_at"] = _utcnow()
            self._save()

    def mark_done(self, key: str, *, result_status: str) -> None:
        with self._lock:
            items = self._data.setdefault("items", {})
            row = items.get(key)
            if not row:
                return
            row["status"] = "done"
            row["result_status"] = result_status
            row["last_error"] = None
            row["updated_at"] = _utcnow()
            row["attempts"] = int(row.get("attempts") or 0) + 1
            self._save()

    def reopen_failed(self) -> int:
        """Reset failed → pending for a fresh resolve pass."""
        with self._lock:
            n = 0
            for row in self._data.get("items", {}).values():
                if row.get("status") == "failed":
                    row["status"] = "pending"
                    row["updated_at"] = _utcnow()
                    n += 1
            if n:
                self._save()
            return n

    def prune_done(self, *, keep: int = 200) -> int:
        with self._lock:
            items: dict[str, Any] = self._data.get("items", {})
            done = [(k, v) for k, v in items.items() if v.get("status") == "done"]
            if len(done) <= keep:
                return 0
            done.sort(key=lambda kv: str(kv[1].get("updated_at") or ""))
            drop = done[: len(done) - keep]
            for k, _ in drop:
                items.pop(k, None)
            self._save()
            return len(drop)

    def stats(self) -> dict[str, int]:
        with self._lock:
            counts = {"pending": 0, "failed": 0, "done": 0, "total": 0}
            for row in self._data.get("items", {}).values():
                st = row.get("status") or "pending"
                if st in counts:
                    counts[st] += 1
                counts["total"] += 1
            return counts

    def summary_lines(self, *, limit: int = 20) -> list[str]:
        open_items = self.get_open(limit=limit)
        lines = []
        for k, post, row in open_items:
            err = row.get("last_error") or ""
            err_s = f" — {err[:80]}" if err else ""
            lines.append(
                f"[{row.get('status')}] {k} attempts={row.get('attempts', 0)} "
                f"{post.url}{err_s}"
            )
        return lines
