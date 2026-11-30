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


def _score_line(v: Verdict) -> str:
    """Minimal score line for the MAIN news post — no bars, no shouty headers."""
    score = _truth_score(v)
    label = LABEL_FA.get(v.label, v.label)
    return f"<b>{_fa_digits(score)}</b><i>/۱۰۰</i>  ·  {_esc(label)}"


def format_main_caption(result: AnalysisResult) -> str:
    """Main news card: quiet score + short story."""
    v = result.verdict
    source = result.post.source_handle.lstrip("@")
    score = _score_line(v)

    body = (v.rewritten_fa or v.summary_fa or v.verdict_fa or "").strip()
    paras = _paragraphs(body, max_paras=3)

    lines = [score, ""]
    for p in paras:
        lines.append(_esc(p))
        lines.append("")

    evidence = _evidence_links(result, limit=2)
    if evidence:
        lines.append("<b>منابع</b>")
        for e in evidence:
            title = (e.title or _host(e.url)).strip()
            if len(title) > 40:
                title = title[:37] + "…"
            lines.append(_a(e.url, title))
        lines.append("")

    lines.append(f"📌 {_a(result.post.url, '@' + source)}")
    caption = "\n".join(lines).strip()
    if len(caption) <= CAPTION_LIMIT:
        return caption

    for max_body in (280, 180, 100):
        trimmed = body if len(body) <= max_body else body[: max_body - 1] + "…"
        compact = "\n".join(
            [score, "", _esc(trimmed), "", f"📌 {_a(result.post.url, '@' + source)}"]
        ).strip()
        if len(compact) <= CAPTION_LIMIT:
            return compact
    return f"{score}\n\n📌 {_a(result.post.url, '@' + source)}"


def format_trustnews_reply(result: AnalysisResult) -> str:
    """Full fact-check reply — all sections visible (nothing hidden/collapsed)."""
    v = result.verdict
    source = result.post.source_handle.lstrip("@")
    lines: list[str] = []

    ruling = (v.verdict_fa or v.summary_fa or "").strip()
    if ruling:
        ruling_body = "\n".join(_esc(p) for p in _paragraphs(ruling, max_paras=3))
        lines += [f"<b>حکم</b>", ruling_body, ""]

    if v.correct_points_fa:
        lines.append("<b>✓ نکات درست</b>")
        for p in v.correct_points_fa[:5]:
            lines.append(f"• {_esc(p)}")
        lines.append("")

    if v.incorrect_points_fa:
        lines.append("<b>✗ نکات نادرست</b>")
        for p in v.incorrect_points_fa[:5]:
            lines.append(f"• {_esc(p)}")
        lines.append("")

    if v.unverified_points_fa:
        lines.append("<b>• هنوز باز</b>")
        for p in v.unverified_points_fa[:4]:
            lines.append(f"• {_esc(p)}")
        lines.append("")

    if v.context_fa:
        lines.append("<b>چه اتفاقی افتاد؟</b>")
        lines.extend(_esc(p) for p in _paragraphs(v.context_fa, max_paras=5))
        lines.append("")

    if v.quotes_fa:
        lines.append("<b>نقل‌قول‌ها</b>")
        for q in v.quotes_fa[:4]:
            lines.append(f"«{_esc(q)}»")
        lines.append("")

    if v.source_notes_fa:
        lines.append("<b>خوانش منابع</b>")
        for n in v.source_notes_fa[:5]:
            lines.append(f"• {_esc(n)}")
        lines.append("")

    if v.caveats_fa:
        lines.append("<b>نکات احتیاطی</b>")
        for c in v.caveats_fa[:4]:
            lines.append(f"• {_esc(c)}")
        lines.append("")

    evidence = _evidence_links(result, limit=5)
    if evidence:
        lines.append("<b>لینک منابع</b>")
        for i, e in enumerate(evidence, 1):
            title = (e.title or _host(e.url)).strip()
            if len(title) > 52:
                title = title[:49] + "…"
            lines.append(f"{_fa_digits(i)}. {_a(e.url, title)}")
        lines.append("")

    lines += [
        DIVIDER,
        f"<i>{_esc(BRAND)}</i>  ·  {_a(result.post.url, '@' + source)}",
    ]
    text = "\n".join(lines).strip()
    return text if len(text) <= MESSAGE_LIMIT else text[: MESSAGE_LIMIT - 1] + "…"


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
        files = {"photo": (f"news.{ext}", img.content, content_type)}
        return self._request("sendPhoto", data=data, files=files)

    def _message_id(self, resp: dict) -> int | None:
        try:
            return int(resp["result"]["message_id"])
        except Exception:
            return None

    def _deliver_to_chat(self, chat_id: str, result: AnalysisResult) -> dict:
        caption = format_main_caption(result)
        analysis = format_trustnews_reply(result)
        if result.post.image_url:
            try:
                main_resp = self.send_photo_url(chat_id, result.post.image_url, caption)
            except Exception:
                logger.exception("Photo publish failed; falling back to text")
                main_resp = self.send_message(chat_id, caption, disable_preview=True)
        else:
            main_resp = self.send_message(chat_id, caption, disable_preview=True)

        mid = self._message_id(main_resp)
        try:
            self.send_message(
                chat_id,
                analysis,
                disable_preview=True,
                reply_to_message_id=mid,
            )
        except Exception:
            logger.exception("Trust News reply failed; sending standalone")
            self.send_message(chat_id, analysis, disable_preview=True)
        return main_resp

    def publish_verdict(self, result: AnalysisResult) -> dict:
        # Archive for /start history replay
        try:
            from src.subscribers import ArchiveStore, SubscriberStore

            ArchiveStore().add(result)
        except Exception:
            logger.exception("Archive save failed")

        main_resp = self._deliver_to_chat(self.settings.dest_channel, result)

        # Fan-out to subscribers (skip dest to avoid duplicate)
        try:
            from src.subscribers import SubscriberStore

            dest = str(self.settings.dest_channel)
            for chat_id in SubscriberStore().active_chat_ids():
                if str(chat_id) == dest:
                    continue
                try:
                    self._deliver_to_chat(str(chat_id), result)
                except Exception:
                    logger.exception("Fan-out failed for %s", chat_id)
        except Exception:
            logger.exception("Subscriber fan-out failed")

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
