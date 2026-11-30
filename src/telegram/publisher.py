from __future__ import annotations

import html
import logging
from urllib.parse import urlparse

import httpx

from src.config import Settings
from src.models import AnalysisResult, EvidenceItem

logger = logging.getLogger(__name__)

LABEL_FA = {
    "verified": "✅ تأییدشده",
    "likely_true": "🟢 احتمالاً درست",
    "unverified": "🟡 تأییدنشده",
    "likely_false": "🟠 احتمالاً نادرست",
    "false": "❌ نادرست",
    "opinion": "💬 نظر / تحلیل",
}


def _score_line(v) -> str:
    score = getattr(v, "score", None)
    if score is None:
        score = v.confidence
    return f"اسکور حقیقت <b>{int(score)}/100</b>  ·  اطمینان <b>{v.confidence}%</b>"

# Telegram caption limit is 1024; message limit 4096
CAPTION_LIMIT = 1020
MESSAGE_LIMIT = 3900


def _esc(text: str) -> str:
    return html.escape(text or "", quote=False)


def _host(url: str) -> str:
    try:
        host = urlparse(url).netloc.lower()
        return host.removeprefix("www.") if host else url
    except Exception:
        return url


def _safe_href(url: str) -> str:
    """Escape URL for Telegram HTML href (also percent-encode non-ASCII path)."""
    from urllib.parse import quote, urlsplit, urlunsplit

    try:
        parts = urlsplit(url.strip())
        path = quote(parts.path, safe="/%")
        query = quote(parts.query, safe="=&%")
        clean = urlunsplit((parts.scheme, parts.netloc, path, query, ""))
    except Exception:
        clean = url
    return html.escape(clean, quote=True)


def _a(url: str, title: str) -> str:
    return f'<a href="{_safe_href(url)}">{_esc(title)}</a>'


def _evidence_links(result: AnalysisResult, *, limit: int = 5) -> list[EvidenceItem]:
    by_url = {e.url: e for e in result.evidence if e.url}
    ordered: list[EvidenceItem] = []
    for url in result.verdict.evidence_used:
        if url in by_url:
            ordered.append(by_url[url])
        else:
            ordered.append(EvidenceItem(title=_host(url), url=url, provider="cited"))
    for e in result.evidence:
        if e.url and all(e.url != x.url for x in ordered):
            ordered.append(e)
        if len(ordered) >= limit:
            break
    return ordered[:limit]


def format_post_html(result: AnalysisResult, *, compact: bool = False) -> str:
    """Full fact-check style post (ChatGPT-depth), for sendMessage follow-up."""
    v = result.verdict
    label = LABEL_FA.get(v.label, v.label)
    source = result.post.source_handle.lstrip("@")

    lines = [
        f"<b>{_esc(label)}</b>",
        _score_line(v),
        "",
        "<b>حکم</b>",
        _esc(v.verdict_fa or v.summary_fa).strip(),
    ]

    if v.summary_fa and v.summary_fa.strip() not in {(v.verdict_fa or "").strip(), (v.rewritten_fa or "").strip()}:
        lines += ["", "<b>ادعا</b>", _esc(v.summary_fa).strip()]

    if v.correct_points_fa and not compact:
        lines += ["", "<b>نکات درست</b>"]
        for p in v.correct_points_fa[:5]:
            lines.append(f"✓ {_esc(p)}")

    if v.incorrect_points_fa and not compact:
        lines += ["", "<b>نکات نادرست / گمراه‌کننده</b>"]
        for p in v.incorrect_points_fa[:5]:
            lines.append(f"✗ {_esc(p)}")

    if v.unverified_points_fa and not compact:
        lines += ["", "<b>هنوز تأییدنشده</b>"]
        for p in v.unverified_points_fa[:4]:
            lines.append(f"? {_esc(p)}")

    if v.context_fa and not compact:
        lines += ["", "<b>چه اتفاقی افتاد؟</b>", _esc(v.context_fa).strip()]

    if v.quotes_fa and not compact:
        lines += ["", "<b>نقل‌قول‌ها</b>"]
        for q in v.quotes_fa[:4]:
            lines.append(f"«{_esc(q)}»")

    if v.source_notes_fa and not compact:
        lines += ["", "<b>منابع بررسی‌شده</b>"]
        for note in v.source_notes_fa[:5]:
            lines.append(f"• {_esc(note)}")

    if v.caveats_fa:
        lines += ["", "<b>نکات مهم</b>"]
        for c in v.caveats_fa[:3]:
            lines.append(f"• {_esc(c)}")

    evidence = _evidence_links(result, limit=5)
    if evidence and not compact:
        lines += ["", "<b>لینک منابع</b>"]
        for i, e in enumerate(evidence, 1):
            title = (e.title or _host(e.url)).strip()
            if len(title) > 60:
                title = title[:57] + "…"
            lines.append(f"{i}. {_a(e.url, title)}")

    lines += [
        "",
        f"📌 منبع ادعا: {_a(result.post.url, '@' + source)}",
    ]
    text = "\n".join(lines).strip()
    return text if len(text) <= MESSAGE_LIMIT else text[: MESSAGE_LIMIT - 1] + "…"


def format_photo_caption(result: AnalysisResult) -> str:
    """Short caption that always fits Telegram's 1024 limit (never mid-tag)."""
    v = result.verdict
    label = LABEL_FA.get(v.label, v.label)
    source = result.post.source_handle.lstrip("@")
    footer = f"\n\n📌 {_a(result.post.url, '@' + source)}"
    score = getattr(v, "score", None) or v.confidence
    header = f"<b>{_esc(label)}</b>  ·  اسکور {int(score)}/100\n\n"

    def build(body: str, evidence_n: int) -> str:
        parts = [header.rstrip("\n"), "", _esc(body)]
        evidence = _evidence_links(result, limit=evidence_n)
        if evidence:
            parts += ["", "<b>منابع</b>"]
            for i, e in enumerate(evidence, 1):
                title = (e.title or _host(e.url)).strip()
                if len(title) > 40:
                    title = title[:37] + "…"
                parts.append(f"{i}. {_a(e.url, title)}")
        return "\n".join(parts) + footer

    body = (v.verdict_fa or "").strip()
    if v.rewritten_fa and v.rewritten_fa.strip() not in body:
        body = (body + "\n\n" + v.rewritten_fa.strip()).strip() if body else v.rewritten_fa.strip()
    if not body:
        body = v.summary_fa.strip()

    for max_body, ev_n in ((420, 3), (300, 2), (200, 1), (140, 0)):
        trimmed = body if len(body) <= max_body else body[: max_body - 1] + "…"
        caption = build(trimmed, ev_n)
        if len(caption) <= CAPTION_LIMIT:
            return caption
    return (header + footer.strip()).strip()[:CAPTION_LIMIT]


def format_admin_html(result: AnalysisResult) -> str:
    v = result.verdict
    label = LABEL_FA.get(v.label, v.label)
    evidence = _evidence_links(result, limit=3)
    score = getattr(v, "score", None) or v.confidence
    lines = [
        f"<b>رد شد</b> — {_esc(label)} · اسکور {int(score)}/100",
        "",
        _esc(v.verdict_fa or v.summary_fa),
    ]
    if v.caveats_fa:
        lines += ["", _esc(v.caveats_fa[0])]
    lines += ["", _a(result.post.url, "مشاهده پست اصلی")]
    if evidence:
        lines += ["", "<b>منابع پیدا شده</b>"]
        for e in evidence:
            title = (e.title or _host(e.url))[:60]
            lines.append(f"• {_a(e.url, title)}")
    return "\n".join(lines)


class TelegramClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.base = f"https://api.telegram.org/bot{settings.telegram_bot_token}"

    def _request(self, method: str, *, data: dict | None = None, files: dict | None = None) -> dict:
        with httpx.Client(timeout=60.0) as client:
            if files:
                resp = client.post(f"{self.base}/{method}", data=data or {}, files=files)
            else:
                resp = client.post(f"{self.base}/{method}", json=data or {})
            payload = resp.json()
            if not payload.get("ok"):
                raise RuntimeError(f"Telegram API error: {payload}")
            return payload

    def send_message(
        self,
        chat_id: str,
        text: str,
        *,
        parse_mode: str | None = "HTML",
        disable_preview: bool = True,
    ) -> dict:
        body: dict = {
            "chat_id": chat_id,
            "text": text[:MESSAGE_LIMIT],
            "disable_web_page_preview": disable_preview,
        }
        if parse_mode:
            body["parse_mode"] = parse_mode
        return self._request("sendMessage", data=body)

    def send_photo_url(
        self,
        chat_id: str,
        photo_url: str,
        caption: str,
        *,
        parse_mode: str | None = "HTML",
    ) -> dict:
        """Download image in-process, then upload — no browser dependency."""
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
        }
        with httpx.Client(timeout=40.0, follow_redirects=True, headers=headers) as client:
            img = client.get(photo_url)
            img.raise_for_status()
            content_type = img.headers.get("content-type", "image/jpeg").split(";")[0]
            ext = "jpg"
            if "png" in content_type:
                ext = "png"
            elif "webp" in content_type:
                ext = "webp"

        data = {
            "chat_id": chat_id,
            "caption": caption[:CAPTION_LIMIT],
        }
        if parse_mode:
            data["parse_mode"] = parse_mode
        files = {"photo": (f"news.{ext}", img.content, content_type)}
        return self._request("sendPhoto", data=data, files=files)

    def publish_verdict(self, result: AnalysisResult) -> dict:
        full_html = format_post_html(result, compact=False)

        if result.post.image_url:
            try:
                caption = format_photo_caption(result)
                photo_resp = self.send_photo_url(
                    self.settings.dest_channel,
                    result.post.image_url,
                    caption,
                )
                # Full analysis (reasons / more sources) as follow-up text
                self.send_message(self.settings.dest_channel, full_html, disable_preview=True)
                return photo_resp
            except Exception:
                logger.exception("Photo publish failed; falling back to text")

        return self.send_message(self.settings.dest_channel, full_html, disable_preview=True)

    def notify_admin(self, text: str) -> None:
        if not self.settings.admin_chat_id:
            return
        try:
            self.send_message(self.settings.admin_chat_id, text[:MESSAGE_LIMIT], disable_preview=True)
        except Exception:
            pass

    def notify_admin_result(self, result: AnalysisResult) -> None:
        if not self.settings.admin_chat_id:
            return
        try:
            html_text = format_admin_html(result)
            if result.post.image_url:
                try:
                    caption = format_photo_caption(result)
                    # For rejects, prefer admin summary caption
                    short = html_text if len(html_text) <= CAPTION_LIMIT else caption
                    self.send_photo_url(self.settings.admin_chat_id, result.post.image_url, short)
                    return
                except Exception:
                    logger.exception("Admin photo notify failed")
            self.send_message(self.settings.admin_chat_id, html_text, disable_preview=True)
        except Exception:
            pass
