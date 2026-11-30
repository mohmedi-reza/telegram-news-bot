from __future__ import annotations

import json
import re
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
from src.situation.relations import (
    aggregate_pair_stances,
    ensure_relation_schema,
    persist_analysis_relations,
    relations_public_schema,
    score_news_relations,
    stance_to_kind,
)

# Lazy back-compat for modules that still import ACTORS
def __getattr__(name: str):
    if name == "ACTORS":
        return load_actors_map()
    raise AttributeError(name)


ESCALATION_TERMS = [
    "جنگ",
    "حمله",
    "موشک",
    "پهپاد",
    "تهاجم",
    "تنش",
    "تهدید",
    "انفجار",
    "بمباران",
    "درگیری",
    "آماده‌باش",
    "آماده باش",
    "نفتکش",
    "تحریم",
    "بسته شدن",
    "war",
    "strike",
    "missile",
    "attack",
    "escalation",
    "invasion",
    "airstrike",
]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_ts(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _blob(row: dict[str, Any]) -> str:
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


def _match_actors(text: str, actors: dict[str, dict[str, Any]] | None = None) -> list[str]:
    return match_actors(text, actors)


def _escalation_hits(text: str) -> int:
    return sum(1 for t in ESCALATION_TERMS if t.lower() in text)


def _label_weight(label: str) -> float:
    return {
        "verified": 1.0,
        "likely_true": 0.85,
        "unverified": 0.55,
        "opinion": 0.4,
        "likely_false": 0.25,
        "false": 0.15,
    }.get((label or "").lower(), 0.5)


def _label_conf(label: str) -> float:
    return _label_weight(label)


def _item_tension(row: dict[str, Any], actors: list[str], esc: int) -> float:
    """0-100 local tension contribution for one analysis."""
    score = int(row.get("score") or 0)
    # Conflict-coded news with higher trust raises tension more.
    base = 35 + (score * 0.25)
    base *= _label_weight(str(row.get("label") or ""))
    base += min(25, esc * 4)
    if "hormuz" in actors:
        base += 12
    if {"iran", "usa"}.issubset(actors) or {"iran", "israel"}.issubset(actors):
        base += 10
    if len(actors) >= 3:
        base += 6
    return max(0.0, min(100.0, base))


def _load_rows(*, days: int = 30) -> list[dict[str, Any]]:
    db = get_db()
    since = (_utcnow() - timedelta(days=days)).isoformat()
    with db.connect() as conn:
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
            WHERE a.created_at >= ?
            ORDER BY a.created_at DESC
            """,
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


def build_situation_report(*, days: int = 14) -> dict[str, Any]:
    ensure_actor_schema()
    ensure_relation_schema()
    actors_catalog = load_actors_map()
    rows = _load_rows(days=max(days, 7))
    now = _utcnow()
    window_start = now - timedelta(days=days)

    enriched = []
    actor_heat: dict[str, float] = defaultdict(float)
    actor_count: dict[str, int] = defaultdict(int)
    pair_weight: dict[tuple[str, str], float] = defaultdict(float)
    window_relation_rows: list[dict[str, Any]] = []
    tensions: list[float] = []
    for row in rows:
        ts = _parse_ts(row.get("created_at"))
        text = _blob(row)
        actors = _match_actors(text, actors_catalog)
        esc = _escalation_hits(text)
        tension = _item_tension(row, actors, esc)
        conf = _label_conf(str(row.get("label") or ""))
        pair_scores = score_news_relations(
            actors=actors,
            text=text,
            item_tension=tension,
            label_conf=conf,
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

        in_window = (ts is None) or (ts >= window_start)
        if in_window:
            tensions.append(tension)
            for a in actors:
                actor_heat[a] += tension
                actor_count[a] += 1
            for rel in pair_scores:
                pair = (rel["actor_a"], rel["actor_b"])
                pair_weight[pair] += abs(float(rel["score"])) + float(rel["tension"]) * 0.35
                window_relation_rows.append(rel)

        enriched.append(
            {
                "analysis_id": row["analysis_id"],
                "created_at": row.get("created_at"),
                "label": row.get("label"),
                "score": row.get("score"),
                "summary_fa": row.get("summary_fa") or row.get("verdict_fa") or "",
                "post_url": row.get("post_url"),
                "source_handle": row.get("source_handle"),
                "image_url": row.get("image_url"),
                "actors": actors,
                "escalation_terms": esc,
                "item_tension": round(tension, 1),
                "relations": pair_scores,
                "in_window": in_window,
            }
        )

    # Persist who appeared in this window (no double-count on every API hit)
    observe_actors(dict(actor_count))
    pair_stances = aggregate_pair_stances(window_relation_rows)

    if tensions:
        # Emphasize recent items (first ones are newest)
        weights = [1.0 / (1 + i * 0.15) for i in range(len(tensions))]
        wsum = sum(weights) or 1.0
        escalation_pct = sum(t * w for t, w in zip(tensions, weights)) / wsum
    else:
        escalation_pct = 0.0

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
                "level": (
                    "critical"
                    if avg >= 70
                    else "elevated"
                    if avg >= 50
                    else "watch"
                    if avg >= 30
                    else "calm"
                ),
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

    timeline = [e for e in enriched if e["in_window"]][:25]
    drivers = sorted(
        [e for e in timeline if e["actors"]],
        key=lambda x: -x["item_tension"],
    )[:5]

    label_counts: dict[str, int] = defaultdict(int)
    for e in timeline:
        label_counts[str(e.get("label") or "unknown")] += 1

    if escalation_pct >= 70:
        band = "critical"
        band_fa = "جنگ — خبرهای تنش‌زا خیلی زیاد شده"
    elif escalation_pct >= 45:
        band = "elevated"
        band_fa = "تنش — خبرهای تنش‌زا بیشتر از حد عادی است"
    elif escalation_pct >= 25:
        band = "watch"
        band_fa = "عادی — خبرها معمولی‌اند، سیگنال قوی نیست"
    else:
        band = "calm"
        band_fa = "صلح — خبر جنگی جدی دیده نمی‌شود"

    hormuz_actor = next((a for a in actors_out if a["id"] == "hormuz"), None)
    hormuz_items = [e for e in timeline if "hormuz" in (e.get("actors") or [])]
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
                "level": (
                    "critical"
                    if e.get("item_tension", 0) >= 70
                    else "elevated"
                    if e.get("item_tension", 0) >= 50
                    else "watch"
                    if e.get("item_tension", 0) >= 30
                    else "calm"
                ),
                "actors_fa": actor_names,
                "count": 1,
                "post_url": e.get("post_url"),
                "created_at": e.get("created_at"),
            }
        )

    timeline_out = []
    for e in timeline:
        t = e.get("item_tension") or 0
        timeline_out.append(
            {
                **e,
                "title": (e.get("summary_fa") or "")[:140] or "بدون عنوان",
                "ts": e.get("created_at"),
                "telegram_url": e.get("post_url"),
                "band": (
                    "critical"
                    if t >= 70
                    else "elevated"
                    if t >= 50
                    else "watch"
                    if t >= 30
                    else "calm"
                ),
            }
        )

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

    return {
        "generated_at": now.isoformat(),
        "as_of": now.isoformat(),
        "window_days": days,
        "sample_size": len(timeline),
        "total_analyses_loaded": len(rows),
        "escalation_pct": round(escalation_pct, 1),
        "band": band,
        "band_fa": band_fa,
        "disclaimer": (
            "این عدد پیش‌بینی قطعی جنگ نیست؛ یک ایندکس تخمینی از روی "
            "خبرهای راستی‌آزمایی‌شدهٔ Trust News در همین پایگاه‌داده است."
        ),
        "disclaimer_fa": (
            "این عدد پیش‌بینی قطعی جنگ نیست؛ یک ایندکس تخمینی از روی "
            "خبرهای راستی‌آزمایی‌شدهٔ Trust News در همین پایگاه‌داده است."
        ),
        "meta": {
            "analyzed": len(timeline),
            "window_days": days,
            "as_of": now.isoformat(),
            "total_loaded": len(rows),
        },
        "label_counts": dict(label_counts),
        "actors": [
            {**a, "name_fa": a["title_fa"], "score": a["heat"]} for a in actors_out
        ],
        "actor_schema": actors_public_schema(),
        "relation_schema": relations_public_schema(),
        "relations": relations,
        "graph": graph,
        "briefing": briefing_preview,
        "hormuz": hormuz,
        "drivers": drivers_out,
        "timeline": timeline_out,
    }
