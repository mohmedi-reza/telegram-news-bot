from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from src.db import get_db

# graph import deferred inside build to avoid circular imports at module load

from src.situation.actors import (
    actors_public_schema,
    ensure_actor_schema,
    load_actors_map,
    match_actors,
    observe_actors,
)
from src.situation.people import (
    ensure_people_schema,
    link_analysis_people,
    linked_people_for_analyses,
    load_people_map,
    match_people,
    observe_people,
    people_public_schema,
)
from src.situation.relations import (
    aggregate_pair_stances,
    ensure_relation_schema,
    persist_analysis_relations,
    relations_public_schema,
    score_news_relations,
    stance_to_kind,
)
from src.situation.tension import (
    aggregate_escalation,
    level_from_tension,
    score_item_tension,
    signal_trust,
)
from src.situation.window import (
    coverage_stats,
    in_window as _ts_in_window,
    is_all_time,
    load_since_utc,
    parse_ts,
    utcnow,
    window_start_utc,
)

# Lazy back-compat for modules that still import ACTORS
def __getattr__(name: str):
    if name == "ACTORS":
        return load_actors_map()
    raise AttributeError(name)


def _utcnow() -> datetime:
    return utcnow()


def _parse_ts(raw: str | None) -> datetime | None:
    return parse_ts(raw)


def _blob(row: dict[str, Any]) -> str:
    """Full text for actor matching (post + analysis)."""
    parts = [
        row.get("text") or "",
        row.get("summary_fa") or "",
        row.get("verdict_fa") or "",
        row.get("context_fa") or "",
        row.get("rewritten_fa") or "",
        row.get("core_claim_en") or "",
    ]
    for key in (
        "correct_json",
        "incorrect_json",
        "unverified_json",
        "reasons_json",
        "claim_atoms_json",
    ):
        try:
            parts.extend(json.loads(row.get(key) or "[]"))
        except Exception:
            pass
    return "\n".join(str(p) for p in parts if p).lower()


def _claim_blob(row: dict[str, Any]) -> str:
    """
    Claim-focused text for tension scoring.

    Prefer summary / rewritten claim over the full analysis blob so phrases like
    «نباید حمله کند» inside long commentary don't inflate kinetic severity, and
    so evidence lists that repeat attack words don't double-count.
    """
    parts = [
        row.get("summary_fa") or "",
        row.get("rewritten_fa") or "",
        row.get("verdict_fa") or "",
        row.get("core_claim_en") or "",
        row.get("text") or "",
    ]
    # Keep short context only — long analysis often restates "حمله" hypothetically
    ctx = str(row.get("context_fa") or "").strip()
    if ctx and len(ctx) <= 420:
        parts.append(ctx)
    blob = "\n".join(str(p) for p in parts if p).strip()
    return blob.lower() if blob else _blob(row)


def _match_actors(text: str, actors: dict[str, dict[str, Any]] | None = None) -> list[str]:
    return match_actors(text, actors)


def _label_conf(label: str) -> float:
    return signal_trust(label=label, confidence=70)


def _item_tension(row: dict[str, Any], actors: list[str], text: str | None = None) -> dict[str, Any]:
    """Per-news tension breakdown (0-100). Truth score is not used as severity."""
    return score_item_tension(
        text=text if text is not None else _claim_blob(row),
        actors=actors,
        label=str(row.get("label") or ""),
        confidence=row.get("confidence"),
    )

def _score_actors_for_relations(
    claim_actors: list[str],
    blob_actors: list[str],
    claim_text: str,
) -> list[str]:
    """
    Prefer claim/summary actors for bilateral scores.

    Gap fix: when the claim is single-actor (or empty) but the same claim text
    still names another country, keep claim actors and only add blob actors
    that also literally match inside the claim text.
    Never pull evidence-only names that are absent from the claim.
    """
    from src.situation.actors import _alias_in_text
    from src.situation.relations import THEATER_ACTORS

    claim = [a for a in claim_actors if a and a not in THEATER_ACTORS]
    if len(claim) >= 2:
        return claim
    if not claim and blob_actors:
        return [a for a in blob_actors if a not in THEATER_ACTORS]

    t = (claim_text or "").lower()
    if not t:
        return claim
    out = list(claim)
    seen = set(out)
    catalog = load_actors_map()
    for aid in blob_actors:
        if aid in seen or aid in THEATER_ACTORS:
            continue
        meta = catalog.get(aid) or {}
        aliases = meta.get("aliases") or meta.get("keywords") or []
        if any(_alias_in_text(t, str(al)) for al in aliases if al):
            out.append(aid)
            seen.add(aid)
    return out


def _load_rows(*, days: int = 30, now: datetime | None = None) -> list[dict[str, Any]]:
    db = get_db()
    all_time = is_all_time(days)
    # Inclusive calendar lower bound (+1 day buffer already folded into helper)
    since = None if all_time else load_since_utc(days, buffer_days=0, now=now).isoformat()
    sql = """
            SELECT
              a.id AS analysis_id,
              a.label, a.confidence, a.score,
              a.verdict_fa, a.summary_fa, a.context_fa, a.rewritten_fa,
              a.correct_json, a.incorrect_json, a.unverified_json,
              a.reasons_json, a.claim_atoms_json, a.core_claim_en,
              a.caption_html, a.analysis_html, a.created_at,
              p.url AS post_url, p.text, p.source_handle, p.image_url
            FROM analyses a
            JOIN posts p ON p.id = a.post_id
            {where}
            ORDER BY a.created_at DESC
            """
    with db.connect() as conn:
        if all_time:
            rows = conn.execute(sql.format(where="")).fetchall()
        else:
            rows = conn.execute(
                sql.format(where="WHERE a.created_at >= ?"),
                (since,),
            ).fetchall()
        # If window is empty (new install), fall back to latest N
        if not rows:
            rows = conn.execute(
                """
                SELECT
                  a.id AS analysis_id,
                  a.label, a.confidence, a.score,
                  a.verdict_fa, a.summary_fa, a.context_fa, a.rewritten_fa,
                  a.correct_json, a.incorrect_json, a.unverified_json,
                  a.reasons_json, a.claim_atoms_json, a.core_claim_en,
                  a.caption_html, a.analysis_html, a.created_at,
                  p.url AS post_url, p.text, p.source_handle, p.image_url
                FROM analyses a
                JOIN posts p ON p.id = a.post_id
                ORDER BY a.created_at DESC
                LIMIT 40
                """
            ).fetchall()
    return [dict(r) for r in rows]


def _pick_timeline(items: list[dict[str, Any]], *, limit: int = 25) -> list[dict[str, Any]]:
    """Newest + high-tension mix so longer windows are not only 'today'."""
    if len(items) <= limit:
        return list(items)
    picked: list[dict[str, Any]] = []
    seen: set[Any] = set()
    recent_n = max(8, (limit * 3) // 5)
    for e in items:  # newest-first
        aid = e.get("analysis_id")
        if aid in seen:
            continue
        picked.append(e)
        seen.add(aid)
        if len(picked) >= recent_n:
            break
    for e in sorted(items, key=lambda x: -float(x.get("item_tension") or 0)):
        aid = e.get("analysis_id")
        if aid in seen:
            continue
        picked.append(e)
        seen.add(aid)
        if len(picked) >= limit:
            break
    picked.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    return picked


def build_situation_report(*, days: int = 14) -> dict[str, Any]:
    ensure_actor_schema()
    ensure_relation_schema()
    ensure_people_schema()
    actors_catalog = load_actors_map()
    people_catalog = load_people_map()
    all_time = is_all_time(days)
    days = 0 if all_time else max(1, int(days))
    now = _utcnow()
    window_start = window_start_utc(days, now=now)
    # Load from one calendar day before window start so boundary mornings are never missed
    # (all-time skips the lower bound entirely)
    rows = _load_rows(days=0 if all_time else days + 1, now=now)

    analysis_ids = [
        int(r["analysis_id"]) for r in rows if r.get("analysis_id") is not None
    ]
    linked_map = linked_people_for_analyses(analysis_ids)

    enriched = []
    actor_heat: dict[str, float] = defaultdict(float)
    actor_count: dict[str, int] = defaultdict(int)
    person_count: dict[str, int] = defaultdict(int)
    person_analysis_ids: dict[str, list[int]] = defaultdict(list)
    pair_weight: dict[tuple[str, str], float] = defaultdict(float)
    window_relation_rows: list[dict[str, Any]] = []
    window_tension_rows: list[dict[str, Any]] = []
    window_timestamps: list[datetime] = []
    for row in rows:
        ts = _parse_ts(row.get("created_at"))
        full_text = _blob(row)
        claim_text = _claim_blob(row)
        # Prefer claim/summary actors for bilateral scoring; full blob only fills gaps
        claim_actors = _match_actors(claim_text, actors_catalog)
        blob_actors = _match_actors(full_text, actors_catalog)
        actors = claim_actors or blob_actors
        score_actors = _score_actors_for_relations(
            claim_actors, blob_actors, claim_text
        )
        scored = _item_tension(row, actors, claim_text)
        tension = float(scored["item_tension"])
        conf = float(scored["trust"])
        pair_scores = score_news_relations(
            actors=score_actors,
            text=claim_text,
            item_tension=tension,
            label_conf=conf,
            label=str(row.get("label") or ""),
        )
        # Persist bilateral scores on the news schema
        try:
            persist_analysis_relations(
                int(row["analysis_id"]),
                pair_scores,
                created_at=str(row.get("created_at") or now.isoformat()),
            )
        except Exception:
            pass

        aid = int(row["analysis_id"])
        people_ids = list(linked_map.get(aid) or [])
        matched = match_people(claim_text or full_text, people_catalog)
        for pid in matched:
            if pid not in people_ids:
                people_ids.append(pid)
        if people_ids:
            try:
                link_analysis_people(aid, people_ids)
            except Exception:
                pass

        # Inclusive calendar window; missing timestamps are excluded
        in_window = _ts_in_window(ts, window_start, window_end=now)
        age_days = ((now - ts).total_seconds() / 86400.0) if ts is not None else None
        if in_window:
            assert age_days is not None and ts is not None
            window_timestamps.append(ts)
            window_tension_rows.append({**scored, "age_days": age_days})
            for a in actors:
                actor_heat[a] += tension
                actor_count[a] += 1
            for pid in people_ids:
                person_count[pid] += 1
                person_analysis_ids[pid].append(aid)
            for rel in pair_scores:
                pair = (rel["actor_a"], rel["actor_b"])
                pair_weight[pair] += abs(float(rel["score"])) + float(rel["tension"]) * 0.35
                window_relation_rows.append(
                    {**rel, "analysis_id": row.get("analysis_id")}
                )

        post_text = (row.get("text") or "").strip()
        summary_fa = (row.get("summary_fa") or row.get("verdict_fa") or "").strip()
        context_fa = (row.get("context_fa") or "").strip()
        enriched.append(
            {
                "analysis_id": row["analysis_id"],
                "created_at": row.get("created_at"),
                "label": row.get("label"),
                "score": row.get("score"),
                "confidence": row.get("confidence"),
                "summary_fa": summary_fa,
                "context_fa": context_fa,
                "text": post_text,
                "post_url": row.get("post_url"),
                "source_handle": row.get("source_handle"),
                "image_url": row.get("image_url"),
                "actors": actors,
                "people": people_ids,
                "escalation_terms": scored["escalation_terms"],
                "item_tension": scored["item_tension"],
                "age_days": round(age_days, 3) if age_days is not None else None,
                "tension_breakdown": {
                    "severity": scored["severity"],
                    "material": scored["material"],
                    "verbal": scored["verbal"],
                    "theater": scored["theater"],
                    "trust": scored["trust"],
                    "polarity": scored.get("polarity"),
                    "theater_tags": scored["theater_tags"],
                    "deescalation_hits": scored.get("deescalation_hits") or [],
                },
                "relations": pair_scores,
                "in_window": in_window,
            }
        )

    # Persist who appeared in this window (no double-count on every API hit)
    observe_actors(dict(actor_count))
    observe_people(dict(person_count))
    people_catalog = load_people_map()
    try:
        from src.situation.people_photos import ensure_avatars_for, ensure_roles_for

        # First pass: only people never looked up (avatar_source IS NULL)
        ensure_avatars_for(list(person_count.keys()), limit=10)
        # Fill empty/generic roles from Wikipedia backgrounds
        ensure_roles_for(list(person_count.keys()), limit=12)
        people_catalog = load_people_map()
        # Cheap retry: up to 3 window people stuck on generated / empty URL
        retry_ids = [
            pid
            for pid in person_count
            if not (people_catalog.get(pid) or {}).get("avatar_url")
        ]
        if retry_ids:
            ensure_avatars_for(retry_ids, limit=3, force=True)
            people_catalog = load_people_map()
    except Exception:
        pass
    pair_stances = aggregate_pair_stances(window_relation_rows)
    esc_window = float(days)
    if all_time:
        if window_timestamps:
            esc_window = max(
                1.0,
                (now - min(window_timestamps)).total_seconds() / 86400.0,
            )
        else:
            esc_window = 30.0
    escalation = aggregate_escalation(
        window_tension_rows, window_days=esc_window
    )
    escalation_pct = float(escalation["escalation_pct"])
    band = str(escalation["band"])
    band_fa = str(escalation["band_fa"])
    index_confidence = int(escalation["index_confidence"])
    tension_components = escalation["components"]
    methodology = escalation.get("methodology") or {}

    sample_size = len(window_tension_rows)
    window_coverage = coverage_stats(
        window_timestamps,
        days=days,
        now=now,
        window_start=window_start,
    )
    # Only actors that appeared in this window (auto from news)
    actors_out = []
    for aid, count in actor_count.items():
        meta = actors_catalog.get(aid) or {}
        heat = actor_heat.get(aid, 0.0)
        avg = (heat / count) if count else 0.0
        actors_out.append(
            {
                "id": aid,
                "title_fa": meta.get("title_fa") or aid,
                "title_en": meta.get("title_en") or "",
                "flag": meta.get("flag", ""),
                "flag_code": meta.get("flag_code", ""),
                "kind": meta.get("kind", "state"),
                "region": meta.get("region", "other"),
                "source": meta.get("source", "seed"),
                "mentions": count,
                "heat": round(avg, 1),
                "level": level_from_tension(avg),
            }
        )
    actors_out.sort(key=lambda x: (-x["heat"], -x["mentions"]))

    relations = []
    for key, agg in sorted(
        pair_stances.items(),
        key=lambda kv: (-abs(kv[1]["score"]), -kv[1]["tension"]),
    )[:18]:
        a, b = key
        relations.append(
            {
                "a": a,
                "b": b,
                "a_fa": (actors_catalog.get(a) or {}).get("title_fa", a),
                "b_fa": (actors_catalog.get(b) or {}).get("title_fa", b),
                "raw": round(pair_weight.get(key, 0), 1),
                "weight": abs(agg["score"]),
                "score": agg["score"],
                "tension": agg["tension"],
                "stance": agg["stance"],
                "color": agg["color"],
                "kind": stance_to_kind(agg["stance"]),
                "events": agg["events"],
                "polarity": agg["polarity"],
            }
        )
    if relations:
        mx = max(r["raw"] for r in relations) or 1.0
        for r in relations:
            r["weight"] = round(100.0 * r["raw"] / mx, 1)

    window_items = [e for e in enriched if e["in_window"]]
    timeline = _pick_timeline(window_items, limit=25)
    drivers = sorted(
        [e for e in window_items if e["actors"]],
        key=lambda x: -float(x.get("item_tension") or 0),
    )[:5]

    label_counts: dict[str, int] = defaultdict(int)
    for e in window_items:
        label_counts[str(e.get("label") or "unknown")] += 1

    hormuz_actor = next((a for a in actors_out if a["id"] == "hormuz"), None)
    hormuz_items = [e for e in window_items if "hormuz" in (e.get("actors") or [])]
    hormuz = {
        "mentions": (hormuz_actor or {}).get("mentions", 0),
        "heat": (hormuz_actor or {}).get("heat", 0),
        "level": (hormuz_actor or {}).get("level", "calm"),
        "summary_fa": (
            hormuz_items[0]["summary_fa"]
            if hormuz_items
            else "خبری دربارهٔ هرمز در این بازه نبود"
        ),
    }

    drivers_out = []
    for e in drivers:
        actor_names = [
            (actors_catalog.get(a) or {}).get("title_fa", a)
            for a in (e.get("actors") or [])
            if a in actors_catalog
        ]
        drivers_out.append(
            {
                "id": e.get("analysis_id"),
                "label_fa": (e.get("summary_fa") or "")[:120] or "بدون عنوان",
                "score": e.get("item_tension", 0),
                "level": level_from_tension(float(e.get("item_tension") or 0)),
                "actors_fa": actor_names,
                "count": 1,
                "post_url": e.get("post_url"),
                "created_at": e.get("created_at"),
            }
        )

    timeline_out = []
    for e in timeline:
        t = float(e.get("item_tension") or 0)
        timeline_out.append(
            {
                **e,
                "title": (e.get("summary_fa") or "")[:140] or "بدون عنوان",
                "ts": e.get("created_at"),
                "telegram_url": e.get("post_url"),
                "band": level_from_tension(t),
            }
        )

    # Full in-window feed for pair → news drill-down from the graph
    feed_out: list[dict[str, Any]] = []
    for e in enriched:
        if not e.get("in_window"):
            continue
        t = float(e.get("item_tension") or 0)
        rels = []
        for r in e.get("relations") or []:
            rels.append(
                {
                    "actor_a": r.get("actor_a"),
                    "actor_b": r.get("actor_b"),
                    "stance": r.get("stance"),
                    "color": r.get("color"),
                    "score": r.get("score"),
                    "kind": stance_to_kind(str(r.get("stance") or "neutral")),
                }
            )
        feed_out.append(
            {
                "analysis_id": e.get("analysis_id"),
                "title": (e.get("summary_fa") or "")[:160] or "بدون عنوان",
                "summary_fa": e.get("summary_fa") or "",
                "context_fa": e.get("context_fa") or "",
                "text": e.get("text") or "",
                "ts": e.get("created_at"),
                "telegram_url": e.get("post_url"),
                "band": level_from_tension(t),
                "item_tension": round(t, 1),
                "image_url": e.get("image_url"),
                "source_handle": e.get("source_handle"),
                "actors": list(e.get("actors") or []),
                "people": list(e.get("people") or []),
                "relations": rels,
                "label": e.get("label"),
                "confidence": e.get("confidence"),
            }
        )
    feed_out.sort(key=lambda x: str(x.get("ts") or ""))

    from src.situation.graph import build_neural_graph

    graph = build_neural_graph(
        enriched,
        actor_heat=dict(actor_heat),
        actor_count=dict(actor_count),
        actors_catalog=actors_catalog,
        pair_stances=pair_stances,
    )

    # Prefer neural edge strengths for the relations strip (many-to-many)
    neural_relations = []
    for e in graph.get("edges") or []:
        neural_relations.append(
            {
                "a": e["source"],
                "b": e["target"],
                "a_fa": e["source_fa"],
                "b_fa": e["target_fa"],
                "raw": e["weight"],
                "weight": e.get("strength", e.get("match", 0)),
                "match": e.get("match"),
                "kind": e.get("kind"),
                "mode": e.get("mode", "direct"),
                "stance": e.get("stance"),
                "color": e.get("color"),
                "score": e.get("relation_score"),
                "tension": e.get("tension"),
                "polarity": e.get("polarity"),
                "events": e.get("events"),
            }
        )
    if neural_relations:
        relations = neural_relations[:18]

    briefing_preview = None
    try:
        from src.situation.briefing import latest_briefing

        briefing_preview = latest_briefing()
        if briefing_preview:
            # Keep payload light for API clients
            briefing_preview = {
                k: briefing_preview[k]
                for k in (
                    "id",
                    "headline_fa",
                    "narrative_fa",
                    "shifts_fa",
                    "hot_links_fa",
                    "risk_outlook_fa",
                    "confidence",
                    "created_at",
                    "model_used",
                    "situation_snapshot",
                )
                if k in briefing_preview
            }
    except Exception:
        briefing_preview = None

    disclaimer = (
        "شاخص تنش Trust از شدت درگیری (Goldstein/CAMEO) × اعتماد (GDELT) "
        "و شیوع کنترل‌شده (ACLED √) ساخته می‌شود؛ پیش‌بینی قطعی جنگ نیست."
    )
    if window_coverage.get("partial"):
        disclaimer += (
            f" پوشش واقعی داده حدود {window_coverage['coverage_days']:.0f} روز است "
            f"(کمتر از بازهٔ انتخابی {days} روز)."
        )

    return {
        "generated_at": now.isoformat(),
        "as_of": now.isoformat(),
        "window_days": days,
        "window_label": "all" if all_time else str(days),
        "sample_size": sample_size,
        "total_analyses_loaded": len(rows),
        "escalation_pct": round(escalation_pct, 1),
        "band": band,
        "band_fa": band_fa,
        "index_confidence": index_confidence,
        "tension_components": tension_components,
        "methodology": methodology,
        "window_coverage": window_coverage,
        "disclaimer": disclaimer,
        "disclaimer_fa": disclaimer,
        "meta": {
            "analyzed": sample_size,
            "window_days": days,
            "as_of": now.isoformat(),
            "window_start": window_start.isoformat(),
            "total_loaded": len(rows),
            "index_confidence": index_confidence,
            "coverage_days": window_coverage["coverage_days"],
            "partial_window": window_coverage["partial"],
        },
        "label_counts": dict(label_counts),
        "actors": [
            {**a, "name_fa": a["title_fa"], "score": a["heat"]} for a in actors_out
        ],
        "actor_schema": actors_public_schema(),
        "people": _people_payload(
            person_count,
            person_analysis_ids,
            people_catalog,
            actors_catalog,
        ),
        "people_schema": people_public_schema(),
        "relation_schema": relations_public_schema(),
        "relations": relations,
        "graph": graph,
        "briefing": briefing_preview,
        "hormuz": hormuz,
        "drivers": drivers_out,
        "timeline": timeline_out,
        "feed": feed_out,
    }


def _people_payload(
    person_count: dict[str, int],
    person_analysis_ids: dict[str, list[int]],
    people_catalog: dict[str, dict[str, Any]],
    actors_catalog: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for pid, count in person_count.items():
        if count <= 0:
            continue
        meta = people_catalog.get(pid) or {}
        country_id = meta.get("country_actor_id") or ""
        actor_meta = actors_catalog.get(country_id) or {}
        ids = list(dict.fromkeys(person_analysis_ids.get(pid) or []))
        out.append(
            {
                "id": pid,
                "name_fa": meta.get("name_fa") or pid,
                "name_en": meta.get("name_en") or "",
                "country_actor_id": country_id,
                "country_fa": meta.get("country_fa")
                or actor_meta.get("title_fa")
                or "",
                "country_flag": actor_meta.get("flag") or "",
                "country_flag_code": actor_meta.get("flag_code") or "",
                "role_fa": meta.get("role_fa") or "",
                "avatar_url": meta.get("avatar_url") or "",
                "avatar_source": meta.get("avatar_source"),
                "source": meta.get("source") or "discovered",
                "mentions": count,
                "analysis_ids": ids,
            }
        )
    out.sort(key=lambda x: (-int(x.get("mentions") or 0), x.get("name_fa") or ""))
    return out
