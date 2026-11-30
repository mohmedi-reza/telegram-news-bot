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
from src.pipeline import bootstrap_seen, ingest_new_posts, resolve_queue, run_once
from src.queue_store import QueueStore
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
    q = QueueStore().stats()
    print(f"Processed: {len(results)} | queue pending={q['pending']} failed={q['failed']}")
    for r in results:
        print(
            f"- {r.post.url} => {r.verdict.label} "
            f"score={r.verdict.score} publish={r.should_publish}"
        )
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    n = ingest_new_posts(pages=args.pages)
    q = QueueStore().stats()
    print(f"Queued new: {n} | pending={q['pending']} failed={q['failed']} done={q['done']}")
    return 0


def cmd_resolve(args: argparse.Namespace) -> int:
    if args.reopen_failed:
        n = QueueStore().reopen_failed()
        print(f"Reopened failed → pending: {n}")
    settings = Settings()
    results = resolve_queue(
        settings,
        limit=args.limit,
        dry_run=args.dry_run,
        require_ai=True,
    )
    q = QueueStore().stats()
    print(f"Resolved: {len(results)} | pending={q['pending']} failed={q['failed']}")
    for r in results:
        print(
            f"- {r.post.url} => {r.verdict.label} "
            f"score={r.verdict.score} publish={r.should_publish}"
        )
    return 0


def cmd_queue(args: argparse.Namespace) -> int:
    store = QueueStore()
    stats = store.stats()
    print(
        f"queue total={stats['total']} pending={stats['pending']} "
        f"failed={stats['failed']} done={stats['done']}"
    )
    for line in store.summary_lines(limit=args.limit):
        print(line)
    return 0


def cmd_loop(args: argparse.Namespace) -> int:
    settings = Settings()
    interval = args.interval or settings.poll_interval_seconds
    logger.info("Starting poll loop every %ss (ingest + resolve queue)", interval)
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
    settings = Settings()
    if not settings.telegram_bot_token:
        raise SystemExit("TELEGRAM_BOT_TOKEN لازم است.")
    tg = TelegramClient(settings)
    offset = 0
    logger.info("Admin bot listening for commands...")
    print("Commands: /addsource /sources /run /ingest /resolve /queue /bootstrap")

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

    if cmd == "/ingest":
        n = ingest_new_posts(settings, pages=1)
        q = QueueStore().stats()
        return f"صف: +{n} جدید | pending={q['pending']} failed={q['failed']}"

    if cmd == "/resolve":
        QueueStore().reopen_failed()
        results = resolve_queue(settings, limit=5, dry_run=False)
        q = QueueStore().stats()
        if not results:
            return f"چیزی resolve نشد. pending={q['pending']} failed={q['failed']}"
        lines = [
            f"{r.verdict.label} {r.verdict.score} — {r.post.url}"
            for r in results
        ]
        return "Resolve:\n" + "\n".join(lines) + f"\n\npending={q['pending']} failed={q['failed']}"

    if cmd == "/queue":
        q = QueueStore()
        stats = q.stats()
        head = (
            f"صف: pending={stats['pending']} failed={stats['failed']} "
            f"done={stats['done']}"
        )
        lines = q.summary_lines(limit=10)
        return head + ("\n" + "\n".join(lines) if lines else "\n(خالی)")

    if cmd == "/run":
        results = run_once(settings, pages=1, dry_run=False, limit=5)
        q = QueueStore().stats()
        if not results:
            return f"خبر جدیدی resolve نشد. pending={q['pending']} failed={q['failed']}"
        lines = [
            f"{r.verdict.label} {r.verdict.score} — {r.post.url}"
            for r in results
        ]
        return "نتیجه:\n" + "\n".join(lines)

    if cmd == "/bootstrap":
        n = bootstrap_seen(pages=2)
        return f"{n} پست فعلی به‌عنوان دیده‌شده علامت خورد."

    if cmd == "/help":
        return (
            "دستورات:\n"
            "/addsource @channel\n"
            "/sources\n"
            "/ingest — فقط صف‌کردن خبر جدید\n"
            "/resolve — پردازش صف با توکن فعلی\n"
            "/queue — وضعیت صف\n"
            "/run — ingest + resolve\n"
            "/bootstrap"
        )

    return "دستور ناشناخته. /help را بزن."


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Free Telegram news fact-check bot")
    sub = parser.add_subparsers(dest="command", required=True)

    once = sub.add_parser("once", help="ingest منابع + resolve صف")
    once.add_argument("--pages", type=int, default=1)
    once.add_argument("--limit", type=int, default=None)
    once.add_argument("--dry-run", action="store_true")
    once.set_defaults(func=cmd_once)

    ingest = sub.add_parser("ingest", help="فقط خبرهای جدید را به صف دائمی اضافه کن")
    ingest.add_argument("--pages", type=int, default=1)
    ingest.set_defaults(func=cmd_ingest)

    resolve = sub.add_parser("resolve", help="صف pending/failed را با توکن فعلی پردازش کن")
    resolve.add_argument("--limit", type=int, default=None)
    resolve.add_argument("--dry-run", action="store_true")
    resolve.add_argument(
        "--reopen-failed",
        action="store_true",
        help="failed را دوباره pending کن قبل از resolve",
    )
    resolve.set_defaults(func=cmd_resolve)

    queue = sub.add_parser("queue", help="وضعیت صف دائمی")
    queue.add_argument("--limit", type=int, default=30)
    queue.set_defaults(func=cmd_queue)

    loop = sub.add_parser("loop", help="حلقه مداوم ingest+resolve")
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

    admin = sub.add_parser("admin-bot", help="ربات ادمین برای مدیریت منابع و صف")
    admin.set_defaults(func=cmd_admin_bot)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    raise SystemExit(args.func(args))


if __name__ == "__main__":
    main()
