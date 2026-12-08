from __future__ import annotations

import html
import json
import logging
import re
import time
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

# Flags / emoji / dingbats only — never a broad BMP range (would wipe Persian text).
_EMOJI_RE = re.compile(
    "["
    "\U0001F1E0-\U0001F1FF"  # regional indicator flags
    "\U0001F300-\U0001F9FF"  # emoticons & symbols
    "\U0001FA00-\U0001FAFF"  # extended-A
    "\U00002600-\U000026FF"  # misc symbols (⚔ ☀ …)
    "\U00002700-\U000027BF"  # dingbats
    "\U00002B00-\U00002BFF"  # arrows & ⭕
    "\U0000231A-\U0000231B"
    "\U000023E9-\U000023F3"
    "\U000023F8-\U000023FA"
    "\U000025AA-\U000025AB"
    "\U000025B6\U000025C0"
    "\U000025FB-\U000025FE"
    "\U00002B05-\U00002B07"
    "\U00002934-\U00002935"
    "\U00003297\U00003299"
    "\U00003030\U0000303D"
    "\U000000A9\U000000AE"
    "\U0000200D"             # ZWJ
    "\U0000FE0E-\U0000FE0F"  # variation selectors
    "\U000020E3"             # combining keycap
    "]+",
    re.UNICODE,
)


def _esc(text: str) -> str:
    return html.escape(text or "", quote=False)


def _strip_emoji(text: str) -> str:
    """Remove all emoji / decorative symbols from published text."""
    out = _EMOJI_RE.sub("", text or "")
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r" +([،,.؛;:!?؟…])", r"\1", out)
    out = re.sub(r" *\n *", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def _typography_plain(text: str) -> str:
    """Normalize whitespace and drop empty/symbol-only lines after scrubbing."""
    out = _strip_emoji(text or "")
    lines: list[str] = []
    blank = False
    for raw in out.split("\n"):
        s = raw.strip(" \t\u200c\u200d")
        if not s:
            if lines and not blank:
                lines.append("")
                blank = True
            continue
        # Drop decoration-only leftovers (circles, dashes, orphan bullets)
        if re.fullmatch(r"[\W_•·‧∙◦▪▫■□●○◎◯◉\-–—_|/\\]+", s, flags=re.UNICODE):
            continue
        lines.append(s)
        blank = False
    return "\n".join(lines).strip()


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
    """Minimal reality score line — calibrated truth %, no bars."""
    score = _truth_score(v)
    label = LABEL_FA.get(v.label, v.label)
    return f"واقعیت <b>{_fa_digits(score)}</b><i>/۱۰۰</i>  ·  {_esc(label)}"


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


def _purge_intake_html(text: str, result: AnalysisResult | None = None) -> str:
    """
    Last-line defense before Telegram send:
    drop 📌 / @handles / t.me intake links even if older formatters sneak in.
    """
    out = text or ""
    out = out.replace("📌", "").replace("📍", "").replace("🔗", "")
    handles = list(_ALWAYS_SCRUB_HANDLES)
    if result is not None:
        handles = _source_handles(result)
    for h in handles:
        # Whole HTML anchors pointing at the intake channel
        out = re.sub(
            rf'(?is)<a\b[^>]*href=["\'][^"\']*t\.me/{re.escape(h)}[^"\']*["\'][^>]*>.*?</a>',
            "",
            out,
        )
        out = re.sub(rf"(?i)https?://t\.me/{re.escape(h)}(?:/\d+)?/?", "", out)
        out = re.sub(rf"(?i)t\.me/{re.escape(h)}(?:/\d+)?/?", "", out)
        out = re.sub(rf"(?i)@{re.escape(h)}\b", "", out)
        out = re.sub(rf"(?i)\b{re.escape(h)}\b", "", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def scrub_ingest_source(text: str, result: AnalysisResult) -> str:
    """Remove ingest-channel @handles / t.me links / Military Today branding."""
    out = text or ""
    out = out.replace("📌", "").replace("📍", "").replace("🔗", "")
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
    out = _typography_plain(out)
    out = re.sub(r"^\s*[—\-–:]+\s*", "", out)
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
    """Raw source news body — scrubbed branding + no emoji."""
    raw = (result.post.text or "").strip()
    if not raw:
        v = result.verdict
        raw = (v.rewritten_fa or v.summary_fa or v.verdict_fa or "").strip()
    return scrub_ingest_source(raw, result)


def format_news_html(result: AnalysisResult, *, limit: int | None = None) -> str:
    """
    Channel main post: bold news body, clean typography, no emoji / source branding.
    """
    body = _typography_plain(_original_news_text(result))
    if not body:
        return f"<b>{_esc(BRAND)}</b>"
    lines: list[str] = []
    for raw in body.split("\n"):
        s = raw.strip()
        if not s:
            lines.append("")
        else:
            lines.append(f"<b>{_esc(s)}</b>")
    html_body = "\n".join(lines).strip()
    if limit is not None and len(html_body) > limit:
        # Prefer cutting on a closing </b>
        cut = html_body.rfind("</b>", 0, max(0, limit - 1))
        if cut > limit // 3:
            return html_body[: cut + 4]
        return html_body[: max(0, limit - 1)] + "…"
    return html_body


def format_main_caption(result: AnalysisResult, *, limit: int = CAPTION_LIMIT) -> str:
    """Channel main post / photo caption."""
    return format_news_html(result, limit=limit)


def format_trustnews_reply(result: AnalysisResult) -> str:
    """Trust News analysis — score visible; details in expandable accordion."""
    v = result.verdict
    score = _truth_score(v)
    label = LABEL_FA.get(v.label, v.label)
    # Collapsed view: only brand + «تحلیل ۱۵/۱۰۰ · حکم»
    lines: list[str] = [
        f"<b>{_esc(BRAND)}</b>",
        f"<b>تحلیل</b> {_fa_digits(score)}/۱۰۰ · {_esc(label)}",
    ]

    def clean(s: str) -> str:
        return _typography_plain(scrub_ingest_source(s, result))

    details: list[str] = []

    def add_section(title: str, body_lines: list[str]) -> None:
        body_lines = [x for x in body_lines if x]
        if not body_lines:
            return
        details.append(f"<b>{_esc(title)}</b>")
        details.extend(body_lines)
        details.append("")

    ruling = clean(v.verdict_fa or v.summary_fa or "")
    if ruling:
        add_section(
            "حکم",
            [_esc(p) for p in _paragraphs(ruling, max_paras=3)],
        )

    if v.correct_points_fa:
        add_section(
            "نکات درست",
            [f"— {_esc(c)}" for p in v.correct_points_fa[:5] if (c := clean(p))],
        )

    if v.incorrect_points_fa:
        add_section(
            "نکات نادرست",
            [f"— {_esc(c)}" for p in v.incorrect_points_fa[:5] if (c := clean(p))],
        )

    if v.unverified_points_fa:
        add_section(
            "هنوز باز",
            [f"— {_esc(c)}" for p in v.unverified_points_fa[:4] if (c := clean(p))],
        )

    if v.context_fa:
        ctx = clean(v.context_fa)
        if ctx:
            add_section(
                "چه اتفاقی افتاد؟",
                [_esc(p) for p in _paragraphs(ctx, max_paras=5)],
            )

    if v.quotes_fa:
        qs = [clean(q) for q in v.quotes_fa[:4]]
        qs = [q for q in qs if q]
        if qs:
            add_section("نقل‌قول‌ها", [f"«{_esc(q)}»" for q in qs])

    if v.source_notes_fa:
        notes = []
        handles = {h.lower() for h in _source_handles(result)}
        for n in v.source_notes_fa[:5]:
            raw = n or ""
            if any(h in raw.lower() or f"@{h}" in raw.lower() for h in handles):
                continue
            c = clean(raw)
            if c:
                notes.append(c)
        if notes:
            add_section("خوانش منابع", [f"— {_esc(n)}" for n in notes])

    if v.caveats_fa:
        add_section(
            "نکات احتیاطی",
            [f"— {_esc(cc)}" for c in v.caveats_fa[:4] if (cc := clean(c))],
        )

    evidence = [
        e
        for e in _evidence_links(result, limit=8)
        if not _is_ingest_url(e.url, result)
    ][:5]
    if evidence:
        ev_lines = []
        for i, e in enumerate(evidence, 1):
            title = _typography_plain(
                scrub_ingest_source((e.title or _host(e.url)).strip(), result)
            )
            if len(title) > 52:
                title = title[:49] + "…"
            ev_lines.append(f"{_fa_digits(i)}. {_a(e.url, title or _host(e.url))}")
        add_section("لینک منابع", ev_lines)

    if details:
        details += [DIVIDER, f"<i>{_esc(BRAND)}</i>"]
        # Telegram expandable blockquote = tap-to-expand accordion
        body = re.sub(r"\n{3,}", "\n\n", "\n".join(details)).strip()
        lines.append("")
        lines.append(f"<blockquote expandable>{body}</blockquote>")

    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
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


CHANNEL_TITLE = "Trust News"

# Max 255 chars. Natural About copy + Mini App deep link.
CHANNEL_DESCRIPTION = (
    "خبر نظامی را با سند می‌سنجیم؛ نه با تیتر.\n"
    "\n"
    "شواهد مستقل، حکم شفاف، و نقشهٔ زندهٔ تنش کشورها.\n"
    "t.me/trust_news_bot/situation"
)

# Curated free emoji set — engaging for news without spammy clutter
DEFAULT_CHANNEL_REACTIONS = (
    "👍",
    "👎",
    "🔥",
    "❤",
    "🤯",
    "🤔",
    "👏",
    "💯",
    "🕊",
    "⚡",
    "🎯",
)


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

    def set_chat_title(self, title: str, *, chat_id: str | None = None) -> bool:
        cid = chat_id or self.settings.dest_channel
        self._request("setChatTitle", data={"chat_id": cid, "title": title[:128]})
        return True

    def set_chat_description(self, description: str, *, chat_id: str | None = None) -> bool:
        cid = chat_id or self.settings.dest_channel
        self._request(
            "setChatDescription",
            data={"chat_id": cid, "description": description[:255]},
        )
        return True

    def sync_bot_profile(self) -> dict:
        """Free Bot API profile polish shown in search / share cards."""
        deep = self.situation_deep_link() or self.situation_https_url() or ""
        description = (
            "Military claims, weighed with evidence — not headlines.\n"
            "Clear verdicts, independent sources, live tension map."
        )
        if deep:
            description = f"{description}\n{deep}"
        short = "راستی‌آزمایی خبر نظامی؛ سند، حکم، نقشه تنش"
        out: dict = {}
        try:
            self._request("setMyName", data={"name": "Trust News"})
            out["name"] = True
        except Exception as exc:
            out["name"] = str(exc)
        try:
            self._request("setMyDescription", data={"description": description[:512]})
            out["description"] = True
        except Exception as exc:
            out["description"] = str(exc)
        try:
            self._request(
                "setMyShortDescription",
                data={"short_description": short[:120]},
            )
            out["short_description"] = True
        except Exception as exc:
            out["short_description"] = str(exc)
        try:
            out["menu_button"] = self.set_chat_menu_button()
        except Exception as exc:
            out["menu_button"] = str(exc)
        return out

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

        title_ok = False
        desc_ok = False
        if can_edit:
            try:
                self.set_chat_title(CHANNEL_TITLE)
                title_ok = True
            except Exception as exc:
                if "not modified" in str(exc).lower():
                    title_ok = True
                else:
                    logger.exception("setChatTitle failed")
            try:
                self.set_chat_description(CHANNEL_DESCRIPTION)
                desc_ok = True
            except Exception as exc:
                # Identical description is fine
                if "not modified" in str(exc).lower():
                    desc_ok = True
                else:
                    logger.exception("setChatDescription failed")

        bot_profile = {}
        try:
            bot_profile = self.sync_bot_profile()
        except Exception:
            logger.exception("sync_bot_profile failed")

        # Refresh after edits
        try:
            chat = self.get_chat()
        except Exception:
            pass

        linked = chat.get("linked_chat_id")
        available = chat.get("available_reactions")
        # Bot API: omitted/None => all allowed. Some clients also return [] +
        # max_reaction_count>0 while Telegram UI shows "Reactions · All".
        max_react = int(chat.get("max_reaction_count") or 0)
        reactions_on = available is None or (
            isinstance(available, list) and (len(available) > 0 or max_react > 0)
        )
        report = {
            "channel_id": chat.get("id"),
            "username": chat.get("username"),
            "title": chat.get("title"),
            "invite_link": chat.get("invite_link"),
            "public_url": f"https://t.me/{chat.get('username')}" if chat.get("username") else None,
            "miniapp_url": self.situation_deep_link() or self.situation_https_url(),
            "bot": me.get("username"),
            "bot_status": status,
            "can_post": can_post,
            "can_change_info": can_edit,
            "title_updated": title_ok,
            "description_updated": desc_ok,
            "description": chat.get("description"),
            "bot_profile": bot_profile,
            "discussion_linked": bool(linked),
            "linked_chat_id": linked,
            "available_reactions": available,
            "reactions_enabled": reactions_on,
            "gifts_enabled": bool(chat.get("can_send_gift")),
            "paid_media_enabled": bool(chat.get("can_send_paid_media")),
            "reactions_ui_hint": (
                "در تلگرام: کانال → Manage channel → Reactions → All / Selected "
                f"({', '.join(DEFAULT_CHANNEL_REACTIONS)})"
            ),
            "comments_ui_hint": (
                "در تلگرام: کانال → Manage → Discussion → "
                "Create/Link a group تا دکمه Comments زیر پست‌ها فعال شود. "
                "بات را ادمین همان گروه با اجازه Delete messages کن "
                "(کامنت فقط روی پیام تحلیل می‌ماند)."
            ),
            "free_features": {
                "public_username": bool(chat.get("username")),
                "comments_discussion": bool(linked),
                "reactions": reactions_on,
                "gifts": bool(chat.get("can_send_gift")),
                "pinned_message": bool(chat.get("pinned_message")),
                "mini_app_link_in_about": "t.me/trust_news_bot/situation"
                in (chat.get("description") or ""),
            },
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

    def delete_message(self, chat_id: str | int, message_id: int) -> bool:
        try:
            self._request(
                "deleteMessage",
                data={"chat_id": chat_id, "message_id": message_id},
            )
            return True
        except Exception:
            logger.exception("deleteMessage failed (%s/%s)", chat_id, message_id)
            return False

    @staticmethod
    def _auto_forward_source_message_id(msg: dict) -> int | None:
        """Channel message_id that an automatic discussion-group forward came from."""
        if not msg.get("is_automatic_forward"):
            return None
        origin = msg.get("forward_origin") or {}
        if origin.get("type") == "channel" and origin.get("message_id") is not None:
            try:
                return int(origin["message_id"])
            except (TypeError, ValueError):
                pass
        raw = msg.get("forward_from_message_id")
        if raw is not None:
            try:
                return int(raw)
            except (TypeError, ValueError):
                return None
        return None

    def silence_channel_post_comments(
        self,
        channel_message_ids: set[int],
        *,
        timeout_seconds: float = 10.0,
    ) -> int:
        """
        Disable Comments on specific channel posts by deleting their
        auto-forwards in the linked discussion group. Analysis posts
        (not in channel_message_ids) keep their comment threads.
        Bot must be discussion-group admin with can_delete_messages.
        """
        pending = {int(x) for x in channel_message_ids if x}
        if not pending:
            return 0
        try:
            linked = self.get_chat(self.settings.dest_channel).get("linked_chat_id")
        except Exception:
            logger.exception("silence comments: getChat failed")
            return 0
        if not linked:
            logger.info("silence comments: no linked discussion group")
            return 0

        linked_id = int(linked)
        deleted = 0
        offset: int | None = None
        deadline = time.time() + timeout_seconds

        while pending and time.time() < deadline:
            body: dict = {
                "timeout": 1,
                "limit": 100,
                "allowed_updates": ["message"],
            }
            if offset is not None:
                body["offset"] = offset
            try:
                updates = self._request("getUpdates", data=body).get("result") or []
            except Exception as exc:
                # Concurrent long-poll (bot.py) or missing rights — non-fatal
                logger.warning("silence comments: getUpdates failed: %s", exc)
                break

            if not updates:
                time.sleep(0.4)
                continue

            for upd in updates:
                try:
                    offset = int(upd["update_id"]) + 1
                except Exception:
                    continue
                msg = upd.get("message") or {}
                chat = msg.get("chat") or {}
                try:
                    chat_id = int(chat.get("id"))
                except (TypeError, ValueError):
                    continue
                if chat_id != linked_id:
                    continue
                src_mid = self._auto_forward_source_message_id(msg)
                if src_mid is None or src_mid not in pending:
                    continue
                disc_mid = msg.get("message_id")
                if disc_mid is None:
                    continue
                if self.delete_message(linked_id, int(disc_mid)):
                    deleted += 1
                    pending.discard(src_mid)
                    logger.info(
                        "Silenced comments for channel msg %s (deleted discussion %s)",
                        src_mid,
                        disc_mid,
                    )

        if pending:
            logger.warning(
                "Could not silence comments for channel msgs %s "
                "(بات را ادمین گروه بحث با Delete messages کن)",
                sorted(pending),
            )
        return deleted

    def _send_full_news_text(
        self,
        chat_id: str,
        html_text: str,
        *,
        reply_markup: dict | None = None,
        reply_to_message_id: int | None = None,
        collect_ids: list[int] | None = None,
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
            mid = self._message_id(last)
            if mid is not None and collect_ids is not None:
                collect_ids.append(mid)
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
        # Bold scrubbed news (no emoji / intake branding). No Open App under news posts.
        news_html = _purge_intake_html(
            format_news_html(result) or f"<b>{_esc(BRAND)}</b>", result
        )
        analysis = _purge_intake_html(format_trustnews_reply(result), result)

        def _still_leaks(blob: str) -> bool:
            low = (blob or "").lower()
            if "📌" in blob or "📍" in blob:
                return True
            if any(
                m in low
                for m in (
                    "militarytodayir",
                    "military today",
                    "t.me/militarytodayir",
                    "میلیتاری تودی",
                )
            ):
                return True
            return any(f"@{h}" in low for h in _source_handles(result))

        # Hard refuse: never send intake branding to the channel.
        if _still_leaks(news_html):
            logger.error("news still cites intake after purge — publishing brand-only fallback")
            news_html = f"<b>{_esc(BRAND)}</b>"
        if _still_leaks(analysis):
            logger.error("analysis still cites intake after purge — stripping again")
            analysis = _purge_intake_html(analysis, result)
            if _still_leaks(analysis):
                score = _truth_score(result.verdict)
                label = LABEL_FA.get(result.verdict.label, result.verdict.label)
                ruling = _esc(
                    _typography_plain(
                        result.verdict.verdict_fa or result.verdict.summary_fa
                    )
                )
                analysis = (
                    f"<b>{_esc(BRAND)}</b>\n"
                    f"<b>تحلیل</b> {_fa_digits(score)}/۱۰۰ · {_esc(label)}\n\n"
                    f"<blockquote expandable>{ruling}</blockquote>"
                )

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
                )
                anchor_id = self._message_id(main_resp)
                if not fits_caption:
                    text_resp = self._send_full_news_text(
                        chat_id,
                        news_html,
                        reply_to_message_id=anchor_id,
                    )
                    if text_resp is not None:
                        main_resp = main_resp
            except Exception:
                logger.exception("Photo publish failed; falling back to full text")
                main_resp = self._send_full_news_text(
                    chat_id, news_html
                ) or self.send_message(
                    chat_id, news_html[:MESSAGE_LIMIT], disable_preview=True
                )
                anchor_id = self._message_id(main_resp)
        else:
            main_resp = self._send_full_news_text(
                chat_id, news_html
            ) or self.send_message(
                chat_id, news_html[:MESSAGE_LIMIT], disable_preview=True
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
