from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import Settings, add_telegram_source, load_sources
from src.pipeline import bootstrap_seen, run_once
from src.telegram.publisher import TelegramClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("newsbot")


def cmd_once(args: argparse.Namespace) -> int:
    settings = Settings()
    results = run_once(
        settings,
        pages=args.pages,
        dry_run=args.dry_run,
        limit=args.limit,
    )
    print(f"Processed: {len(results)}")
    for r in results:
        print(
            f"- {r.post.url} => {r.verdict.label} ({r.verdict.confidence}%) "
            f"publish={r.should_publish}"
        )
    return 0


def cmd_loop(args: argparse.Namespace) -> int:
    settings = Settings()
    interval = args.interval or settings.poll_interval_seconds
    logger.info("Starting poll loop every %ss", interval)
    while True:
        try:
            run_once(settings, pages=args.pages, dry_run=args.dry_run, limit=args.limit)
        except Exception:
            logger.exception("Poll cycle failed")
        time.sleep(interval)


def cmd_bootstrap(_: argparse.Namespace) -> int:
    n = bootstrap_seen(pages=2)
    print(f"Marked {n} existing posts as seen.")
    return 0


def cmd_add_source(args: argparse.Namespace) -> int:
    item = add_telegram_source(args.handle, source_id=args.id)
    print(f"Added/enabled source: {item.id} (@{item.handle})")
    return 0


def cmd_list_sources(_: argparse.Namespace) -> int:
    for s in load_sources():
        flag = "ON" if s.enabled else "OFF"
        print(f"[{flag}] {s.id}  @{s.handle}  ({s.type})")
    return 0


def cmd_admin_bot(_: argparse.Namespace) -> int:
    """Simple long-poll admin bot: /addsource @channel /sources /run"""
    settings = Settings()
    if not settings.telegram_bot_token:
        raise SystemExit("TELEGRAM_BOT_TOKEN لازم است.")
    tg = TelegramClient(settings)
    offset = 0
    logger.info("Admin bot listening for commands...")
    print("Commands: /addsource @handle | /sources | /run | /bootstrap")

    while True:
        with __import__("httpx").Client(timeout=40.0) as client:
            resp = client.get(
                f"{tg.base}/getUpdates",
                params={"timeout": 25, "offset": offset},
            )
            data = resp.json()
        if not data.get("ok"):
            time.sleep(2)
            continue

        for update in data.get("result", []):
            offset = update["update_id"] + 1
            message = update.get("message") or update.get("channel_post")
            if not message:
                continue
            chat_id = str(message["chat"]["id"])
            text = (message.get("text") or "").strip()
            if settings.admin_chat_id and chat_id != str(settings.admin_chat_id):
                continue
            if not text.startswith("/"):
                continue

            try:
                reply = _handle_admin_command(text, settings)
            except Exception as exc:  # noqa: BLE001
                reply = f"خطا: {exc}"
            tg.send_message(chat_id, reply)
        time.sleep(0.3)


def _handle_admin_command(text: str, settings: Settings) -> str:
    parts = text.split()
    cmd = parts[0].split("@")[0].lower()

    if cmd == "/addsource":
        if len(parts) < 2:
            return "مثال: /addsource MILITARYTODAYIR"
        item = add_telegram_source(parts[1])
        return f"منبع اضافه شد: @{item.handle} (id={item.id})"

    if cmd == "/sources":
        lines = []
        for s in load_sources():
            flag = "✅" if s.enabled else "⏸"
            lines.append(f"{flag} {s.id} — @{s.handle}")
        return "منابع:\n" + ("\n".join(lines) if lines else "خالی")

    if cmd == "/run":
        results = run_once(settings, pages=1, dry_run=False, limit=5)
        if not results:
            return "خبر جدیدی نبود."
        lines = [
            f"{r.verdict.label} {r.verdict.confidence}% — {r.post.url}"
            for r in results
        ]
        return "نتیجه اجرا:\n" + "\n".join(lines)

    if cmd == "/bootstrap":
        n = bootstrap_seen(pages=2)
        return f"{n} پست فعلی به‌عنوان دیده‌شده علامت خورد."

    if cmd == "/help":
        return (
            "دستورات:\n"
            "/addsource @channel — افزودن منبع\n"
            "/sources — لیست منابع\n"
            "/run — یک دور بررسی\n"
            "/bootstrap — علامت‌زدن اخبار قدیمی"
        )

    return "دستور ناشناخته. /help را بزن."


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Free Telegram news fact-check bot")
    sub = parser.add_subparsers(dest="command", required=True)

    once = sub.add_parser("once", help="یک دور بررسی منابع")
    once.add_argument("--pages", type=int, default=1)
    once.add_argument("--limit", type=int, default=None)
    once.add_argument("--dry-run", action="store_true")
    once.set_defaults(func=cmd_once)

    loop = sub.add_parser("loop", help="حلقه مداوم بررسی")
    loop.add_argument("--pages", type=int, default=1)
    loop.add_argument("--limit", type=int, default=None)
    loop.add_argument("--interval", type=int, default=None)
    loop.add_argument("--dry-run", action="store_true")
    loop.set_defaults(func=cmd_loop)

    boot = sub.add_parser("bootstrap", help="اخبار فعلی را بدون تحلیل علامت بزن")
    boot.set_defaults(func=cmd_bootstrap)

    add = sub.add_parser("add-source", help="افزودن کانال عمومی")
    add.add_argument("handle")
    add.add_argument("--id", default=None)
    add.set_defaults(func=cmd_add_source)

    lst = sub.add_parser("list-sources", help="لیست منابع")
    lst.set_defaults(func=cmd_list_sources)

    admin = sub.add_parser("admin-bot", help="ربات ادمین برای مدیریت منابع")
    admin.set_defaults(func=cmd_admin_bot)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    raise SystemExit(args.func(args))


if __name__ == "__main__":
    main()
