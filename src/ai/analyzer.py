from __future__ import annotations

import json
import re
from typing import Any

import httpx

from src.config import Settings
from src.models import EvidenceItem, NewsPost, Verdict

SYSTEM_PROMPT = """تو یک راستی‌آزمای حرفه‌ای خبر نظامی/سیاسی هستی؛ خروجی‌ات باید شبیه یک فکت‌چک کامل باشد نه یک بازنویسی کوتاه.

قوانین سخت:
1) فقط بر اساس متن خبر منبع + شواهد وب حکم بده. چیزی که در شواهد نیست را اختراع نکن.
2) اگر شواهد کافی نیست → unverified (حدس نزن).
3) اگر خبر درست است ولی جزئیات مهم/nuance دارد، حتماً بگو: اصل خبر درست است، اما …
4) نقل‌قول‌ها را فقط وقتی بنویس که در snippet/متن شواهد آمده باشد (یا نقل‌قول نزدیک با ذکر منبع).
5) منابع را با نام رسانه بنویس (مثلاً Times of Israel، Ynet، العربیه) نه فقط URL.
6) نظر/تحلیل کانال را از خبر قابل‌تأیید جدا کن.
7) فقط JSON معتبر برگردان، بدون markdown.
"""


def _build_user_prompt(post: NewsPost, evidence: list[EvidenceItem]) -> str:
    evidence_lines = []
    for i, e in enumerate(evidence, 1):
        snippet = (e.snippet or "").strip()
        if len(snippet) > 900:
            snippet = snippet[:900] + "…"
        evidence_lines.append(
            f"{i}. [{e.provider}] {e.title}\n"
            f"   URL: {e.url}\n"
            f"   Content: {snippet or '(بدون متن)'}"
        )
    evidence_block = "\n".join(evidence_lines) if evidence_lines else "(هیچ شاهدی پیدا نشد)"
    return f"""ادعای کانال منبع (@{post.source_handle}):
{post.text}

لینک پست: {post.url}

شواهد وب (عنوان + متن استخراج‌شده):
{evidence_block}

یک فکت‌چک کامل به فارسی بنویس و فقط JSON زیر را برگردان:
{{
  "label": "verified|likely_true|unverified|likely_false|false|opinion",
  "confidence": 0-100,
  "verdict_fa": "پاسخ مستقیم ۱–۲ جمله‌ای مثل: بله اصل خبر تأیید شده؛ اما … / خیر… / هنوز تأیید نشده…",
  "summary_fa": "بازنویسی خنثی ادعای اصلی در ۱ جمله",
  "context_fa": "چه اتفاقی افتاد: زمینه، کجا گفته شد، کی گفته، در پاسخ به چه چیزی (۳ تا ۷ جمله؛ جزئیات مهم را حذف نکن)",
  "quotes_fa": ["نقل‌قول دقیق یا نزدیک از شواهد، در صورت وجود"],
  "rewritten_fa": "متن کوتاه خنثی برای کپشن عکس (۲ تا ۴ جمله؛ بدون لیست)",
  "reasons_fa": ["چرا این حکم را دادی — هر مورد یک دلیل مشخص با ارجاع به منبع"],
  "source_notes_fa": ["نام رسانه — چه چیزی را گزارش کرده (حداکثر ۶ مورد از معتبرترین‌ها)"],
  "caveats_fa": ["نکته احتیاطی / nuance / چیزی که کانال نگفته"],
  "evidence_used": ["فقط URLهای واقعی از لیست شواهد بالا"]
}}

استاندارد کیفیت: اگر کسی فکت‌چک حرفه‌ای خوانده، باید بعد از خواندن بداند اصل ادعا درست است یا نه، nuance چیست، چه نقل‌قول‌هایی هست، و کدام رسانه‌ها تأیید کرده‌اند.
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


def _as_list(value: Any, *, limit: int) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value.strip()][:limit] if value.strip() else []
    return [str(x).strip() for x in value if str(x).strip()][:limit]


def _to_verdict(data: dict[str, Any]) -> Verdict:
    label = str(data.get("label", "unverified")).lower().strip()
    allowed = {"verified", "likely_true", "unverified", "likely_false", "false", "opinion"}
    if label not in allowed:
        label = "unverified"
    confidence = int(data.get("confidence", 0))
    confidence = max(0, min(100, confidence))

    summary = str(data.get("summary_fa") or "").strip() or "تحلیل موجود نیست."
    rewritten = str(data.get("rewritten_fa") or "").strip() or summary
    verdict_fa = str(data.get("verdict_fa") or "").strip()
    if not verdict_fa:
        verdict_fa = summary

    return Verdict(
        label=label,  # type: ignore[arg-type]
        confidence=confidence,
        verdict_fa=verdict_fa,
        summary_fa=summary,
        context_fa=str(data.get("context_fa") or "").strip(),
        quotes_fa=_as_list(data.get("quotes_fa"), limit=5),
        rewritten_fa=rewritten,
        reasons_fa=_as_list(data.get("reasons_fa"), limit=8),
        source_notes_fa=_as_list(data.get("source_notes_fa"), limit=6),
        caveats_fa=_as_list(data.get("caveats_fa"), limit=6),
        evidence_used=_as_list(data.get("evidence_used"), limit=8),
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
            "temperature": 0.15,
            "response_format": {"type": "json_object"},
        }
        with httpx.Client(timeout=120.0) as client:
            resp = client.post(f"{base_url}/chat/completions", headers=headers, json=payload)
            if resp.status_code >= 400:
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
                "temperature": 0.15,
                "responseMimeType": "application/json",
            },
        }
        with httpx.Client(timeout=120.0) as client:
            resp = client.post(url, params={"key": self.settings.gemini_api_key}, json=payload)
            resp.raise_for_status()
            data = resp.json()
            return data["candidates"][0]["content"]["parts"][0]["text"]
