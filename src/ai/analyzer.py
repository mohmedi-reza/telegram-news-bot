from __future__ import annotations

import json
import re
from typing import Any

import httpx

from src.config import Settings
from src.models import EvidenceItem, NewsPost, Verdict

SYSTEM_PROMPT = """تو یک تحلیل‌گر و راستی‌آزمای خبر نظامی/سیاسی هستی.
وظیفه‌ات: فقط بر اساس متن خبر و شواهد وب، حکم بدهی.
قوانین:
- اگر شواهد کافی نیست، unverified بده؛ حدس نزن.
- نظر، تحلیل شخصی، طنز و شایعه را opinion یا unverified علامت بزن.
- خبر درست را به فارسی خنثی، کوتاه و حرفه‌ای بازنویسی کن (۲ تا ۵ جمله).
- در evidence_used فقط URLهای واقعی از لیست شواهد بگذار.
- فقط JSON معتبر برگردان، بدون markdown.
"""


def _build_user_prompt(post: NewsPost, evidence: list[EvidenceItem]) -> str:
    evidence_lines = []
    for i, e in enumerate(evidence, 1):
        evidence_lines.append(
            f"{i}. [{e.provider}] {e.title}\n   URL: {e.url}\n   Snippet: {e.snippet[:280]}"
        )
    evidence_block = "\n".join(evidence_lines) if evidence_lines else "(هیچ شاهدی پیدا نشد)"
    return f"""خبر منبع (@{post.source_handle}):
{post.text}

لینک اصلی: {post.url}

شواهد وب:
{evidence_block}

خروجی JSON با این کلیدها:
{{
  "label": "verified|likely_true|unverified|likely_false|false|opinion",
  "confidence": 0-100,
  "summary_fa": "خلاصه کوتاه فارسی",
  "rewritten_fa": "بازنویسی خنثی فارسی برای انتشار",
  "reasons_fa": ["دلیل1", "دلیل2"],
  "caveats_fa": ["نکته احتیاطی"],
  "evidence_used": ["url1", "url2"]
}}
"""


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("No JSON object in model response")
    return json.loads(text[start : end + 1])


def _to_verdict(data: dict[str, Any]) -> Verdict:
    label = str(data.get("label", "unverified")).lower().strip()
    allowed = {"verified", "likely_true", "unverified", "likely_false", "false", "opinion"}
    if label not in allowed:
        label = "unverified"
    confidence = int(data.get("confidence", 0))
    confidence = max(0, min(100, confidence))
    return Verdict(
        label=label,  # type: ignore[arg-type]
        confidence=confidence,
        summary_fa=str(data.get("summary_fa") or "").strip() or "تحلیل موجود نیست.",
        rewritten_fa=str(data.get("rewritten_fa") or "").strip() or str(data.get("summary_fa") or "").strip(),
        reasons_fa=[str(x) for x in (data.get("reasons_fa") or [])][:6],
        caveats_fa=[str(x) for x in (data.get("caveats_fa") or [])][:6],
        evidence_used=[str(x) for x in (data.get("evidence_used") or [])][:8],
    )


class AIAnalyzer:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def analyze(self, post: NewsPost, evidence: list[EvidenceItem]) -> tuple[Verdict, str]:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": _build_user_prompt(post, evidence)},
        ]
        errors: list[str] = []

        if self.settings.groq_api_key:
            try:
                raw = self._chat_openai_compatible(
                    base_url="https://api.groq.com/openai/v1",
                    api_key=self.settings.groq_api_key,
                    model=self.settings.groq_model,
                    messages=messages,
                )
                return _to_verdict(_extract_json(raw)), f"groq:{self.settings.groq_model}"
            except Exception as exc:  # noqa: BLE001
                errors.append(f"groq: {exc}")

        if self.settings.gemini_api_key:
            try:
                raw = self._chat_gemini(messages)
                return _to_verdict(_extract_json(raw)), f"gemini:{self.settings.gemini_model}"
            except Exception as exc:  # noqa: BLE001
                errors.append(f"gemini: {exc}")

        if self.settings.openrouter_api_key:
            try:
                raw = self._chat_openai_compatible(
                    base_url="https://openrouter.ai/api/v1",
                    api_key=self.settings.openrouter_api_key,
                    model=self.settings.openrouter_model,
                    messages=messages,
                )
                return _to_verdict(_extract_json(raw)), f"openrouter:{self.settings.openrouter_model}"
            except Exception as exc:  # noqa: BLE001
                errors.append(f"openrouter: {exc}")

        detail = " | ".join(errors) if errors else "no AI key configured"
        raise RuntimeError(f"All AI providers failed: {detail}")

    def _chat_openai_compatible(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, str]],
    ) -> str:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "messages": messages,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
        }
        with httpx.Client(timeout=90.0) as client:
            resp = client.post(f"{base_url}/chat/completions", headers=headers, json=payload)
            if resp.status_code >= 400:
                # Some free models reject response_format
                payload.pop("response_format", None)
                resp = client.post(f"{base_url}/chat/completions", headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"]

    def _chat_gemini(self, messages: list[dict[str, str]]) -> str:
        system = next((m["content"] for m in messages if m["role"] == "system"), "")
        user = next((m["content"] for m in messages if m["role"] == "user"), "")
        model = self.settings.gemini_model
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent"
        )
        payload = {
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }
        with httpx.Client(timeout=90.0) as client:
            resp = client.post(url, params={"key": self.settings.gemini_api_key}, json=payload)
            resp.raise_for_status()
            data = resp.json()
            return data["candidates"][0]["content"]["parts"][0]["text"]
