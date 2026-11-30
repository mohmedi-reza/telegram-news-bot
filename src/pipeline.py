from __future__ import annotations

import logging

from src.ai.analyzer import AIAnalyzer
from src.config import Settings, SourceConfig, load_sources
from src.models import AnalysisResult
from src.sources.telegram_web import fetch_latest_posts
from src.storage import StateStore
from src.telegram.publisher import TelegramClient

logger = logging.getLogger(__name__)

PUBLISHABLE = {"verified", "likely_true"}


def analyze_post(
    post,
    *,
    settings: Settings,
    analyzer: AIAnalyzer,
) -> AnalysisResult:
    # 1) AI plans multilingual queries (low token) → 2) wide search → 3) scored fact-check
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


def run_once(
    settings: Settings | None = None,
    *,
    pages: int = 1,
    dry_run: bool = False,
    limit: int | None = None,
) -> list[AnalysisResult]:
    settings = settings or Settings()
    if not settings.has_ai:
        raise RuntimeError("حداقل یک کلید AI رایگان لازم است (GROQ / GEMINI / OPENROUTER).")

    store = StateStore()
    analyzer = AIAnalyzer(settings)
    tg = TelegramClient(settings) if settings.has_telegram else None
    sources = [s for s in load_sources() if s.enabled]
    if not sources:
        raise RuntimeError("هیچ منبع فعالی در sources.yaml نیست.")

    results: list[AnalysisResult] = []
    processed = 0

    for source in sources:
        if source.type != "telegram_web":
            logger.warning("Unsupported source type: %s", source.type)
            continue

        posts = fetch_latest_posts(source.handle, source_id=source.id, pages=pages)
        # Newest first so fresh news is checked before older backlog
        new_posts = sorted(
            (p for p in posts if not store.seen(p.source_id, p.post_id)),
            key=lambda p: p.post_id,
            reverse=True,
        )
        logger.info(
            "Source @%s: %s posts fetched, %s new",
            source.handle,
            len(posts),
            len(new_posts),
        )

        for post in new_posts:
            if limit is not None and processed >= limit:
                return results
            try:
                result = analyze_post(post, settings=settings, analyzer=analyzer)
                results.append(result)
                processed += 1

                status = "published" if result.should_publish else f"skipped:{result.verdict.label}"
                if dry_run:
                    status = f"dry_run:{status}"
                    logger.info(
                        "[dry-run] %s conf=%s label=%s",
                        post.url,
                        result.verdict.confidence,
                        result.verdict.label,
                    )
                elif result.should_publish:
                    if tg is None:
                        raise RuntimeError("TELEGRAM_BOT_TOKEN و DEST_CHANNEL برای انتشار لازم است.")
                    tg.publish_verdict(result)
                    logger.info("Published %s", post.url)
                else:
                    logger.info(
                        "Not publishing %s (%s / %s)",
                        post.url,
                        result.verdict.label,
                        result.verdict.confidence,
                    )
                    if tg:
                        tg.notify_admin_result(result)

                if not dry_run:
                    store.mark(
                        post.source_id,
                        post.post_id,
                        status=status,
                        confidence=result.verdict.confidence,
                    )
            except Exception:
                logger.exception("Failed processing %s", post.url)
                if not dry_run:
                    store.mark(post.source_id, post.post_id, status="error")

    return results


def bootstrap_seen(settings: Settings | None = None, *, pages: int = 1) -> int:
    """Mark current posts as seen without analyzing (first-run safety)."""
    settings = settings or Settings()
    store = StateStore()
    count = 0
    for source in load_sources():
        if not source.enabled or source.type != "telegram_web":
            continue
        posts = fetch_latest_posts(source.handle, source_id=source.id, pages=pages)
        for post in posts:
            if not store.seen(post.source_id, post.post_id):
                store.mark(post.source_id, post.post_id, status="bootstrap")
                count += 1
    return count


def list_enabled_sources() -> list[SourceConfig]:
    return [s for s in load_sources() if s.enabled]
