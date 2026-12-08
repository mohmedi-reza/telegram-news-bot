from __future__ import annotations

import logging

from src.ai.analyzer import AIAnalyzer
from src.config import Settings, SourceConfig, load_sources
from src.models import AnalysisResult, NewsPost
from src.queue_store import QueueStore
from src.sources.telegram_web import fetch_latest_posts
from src.storage import StateStore
from src.telegram.publisher import TelegramClient
from src.triage import TriageResult, triage_text

logger = logging.getLogger(__name__)


def triage_post(post: NewsPost) -> TriageResult:
    """Cheap schema gate: skip satire/opinion before any AI/search spend."""
    return triage_text(post.text)


def analyze_post(
    post: NewsPost,
    *,
    settings: Settings,
    analyzer: AIAnalyzer,
) -> AnalysisResult:
    # Primary: Groq browser_search on the claim itself (AI chooses queries).
    # Fallback inside analyzer: planner + DuckDuckGo cards.
    plan, evidence, queries, verdict, model_used = analyzer.analyze_post_full(post)
    from src.models import PersonMention

    people = [
        PersonMention(
            name_fa=p.name_fa,
            name_en=p.name_en,
            country=p.country,
            role_fa=p.role_fa,
        )
        for p in (plan.people or [])
    ]
    return AnalysisResult(
        post=post,
        evidence=evidence,
        verdict=verdict,
        model_used=model_used,
        should_publish=True,
        search_queries=queries,
        core_claim_en=plan.core_claim_en,
        claim_atoms=plan.claim_atoms,
        people=people,
    )


def retriage_false_skips(*, limit: int = 100) -> int:
    """
    Re-open posts previously skipped as satire/soft that triage would now accept
    (e.g. attributed quotes with decorative 😂).
    Skip posts that already have a saved analysis (already published manually).
    """
    from src.db import get_db

    db = get_db()
    queue = QueueStore()
    reopened = 0
    for post in db.list_skipped_posts(
        categories=("satire_commentary", "pure_opinion", "unknown"),
        limit=limit,
        max_age_hours=36,
    ):
        gate = triage_post(post)
        if not gate.worth_analyze:
            continue
        # Already fact-checked → mark published, don't flood the channel again
        with db.connect() as conn:
            row = conn.execute(
                "SELECT id FROM posts WHERE source_id=? AND post_id=?",
                (post.source_id, post.post_id),
            ).fetchone()
            if row:
                has_a = conn.execute(
                    "SELECT 1 FROM analyses WHERE post_id=? LIMIT 1",
                    (row["id"],),
                ).fetchone()
                if has_a:
                    StateStore().mark(
                        post.source_id,
                        post.post_id,
                        status="published",
                        confidence=None,
                    )
                    queue.mark_done(
                        f"{post.source_id}:{post.post_id}",
                        result_status="published",
                    )
                    continue
        if queue.reopen_post(post.source_id, post.post_id):
            reopened += 1
            logger.info(
                "Retriage reopen %s → %s (%s)",
                post.url,
                gate.category,
                gate.score,
            )
    return reopened


def ingest_new_posts(
    settings: Settings | None = None,
    *,
    pages: int = 1,
) -> int:
    """Fetch sources and put every unseen post into the persistent queue."""
    settings = settings or Settings()
    store = StateStore()
    queue = QueueStore()
    added = 0

    # Heal stuck statuses before deciding what's "seen"
    healed = queue.heal_status_desync()
    if any(healed.values()):
        logger.info("Healed status desync: %s", healed)

    for source in load_sources():
        if not source.enabled or source.type != "telegram_web":
            continue
        posts = fetch_latest_posts(source.handle, source_id=source.id, pages=pages)
        # Keep chronological enqueue; resolve prefers newest
        posts = sorted(posts, key=lambda p: p.post_id)
        newish = [p for p in posts if not store.seen(p.source_id, p.post_id)]
        logger.info(
            "Ingest @%s: fetched=%s unseen=%s",
            source.handle,
            len(posts),
            len(newish),
        )
        for post in newish:
            if queue.enqueue(post):
                added += 1
                logger.info("Queued %s", post.url)
    # Also reopen false satire skips under new triage rules
    added += retriage_false_skips(limit=80)
    return added


def resolve_queue(
    settings: Settings | None = None,
    *,
    limit: int | None = None,
    dry_run: bool = False,
    require_ai: bool = True,
) -> list[AnalysisResult]:
    """
    Process pending/failed queue items.
    On token/search/publish failure the item stays in queue as failed for later retry.
    """
    settings = settings or Settings()
    if require_ai and not settings.has_ai:
        raise RuntimeError(
            "کلید AI نیست — صف دست‌نخورده می‌ماند. بعد از شارژ توکن: python -m src.main resolve"
        )

    store = StateStore()
    queue = QueueStore()
    analyzer = AIAnalyzer(settings)
    tg = TelegramClient(settings) if settings.has_telegram else None

    results: list[AnalysisResult] = []
    batch = queue.get_open(limit=limit)
    logger.info("Resolve queue: %s open item(s)", len(batch))

    for key, post, meta in batch:
        # Skip if somehow already marked processed (e.g. bootstrap race)
        if store.seen(post.source_id, post.post_id):
            queue.mark_done(key, result_status="already_processed")
            continue

        attempts = int(meta.get("attempts") or 0)
        try:
            gate = triage_post(post)
            if not gate.worth_analyze:
                status = gate.status_tag
                logger.info(
                    "Triage skip %s category=%s claimability=%s reasons=%s",
                    post.url,
                    gate.category,
                    gate.score,
                    " | ".join(gate.reasons),
                )
                if dry_run:
                    continue
                store.mark(
                    post.source_id,
                    post.post_id,
                    status=status,
                    confidence=0,
                )
                queue.mark_done(key, result_status=status)
                if tg and settings.notify_admin_skips:
                    tg.notify_admin(
                        f"<b>Trust News</b> — رد triage (بدون AI)\n"
                        f"<code>{post.url}</code>\n"
                        f"{gate.category} · {gate.score}/100\n"
                        f"{' · '.join(gate.reasons)}"
                    )
                continue

            result = analyze_post(post, settings=settings, analyzer=analyzer)
            results.append(result)

            status = "published"
            if dry_run:
                status = f"dry_run:{result.verdict.label}"
                logger.info(
                    "[dry-run] %s score=%s label=%s evidence=%s",
                    post.url,
                    result.verdict.score,
                    result.verdict.label,
                    len(result.evidence),
                )
                continue

            if tg is None:
                raise RuntimeError("TELEGRAM_BOT_TOKEN و DEST_CHANNEL برای انتشار لازم است.")
            tg.publish_verdict(result)
            try:
                from src.db import get_db

                get_db().save_analysis(result)
            except Exception:
                logger.exception("save_analysis failed (non-fatal)")
            logger.info(
                "Published %s (%s / score=%s)",
                post.url,
                result.verdict.label,
                result.verdict.score,
            )

            # Always terminal "published" so ingest won't re-queue
            store.mark(
                post.source_id,
                post.post_id,
                status=status,
                confidence=result.verdict.confidence,
            )
            queue.mark_done(key, result_status=status)
        except Exception as exc:
            logger.exception("Queue item failed (will retry later): %s", post.url)
            if not dry_run:
                queue.mark_failed(key, str(exc))
                if tg and attempts + 1 >= int(settings.max_evidence_retries):
                    tg.notify_admin(
                        f"<b>Trust News</b> — خطای فنی صف (بعد از چند تلاش)\n"
                        f"<code>{post.url}</code>\n{exc}"
                    )

    queue.prune_done(keep=300)
    return results


def run_once(
    settings: Settings | None = None,
    *,
    pages: int = 1,
    dry_run: bool = False,
    limit: int | None = None,
) -> list[AnalysisResult]:
    """Ingest new source posts into the durable queue, then resolve what we can."""
    settings = settings or Settings()
    added = ingest_new_posts(settings, pages=pages)
    logger.info("Ingested %s new queue item(s)", added)

    # Re-open deferred/failed items every cycle so gaps heal automatically
    reopened = QueueStore().reopen_failed()
    if reopened:
        logger.info("Reopened %s failed/deferred queue item(s)", reopened)

    # Even without AI we still ingest; resolve only if AI is configured
    if not settings.has_ai:
        logger.warning("No AI key — queue filled but not resolved")
        return []

    return resolve_queue(settings, limit=limit, dry_run=dry_run, require_ai=True)


def analyze_recent_posts(
    settings: Settings | None = None,
    *,
    limit: int = 3,
    pages: int = 1,
) -> list[AnalysisResult]:
    """
    Fact-check the newest posts from enabled sources (for /start history).
    Does not require them to be unseen — used to really load previous news.
    """
    settings = settings or Settings()
    if not settings.has_ai:
        raise RuntimeError("کلید AI لازم است.")

    analyzer = AIAnalyzer(settings)
    store = StateStore()
    collected: list[NewsPost] = []
    for source in load_sources():
        if not source.enabled or source.type != "telegram_web":
            continue
        posts = fetch_latest_posts(source.handle, source_id=source.id, pages=pages)
        collected.extend(posts)

    # Newest first, unique by source:post
    seen_keys: set[str] = set()
    ordered: list[NewsPost] = []
    for post in sorted(collected, key=lambda p: p.post_id, reverse=True):
        k = f"{post.source_id}:{post.post_id}"
        if k in seen_keys:
            continue
        seen_keys.add(k)
        ordered.append(post)
        if len(ordered) >= limit:
            break

    results: list[AnalysisResult] = []
    for post in ordered:
        try:
            gate = triage_post(post)
            if not gate.worth_analyze:
                logger.info(
                    "History triage skip %s category=%s score=%s",
                    post.url,
                    gate.category,
                    gate.score,
                )
                if not store.seen(post.source_id, post.post_id):
                    store.mark(
                        post.source_id,
                        post.post_id,
                        status=gate.status_tag,
                        confidence=0,
                    )
                continue
            result = analyze_post(post, settings=settings, analyzer=analyzer)
            results.append(result)
            # Mark seen so the durable queue won't re-treat as brand-new flood
            if not store.seen(post.source_id, post.post_id):
                store.mark(
                    post.source_id,
                    post.post_id,
                    status="history_backfill",
                    confidence=result.verdict.confidence,
                )
            try:
                from src.subscribers import ArchiveStore

                ArchiveStore().add(result)
            except Exception:
                logger.exception("DB history save failed for %s", post.url)
        except Exception:
            logger.exception("History analyze failed for %s", post.url)
    return results


def bootstrap_seen(settings: Settings | None = None, *, pages: int = 1) -> int:
    """Mark current posts as seen without analyzing (first-run safety)."""
    settings = settings or Settings()
    store = StateStore()
    from src.db import get_db

    db = get_db()
    count = 0
    for source in load_sources():
        if not source.enabled or source.type != "telegram_web":
            continue
        posts = fetch_latest_posts(source.handle, source_id=source.id, pages=pages)
        for post in posts:
            if not store.seen(post.source_id, post.post_id):
                db.upsert_post(post, status="bootstrap")
                store.mark(post.source_id, post.post_id, status="bootstrap")
                count += 1
    return count


def list_enabled_sources() -> list[SourceConfig]:
    return [s for s in load_sources() if s.enabled]
