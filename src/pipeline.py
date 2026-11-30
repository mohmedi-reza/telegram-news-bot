from __future__ import annotations

import logging

from src.ai.analyzer import AIAnalyzer
from src.config import Settings, SourceConfig, load_sources
from src.models import AnalysisResult, NewsPost
from src.queue_store import QueueStore
from src.sources.telegram_web import fetch_latest_posts
from src.storage import StateStore
from src.telegram.publisher import TelegramClient

logger = logging.getLogger(__name__)

PUBLISHABLE = {"verified", "likely_true"}


def analyze_post(
    post: NewsPost,
    *,
    settings: Settings,
    analyzer: AIAnalyzer,
) -> AnalysisResult:
    plan, evidence, queries, planner_model = analyzer.plan_and_gather(post)
    verdict, checker_model = analyzer.analyze(post, evidence, plan=plan)
    should_publish = (
        verdict.label in PUBLISHABLE
        and max(verdict.confidence, verdict.score) >= settings.min_confidence
    )
    return AnalysisResult(
        post=post,
        evidence=evidence,
        verdict=verdict,
        model_used=f"{planner_model}|{checker_model}",
        should_publish=should_publish,
        search_queries=queries,
        core_claim_en=plan.core_claim_en,
        claim_atoms=plan.claim_atoms,
    )


def _should_defer_decision(
    result: AnalysisResult,
    *,
    settings: Settings,
    attempts: int,
) -> bool:
    """
    Keep weak/uncertain items in the queue instead of finalizing too early.
    Only defer unverified/opinion with thin evidence; clear falsehoods finalize.
    """
    if result.should_publish:
        return False
    max_retries = max(1, int(settings.max_evidence_retries))
    if attempts >= max_retries:
        return False
    label = result.verdict.label
    if label in {"false", "likely_false"}:
        return False
    min_ev = max(1, int(settings.min_evidence_for_final))
    if len(result.evidence) < min_ev and label in {"unverified", "opinion"}:
        return True
    if len(result.evidence) < 2 and max(result.verdict.score, result.verdict.confidence) < settings.min_confidence:
        return True
    return False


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

    for source in load_sources():
        if not source.enabled or source.type != "telegram_web":
            continue
        posts = fetch_latest_posts(source.handle, source_id=source.id, pages=pages)
        # Oldest first into queue so FIFO resolve matches chronology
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
            result = analyze_post(post, settings=settings, analyzer=analyzer)
            results.append(result)

            status = "published" if result.should_publish else f"skipped:{result.verdict.label}"
            if dry_run:
                status = f"dry_run:{status}"
                logger.info(
                    "[dry-run] %s score=%s label=%s evidence=%s",
                    post.url,
                    result.verdict.score,
                    result.verdict.label,
                    len(result.evidence),
                )
                continue

            # Thin evidence → wait and retry later (do NOT spam admin / finalize)
            if _should_defer_decision(result, settings=settings, attempts=attempts):
                reason = (
                    f"deferred:thin_evidence evid={len(result.evidence)} "
                    f"score={result.verdict.score} attempt={attempts + 1}"
                )
                logger.info("Deferring decision (will retry): %s — %s", post.url, reason)
                queue.mark_failed(key, reason)
                continue

            if result.should_publish:
                if tg is None:
                    raise RuntimeError("TELEGRAM_BOT_TOKEN و DEST_CHANNEL برای انتشار لازم است.")
                tg.publish_verdict(result)
                logger.info("Published %s", post.url)
                if tg:
                    tg.notify_admin_published(result)
            else:
                # Final reject after enough evidence/retries — silent (no admin spam)
                logger.info(
                    "Final skip %s (%s / score=%s evid=%s)",
                    post.url,
                    result.verdict.label,
                    result.verdict.score,
                    len(result.evidence),
                )
                if tg:
                    tg.notify_admin_result(result)

            store.mark(
                post.source_id,
                post.post_id,
                status=status,
                confidence=result.verdict.confidence,
            )
            queue.mark_done(key, result_status=status)
            if not result.should_publish:
                try:
                    from src.subscribers import ArchiveStore

                    ArchiveStore().add(result)
                except Exception:
                    logger.exception("DB analysis save failed for %s", post.url)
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
