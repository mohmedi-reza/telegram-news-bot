"""
Backfill person entities from archived analyses.

1) Alias match against gazetteer (cheap)
2) Batch LLM extraction over summaries (discovers new humans)
3) Link analysis_people + fetch Wikimedia avatars
"""

from __future__ import annotations

import logging
import re
from typing import Any

from src.ai.client import LLMClient
from src.ai.planner import _as_people_list
from src.config import Settings
from src.db import get_db
from src.situation.people import (
    ensure_people_schema,
    link_analysis_people,
    load_people_map,
    match_people,
    register_people_from_analysis,
)

logger = logging.getLogger(__name__)

EXTRACT_SYSTEM = """You extract REAL individual humans mentioned in news blurbs.
Return compact JSON only. No markdown.
Rules:
- Name must appear verbatim in the blurb. Never invent a person for an unnamed office.
- Skip countries, armies, parties, companies, weapons, and anonymous roles
  (e.g. "مقامات ایرانی", "تحلیلگران", "نخست‌وزیر عراق" without a personal name).
- role_fa = concrete title from the text when available.
"""


def _load_analysis_rows(*, limit: int | None = None) -> list[dict[str, Any]]:
    sql = """
      SELECT a.id AS analysis_id,
             COALESCE(a.summary_fa, '') AS summary_fa,
             COALESCE(a.context_fa, '') AS context_fa,
             COALESCE(a.rewritten_fa, '') AS rewritten_fa,
             COALESCE(p.text, '') AS text
      FROM analyses a
      JOIN posts p ON p.id = a.post_id
      ORDER BY a.id ASC
    """
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    db = get_db()
    with db.connect() as conn:
        rows = conn.execute(sql).fetchall()
    return [dict(r) for r in rows]


def _blob(row: dict[str, Any], *, short: bool = False) -> str:
    parts = [
        row.get("summary_fa") or "",
        row.get("context_fa") or "",
    ]
    if not short:
        parts.append(row.get("rewritten_fa") or "")
        text = row.get("text") or ""
        if text:
            parts.append(text[:500])
    blob = re.sub(r"\s+", " ", " ".join(parts)).strip()
    return blob[:1200] if short else blob[:2000]


def backfill_alias_links(*, limit: int | None = None) -> dict[str, int]:
    """Match gazetteer aliases into every analysis and persist links."""
    ensure_people_schema()
    catalog = load_people_map()
    rows = _load_analysis_rows(limit=limit)
    linked = 0
    people_hit: set[str] = set()
    for row in rows:
        aid = int(row["analysis_id"])
        hits = match_people(_blob(row), catalog)
        if not hits:
            continue
        link_analysis_people(aid, hits)
        linked += 1
        people_hit.update(hits)
    return {
        "analyses": len(rows),
        "analyses_linked": linked,
        "unique_people": len(people_hit),
    }


def _extract_batch(
    items: list[tuple[int, str]],
    *,
    client: LLMClient,
) -> dict[int, list[dict[str, Any]]]:
    """One LLM call for a small batch of analysis blurbs."""
    if not items:
        return {}
    blocks = []
    for aid, text in items:
        blocks.append(f"[id={aid}]\n{text}")
    user = f"""For each news blurb below, list real people mentioned.

Blurbs:
{chr(10).join(blocks)}

Return JSON:
{{
  "items": [
    {{
      "id": 123,
      "people": [
        {{
          "name_fa": "Persian name if known",
          "name_en": "Latin name",
          "country": "usa|iran|israel|russia|...",
          "role_fa": "short role"
        }}
      ]
    }}
  ]
}}
Max 6 people per blurb. Empty people array if none.
"""
    data, _model = client.chat_json(
        system=EXTRACT_SYSTEM,
        user=user,
        temperature=0.0,
        max_tokens=1400,
    )
    out: dict[int, list[dict[str, Any]]] = {}
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        try:
            aid = int(item.get("id"))
        except Exception:
            continue
        people = _as_people_list(item.get("people"), limit=6)
        out[aid] = [p.model_dump() for p in people]
    return out


def backfill_llm_discover(
    *,
    settings: Settings | None = None,
    batch_size: int = 8,
    limit: int | None = None,
    only_unlinked: bool = True,
) -> dict[str, Any]:
    """Discover people with batched LLM calls and register+link them."""
    settings = settings or Settings()
    if not settings.has_ai:
        raise RuntimeError("کلید AI لازم است برای استخراج اشخاص.")

    ensure_people_schema()
    rows = _load_analysis_rows(limit=limit)
    db = get_db()
    linked_ids: set[int] = set()
    if only_unlinked:
        with db.connect() as conn:
            linked_ids = {
                int(r["analysis_id"])
                for r in conn.execute(
                    "SELECT DISTINCT analysis_id FROM analysis_people"
                ).fetchall()
            }

    targets = []
    for row in rows:
        aid = int(row["analysis_id"])
        if only_unlinked and aid in linked_ids:
            continue
        text = _blob(row, short=True)
        if len(text) < 30:
            continue
        targets.append((aid, text, row))

    client = LLMClient(settings)
    discovered = 0
    linked = 0
    batches = 0
    errors = 0
    new_people: set[str] = set()

    for i in range(0, len(targets), max(1, batch_size)):
        chunk = targets[i : i + batch_size]
        batch_items = [(aid, text) for aid, text, _ in chunk]
        try:
            extracted = _extract_batch(batch_items, client=client)
            batches += 1
        except Exception:
            logger.exception("people backfill batch failed at offset %s", i)
            errors += 1
            continue

        row_by_id = {aid: row for aid, _text, row in chunk}
        for aid, people in extracted.items():
            row = row_by_id.get(aid)
            blob = _blob(row) if row else ""
            before = set(load_people_map().keys())
            ids = register_people_from_analysis(aid, people, text=blob)
            if ids:
                linked += 1
            after = set(load_people_map().keys())
            gained = after - before
            if gained:
                discovered += len(gained)
                new_people.update(gained)
            elif people:
                # people may have merged into existing ids
                discovered += 0

        # Also alias-match rows in this chunk even if LLM returned empty
        catalog = load_people_map()
        for aid, _text, row in chunk:
            hits = match_people(_blob(row), catalog)
            if hits:
                link_analysis_people(aid, hits)

    return {
        "targets": len(targets),
        "batches": batches,
        "errors": errors,
        "analyses_linked": linked,
        "new_people_estimate": discovered,
        "new_people_ids": sorted(new_people)[:40],
        "registry_size": len(load_people_map()),
    }


def backfill_people(
    *,
    settings: Settings | None = None,
    batch_size: int = 8,
    limit: int | None = None,
    skip_llm: bool = False,
    fetch_avatars: bool = True,
    avatar_limit: int = 40,
) -> dict[str, Any]:
    """Full pipeline: seed refresh → alias links → LLM discover → avatars."""
    ensure_people_schema()  # refreshes seed rows/aliases
    alias_stats = backfill_alias_links(limit=limit)
    llm_stats: dict[str, Any] = {"skipped": True}
    if not skip_llm:
        llm_stats = backfill_llm_discover(
            settings=settings,
            batch_size=batch_size,
            limit=limit,
            only_unlinked=True,
        )
        # Second alias pass after discoveries added new aliases
        alias_stats2 = backfill_alias_links(limit=limit)
    else:
        alias_stats2 = alias_stats

    avatar_stats: dict[str, Any] = {}
    if fetch_avatars:
        from src.situation.people_photos import ensure_avatar, refresh_missing_avatars
        from src.situation.people import people_needing_avatar

        # New people have avatar_source NULL
        pending = people_needing_avatar(limit=avatar_limit)
        ok = fail = 0
        for person in pending:
            url = ensure_avatar(person, force=False)
            if url:
                ok += 1
            else:
                fail += 1
        avatar_stats = {
            "pending_tried": len(pending),
            "ok": ok,
            "fail": fail,
            **refresh_missing_avatars(limit=avatar_limit),
        }

    catalog = load_people_map()
    db = get_db()
    with db.connect() as conn:
        n_links = conn.execute("SELECT COUNT(*) AS c FROM analysis_people").fetchone()["c"]
        n_analyses_linked = conn.execute(
            "SELECT COUNT(DISTINCT analysis_id) AS c FROM analysis_people"
        ).fetchone()["c"]
        n_analyses = conn.execute("SELECT COUNT(*) AS c FROM analyses").fetchone()["c"]

    return {
        "alias_pass_1": alias_stats,
        "llm": llm_stats,
        "alias_pass_2": alias_stats2,
        "avatars": avatar_stats,
        "registry_size": len(catalog),
        "discovered_count": sum(1 for p in catalog.values() if p.get("source") == "discovered"),
        "analyses_total": n_analyses,
        "analyses_with_people": n_analyses_linked,
        "links_total": n_links,
    }
