from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent
SOURCES_PATH = ROOT / "sources.yaml"
STATE_PATH = ROOT / "data" / "state.json"
QUEUE_PATH = ROOT / "data" / "queue.json"


class SourceConfig(BaseModel):
    id: str
    type: Literal["telegram_web"] = "telegram_web"
    handle: str
    enabled: bool = True
    note: str | None = None


class SourcesFile(BaseModel):
    sources: list[SourceConfig] = Field(default_factory=list)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    telegram_bot_token: str = ""
    dest_channel: str = ""
    admin_chat_id: str = ""
    min_confidence: int = 70
    poll_interval_seconds: int = 180

    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    openrouter_api_key: str = ""
    openrouter_model: str = "google/gemma-4-31b-it:free"

    @property
    def has_telegram(self) -> bool:
        return bool(self.telegram_bot_token and self.dest_channel)

    @property
    def has_ai(self) -> bool:
        return bool(self.groq_api_key or self.gemini_api_key or self.openrouter_api_key)


def load_settings() -> Settings:
    return Settings()


def load_sources(path: Path = SOURCES_PATH) -> list[SourceConfig]:
    if not path.exists():
        return []
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return SourcesFile.model_validate(raw).sources


def save_sources(sources: list[SourceConfig], path: Path = SOURCES_PATH) -> None:
    payload = SourcesFile(sources=sources).model_dump()
    path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def add_telegram_source(handle: str, source_id: str | None = None) -> SourceConfig:
    handle = handle.lstrip("@").strip()
    sources = load_sources()
    sid = source_id or handle.lower()
    for existing in sources:
        if existing.handle.lower() == handle.lower() or existing.id == sid:
            existing.enabled = True
            existing.handle = handle
            save_sources(sources)
            return existing
    item = SourceConfig(id=sid, type="telegram_web", handle=handle, enabled=True)
    sources.append(item)
    save_sources(sources)
    return item
