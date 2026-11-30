from __future__ import annotations

import html
import logging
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


def _esc(text: str) -> str:
    return html.escape(text or "", quote=False)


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


def _score_badge(v: Verdict) -> str:
    """Eye-catching score tag — only for the main news post."""
    score = _truth_score(v)
    icon = LABEL_ICON.get(v.label, "🟡")
    label = LABEL_FA.get(v.label, v.label)
    # Visual meter (10 blocks)
    filled = max(0, min(10, round(score / 10)))
    meter = "█" * filled + "░" * (10 - filled)
    return (
        f"<blockquote>"
        f"<b>◈ TrustScore</b>   <b>{score}</b><i>/100</i>\n"
        f"<code>{meter}</code>\n"
        f"{icon} <b>{_esc(label)}</b>"
        f"</blockquote>"
    )


def _paragraphs(text: str) -> list[str]:
    """Split long prose into short readable paragraphs for Telegram."""
    text = (text or "").strip()
    if not text:
        return []
    # Prefer existing newlines; otherwise soft-wrap by sentences
    if "\n" in text:
        parts = [p.strip() for p in text.split("\n") if p.strip()]
        return parts
    chunks: list[str] = []
    buf = ""
    for sentence in __import__("re").split(r"(?<=[.!?؟])\s+", text):
        sentence = sentence.strip()
        if not sentence:
            continue
        if not buf:
            buf = sentence
        elif len(buf) + 1 + len(sentence) <= 180:
            buf = f"{buf} {sentence}"
        else:
            chunks.append(buf)
            buf = sentence
    if buf:
        chunks.append(buf)
    return chunks


def _section(title: str, body_lines: list[str]) -> list[str]:
    if not body_lines:
        return []
    out = ["", f"<b>{_esc(title)}</b>"]
    out.extend(body_lines)
    return out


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


def format_main_caption(result: AnalysisResult) -> str:
    """Main news post: beautiful score badge + short story. No deep analysis here."""
    v = result.verdict
    source = result.post.source_handle.lstrip("@")
    badge = _score_badge(v)

    body = (v.rewritten_fa or v.summary_fa or "").strip()
    if not body:
        body = (v.verdict_fa or "").strip()

    lines = [badge, ""]
    for para in _paragraphs(body)[:4]:
        lines.append(_esc(para))
        lines.append("")

    evidence = _evidence_links(result, limit=2)
    if evidence:
        lines.append("<b>منابع</b>")
        for i, e in enumerate(evidence, 1):
            title = (e.title or _host(e.url)).strip()
            if len(title) > 42:
                title = title[:39] + "…"
            lines.append(f"{i}. {_a(e.url, title)}")
        lines.append("")

    lines.append(f"📌 {_a(result.post.url, '@' + source)}")
    caption = "\n".join(lines).strip()
    if len(caption) <= CAPTION_LIMIT:
        return caption

    # Shrink body if over limit (never cut badge HTML mid-tag)
    for max_body in (320, 220, 140, 80):
        lines = [badge, ""]
        trimmed = body if len(body) <= max_body else body[: max_body - 1] + "…"
        lines.append(_esc(trimmed))
        lines.append("")
        lines.append(f"📌 {_a(result.post.url, '@' + source)}")
        caption = "\n".join(lines).strip()
        if len(caption) <= CAPTION_LIMIT:
            return caption
    return f"{badge}\n\n📌 {_a(result.post.url, '@' + source)}"


def format_trustnews_reply(result: AnalysisResult) -> str:
    """
    Trust News analysis as a REPLY to the main post.
    No score title — score lives only on the main news card.
    """
    v = result.verdict
    source = result.post.source_handle.lstrip("@")

    lines = [
        f"<b>🛡 تحلیل {BRAND}</b>",
        "<i>راستی‌آزمایی مستقل بر اساس منابع چندزبانه</i>",
    ]

    # Ruling — prose, not a score headline
    ruling = (v.verdict_fa or v.summary_fa or "").strip()
    if ruling:
        lines += _section("حکم", [_esc(p) for p in _paragraphs(ruling)[:3]])

    if v.correct_points_fa:
        lines += _section(
            "نکات درست",
            [f"✓  {_esc(p)}" for p in v.correct_points_fa[:5]],
        )

    if v.incorrect_points_fa:
        lines += _section(
            "نکات نادرست / گمراه‌کننده",
            [f"✗  {_esc(p)}" for p in v.incorrect_points_fa[:5]],
        )

    if v.unverified_points_fa:
        lines += _section(
            "هنوز تأییدنشده",
            [f"•  {_esc(p)}" for p in v.unverified_points_fa[:4]],
        )

    if v.context_fa:
        ctx_paras = [_esc(p) for p in _paragraphs(v.context_fa)[:5]]
        lines += _section("چه اتفاقی افتاد؟", ctx_paras)

    if v.quotes_fa:
        q_lines = [f"<i>«{_esc(q)}»</i>" for q in v.quotes_fa[:4]]
        lines += _section("نقل‌قول‌ها", q_lines)

    if v.source_notes_fa:
        lines += _section(
            "منابع بررسی‌شده",
            [f"•  {_esc(n)}" for n in v.source_notes_fa[:5]],
        )

    if v.caveats_fa:
        lines += _section(
            "نکات مهم",
            [f"•  {_esc(c)}" for c in v.caveats_fa[:3]],
        )

    evidence = _evidence_links(result, limit=5)
    if evidence:
        link_lines = []
        for i, e in enumerate(evidence, 1):
            title = (e.title or _host(e.url)).strip()
            if len(title) > 58:
                title = title[:55] + "…"
            link_lines.append(f"{i}. {_a(e.url, title)}")
        lines += _section("لینک منابع", link_lines)

    lines += [
        "",
        f"<i>{_esc(BRAND)}</i>  ·  {_a(result.post.url, '@' + source)}",
    ]
    text = "\n".join(lines).strip()
    return text if len(text) <= MESSAGE_LIMIT else text[: MESSAGE_LIMIT - 1] + "…"


# Back-compat aliases used elsewhere
def format_photo_caption(result: AnalysisResult) -> str:
    return format_main_caption(result)


def format_post_html(result: AnalysisResult, *, compact: bool = False) -> str:
    return format_trustnews_reply(result)


def format_admin_html(result: AnalysisResult) -> str:
    """Compact admin note — no fancy score card (score belongs on main post)."""
    v = result.verdict
    lines = [
        f"<b>{BRAND}</b> — منتشر نشد",
        "",
        _esc(v.verdict_fa or v.summary_fa),
        "",
        _a(result.post.url, "مشاهده پست اصلی"),
    ]
    if v.incorrect_points_fa:
        lines += ["", f"✗ {_esc(v.incorrect_points_fa[0])}"]
    elif v.unverified_points_fa:
        lines += ["", f"• {_esc(v.unverified_points_fa[0])}"]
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

    def publish_verdict(self, result: AnalysisResult) -> dict:
        """Publish main news card (with TrustScore), then Trust News analysis as reply."""
        caption = format_main_caption(result)
        analysis = format_trustnews_reply(result)
        chat = self.settings.dest_channel

        main_resp: dict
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
            )
        except Exception:
            logger.exception("Trust News reply failed; sending as standalone")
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
        """Rejected items: one short admin note (no score card spam)."""
        if not self.settings.admin_chat_id:
            return
        # If admin chat is the same as dest, avoid a second ugly "رد شد" post —
        # the product surface for scores is publish_verdict only.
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
