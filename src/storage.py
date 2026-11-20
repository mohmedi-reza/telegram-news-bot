from __future__ import annotations

import json
from pathlib import Path
from threading import Lock

from src.config import STATE_PATH


class StateStore:
    """Tracks processed post keys so we only analyze new items."""

    def __init__(self, path: Path = STATE_PATH) -> None:
        self.path = path
        self._lock = Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._data = self._load()

    def _load(self) -> dict:
        if not self.path.exists():
            return {"processed": {}}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {"processed": {}}

    def _save(self) -> None:
        self.path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @staticmethod
    def key(source_id: str, post_id: int) -> str:
        return f"{source_id}:{post_id}"

    def seen(self, source_id: str, post_id: int) -> bool:
        with self._lock:
            return self.key(source_id, post_id) in self._data.get("processed", {})

    def mark(
        self,
        source_id: str,
        post_id: int,
        *,
        status: str,
        confidence: int | None = None,
    ) -> None:
        with self._lock:
            processed = self._data.setdefault("processed", {})
            processed[self.key(source_id, post_id)] = {
                "status": status,
                "confidence": confidence,
            }
            # Keep file bounded
            if len(processed) > 5000:
                keys = list(processed.keys())
                for old in keys[: len(keys) - 4000]:
                    processed.pop(old, None)
            self._save()
