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


def cmd_triage(args: argparse.Namespace) -> int:
    """Dry-run the zero-cost claimability gate on text or stdin."""
    from src.triage import triage_text

    text = args.text
    if not text:
        text = sys.stdin.read()
    r = triage_text(text)
    decision = "ANALYZE" if r.worth_analyze else "SKIP"
    print(f"{decision}  category={r.category}  score={r.score}/100")
    print("reasons:", " | ".join(r.reasons) or "(none)")
    print("signals:", r.signals)
    return 0 if r.worth_analyze else 2


def cmd_bot(_: argparse.Namespace) -> int:
    """User bot: Situation Board commands only (no news DMs). Channel publish untouched."""
    from src.bot import TrustNewsBot

    TrustNewsBot(Settings()).run_polling()
    return 0


def cmd_setup_channel(_: argparse.Namespace) -> int:
    """Verify DEST_CHANNEL admin rights, refresh description, print comment/reaction checklist."""
    settings = Settings()
    if not settings.has_telegram:
        print("TELEGRAM_BOT_TOKEN و DEST_CHANNEL لازم است.")
        return 1
    tg = TelegramClient(settings)
    report = tg.setup_dest_channel()
    print(f"channel: @{report.get('username')} ({report.get('channel_id')})")
    print(f"title: {report.get('title')} (updated={report.get('title_updated')})")
    print(f"public: {report.get('public_url')}")
    print(f"invite: {report.get('invite_link')}")
    print(f"miniapp: {report.get('miniapp_url')}")
    print(f"bot: @{report.get('bot')} status={report.get('bot_status')} can_post={report.get('can_post')}")
    print(f"description_updated: {report.get('description_updated')}")
    print(f"description:\n{report.get('description')}\n")
    print(f"bot_profile: {report.get('bot_profile')}")
    print(f"discussion_linked: {report.get('discussion_linked')} linked_chat_id={report.get('linked_chat_id')}")
    print(f"reactions_enabled: {report.get('reactions_enabled')} raw={report.get('available_reactions')}")
    print(f"free_features: {report.get('free_features')}")
    print()
    print("چک‌لیست دستی در تلگرام (یک‌بار برای گزینه‌هایی که Bot API نمی‌تواند):")
    print(f"- Reactions: {report.get('reactions_ui_hint')}")
    if not report.get("discussion_linked"):
        print(f"- Comments:  {report.get('comments_ui_hint')}")
        print("\n⚠️  گروه بحث هنوز وصل نیست — دکمه Comments زیر پست‌ها ظاهر نمی‌شود.")
    elif not report.get("reactions_enabled"):
        print("\n⚠️  ری‌اکشن هنوز خاموش است — از Manage channel → Reactions روشن کن.")
    return 0


def cmd_briefing(args: argparse.Namespace) -> int:
    """Generate or show the 24h AI situation briefing."""
    from src.situation.briefing import generate_daily_briefing, latest_briefing

    if args.show:
        b = latest_briefing()
        if not b:
            print("briefing: none")
            return 1
        print(f"#{b['id']} conf={b.get('confidence')} {b.get('created_at')}")
        print(b.get("headline_fa"))
        print(b.get("narrative_fa"))
        return 0

    b = generate_daily_briefing(Settings(), force=args.force)
    print(
        f"briefing #{b['id']} cached={b.get('cached')} "
        f"conf={b.get('confidence')} model={b.get('model_used')}"
    )
    print(b.get("headline_fa"))
    return 0


def cmd_publish_board(_: argparse.Namespace) -> int:
    """Post + pin Situation Board entry in DEST_CHANNEL and set bot menu."""
    settings = Settings()
    if not settings.has_telegram:
        print("TELEGRAM_BOT_TOKEN و DEST_CHANNEL لازم است.")
        return 1
    if not settings.miniapp_url:
        print("هشدار: MINIAPP_URL خالی است — دکمه ممکن است کار نکند.")
    tg = TelegramClient(settings)
    report = tg.publish_situation_board_post()
    print(report)
    return 0


def cmd_serve_miniapp(args: argparse.Namespace) -> int:
    """Serve Trust News Situation Mini App (FastAPI + static UI)."""
    try:
        import uvicorn
    except ImportError as exc:
        raise SystemExit(
            "fastapi/uvicorn نصب نیست. اجرا کن: pip install fastapi uvicorn"
        ) from exc

    host = args.host
    port = args.port
    print(f"Situation Mini App → http://{host}:{port}")
    print("برای تلگرام باید HTTPS عمومی باشد (Cloudflare Tunnel / ngrok / VPS).")
    uvicorn.run(
        "src.miniapp.server:app",
        host=host,
        port=port,
        reload=args.reload,
    )
    return 0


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

    triage = sub.add_parser(
        "triage",
        help="تست gate قبل از AI: آیا متن ارزش راستی‌آزمایی دارد؟",
    )
    triage.add_argument("text", nargs="?", default=None, help="متن پست (یا stdin)")
    triage.set_defaults(func=cmd_triage)

    bot = sub.add_parser("bot", help="ربات تلگرام: /start خوش‌آمد + انتخاب خبر جدید/قبلی")
    bot.set_defaults(func=cmd_bot)

    admin = sub.add_parser("admin-bot", help="alias برای bot")
    admin.set_defaults(func=cmd_bot)

    setup = sub.add_parser(
        "setup-channel",
        help="تنظیم/بررسی کانال مقصد (ادمین، توضیح، چک‌لیست کامنت و ری‌اکشن)",
    )
    setup.set_defaults(func=cmd_setup_channel)

    mini = sub.add_parser(
        "serve-miniapp",
        help="Situation Board Mini App (FastAPI + UI)",
    )
    mini.add_argument("--host", default="0.0.0.0")
    mini.add_argument("--port", type=int, default=8080)
    mini.add_argument("--reload", action="store_true")
    mini.set_defaults(func=cmd_serve_miniapp)

    brief = sub.add_parser("briefing", help="تحلیل AI روزانه Situation Board")
    brief.add_argument("--force", action="store_true")
    brief.add_argument("--show", action="store_true")
    brief.set_defaults(func=cmd_briefing)

    board = sub.add_parser(
        "publish-board",
        help="پست پین Situation Board در کانال + Menu Button",
    )
    board.set_defaults(func=cmd_publish_board)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    raise SystemExit(args.func(args))


if __name__ == "__main__":
    main()
