from __future__ import annotations

import html
import logging
import re
from urllib.parse import urlparse

import httpx

from src.config import Settings
from src.models import AnalysisResult, EvidenceItem, Verdict

logger = logging.getLogger(__name__)

BRAND = "Trust News"

LABEL_FA = {
    "verified": "تأییدشده",
    "likely_true": "احتمالاً درست",
    "unverified": "تأییدنشده",
    "likely_false": "احتمالاً نادرست",
    "false": "نادرست",
    "opinion": "نظر / تحلیل",
}

LABEL_ICON = {
    "verified": "🟢",
    "likely_true": "🟢",
    "unverified": "🟡",
    "likely_false": "🟠",
    "false": "🔴",
    "opinion": "⚪",
}

CAPTION_LIMIT = 1020
MESSAGE_LIMIT = 3900
DIVIDER = "────────"


def _esc(text: str) -> str:
    return html.escape(text or "", quote=False)


def _fa_digits(value: int | str) -> str:
    return str(value).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def _host(url: str) -> str:
    try:
        host = urlparse(url).netloc.lower()
        return host.removeprefix("www.") if host else url
    except Exception:
        return url


def _safe_href(url: str) -> str:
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


def _truth_score(v: Verdict) -> int:
    score = getattr(v, "score", None)
    if score is None or int(score) <= 0:
        return int(v.confidence or 0)
    return int(score)


def _meter(score: int, *, width: int = 10) -> str:
    filled = max(0, min(width, round(score / (100 / width))))
    return "▓" * filled + "░" * (width - filled)


def _paragraphs(text: str, *, max_paras: int = 5) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    if "\n" in text:
        parts = [p.strip() for p in text.split("\n") if p.strip()]
        return parts[:max_paras]
    chunks: list[str] = []
    buf = ""
    for sentence in re.split(r"(?<=[.!?؟])\s+", text):
        sentence = sentence.strip()
        if not sentence:
            continue
        if not buf:
            buf = sentence
        elif len(buf) + 1 + len(sentence) <= 160:
            buf = f"{buf} {sentence}"
        else:
            chunks.append(buf)
            buf = sentence
        if len(chunks) >= max_paras:
            break
    if buf and len(chunks) < max_paras:
        chunks.append(buf)
    return chunks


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


def _score_card(v: Verdict) -> str:
    """Modern TrustScore card for the MAIN news post only."""
    score = _truth_score(v)
    icon = LABEL_ICON.get(v.label, "🟡")
    label = LABEL_FA.get(v.label, v.label)
    return (
        "<blockquote>"
        f"<b>◈  TRUST SCORE</b>\n"
        f"<b>{_fa_digits(score)}</b><i> / ۱۰۰</i>\n"
        f"<code>{_meter(score)}</code>\n"
        f"{icon}  <b>{_esc(label)}</b>"
        "</blockquote>"
    )


def format_main_caption(result: AnalysisResult) -> str:
    """Main news card: score + short story. Clean, scannable, modern."""
    v = result.verdict
    source = result.post.source_handle.lstrip("@")
    card = _score_card(v)

    body = (v.rewritten_fa or v.summary_fa or v.verdict_fa or "").strip()
    paras = _paragraphs(body, max_paras=3)

    lines = [card, ""]
    for p in paras:
        lines.append(_esc(p))
        lines.append("")

    evidence = _evidence_links(result, limit=2)
    if evidence:
        lines.append(f"<b>منابع کلیدی</b>")
        for e in evidence:
            title = (e.title or _host(e.url)).strip()
            if len(title) > 40:
                title = title[:37] + "…"
            lines.append(f"› {_a(e.url, title)}")
        lines.append("")

    lines += [
        DIVIDER,
        f"📌  {_a(result.post.url, '@' + source)}",
        f"<i>{_esc(BRAND)}</i>  ·  #راستی‌آزمایی",
    ]
    caption = "\n".join(lines).strip()
    if len(caption) <= CAPTION_LIMIT:
        return caption

    for max_body in (280, 180, 100):
        trimmed = body if len(body) <= max_body else body[: max_body - 1] + "…"
        compact = "\n".join(
            [
                card,
                "",
                _esc(trimmed),
                "",
                DIVIDER,
                f"📌  {_a(result.post.url, '@' + source)}",
            ]
        ).strip()
        if len(compact) <= CAPTION_LIMIT:
            return compact
    return f"{card}\n\n📌  {_a(result.post.url, '@' + source)}"


def format_trustnews_reply(result: AnalysisResult) -> str:
    """
    Trust News analysis as a REPLY — modern Telegram news layout:
    - brand header + underline
    - ruling in blockquote (no score headline)
    - scannable bullets
    - long details in expandable blockquote (tap to expand)
    """
    v = result.verdict
    source = result.post.source_handle.lstrip("@")

    lines: list[str] = [
        f"🛡  <b>{_esc(BRAND)}</b>",
        "<u>تحلیل راستی‌آزمایی</u>",
        f"<i>بررسی چندزبانه · منابع مستقل</i>",
        "",
    ]

    ruling = (v.verdict_fa or v.summary_fa or "").strip()
    if ruling:
        ruling_body = "\n".join(_esc(p) for p in _paragraphs(ruling, max_paras=3))
        lines += [
            "<blockquote>"
            f"<b>حکم</b>\n{ruling_body}"
            "</blockquote>",
            "",
        ]

    if v.correct_points_fa:
        lines.append("<b>✓  نکات درست</b>")
        for p in v.correct_points_fa[:4]:
            lines.append(f"  {_esc(p)}")
        lines.append("")

    if v.incorrect_points_fa:
        lines.append("<b>✗  نکات نادرست</b>")
        for p in v.incorrect_points_fa[:4]:
            lines.append(f"  {_esc(p)}")
        lines.append("")

    if v.unverified_points_fa:
        lines.append("<b>•  هنوز باز</b>")
        for p in v.unverified_points_fa[:3]:
            # Spoiler for unsettled claims — modern Telegram trick
            lines.append(f"  <tg-spoiler>{_esc(p)}</tg-spoiler>")
        lines.append("")

    # Collapsible deep dive (expandable blockquote = latest Bot API UX)
    detail_parts: list[str] = []
    if v.context_fa:
        detail_parts.append("<b>چه اتفاقی افتاد؟</b>")
        detail_parts.extend(_esc(p) for p in _paragraphs(v.context_fa, max_paras=4))
        detail_parts.append("")
    if v.quotes_fa:
        detail_parts.append("<b>نقل‌قول‌ها</b>")
        for q in v.quotes_fa[:3]:
            detail_parts.append(f"«{_esc(q)}»")
        detail_parts.append("")
    if v.source_notes_fa:
        detail_parts.append("<b>خوانش منابع</b>")
        for n in v.source_notes_fa[:4]:
            detail_parts.append(f"• {_esc(n)}")
        detail_parts.append("")
    if v.caveats_fa:
        detail_parts.append("<b>نکات احتیاطی</b>")
        for c in v.caveats_fa[:3]:
            detail_parts.append(f"• {_esc(c)}")

    if detail_parts:
        # Need multiple lines so Telegram actually collapses
        while len([x for x in detail_parts if x.strip()]) < 4:
            detail_parts.append("·")
        lines += [
            "<blockquote expandable>",
            "<b>جزئیات کامل</b>",
            *detail_parts,
            "</blockquote>",
            "",
        ]

    evidence = _evidence_links(result, limit=4)
    if evidence:
        lines.append(f"<b>لینک منابع</b>")
        for i, e in enumerate(evidence, 1):
            title = (e.title or _host(e.url)).strip()
            host = _host(e.url)
            if len(title) > 48:
                title = title[:45] + "…"
            lines.append(f"{_fa_digits(i)}. {_a(e.url, title)}")
            lines.append(f"    <i>{_esc(host)}</i>")
        lines.append("")

    lines += [
        DIVIDER,
        f"<i>{_esc(BRAND)}</i>  ·  {_a(result.post.url, '@' + source)}",
        "#TrustNews  #FactCheck",
    ]
    text = "\n".join(lines).strip()
    return text if len(text) <= MESSAGE_LIMIT else text[: MESSAGE_LIMIT - 1] + "…"


def build_sources_keyboard(result: AnalysisResult, *, limit: int = 3) -> dict | None:
    """Inline URL buttons under the analysis — modern news-bot pattern."""
    rows: list[list[dict]] = []
    for e in _evidence_links(result, limit=limit):
        if not e.url.startswith("http"):
            continue
        label = _host(e.url) or "منبع"
        if len(label) > 28:
            label = label[:25] + "…"
        rows.append([{"text": f"🔗 {label}", "url": e.url}])
    if result.post.url.startswith("http"):
        rows.append([{"text": "📌 پست اصلی", "url": result.post.url}])
    if not rows:
        return None
    return {"inline_keyboard": rows}


def format_photo_caption(result: AnalysisResult) -> str:
    return format_main_caption(result)


def format_post_html(result: AnalysisResult, *, compact: bool = False) -> str:
    return format_trustnews_reply(result)


def format_admin_html(result: AnalysisResult) -> str:
    v = result.verdict
    lines = [
        f"<b>{_esc(BRAND)}</b> — منتشر نشد",
        "",
        _esc(v.verdict_fa or v.summary_fa),
        "",
        _a(result.post.url, "مشاهده پست اصلی"),
    ]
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
        reply_to_message_id: int | None = None,
        reply_markup: dict | None = None,
    ) -> dict:
        body: dict = {
            "chat_id": chat_id,
            "text": text[:MESSAGE_LIMIT],
            "disable_web_page_preview": disable_preview,
        }
        if parse_mode:
            body["parse_mode"] = parse_mode
        if reply_to_message_id:
            body["reply_to_message_id"] = reply_to_message_id
            body["allow_sending_without_reply"] = True
        if reply_markup:
            body["reply_markup"] = reply_markup
        return self._request("sendMessage", data=body)

    def send_photo_url(
        self,
        chat_id: str,
        photo_url: str,
        caption: str,
        *,
        parse_mode: str | None = "HTML",
        reply_to_message_id: int | None = None,
        reply_markup: dict | None = None,
    ) -> dict:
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

        data: dict = {
            "chat_id": chat_id,
            "caption": caption[:CAPTION_LIMIT],
        }
        if parse_mode:
            data["parse_mode"] = parse_mode
        if reply_to_message_id:
            data["reply_to_message_id"] = str(reply_to_message_id)
            data["allow_sending_without_reply"] = "true"
        if reply_markup:
            import json as _json

            data["reply_markup"] = _json.dumps(reply_markup, ensure_ascii=False)
        files = {"photo": (f"news.{ext}", img.content, content_type)}
        return self._request("sendPhoto", data=data, files=files)

    def _message_id(self, resp: dict) -> int | None:
        try:
            return int(resp["result"]["message_id"])
        except Exception:
            return None

    def publish_verdict(self, result: AnalysisResult) -> dict:
        caption = format_main_caption(result)
        analysis = format_trustnews_reply(result)
        keyboard = build_sources_keyboard(result)
        chat = self.settings.dest_channel

        if result.post.image_url:
            try:
                main_resp = self.send_photo_url(chat, result.post.image_url, caption)
            except Exception:
                logger.exception("Photo publish failed; falling back to text")
                main_resp = self.send_message(chat, caption, disable_preview=True)
        else:
            main_resp = self.send_message(chat, caption, disable_preview=True)

        mid = self._message_id(main_resp)
        try:
            self.send_message(
                chat,
                analysis,
                disable_preview=True,
                reply_to_message_id=mid,
                reply_markup=keyboard,
            )
        except Exception:
            logger.exception("Trust News reply failed; retry without keyboard/expandable extras")
            # Fallback: simpler reply if expandable/spoiler rejected by older clients path
            try:
                self.send_message(
                    chat,
                    analysis,
                    disable_preview=True,
                    reply_to_message_id=mid,
                )
            except Exception:
                logger.exception("Standalone analysis fallback")
                self.send_message(chat, analysis, disable_preview=True)
        return main_resp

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
        if self.settings.admin_chat_id == self.settings.dest_channel:
            return
        try:
            self.send_message(
                self.settings.admin_chat_id,
                format_admin_html(result),
                disable_preview=True,
            )
        except Exception:
            pass
