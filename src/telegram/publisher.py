from __future__ import annotations

import html
import json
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


# Always strip these intake channels even if post.source_handle is missing.
_ALWAYS_SCRUB_HANDLES = ("militarytodayir",)


def _source_handles(result: AnalysisResult) -> list[str]:
    handles: list[str] = []
    for raw in (
        result.post.source_handle,
        result.post.source_id,
        (result.post.url or "").rstrip("/").split("/")[-2]
        if "t.me/" in (result.post.url or "")
        else "",
        *_ALWAYS_SCRUB_HANDLES,
    ):
        h = (raw or "").strip().lstrip("@").lower()
        if h and h not in handles and re.fullmatch(r"[a-zA-Z][\w\d_]{3,}", h):
            handles.append(h)
    return handles


_BRAND_SCRUB = (
    r"military\s*today(?:\s*ir)?",
    r"میلیتاری\s*تودی(?:\s*آی\s*آر)?",
    r"میلیتاری\s*تودی",
)


def scrub_ingest_source(text: str, result: AnalysisResult) -> str:
    """Remove ingest-channel @handles / t.me links / Military Today branding."""
    out = text or ""
    for h in _source_handles(result):
        out = re.sub(rf"https?://t\.me/{re.escape(h)}(?:/\d+)?/?", "", out, flags=re.I)
        out = re.sub(rf"t\.me/{re.escape(h)}(?:/\d+)?/?", "", out, flags=re.I)
        out = re.sub(rf"@{re.escape(h)}\b", "", out, flags=re.I)
        out = re.sub(rf"(?i)\b{re.escape(h)}\b", "", out)
    for pat in _BRAND_SCRUB:
        out = re.sub(pat, "", out, flags=re.I)
    # Any leftover telegram post links that point at the intake post
    if result.post.url:
        out = out.replace(result.post.url, "")
    # Orphan phrasing after handle removal (ZWNJ \u200c common in Persian compounds)
    zw = r"[\s\u200c\u200d\-]*"
    out = re.sub(rf"در{zw}پیام{zw}کانال", "", out)
    out = re.sub(rf"پیام{zw}کانال", "", out)
    out = re.sub(rf"(طبق|از|در){zw}کانال({zw}منبع)?", "", out)
    out = re.sub(rf"کانال{zw}منبع", "", out)
    out = re.sub(rf"منبع{zw}خبر\s*[:：]?\s*", "", out)
    out = re.sub(r"(?m)^\s*[📌📍🔗•\-–—]*\s*$", "", out)
    out = re.sub(r"^\s*[—\-–:]+\s*", "", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    out = out.strip(" \n\t-—–:")
    if len(re.sub(r"\W+", "", out, flags=re.UNICODE)) < 3:
        return ""
    return out.strip()


def _chunk_html(text: str, *, limit: int = MESSAGE_LIMIT) -> list[str]:
    """Split long plain/HTML text into Telegram-safe chunks without cutting mid-tag roughly."""
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    rest = text
    while rest:
        if len(rest) <= limit:
            chunks.append(rest)
            break
        cut = rest.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = rest.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    return chunks


def _is_ingest_url(url: str, result: AnalysisResult) -> bool:
    u = (url or "").lower()
    if not u:
        return False
    for h in _source_handles(result):
        if f"t.me/{h}" in u:
            return True
    return False


def _original_news_text(result: AnalysisResult) -> str:
    """Raw source news body — scrubbed of ingest-channel branding."""
    raw = (result.post.text or "").strip()
    if not raw:
        v = result.verdict
        raw = (v.rewritten_fa or v.summary_fa or v.verdict_fa or "").strip()
    return scrub_ingest_source(raw, result)


def format_main_caption(result: AnalysisResult, *, limit: int = CAPTION_LIMIT) -> str:
    """Channel main post: full news text, never cites the ingest Telegram channel."""
    body = _esc(_original_news_text(result))
    if not body:
        return _esc(BRAND)
    if len(body) <= limit:
        return body
    return body[: max(0, limit - 1)] + "…"


def format_trustnews_reply(result: AnalysisResult) -> str:
    """Our fact-check analysis — no ingest-channel @handle or t.me link."""
    v = result.verdict
    score = _score_line(v)
    lines: list[str] = [
        f"<b>{_esc(BRAND)} · تحلیل</b>",
        score,
        "",
    ]

    def clean(s: str) -> str:
        return scrub_ingest_source(s, result)

    ruling = clean(v.verdict_fa or v.summary_fa or "")
    if ruling:
        ruling_body = "\n".join(_esc(p) for p in _paragraphs(ruling, max_paras=3))
        lines += ["<b>حکم</b>", ruling_body, ""]

    if v.correct_points_fa:
        lines.append("<b>✓ نکات درست</b>")
        for p in v.correct_points_fa[:5]:
            c = clean(p)
            if c:
                lines.append(f"• {_esc(c)}")
        lines.append("")

    if v.incorrect_points_fa:
        lines.append("<b>✗ نکات نادرست</b>")
        for p in v.incorrect_points_fa[:5]:
            c = clean(p)
            if c:
                lines.append(f"• {_esc(c)}")
        lines.append("")

    if v.unverified_points_fa:
        lines.append("<b>• هنوز باز</b>")
        for p in v.unverified_points_fa[:4]:
            c = clean(p)
            if c:
                lines.append(f"• {_esc(c)}")
        lines.append("")

    if v.context_fa:
        ctx = clean(v.context_fa)
        if ctx:
            lines.append("<b>چه اتفاقی افتاد؟</b>")
            lines.extend(_esc(p) for p in _paragraphs(ctx, max_paras=5))
            lines.append("")

    if v.quotes_fa:
        qs = [clean(q) for q in v.quotes_fa[:4] if clean(q)]
        if qs:
            lines.append("<b>نقل‌قول‌ها</b>")
            for q in qs:
                lines.append(f"«{_esc(q)}»")
            lines.append("")

    if v.source_notes_fa:
        notes = []
        handles = {h.lower() for h in _source_handles(result)}
        for n in v.source_notes_fa[:5]:
            raw = n or ""
            # Skip notes that cited the ingest Telegram channel
            if any(h in raw.lower() or f"@{h}" in raw.lower() for h in handles):
                continue
            c = clean(raw)
            if c:
                notes.append(c)
        if notes:
            lines.append("<b>خوانش منابع</b>")
            for n in notes:
                lines.append(f"• {_esc(n)}")
            lines.append("")

    if v.caveats_fa:
        lines.append("<b>نکات احتیاطی</b>")
        for c in v.caveats_fa[:4]:
            cc = clean(c)
            if cc:
                lines.append(f"• {_esc(cc)}")
        lines.append("")

    evidence = [
        e
        for e in _evidence_links(result, limit=8)
        if not _is_ingest_url(e.url, result)
    ][:5]
    if evidence:
        lines.append("<b>لینک منابع</b>")
        for i, e in enumerate(evidence, 1):
            title = scrub_ingest_source((e.title or _host(e.url)).strip(), result)
            if len(title) > 52:
                title = title[:49] + "…"
            lines.append(f"{_fa_digits(i)}. {_a(e.url, title or _host(e.url))}")
        lines.append("")

    lines += [DIVIDER, f"<i>{_esc(BRAND)}</i>"]
    text = "\n".join(lines).strip()
    return text if len(text) <= MESSAGE_LIMIT else text[: MESSAGE_LIMIT - 1] + "…"


def format_photo_caption(result: AnalysisResult) -> str:
    return format_main_caption(result, limit=CAPTION_LIMIT)


def format_post_html(result: AnalysisResult, *, compact: bool = False) -> str:
    return format_trustnews_reply(result)


def format_admin_html(result: AnalysisResult) -> str:
    """Optional admin note for rejected claims (off by default — avoid spam)."""
    v = result.verdict
    score = _truth_score(v)
    label = LABEL_FA.get(v.label, v.label)
    lines = [
        f"<b>{_esc(BRAND)}</b> — رد راستی‌آزمایی",
        f"{_fa_digits(score)}/۱۰۰ · {_esc(label)}",
        "",
        _esc(scrub_ingest_source(v.verdict_fa or v.summary_fa, result)),
        "",
        "<i>روی کانال منتشر نمی‌شود (امتیاز/شواهد کافی نیست).</i>",
    ]
    return "\n".join(lines)


def format_admin_published(result: AnalysisResult) -> str:
    v = result.verdict
    score = _truth_score(v)
    label = LABEL_FA.get(v.label, v.label)
    return "\n".join(
        [
            f"<b>{_esc(BRAND)}</b> — منتشر شد ✅",
            f"{_fa_digits(score)}/۱۰۰ · {_esc(label)}",
        ]
    )


CHANNEL_DESCRIPTION = (
    "راستی‌آزمایی خبرهای نظامی توسط Trust News\n"
    "Situation Board: شبکهٔ عصبی تنش و تحلیل روزانه AI\n"
    "کامنت و ری‌اکشن فعال است"
)

# Emoji reactions allowed by Telegram for bots (subset curated for news)
DEFAULT_CHANNEL_REACTIONS = ("👍", "👎", "🔥", "💯", "🤔", "🤯", "👏", "❤")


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

    def get_chat(self, chat_id: str | None = None) -> dict:
        cid = chat_id or self.settings.dest_channel
        return self._request("getChat", data={"chat_id": cid})["result"]

    def get_chat_member(self, user_id: int, *, chat_id: str | None = None) -> dict:
        cid = chat_id or self.settings.dest_channel
        return self._request(
            "getChatMember",
            data={"chat_id": cid, "user_id": user_id},
        )["result"]

    def get_me(self) -> dict:
        return self._request("getMe")["result"]

    def set_chat_description(self, description: str, *, chat_id: str | None = None) -> bool:
        cid = chat_id or self.settings.dest_channel
        self._request(
            "setChatDescription",
            data={"chat_id": cid, "description": description[:255]},
        )
        return True

    def set_message_reaction(
        self,
        chat_id: str,
        message_id: int,
        emoji: str,
        *,
        is_big: bool = False,
    ) -> bool:
        try:
            self._request(
                "setMessageReaction",
                data={
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "reaction": [{"type": "emoji", "emoji": emoji}],
                    "is_big": is_big,
                },
            )
            return True
        except Exception:
            logger.exception("setMessageReaction failed (%s on %s/%s)", emoji, chat_id, message_id)
            return False

    @staticmethod
    def reaction_for_verdict(result: AnalysisResult) -> str:
        score = _truth_score(result.verdict)
        label = result.verdict.label
        if label in {"verified", "likely_true"} and score >= 85:
            return "🔥"
        if label in {"verified", "likely_true"}:
            return "👍"
        if label in {"false", "likely_false"}:
            return "👎"
        return "🤔"

    def setup_dest_channel(self) -> dict:
        """
        Verify bot admin rights on DEST_CHANNEL, refresh description,
        and report comment/reaction readiness.
        Linking a discussion group (comments) and enabling channel reactions
        must be done once in Telegram UI by the channel owner.
        """
        if not self.settings.dest_channel:
            raise RuntimeError("DEST_CHANNEL خالی است.")

        me = self.get_me()
        chat = self.get_chat()
        member = self.get_chat_member(int(me["id"]))
        status = member.get("status")
        can_post = bool(member.get("can_post_messages") or status == "creator")
        can_edit = bool(member.get("can_change_info") or status == "creator")

        if status not in {"administrator", "creator"} or not can_post:
            raise RuntimeError(
                f"بات باید ادمین کانال {self.settings.dest_channel} با اجازه Post باشد "
                f"(status={status})."
            )

        desc_ok = False
        if can_edit:
            try:
                self.set_chat_description(CHANNEL_DESCRIPTION)
                desc_ok = True
            except Exception as exc:
                # Identical description is fine
                if "not modified" in str(exc).lower():
                    desc_ok = True
                else:
                    logger.exception("setChatDescription failed")

        linked = chat.get("linked_chat_id")
        available = chat.get("available_reactions")
        report = {
            "channel_id": chat.get("id"),
            "username": chat.get("username"),
            "title": chat.get("title"),
            "bot": me.get("username"),
            "bot_status": status,
            "can_post": can_post,
            "can_change_info": can_edit,
            "description_updated": desc_ok,
            "discussion_linked": bool(linked),
            "linked_chat_id": linked,
            "available_reactions": available,
            "reactions_ui_hint": (
                "در تلگرام: کانال → Manage → Reactions → روشن کن "
                f"({', '.join(DEFAULT_CHANNEL_REACTIONS)})"
            ),
            "comments_ui_hint": (
                "در تلگرام: کانال → Manage → Discussion → "
                "Create/Link a group تا دکمه Comments زیر پست‌ها فعال شود"
            ),
        }
        return report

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

    def situation_https_url(self) -> str | None:
        url = (self.settings.miniapp_url or "").strip()
        return url.rstrip("/") if url else None

    def situation_deep_link(self) -> str | None:
        """t.me/<bot>/<short_name> — opens as Mini App when registered in BotFather."""
        short = (self.settings.miniapp_short_name or "situation").strip() or "situation"
        try:
            me = self.get_me()
        except Exception:
            me = None
        username = (me or {}).get("username")
        if username:
            return f"https://t.me/{username}/{short}"
        return None

    def situation_open_url(self) -> str | None:
        """Prefer deep link for channel buttons; fall back to HTTPS Pages URL."""
        return self.situation_deep_link() or self.situation_https_url()

    def situation_keyboard(self) -> dict | None:
        """
        Channel posts cannot use web_app buttons (Bot API rejects them).
        A single URL button to t.me/<bot>/<short_name> opens the Mini App in Telegram.
        """
        deep = self.situation_deep_link() or self.situation_https_url()
        if not deep:
            return None
        return {
            "inline_keyboard": [
                [{"text": "Open App", "url": deep}],
            ]
        }

    def set_chat_menu_button(self) -> bool:
        """
        Blue/primary Open App button beside the compose field in the bot chat.
        (Chat-list / profile Open App requires Main Mini App in @BotFather.)
        """
        open_url = self.situation_https_url()
        if not open_url:
            self._request(
                "setChatMenuButton",
                data={"menu_button": {"type": "commands"}},
            )
            return False
        self._request(
            "setChatMenuButton",
            data={
                "menu_button": {
                    "type": "web_app",
                    "text": "Open App",
                    "web_app": {"url": open_url},
                }
            },
        )
        return True

    def pin_chat_message(self, chat_id: str, message_id: int) -> bool:
        try:
            self._request(
                "pinChatMessage",
                data={
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "disable_notification": True,
                },
            )
            return True
        except Exception:
            logger.exception("pinChatMessage failed")
            return False

    def publish_situation_board_post(self) -> dict:
        """Post + pin a channel entry point for the Mini App."""
        kb = self.situation_keyboard()
        open_url = self.situation_open_url() or ""
        text = (
            "<b>Trust News</b>\n"
            "Situation Board — تنش، روابط کشورها، تحلیل زنده"
        )
        resp = self.send_message(
            self.settings.dest_channel,
            text,
            disable_preview=True,
            reply_markup=kb,
        )
        mid = self._message_id(resp)
        pinned = False
        if mid is not None:
            pinned = self.pin_chat_message(self.settings.dest_channel, mid)
        try:
            self.set_chat_menu_button()
        except Exception:
            logger.exception("setChatMenuButton failed")
        if open_url:
            try:
                self.set_chat_description(
                    CHANNEL_DESCRIPTION + f"\n{open_url}"[:255]
                )
            except Exception:
                pass
        return {"message_id": mid, "pinned": pinned, "url": open_url}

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
            data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
        files = {"photo": (f"news.{ext}", img.content, content_type)}
        return self._request("sendPhoto", data=data, files=files)

    def _message_id(self, resp: dict) -> int | None:
        try:
            return int(resp["result"]["message_id"])
        except Exception:
            return None

    def _send_full_news_text(
        self,
        chat_id: str,
        html_text: str,
        *,
        reply_markup: dict | None = None,
        reply_to_message_id: int | None = None,
    ) -> dict | None:
        """Send complete news body (chunked). Never silently drop content."""
        chunks = _chunk_html(html_text, limit=MESSAGE_LIMIT)
        if not chunks:
            return None
        last: dict | None = None
        for i, chunk in enumerate(chunks):
            last = self.send_message(
                chat_id,
                chunk,
                disable_preview=True,
                reply_markup=reply_markup if i == 0 else None,
                reply_to_message_id=reply_to_message_id if i == 0 else None,
            )
        return last

    def deliver_to_chat(
        self,
        chat_id: str,
        result: AnalysisResult,
        *,
        react: bool = False,
    ) -> dict:
        """
        Channel delivery guarantee:
        1) original news media (if any)
        2) COMPLETE scrubbed news text (no ingest @handle / Military Today / source URL)
        3) Trust News analysis as reply
        """
        # Full scrubbed body (no silent truncation — chunked on send)
        news_html = _esc(_original_news_text(result)) or _esc(BRAND)
        analysis = format_trustnews_reply(result)
        # Safety: never publish intake branding (log only — do not abort channel)
        for blob_name, blob in (("news", news_html), ("analysis", analysis)):
            low = blob.lower()
            leak = any(
                marker in low
                for marker in (
                    "militarytodayir",
                    "military today",
                    "t.me/militarytodayir",
                    "میلیتاری تودی",
                )
            ) or any(f"@{h}" in low for h in _source_handles(result))
            if leak:
                logger.warning("scrub miss in %s — forcing rescrub", blob_name)
                if blob_name == "news":
                    news_html = _esc(scrub_ingest_source(_original_news_text(result), result)) or _esc(BRAND)
                else:
                    analysis = format_trustnews_reply(result)
                    # Last resort: strip any remaining @handle / t.me from HTML blob
                    for h in _source_handles(result):
                        analysis = re.sub(
                            rf"(?i)https?://t\.me/{re.escape(h)}(?:/\d+)?/?", "", analysis
                        )
                        analysis = re.sub(
                            rf"(?i)t\.me/{re.escape(h)}(?:/\d+)?/?", "", analysis
                        )
                        analysis = re.sub(rf"(?i)@{re.escape(h)}\b", "", analysis)

        board_kb = None
        if str(chat_id) in {
            str(self.settings.dest_channel),
            str(getattr(self.settings, "_resolved_dest_id", "") or ""),
        } or (
            isinstance(chat_id, str)
            and chat_id.startswith("@")
            and chat_id.lower() == str(self.settings.dest_channel).lower()
        ):
            board_kb = self.situation_keyboard()
        if board_kb is None and react:
            board_kb = self.situation_keyboard()

        main_resp: dict
        anchor_id: int | None = None

        if result.post.image_url:
            # If full text fits in photo caption → one post. Else: media + full text message.
            fits_caption = len(news_html) <= CAPTION_LIMIT
            try:
                main_resp = self.send_photo_url(
                    chat_id,
                    result.post.image_url,
                    news_html if fits_caption else "",
                    reply_markup=board_kb if fits_caption else None,
                )
                anchor_id = self._message_id(main_resp)
                if not fits_caption:
                    text_resp = self._send_full_news_text(
                        chat_id,
                        news_html,
                        reply_markup=board_kb,
                        reply_to_message_id=anchor_id,
                    )
                    if text_resp is not None:
                        # Prefer reacting on media; analysis replies to media
                        main_resp = main_resp
            except Exception:
                logger.exception("Photo publish failed; falling back to full text")
                main_resp = self._send_full_news_text(
                    chat_id, news_html, reply_markup=board_kb
                ) or self.send_message(
                    chat_id, news_html[:MESSAGE_LIMIT], disable_preview=True, reply_markup=board_kb
                )
                anchor_id = self._message_id(main_resp)
        else:
            main_resp = self._send_full_news_text(
                chat_id, news_html, reply_markup=board_kb
            ) or self.send_message(
                chat_id, news_html[:MESSAGE_LIMIT], disable_preview=True, reply_markup=board_kb
            )
            anchor_id = self._message_id(main_resp)

        mid = anchor_id or self._message_id(main_resp)
        try:
            self.send_message(
                chat_id,
                analysis,
                disable_preview=True,
                reply_to_message_id=mid,
            )
        except Exception:
            logger.exception("Trust News reply failed; sending standalone")
            try:
                self.send_message(chat_id, analysis, disable_preview=True)
            except Exception:
                logger.exception("Standalone analysis also failed")

        if react and mid is not None:
            try:
                self.set_message_reaction(
                    chat_id, mid, self.reaction_for_verdict(result), is_big=True
                )
            except Exception:
                logger.exception("Reaction failed (non-fatal)")
        return main_resp

    def publish_verdict(self, result: AnalysisResult) -> dict:
        """
        Publish ONLY to DEST_CHANNEL. User DMs never receive news fan-out.
        Channel path is isolated: archive/side-effects must not block publish.
        """
        try:
            from src.subscribers import ArchiveStore

            ArchiveStore().add(result)
        except Exception:
            logger.exception("Archive save failed (non-fatal for channel publish)")

        # Critical path — channel only
        main_resp = self.deliver_to_chat(
            self.settings.dest_channel, result, react=True
        )
        return main_resp

    def notify_admin(self, text: str) -> None:
        if not self.settings.admin_chat_id:
            return
        try:
            self.send_message(self.settings.admin_chat_id, text[:MESSAGE_LIMIT], disable_preview=True)
        except Exception:
            pass

    def notify_admin_result(self, result: AnalysisResult) -> None:
        """Skip notifications are opt-in (NOTIFY_ADMIN_SKIPS=true)."""
        if not self.settings.admin_chat_id:
            return
        if self.settings.admin_chat_id == self.settings.dest_channel:
            return
        if not getattr(self.settings, "notify_admin_skips", False):
            return
        try:
            self.send_message(
                self.settings.admin_chat_id,
                format_admin_html(result),
                disable_preview=True,
            )
        except Exception:
            pass

    def notify_admin_published(self, result: AnalysisResult) -> None:
        if not self.settings.admin_chat_id:
            return
        if self.settings.admin_chat_id == self.settings.dest_channel:
            return
        try:
            self.send_message(
                self.settings.admin_chat_id,
                format_admin_published(result),
                disable_preview=True,
            )
        except Exception:
            pass
