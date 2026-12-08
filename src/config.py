from __future__ import annotations

from functools import cached_property
from pathlib import Path
from typing import Literal

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent
SOURCES_PATH = ROOT / "sources.yaml"
DB_PATH = ROOT / "data" / "newsbot.db"
# Legacy JSON paths (one-time migration into SQLite)
STATE_PATH = ROOT / "data" / "state.json"
QUEUE_PATH = ROOT / "data" / "queue.json"
SUBSCRIBERS_PATH = ROOT / "data" / "subscribers.json"
ARCHIVE_PATH = ROOT / "data" / "archive.json"


def _merged_env() -> dict[str, str]:
    """os.environ + .env file (so GROQ_API_KEY_2.. are visible)."""
    file_env = {k: (v or "") for k, v in dotenv_values(ROOT / ".env").items() if k}
    merged = {**file_env, **{k: str(v) for k, v in dict(__import__("os").environ).items()}}
    return merged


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
    # Notify admin only for publishes / hard failures — never spam "منتشر نشد"
    notify_admin_skips: bool = False
    # Soft-reject with thin evidence stays in queue for later retry
    max_evidence_retries: int = 3
    min_evidence_for_final: int = 3
    # Mini App (Situation Board)
    miniapp_url: str = ""  # public HTTPS URL of the Mini App
    miniapp_short_name: str = "situation"  # t.me/<bot>/<short_name> after BotFather
    miniapp_public_read: bool = True  # allow reading situation without initData
    miniapp_ingest_url: str = ""  # Cloudflare Worker ingest endpoint
    miniapp_ingest_secret: str = ""
    carto_map_key: str = ""  # Carto basemap key (client-visible in miniapp)

    # Single-key fields kept for backward compatibility
    groq_api_key: str = ""
    groq_api_keys: str = ""  # comma/newline separated pool
    groq_model: str = "openai/gpt-oss-120b"
    gemini_api_key: str = ""
    gemini_api_keys: str = ""
    gemini_model: str = "gemini-2.5-flash"
    openrouter_api_key: str = ""
    openrouter_api_keys: str = ""
    openrouter_model: str = "google/gemma-4-31b-it:free"

    def _key_list(self, base: str, single: str, many: str) -> list[str]:
        # Lazy import to avoid circular import with src.ai
        from src.ai.keys import collect_env_keys

        env = _merged_env()
        env[base] = single or env.get(base, "")
        env[f"{base}S"] = many or env.get(f"{base}S", "")
        return collect_env_keys(base, env=env)

    @cached_property
    def groq_key_list(self) -> list[str]:
        return self._key_list("GROQ_API_KEY", self.groq_api_key, self.groq_api_keys)

    @cached_property
    def gemini_key_list(self) -> list[str]:
        return self._key_list("GEMINI_API_KEY", self.gemini_api_key, self.gemini_api_keys)

    @cached_property
    def openrouter_key_list(self) -> list[str]:
        return self._key_list("OPENROUTER_API_KEY", self.openrouter_api_key, self.openrouter_api_keys)

    @property
    def has_telegram(self) -> bool:
        return bool(self.telegram_bot_token and self.dest_channel)

    @property
    def has_ai(self) -> bool:
        return bool(self.groq_key_list or self.gemini_key_list or self.openrouter_key_list)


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
