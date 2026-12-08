from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from src.config import Settings, add_telegram_source, load_sources
from src.pipeline import bootstrap_seen, ingest_new_posts, resolve_queue, run_once
from src.queue_store import QueueStore
from src.telegram.publisher import TelegramClient

logger = logging.getLogger(__name__)

BAND_FA = {
    "calm": "آرام",
    "watch": "تحت‌نظر",
    "elevated": "تنش",
    "critical": "بحرانی",
}
STANCE_FA = {
    "negative": "منفی 🔴",
    "positive": "مثبت 🟢",
    "mixed": "زرد 🟡",
    "neutral": "خنثی ⚪",
}

WELCOME = (
    "سلام، به <b>Trust News</b> خوش آمدی 👋\n\n"
    "این بات <b>خبر نمی‌فرستد</b> — خبرها فقط در کانال "
    "<b>@trust_news_military</b> منتشر می‌شوند.\n\n"
    "اینجا می‌توانی وضعیت لحظه‌ای Situation Board را ببینی:\n"
    "/status — شاخص تنش\n"
    "/actors — بازیگران داغ\n"
    "/relations — روابط کشورها\n"
    "/briefing — تحلیل ۲۴ ساعت\n"
    "/situation — باز کردن مینی‌اپ\n"
    "/help — راهنما"
)


class TrustNewsBot:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        self.tg = TelegramClient(self.settings)

    def _situation_kb(self) -> dict | None:
        https = self.tg.situation_https_url()
        deep = self.tg.situation_deep_link()
        rows: list[list[dict]] = []
        if https:
            rows.append([{"text": "Open App", "web_app": {"url": https}}])
        if deep:
            rows.append([{"text": "لینک مینی‌اپ", "url": deep}])
        return {"inline_keyboard": rows} if rows else None

    def ensure_open_app_menu(self, chat_id: str | None = None) -> None:
        """Keep Open App as the button beside the compose field."""
        try:
            https = self.tg.situation_https_url()
            if not https:
                return
            data: dict[str, Any] = {
                "menu_button": {
                    "type": "web_app",
                    "text": "Open App",
                    "web_app": {"url": https},
                }
            }
            if chat_id:
                data["chat_id"] = chat_id
            self.tg._request("setChatMenuButton", data=data)
        except Exception:
            logger.exception("ensure_open_app_menu failed")

    def send_welcome(self, chat_id: str) -> None:
        self.ensure_open_app_menu(chat_id)
        self.tg.send_message(
            chat_id,
            WELCOME,
            disable_preview=True,
            reply_markup=self._situation_kb(),
        )

    def send_situation_link(self, chat_id: str) -> None:
        deep = self.tg.situation_deep_link()
        https = self.tg.situation_https_url()
        url = deep or https
        if not url:
            self.tg.send_message(
                chat_id,
                "Situation Board هنوز پیکربندی نشده.\n"
                "ادمین باید <code>MINIAPP_URL</code> و Mini App در BotFather را تنظیم کند.",
                disable_preview=True,
            )
            return
        self.tg.send_message(
            chat_id,
            "📊 <b>Situation Board</b>\n"
            "گراف تنش، روابط کشورها و تحلیل زنده:",
            disable_preview=True,
            reply_markup=self._situation_kb(),
        )

    def _load_report(self, *, days: int = 7) -> dict[str, Any]:
        from src.situation.engine import build_situation_report

        return build_situation_report(days=days)

    def send_status(self, chat_id: str) -> None:
        try:
            r = self._load_report(days=7)
        except Exception as exc:
            logger.exception("status failed")
            self.tg.send_message(chat_id, f"وضعیت الان در دسترس نیست.\n<code>{exc}</code>")
            return
        pct = round(float(r.get("escalation_pct") or 0))
        band = str(r.get("band") or "watch")
        band_fa = r.get("band_fa") or BAND_FA.get(band, band)
        idx_conf = r.get("index_confidence")
        comps = r.get("tension_components") or {}
        cov = r.get("window_coverage") or {}
        stats = (r.get("graph") or {}).get("stats") or {}
        actors = len(r.get("actors") or [])
        edges = len((r.get("graph") or {}).get("edges") or [])
        sample_n = comps.get("sample_size") or r.get("sample_size") or 0
        conf_line = (
            f"اطمینان شاخص: {int(idx_conf)}٪ · نمونه {sample_n}\n"
            if idx_conf is not None
            else ""
        )
        cover_line = ""
        if cov.get("partial") and cov.get("coverage_days") is not None:
            cover_line = (
                f"پوشش داده: ~{round(float(cov['coverage_days']))} روز "
                f"(بازهٔ درخواستی ۷ روز)\n"
            )
        text = (
            f"<b>وضعیت · ۷ روز</b>\n"
            f"تنش: <b>{pct}</b>/۱۰۰ · {BAND_FA.get(band, band)}\n"
            f"{band_fa}\n"
            f"{conf_line}"
            f"{cover_line}"
            f"بازیگران: {actors} · روابط: {edges}\n"
            f"سیناپس: {stats.get('synapses') or 0}"
        )
        self.tg.send_message(
            chat_id, text, disable_preview=True, reply_markup=self._situation_kb()
        )

    def send_actors(self, chat_id: str) -> None:
        try:
            r = self._load_report(days=7)
        except Exception as exc:
            self.tg.send_message(chat_id, f"بازیگران در دسترس نیست.\n<code>{exc}</code>")
            return
        actors = list(r.get("actors") or [])[:12]
        if not actors:
            self.tg.send_message(chat_id, "در این بازه بازیگر برجسته‌ای نیست.")
            return
        lines = ["<b>بازیگران داغ</b>"]
        for a in actors:
            heat = round(float(a.get("heat") or 0))
            mentions = int(a.get("mentions") or 0)
            title = a.get("title_fa") or a.get("id")
            lines.append(f"• <b>{title}</b> — حرارت {heat} · {mentions} خبر")
        self.tg.send_message(
            chat_id,
            "\n".join(lines),
            disable_preview=True,
            reply_markup=self._situation_kb(),
        )

    def send_relations(self, chat_id: str) -> None:
        try:
            r = self._load_report(days=7)
        except Exception as exc:
            self.tg.send_message(chat_id, f"روابط در دسترس نیست.\n<code>{exc}</code>")
            return
        rels = list(r.get("relations") or [])[:10]
        if not rels:
            # fall back to graph edges
            rels = []
            for e in ((r.get("graph") or {}).get("edges") or [])[:10]:
                rels.append(
                    {
                        "a_fa": e.get("source_fa"),
                        "b_fa": e.get("target_fa"),
                        "stance": e.get("stance"),
                        "score": e.get("relation_score"),
                        "tension": e.get("tension"),
                    }
                )
        if not rels:
            self.tg.send_message(chat_id, "رابطهٔ برجسته‌ای نیست.")
            return
        lines = ["<b>روابط کشورها</b>", "🔴 منفی · 🟢 مثبت · 🟡 زرد · ⚪ خنثی", ""]
        for x in rels:
            stance = STANCE_FA.get(str(x.get("stance") or ""), str(x.get("stance") or "—"))
            score = x.get("score")
            if score is None:
                score = x.get("relation_score")
            tension = x.get("tension")
            a = x.get("a_fa") or x.get("a") or "?"
            b = x.get("b_fa") or x.get("b") or "?"
            extra = []
            if score is not None:
                extra.append(f"امتیاز {round(float(score))}")
            if tension is not None:
                extra.append(f"تنش {round(float(tension))}")
            tail = " · ".join(extra)
            lines.append(f"• <b>{a}</b> ↔ <b>{b}</b>\n  {stance}" + (f" · {tail}" if tail else ""))
        self.tg.send_message(
            chat_id,
            "\n".join(lines),
            disable_preview=True,
            reply_markup=self._situation_kb(),
        )

    def send_briefing(self, chat_id: str) -> None:
        try:
            from src.situation.briefing import latest_briefing

            b = latest_briefing()
            if not b:
                r = self._load_report(days=7)
                b = r.get("briefing")
        except Exception as exc:
            self.tg.send_message(chat_id, f"تحلیل در دسترس نیست.\n<code>{exc}</code>")
            return
        if not b:
            self.tg.send_message(
                chat_id,
                "هنوز briefing روزانه ساخته نشده. از /status استفاده کن.",
                disable_preview=True,
            )
            return
        headline = b.get("headline_fa") or "—"
        narrative = (b.get("narrative_fa") or "")[:900]
        risk = (b.get("risk_outlook_fa") or "")[:400]
        shifts = b.get("shifts_fa") or []
        links = b.get("hot_links_fa") or []
        lines = [
            "<b>تحلیل ۲۴ ساعت</b>",
            f"<b>{headline}</b>",
            "",
            narrative,
        ]
        if shifts:
            lines += ["", "<b>تغییرهای مهم</b>"]
            for s in shifts[:5]:
                lines.append(f"• {s}")
        if links:
            lines += ["", "<b>روابط مهم</b>"]
            for s in links[:5]:
                lines.append(f"• {s}")
        if risk:
            lines += ["", f"<b>ریسک</b>\n{risk}"]
        text = "\n".join(lines).strip()
        if len(text) > 3900:
            text = text[:3899] + "…"
        self.tg.send_message(
            chat_id, text, disable_preview=True, reply_markup=self._situation_kb()
        )

    def handle_callback(self, callback: dict[str, Any]) -> None:
        # Legacy news-preference callbacks — redirect to Situation commands
        cq_id = callback.get("id")
        message = callback.get("message") or {}
        chat = message.get("chat") or {}
        chat_id = str(chat.get("id") or "")
        if cq_id:
            try:
                self.tg._request(
                    "answerCallbackQuery",
                    data={
                        "callback_query_id": cq_id,
                        "text": "خبر فقط در کانال است",
                        "show_alert": False,
                    },
                )
            except Exception:
                pass
        if chat_id:
            self.tg.send_message(
                chat_id,
                "خبر به کاربر فرستاده نمی‌شود.\n"
                "از /status /actors /relations /briefing یا /situation استفاده کن.",
                disable_preview=True,
                reply_markup=self._situation_kb(),
            )

    def handle_message(self, message: dict[str, Any]) -> None:
        chat = message.get("chat") or {}
        chat_id = str(chat.get("id") or "")
        text = (message.get("text") or "").strip()
        if not chat_id or not text:
            return

        # Strip @bot suffix from commands
        cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""

        if cmd == "/start":
            self.send_welcome(chat_id)
            return
        if cmd in {"/situation", "/board", "/app"}:
            self.send_situation_link(chat_id)
            return
        if cmd in {"/status", "/tension"}:
            self.send_status(chat_id)
            return
        if cmd == "/actors":
            self.send_actors(chat_id)
            return
        if cmd in {"/relations", "/links"}:
            self.send_relations(chat_id)
            return
        if cmd in {"/briefing", "/brief"}:
            self.send_briefing(chat_id)
            return
        if cmd == "/help":
            self.tg.send_message(
                chat_id,
                "دستورات کاربر:\n"
                "/start /status /actors /relations /briefing /situation\n\n"
                "خبرها فقط در کانال @trust_news_military هستند.",
                disable_preview=True,
                reply_markup=self._situation_kb(),
            )
            return

        admin = str(self.settings.admin_chat_id or "")
        if admin and chat_id != admin:
            if text.startswith("/"):
                self.tg.send_message(
                    chat_id,
                    "دستور ناشناخته. /help را بزن.",
                    disable_preview=True,
                )
            return

        if not text.startswith("/"):
            return

        try:
            reply = self._admin_command(text)
        except Exception as exc:  # noqa: BLE001
            reply = f"خطا: {exc}"
        if reply:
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

        if cmd == "/bootstrap":
            n = bootstrap_seen(pages=2)
            return f"{n} پست فعلی دیده‌شده شد."

        if cmd == "/keys":
            s = self.settings
            return (
                f"کلیدها: groq={len(s.groq_key_list)} "
                f"gemini={len(s.gemini_key_list)} openrouter={len(s.openrouter_key_list)}"
            )

        if cmd == "/publishboard":
            report = self.tg.publish_situation_board_post()
            return f"board post: {report}"

        if cmd == "/help":
            return (
                "کاربر:\n/start /status /actors /relations /briefing /situation\n\n"
                "ادمین:\n/addsource /sources /ingest /resolve /queue /run "
                "/bootstrap /keys /publishboard"
            )

        return "دستور ناشناخته. /help"

    def sync_commands(self) -> None:
        """Register slash commands + show menu button beside the compose field."""
        try:
            self.tg._request(
                "setMyCommands",
                data={
                    "commands": [
                        {"command": "start", "description": "شروع و راهنما"},
                        {"command": "status", "description": "شاخص تنش"},
                        {"command": "actors", "description": "بازیگران داغ"},
                        {"command": "relations", "description": "روابط کشورها"},
                        {"command": "briefing", "description": "تحلیل ۲۴ ساعت"},
                        {"command": "situation", "description": "باز کردن مینی‌اپ"},
                        {"command": "help", "description": "لیست دستورات"},
                    ]
                },
            )
            # Open App beside compose; slash commands still work via / menu
            self.tg.set_chat_menu_button()
        except Exception:
            logger.exception("setMyCommands / menu button failed")

    def run_polling(self) -> None:
        if not self.settings.telegram_bot_token:
            raise SystemExit("TELEGRAM_BOT_TOKEN لازم است.")
        self.sync_commands()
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
