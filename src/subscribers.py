from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from src.config import ARCHIVE_PATH, SUBSCRIBERS_PATH
from src.models import AnalysisResult

Pref = Literal["new_only", "with_history"]


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class SubscriberStore:
    def __init__(self, path: Path = SUBSCRIBERS_PATH) -> None:
        self.path = path
        self._lock = Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._data = self._load()

    def _load(self) -> dict:
        if not self.path.exists():
            return {"users": {}}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            raw.setdefault("users", {})
            return raw
        except json.JSONDecodeError:
            return {"users": {}}

    def _save(self) -> None:
        self.path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def upsert(self, chat_id: str, *, preference: Pref, name: str = "") -> None:
        with self._lock:
            users = self._data.setdefault("users", {})
            row = users.get(chat_id) or {}
            row.update(
                {
                    "preference": preference,
                    "name": name or row.get("name") or "",
                    "active": True,
                    "updated_at": _utcnow(),
                    "created_at": row.get("created_at") or _utcnow(),
                }
            )
            users[chat_id] = row
            self._save()

    def active_chat_ids(self) -> list[str]:
        with self._lock:
            return [
                cid
                for cid, row in self._data.get("users", {}).items()
                if row.get("active")
            ]

    def get(self, chat_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._data.get("users", {}).get(str(chat_id))


class ArchiveStore:
    """Keeps recent published fact-checks so /start can replay history."""

    def __init__(self, path: Path = ARCHIVE_PATH, *, keep: int = 40) -> None:
        self.path = path
        self.keep = keep
        self._lock = Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._data = self._load()

    def _load(self) -> dict:
        if not self.path.exists():
            return {"items": []}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            raw.setdefault("items", [])
            return raw
        except json.JSONDecodeError:
            return {"items": []}

    def _save(self) -> None:
        self.path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def add(self, result: AnalysisResult) -> None:
        from src.telegram.publisher import format_main_caption, format_trustnews_reply

        item = {
            "saved_at": _utcnow(),
            "post_url": result.post.url,
            "image_url": result.post.image_url,
            "score": result.verdict.score,
            "label": result.verdict.label,
            "caption_html": format_main_caption(result),
            "analysis_html": format_trustnews_reply(result),
        }
        with self._lock:
            items = self._data.setdefault("items", [])
            items.append(item)
            if len(items) > self.keep:
                self._data["items"] = items[-self.keep :]
            self._save()

    def latest(self, *, limit: int = 5) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._data.get("items") or [])
            return list(reversed(items[-limit:]))
