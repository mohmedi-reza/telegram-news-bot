from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from src.ai.keys import (
    KeyPool,
    cooldown_minutes_for_error,
    is_quota_or_auth_error,
    key_label,
)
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


def groq_model_supports_browser_search(model: str) -> bool:
    m = (model or "").lower()
    return "gpt-oss" in m or m.startswith("groq/compound")


class LLMClient:
    """Multi-provider chat client with multi-key failover (5–10 free keys)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.groq_pool = KeyPool(settings.groq_key_list, name="groq")
        self.gemini_pool = KeyPool(settings.gemini_key_list, name="gemini")
        self.openrouter_pool = KeyPool(settings.openrouter_key_list, name="openrouter")
        if self.groq_pool:
            logger.info("Groq key pool: %s key(s)", len(self.groq_pool))
        if self.gemini_pool:
            logger.info("Gemini key pool: %s key(s)", len(self.gemini_pool))
        if self.openrouter_pool:
            logger.info("OpenRouter key pool: %s key(s)", len(self.openrouter_pool))

    def _effective_max_tokens(self, max_tokens: int, model: str) -> int:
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

        # 1) Groq key pool
        for api_key in self.groq_pool.available():
            model = self.settings.groq_model
            try:
                raw = self._openai_compatible(
                    base_url="https://api.groq.com/openai/v1",
                    api_key=api_key,
                    model=model,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=self._effective_max_tokens(max_tokens, model),
                )
                return extract_json(raw), f"groq:{model}:{key_label(api_key)}"
            except Exception as exc:  # noqa: BLE001
                errors.append(f"groq[{key_label(api_key)}]: {exc}")
                if is_quota_or_auth_error(exc):
                    self.groq_pool.mark_exhausted(
                        api_key,
                        minutes=cooldown_minutes_for_error(exc),
                        reason=str(exc)[:120],
                    )
                    continue
                continue

        # 2) Gemini key pool
        for api_key in self.gemini_pool.available():
            try:
                raw = self._gemini(
                    api_key=api_key,
                    system=system,
                    user=user,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                return extract_json(raw), f"gemini:{self.settings.gemini_model}:{key_label(api_key)}"
            except Exception as exc:  # noqa: BLE001
                errors.append(f"gemini[{key_label(api_key)}]: {exc}")
                if is_quota_or_auth_error(exc):
                    self.gemini_pool.mark_exhausted(
                        api_key,
                        minutes=cooldown_minutes_for_error(exc),
                        reason=str(exc)[:120],
                    )
                continue

        # 3) OpenRouter key pool
        for api_key in self.openrouter_pool.available():
            model = self.settings.openrouter_model
            try:
                raw = self._openai_compatible(
                    base_url="https://openrouter.ai/api/v1",
                    api_key=api_key,
                    model=model,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=self._effective_max_tokens(max_tokens, model),
                )
                return extract_json(raw), f"openrouter:{model}:{key_label(api_key)}"
            except Exception as exc:  # noqa: BLE001
                errors.append(f"openrouter[{key_label(api_key)}]: {exc}")
                if is_quota_or_auth_error(exc):
                    self.openrouter_pool.mark_exhausted(
                        api_key,
                        minutes=cooldown_minutes_for_error(exc),
                        reason=str(exc)[:120],
                    )
                continue

        detail = " | ".join(errors) if errors else "no AI key configured"
        raise RuntimeError(f"All AI providers/keys failed: {detail}")

    def chat_json_with_browser_search(
        self,
        *,
        system: str,
        user: str,
        temperature: float = 0.1,
        max_tokens: int = 1800,
        tool_choice: str = "required",
        reasoning_effort: str = "low",
    ) -> tuple[dict[str, Any], str, list[dict[str, Any]]]:
        """
        Groq gpt-oss built-in browser_search (server-side).
        Incompatible with response_format=json_object — JSON is requested in the prompt.
        Returns (parsed_json, model_tag, executed_tools).
        """
        model = self.settings.groq_model
        if not self.groq_pool or not groq_model_supports_browser_search(model):
            raise RuntimeError(
                f"browser_search unavailable (need Groq gpt-oss; model={model!r})"
            )

        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        errors: list[str] = []

        for api_key in self.groq_pool.available():
            try:
                text, tools = self._groq_browser_search(
                    api_key=api_key,
                    model=model,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    tool_choice=tool_choice,
                    reasoning_effort=reasoning_effort,
                )
                return (
                    extract_json(text),
                    f"groq:{model}:browse:{key_label(api_key)}",
                    tools,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"groq-browse[{key_label(api_key)}]: {exc}")
                if is_quota_or_auth_error(exc):
                    self.groq_pool.mark_exhausted(
                        api_key,
                        minutes=cooldown_minutes_for_error(exc),
                        reason=str(exc)[:120],
                    )
                    continue
                continue

        detail = " | ".join(errors) if errors else "no Groq key"
        raise RuntimeError(f"Groq browser_search failed: {detail}")

    def _groq_browser_search(
        self,
        *,
        api_key: str,
        model: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
        tool_choice: str,
        reasoning_effort: str,
    ) -> tuple[str, list[dict[str, Any]]]:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        # Do NOT set response_format — incompatible with browser_search
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_completion_tokens": max(max_tokens, 1200),
            "reasoning_effort": reasoning_effort,
            "tools": [{"type": "browser_search"}],
            "tool_choice": tool_choice,
        }
        with httpx.Client(timeout=180.0) as client:
            resp = client.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers=headers,
                json=payload,
            )
            if resp.status_code >= 400:
                if is_quota_or_auth_error(
                    RuntimeError(resp.text),
                    status_code=resp.status_code,
                    body=resp.text,
                ):
                    resp.raise_for_status()
                raise RuntimeError(f"Groq browse HTTP {resp.status_code}: {resp.text[:400]}")
            data = resp.json()
            msg = data["choices"][0].get("message") or {}
            tools = msg.get("executed_tools") or []
            if not isinstance(tools, list):
                tools = []
            text = _message_text(msg)
            if not text or "{" not in text:
                # One nudge without tools (search already ran server-side in prior turn
                # is not replayed — ask model to format from its own answer context)
                retry = {
                    "model": model,
                    "messages": messages
                    + [
                        {
                            "role": "assistant",
                            "content": text or "(searched; format JSON now)",
                        },
                        {
                            "role": "user",
                            "content": "Return ONLY a minified JSON object matching the schema. No markdown.",
                        },
                    ],
                    "temperature": 0,
                    "max_completion_tokens": max(max_tokens, 1200),
                    "response_format": {"type": "json_object"},
                }
                resp2 = client.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers=headers,
                    json=retry,
                )
                resp2.raise_for_status()
                msg2 = resp2.json()["choices"][0].get("message") or {}
                text = _message_text(msg2)
            if not text:
                raise ValueError("Empty model response after browser_search")
            return text, [t for t in tools if isinstance(t, dict)]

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
                if is_quota_or_auth_error(
                    RuntimeError(resp.text),
                    status_code=resp.status_code,
                    body=resp.text,
                ):
                    resp.raise_for_status()
                logger.warning("JSON mode rejected (%s); retrying plain", resp.status_code)
                payload.pop("response_format", None)
                payload["messages"] = list(messages) + [
                    {"role": "user", "content": "Return ONLY a valid JSON object."}
                ]
                resp = client.post(f"{base_url}/chat/completions", headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            msg = data["choices"][0].get("message") or {}
            text = _message_text(msg)
            if not text or "{" not in text:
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

    def _gemini(
        self,
        *,
        api_key: str,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
    ) -> str:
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
            resp = client.post(url, params={"key": api_key}, json=payload)
            resp.raise_for_status()
            data = resp.json()
            return data["candidates"][0]["content"]["parts"][0]["text"]
