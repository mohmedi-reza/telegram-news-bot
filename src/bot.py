from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from src.config import Settings, add_telegram_source, load_sources
from src.pipeline import (
    analyze_recent_posts,
    bootstrap_seen,
    ingest_new_posts,
    resolve_queue,
    run_once,
)
from src.queue_store import QueueStore
from src.subscribers import ArchiveStore, SubscriberStore
from src.telegram.publisher import TelegramClient

logger = logging.getLogger(__name__)

WELCOME = (
    "سلام، به <b>Trust News</b> خوش آمدی 👋\n\n"
    "اینجا خبرهای منابع را راستی‌آزمایی می‌کنیم و نتیجهٔ بررسی‌شده را می‌فرستیم.\n"
    "برای داشبورد تنش: /situation\n\n"
    "چی می‌خوای؟"
)

CB_NEW = "pref:new_only"
CB_HIST = "pref:with_history"


def _start_keyboard() -> dict:
    return {
        "inline_keyboard": [
            [{"text": "فقط خبرهای جدید", "callback_data": CB_NEW}],
            [{"text": "خبرهای قبلی هم ببینم", "callback_data": CB_HIST}],
        ]
    }


class TrustNewsBot:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        self.tg = TelegramClient(self.settings)
        self.subs = SubscriberStore()
        self.archive = ArchiveStore()

    def send_welcome(self, chat_id: str) -> None:
        self.tg.send_message(
            chat_id,
            WELCOME,
            disable_preview=True,
            reply_markup=_start_keyboard(),
        )

    def send_situation_link(self, chat_id: str) -> None:
        deep = self.tg.situation_deep_link()
        https = self.tg.situation_https_url()
        url = deep or https
        if not url:
            self.tg.send_message(
                chat_id,
                "Situation Board هنوز پیکربندی نشده.\n"
                "ادمین باید <code>MINIAPP_URL</code> را بگذارد و در BotFather "
                "با <code>/newapp</code> مینی‌اپ را ثبت کند "
                "(مثلاً <code>t.me/trust_news_bot/situation</code>).",
                disable_preview=True,
            )
            return
        # Prefer deep link so Telegram opens it as Mini App (web_app ok in private chats)
        rows: list[list[dict]] = []
        if https and chat_id and not str(chat_id).startswith("@"):
            rows.append(
                [{"text": "باز کردن Situation Board", "web_app": {"url": https}}]
            )
        rows.append([{"text": "لینک Situation Board", "url": url}])
        self.tg.send_message(
            chat_id,
            "📊 <b>Situation Board</b>\n"
            "شاخص تنش، بازیگران، پیوندها و تایم‌لاین از روی خبرهای راستی‌آزمایی‌شده:",
            disable_preview=True,
            reply_markup={"inline_keyboard": rows},
        )

    def send_archived(self, chat_id: str, *, limit: int = 3) -> int:
        items = self.archive.latest(limit=limit)
        if not items:
            return 0
        for item in items:
            caption = item.get("caption_html") or ""
            analysis = item.get("analysis_html") or ""
            image_url = item.get("image_url")
            try:
                if image_url:
                    main = self.tg.send_photo_url(chat_id, image_url, caption)
                else:
                    main = self.tg.send_message(chat_id, caption, disable_preview=True)
                mid = None
                try:
                    mid = int(main["result"]["message_id"])
                except Exception:
                    mid = None
                if analysis:
                    self.tg.send_message(
                        chat_id,
                        analysis,
                        disable_preview=True,
                        reply_to_message_id=mid,
                    )
            except Exception:
                logger.exception("Failed sending archived item to %s", chat_id)
            time.sleep(0.35)
        return len(items)

    def load_and_send_previous(self, chat_id: str, *, limit: int = 3) -> int:
        """
        Really load previous source news: live fact-check newest posts, archive, deliver.
        Falls back to archive-only if AI fails mid-way but archive has items.
        """
        # Fast path: if we already have enough archived analyses, send those first
        archived = self.archive.latest(limit=limit)
        if len(archived) >= limit:
            self.tg.send_message(
                chat_id,
                f"آخرین <b>{limit}</b> خبر بررسی‌شده از آرشیو:",
                disable_preview=True,
            )
            return self.send_archived(chat_id, limit=limit)

        self.tg.send_message(
            chat_id,
            "دارم خبرهای اخیر منابع را می‌گیرم و <b>واقعی</b> راستی‌آزمایی می‌کنم…\n"
            "این کار ممکن است چند دقیقه طول بکشد.",
            disable_preview=True,
        )

        try:
            results = analyze_recent_posts(self.settings, limit=limit, pages=1)
        except Exception as exc:
            logger.exception("Live history backfill failed")
            if archived:
                self.tg.send_message(
                    chat_id,
                    "تحلیل زنده فعلاً ممکن نبود؛ آرشیو موجود را می‌فرستم.",
                    disable_preview=True,
                )
                return self.send_archived(chat_id, limit=limit)
            self.tg.send_message(
                chat_id,
                f"نتوانستم خبرهای قبلی را الان بررسی کنم.\n<code>{exc}</code>\n"
                "بعداً دوباره /start بزن یا صبر کن تا توکن آزاد شود.",
                disable_preview=True,
            )
            return 0

        if not results:
            if archived:
                return self.send_archived(chat_id, limit=limit)
            self.tg.send_message(
                chat_id,
                "خبری از منابع پیدا نشد.",
                disable_preview=True,
            )
            return 0

        self.tg.send_message(
            chat_id,
            f"<b>{len(results)}</b> خبر اخیر بررسی شد — الان می‌فرستم:",
            disable_preview=True,
        )

        sent = 0
        for result in results:
            try:
                # Analysis already persisted in analyze_recent_posts → SQLite
                self.tg.deliver_to_chat(chat_id, result)
                sent += 1
            except Exception:
                logger.exception("Deliver history failed for %s", result.post.url)
            time.sleep(0.5)

        self.tg.send_message(
            chat_id,
            "تمام ✅ از این به بعد خبرهای جدید را هم می‌گیری.",
            disable_preview=True,
        )
        return sent

    def handle_callback(self, callback: dict[str, Any]) -> None:
        data = callback.get("data") or ""
        cq_id = callback.get("id")
        message = callback.get("message") or {}
        chat = message.get("chat") or {}
        chat_id = str(chat.get("id") or "")
        from_user = callback.get("from") or {}
        name = (from_user.get("first_name") or "").strip()

        if cq_id:
            try:
                self.tg._request(
                    "answerCallbackQuery",
                    data={
                        "callback_query_id": cq_id,
                        "text": "باشه، شروع می‌کنم…",
                        "show_alert": False,
                    },
                )
            except Exception:
                pass

        if not chat_id or data not in {CB_NEW, CB_HIST}:
            return

        if data == CB_NEW:
            self.subs.upsert(chat_id, preference="new_only", name=name)
            self.tg.send_message(
                chat_id,
                "باشه ✅\nاز این به بعد فقط <b>خبرهای جدید</b> بررسی‌شده را می‌گیری.",
                disable_preview=True,
            )
            return

        self.subs.upsert(chat_id, preference="with_history", name=name)
        self.tg.send_message(
            chat_id,
            "باشه ✅\nالان خبرهای قبلی را <b>واقعی</b> از منابع لود و بررسی می‌کنم.",
            disable_preview=True,
        )
        self.load_and_send_previous(chat_id, limit=3)

    def handle_message(self, message: dict[str, Any]) -> None:
        chat = message.get("chat") or {}
        chat_id = str(chat.get("id") or "")
        text = (message.get("text") or "").strip()
        if not chat_id or not text:
            return

        if text.startswith("/start"):
            self.send_welcome(chat_id)
            return

        if text.startswith("/situation") or text.startswith("/board"):
            self.send_situation_link(chat_id)
            return

        admin = str(self.settings.admin_chat_id or "")
        if admin and chat_id != admin:
            if text.startswith("/"):
                self.tg.send_message(
                    chat_id,
                    "برای شروع دوباره /start را بزن.\nبرای Situation Board: /situation",
                    disable_preview=True,
                )
            return

        if not text.startswith("/"):
            return

        try:
            reply = self._admin_command(text)
        except Exception as exc:  # noqa: BLE001
            reply = f"خطا: {exc}"
        self.tg.send_message(chat_id, reply, disable_preview=True)

    def _admin_command(self, text: str) -> str:
        parts = text.split()
        cmd = parts[0].split("@")[0].lower()

        if cmd == "/addsource":
            if len(parts) < 2:
                return "مثال: /addsource MILITARYTODAYIR"
            item = add_telegram_source(parts[1])
            return f"منبع اضافه شد: @{item.handle}"

        if cmd == "/sources":
            lines = [
                f"{'✅' if s.enabled else '⏸'} {s.id} — @{s.handle}"
                for s in load_sources()
            ]
            return "منابع:\n" + ("\n".join(lines) if lines else "خالی")

        if cmd == "/ingest":
            n = ingest_new_posts(self.settings, pages=1)
            q = QueueStore().stats()
            return f"صف: +{n} | pending={q['pending']} failed={q['failed']}"

        if cmd == "/resolve":
            QueueStore().reopen_failed()
            results = resolve_queue(self.settings, limit=5, dry_run=False)
            q = QueueStore().stats()
            if not results:
                return f"چیزی resolve نشد. pending={q['pending']} failed={q['failed']}"
            lines = [f"{r.verdict.label} {r.verdict.score} — {r.post.url}" for r in results]
            return "Resolve:\n" + "\n".join(lines)

        if cmd == "/queue":
            q = QueueStore()
            stats = q.stats()
            head = f"صف: pending={stats['pending']} failed={stats['failed']} done={stats['done']}"
            lines = q.summary_lines(limit=8)
            return head + ("\n" + "\n".join(lines) if lines else "\n(خالی)")

        if cmd == "/run":
            results = run_once(self.settings, pages=1, dry_run=False, limit=5)
            q = QueueStore().stats()
            if not results:
                return f"resolve نشد. pending={q['pending']} failed={q['failed']}"
            return "نتیجه:\n" + "\n".join(
                f"{r.verdict.label} {r.verdict.score} — {r.post.url}" for r in results
            )

        if cmd == "/history":
            n = self.load_and_send_previous(str(self.settings.admin_chat_id), limit=3)
            return f"history sent={n}"

        if cmd == "/bootstrap":
            n = bootstrap_seen(pages=2)
            return f"{n} پست فعلی دیده‌شده شد."

        if cmd == "/keys":
            s = self.settings
            return (
                f"کلیدها: groq={len(s.groq_key_list)} "
                f"gemini={len(s.gemini_key_list)} openrouter={len(s.openrouter_key_list)}"
            )

        if cmd == "/situation" or cmd == "/board":
            self.send_situation_link(str(self.settings.admin_chat_id))
            return "لینک Situation Board ارسال شد."

        if cmd == "/help":
            return (
                "کاربر:\n/start\n/situation\n\n"
                "ادمین:\n/addsource /sources /ingest /resolve /queue /run "
                "/history /bootstrap /keys /situation"
            )

        return "دستور ناشناخته. /help یا /start"

    def run_polling(self) -> None:
        if not self.settings.telegram_bot_token:
            raise SystemExit("TELEGRAM_BOT_TOKEN لازم است.")
        offset = 0
        logger.info("Trust News bot polling…")
        print("Bot is running. Open Telegram and tap /start")
        while True:
            try:
                with httpx.Client(timeout=40.0) as client:
                    resp = client.get(
                        f"{self.tg.base}/getUpdates",
                        params={"timeout": 25, "offset": offset},
                    )
                    data = resp.json()
            except Exception:
                logger.exception("getUpdates failed")
                time.sleep(2)
                continue

            if not data.get("ok"):
                time.sleep(2)
                continue

            for update in data.get("result", []):
                offset = update["update_id"] + 1
                try:
                    if "callback_query" in update:
                        self.handle_callback(update["callback_query"])
                    elif "message" in update:
                        self.handle_message(update["message"])
                except Exception:
                    logger.exception("Update handling failed")
            time.sleep(0.2)
