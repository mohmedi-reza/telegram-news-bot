from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from src.config import Settings

logger = logging.getLogger(__name__)


def extract_json(text: str) -> dict[str, Any]:
    text = (text or "").strip()
    if not text:
        raise ValueError("Empty model response")
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("No JSON object in model response")
    return json.loads(text[start : end + 1])


def _message_text(message: dict[str, Any]) -> str:
    """Groq gpt-oss may put useful text in content, reasoning, or multi-part content."""
    content = message.get("content")
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, dict):
                parts.append(str(p.get("text") or p.get("content") or ""))
            else:
                parts.append(str(p))
        content = "\n".join(parts)
    content = (content or "").strip()
    if content:
        return content
    for key in ("reasoning", "reasoning_content"):
        alt = message.get(key)
        if isinstance(alt, str) and alt.strip():
            return alt.strip()
    return ""


class LLMClient:
    """Thin multi-provider chat client optimized for short JSON calls."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _effective_max_tokens(self, max_tokens: int, model: str) -> int:
        # gpt-oss spends many tokens on hidden reasoning; give headroom for JSON.
        if "gpt-oss" in (model or "").lower() or "oss" in (model or "").lower():
            return max(max_tokens, 2500)
        return max_tokens

    def chat_json(
        self,
        *,
        system: str,
        user: str,
        temperature: float = 0.1,
        max_tokens: int = 900,
    ) -> tuple[dict[str, Any], str]:
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        errors: list[str] = []

        if self.settings.groq_api_key:
            try:
                model = self.settings.groq_model
                raw = self._openai_compatible(
                    base_url="https://api.groq.com/openai/v1",
                    api_key=self.settings.groq_api_key,
                    model=model,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=self._effective_max_tokens(max_tokens, model),
                )
                return extract_json(raw), f"groq:{model}"
            except Exception as exc:  # noqa: BLE001
                errors.append(f"groq: {exc}")

        if self.settings.gemini_api_key:
            try:
                raw = self._gemini(
                    system=system,
                    user=user,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                return extract_json(raw), f"gemini:{self.settings.gemini_model}"
            except Exception as exc:  # noqa: BLE001
                errors.append(f"gemini: {exc}")

        if self.settings.openrouter_api_key:
            try:
                model = self.settings.openrouter_model
                raw = self._openai_compatible(
                    base_url="https://openrouter.ai/api/v1",
                    api_key=self.settings.openrouter_api_key,
                    model=model,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=self._effective_max_tokens(max_tokens, model),
                )
                return extract_json(raw), f"openrouter:{model}"
            except Exception as exc:  # noqa: BLE001
                errors.append(f"openrouter: {exc}")

        detail = " | ".join(errors) if errors else "no AI key configured"
        raise RuntimeError(f"All AI providers failed: {detail}")

    def _openai_compatible(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
    ) -> str:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
        }
        with httpx.Client(timeout=120.0) as client:
            resp = client.post(f"{base_url}/chat/completions", headers=headers, json=payload)
            if resp.status_code >= 400:
                logger.warning("JSON mode rejected (%s); retrying plain", resp.status_code)
                payload.pop("response_format", None)
                # Nudge model explicitly
                payload["messages"] = list(messages) + [
                    {"role": "user", "content": "Return ONLY a valid JSON object."}
                ]
                resp = client.post(f"{base_url}/chat/completions", headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            msg = data["choices"][0].get("message") or {}
            text = _message_text(msg)
            if not text or "{" not in text:
                # One more plain retry with higher token budget
                payload.pop("response_format", None)
                payload["max_tokens"] = max(max_tokens, 3000)
                payload["messages"] = list(messages) + [
                    {"role": "user", "content": "Reply with ONLY minified JSON. No prose."}
                ]
                resp = client.post(f"{base_url}/chat/completions", headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
                text = _message_text(data["choices"][0].get("message") or {})
            if not text:
                raise ValueError("Empty model response")
            return text

    def _gemini(self, *, system: str, user: str, temperature: float, max_tokens: int) -> str:
        model = self.settings.gemini_model
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent"
        )
        payload = {
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max(max_tokens, 1200),
                "responseMimeType": "application/json",
            },
        }
        with httpx.Client(timeout=120.0) as client:
            resp = client.post(url, params={"key": self.settings.gemini_api_key}, json=payload)
            resp.raise_for_status()
            data = resp.json()
            return data["candidates"][0]["content"]["parts"][0]["text"]
