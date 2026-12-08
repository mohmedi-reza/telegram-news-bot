"""
Per-news bilateral relation scores → country graph stances.

Schema (`analysis_relations`):
  analysis_id   FK analyses
  actor_a/b     canonical ids (sorted a < b)
  stance        negative | positive | mixed | neutral
  score         -100..+100  (neg=friction, pos=alignment/coop)
  tension       0..100      heat of the link in this news
  polarity      -1..+1
  context_json  optional extras (blocs, vs_third, …)
  created_at

Aggregation feeds the Situation Board graph:
  red    = negative (درگیری)
  green  = positive (همسویی/همکاری)
  yellow = mixed    (مختلط / تنش‌دار)
  gray   = neutral  (خنثی)
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from src.db import get_db

CONFLICT_MARKERS = (
    "جنگ",
    "حمله",
    "موشک",
    "تهدید",
    "تنش",
    "تحریم",
    "تهاجم",
    "انفجار",
    "بمباران",
    "درگیری",
    "strike",
    "attack",
    "missile",
    "war",
    "sanction",
    "escalation",
    "invasion",
)
COOP_MARKERS = (
    "گفتگو",
    "مذاکره",
    "توافق",
    "همکاری",
    "صلح",
    "دیپلماسی",
    "ائتلاف",
    "پیمان",
    "حمایت",
    "ceasefire",
    "talks",
    "deal",
    "alliance",
    "cooperation",
    "support",
)

# Situational blocs — same-side vs opposite-side scoring
BLOC_WEST = frozenset({"usa", "israel", "uk", "nato", "france", "germany", "eu", "saudi", "uae", "bahrain"})
BLOC_AXIS = frozenset({"iran", "russia", "china", "houthis", "syria", "lebanon", "north_korea"})

RELATION_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS analysis_relations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  analysis_id INTEGER NOT NULL REFERENCES analyses(id) ON DELETE CASCADE,
  actor_a TEXT NOT NULL,
  actor_b TEXT NOT NULL,
  stance TEXT NOT NULL,
  score REAL NOT NULL DEFAULT 0,
  tension REAL NOT NULL DEFAULT 0,
  polarity REAL NOT NULL DEFAULT 0,
  context_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  UNIQUE(analysis_id, actor_a, actor_b)
);
CREATE INDEX IF NOT EXISTS idx_analysis_relations_analysis
  ON analysis_relations(analysis_id);
CREATE INDEX IF NOT EXISTS idx_analysis_relations_pair
  ON analysis_relations(actor_a, actor_b);
"""


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_relation_schema() -> None:
    db = get_db()
    with db.connect() as conn:
        conn.executescript(RELATION_TABLE_SQL)


def _pair_key(a: str, b: str) -> tuple[str, str]:
    return tuple(sorted((a, b)))  # type: ignore[return-value]


def _text_polarity(text: str) -> float:
    t = (text or "").lower()
    c = sum(1 for m in CONFLICT_MARKERS if m in t)
    p = sum(1 for m in COOP_MARKERS if m in t)
    if c == 0 and p == 0:
        return 0.0
    return max(-1.0, min(1.0, (p - c) / (p + c)))


def _stance_from_score(score: float, tension: float) -> str:
    if abs(score) < 12 and tension < 25:
        return "neutral"
    if score <= -20:
        return "negative"
    if score >= 20:
        return "positive"
    return "mixed"


def score_pair_in_news(
    *,
    actor_a: str,
    actor_b: str,
    actors: list[str],
    text: str,
    item_tension: float,
    label_conf: float = 0.55,
) -> dict[str, Any]:
    """
    Score bilateral relation implied by one news item.
    Example: conflict news with iran+usa+israel →
      usa–israel positive (alignment), usa–iran / israel–iran negative.
    """
    a, b = _pair_key(actor_a, actor_b)
    base = _text_polarity(text)
    present = set(actors)
    tension = float(item_tension or 0)
    score = base * 55.0  # map polarity toward ±55 before situational boosts
    ctx: dict[str, Any] = {"base_polarity": round(base, 3)}

    a_west, b_west = a in BLOC_WEST, b in BLOC_WEST
    a_axis, b_axis = a in BLOC_AXIS, b in BLOC_AXIS
    has_west = bool(present & BLOC_WEST)
    has_axis = bool(present & BLOC_AXIS)
    cross_theater = has_west and has_axis and tension >= 28

    if a_west and b_west and cross_theater:
        # Same bloc under shared threat → alignment (e.g. Israel–USA vs Iran tension)
        boost = 28 + min(25, tension * 0.25)
        score = max(score, 0) + boost
        ctx["alignment"] = "west_bloc"
        ctx["vs"] = sorted(present & BLOC_AXIS)
    elif a_axis and b_axis and cross_theater:
        boost = 22 + min(20, tension * 0.2)
        score = max(score, 0) + boost
        ctx["alignment"] = "axis_bloc"
        ctx["vs"] = sorted(present & BLOC_WEST)
    elif ((a_west and b_axis) or (a_axis and b_west)) and (cross_theater or base < 0):
        # Cross-bloc under tension → friction
        penalty = 30 + min(30, tension * 0.3)
        score = min(score, 0) - penalty
        ctx["opposition"] = True
    elif base < -0.05:
        score -= 8
    elif base > 0.05:
        score += 8

    score *= 0.65 + 0.35 * float(label_conf or 0.55)
    score = max(-100.0, min(100.0, score))
    # Tension on the link: hotter when conflictive or high item tension
    link_tension = min(
        100.0,
        tension * 0.7 + abs(score) * 0.25 + (18 if ctx.get("opposition") else 0),
    )
    stance = _stance_from_score(score, link_tension)
    polarity = max(-1.0, min(1.0, score / 100.0))
    return {
        "actor_a": a,
        "actor_b": b,
        "stance": stance,
        "score": round(score, 1),
        "tension": round(link_tension, 1),
        "polarity": round(polarity, 3),
        "color": stance_color(stance),
        "context": ctx,
    }


def score_news_relations(
    *,
    actors: list[str],
    text: str,
    item_tension: float,
    label_conf: float = 0.55,
) -> list[dict[str, Any]]:
    actors = [a for a in actors if a]
    if len(actors) < 2:
        return []
    out = []
    for i, a in enumerate(actors):
        for b in actors[i + 1 :]:
            out.append(
                score_pair_in_news(
                    actor_a=a,
                    actor_b=b,
                    actors=actors,
                    text=text,
                    item_tension=item_tension,
                    label_conf=label_conf,
                )
            )
    return out


def persist_analysis_relations(
    analysis_id: int,
    relations: list[dict[str, Any]],
    *,
    created_at: str | None = None,
) -> None:
    if not analysis_id:
        return
    ensure_relation_schema()
    ts = created_at or _utcnow()
    db = get_db()
    with db.connect() as conn:
        conn.execute(
            "DELETE FROM analysis_relations WHERE analysis_id=?", (analysis_id,)
        )
        for r in relations:
            conn.execute(
                """
                INSERT INTO analysis_relations(
                  analysis_id, actor_a, actor_b, stance, score, tension,
                  polarity, context_json, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (
                    analysis_id,
                    r["actor_a"],
                    r["actor_b"],
                    r["stance"],
                    r["score"],
                    r["tension"],
                    r["polarity"],
                    json.dumps(r.get("context") or {}, ensure_ascii=False),
                    ts,
                ),
            )


def aggregate_pair_stances(
    relation_rows: list[dict[str, Any]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Roll up per-news pair scores into board edge stance."""
    acc: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {"score": 0.0, "tension": 0.0, "w": 0.0, "events": 0.0, "ids": []}
    )
    for r in relation_rows:
        key = _pair_key(r["actor_a"], r["actor_b"])
        w = 1.0 + abs(float(r.get("score") or 0)) / 50.0
        acc[key]["score"] += float(r.get("score") or 0) * w
        acc[key]["tension"] += float(r.get("tension") or 0) * w
        acc[key]["w"] += w
        acc[key]["events"] += 1
        aid = r.get("analysis_id")
        if aid is not None:
            acc[key]["ids"].append(int(aid))

    out: dict[tuple[str, str], dict[str, Any]] = {}
    for key, v in acc.items():
        w = v["w"] or 1.0
        score = v["score"] / w
        tension = v["tension"] / w
        stance = _stance_from_score(score, tension)
        ids: list[int] = []
        seen_ids: set[int] = set()
        for aid in v["ids"]:
            if aid in seen_ids:
                continue
            seen_ids.add(aid)
            ids.append(aid)
        out[key] = {
            "actor_a": key[0],
            "actor_b": key[1],
            "stance": stance,
            "score": round(score, 1),
            "tension": round(tension, 1),
            "polarity": round(max(-1.0, min(1.0, score / 100.0)), 3),
            "events": int(v["events"]),
            "analysis_ids": ids,
            "color": stance_color(stance),
        }
    return out


def stance_color(stance: str) -> str:
    return {
        "negative": "red",
        "positive": "green",
        "mixed": "yellow",
        "neutral": "neutral",
    }.get(stance, "neutral")


def stance_to_kind(stance: str) -> str:
    """Map to graph kind keys used by miniapp."""
    return {
        "negative": "conflict",
        "positive": "cooperation",
        "mixed": "entangled",
        "neutral": "neutral",
    }.get(stance, "neutral")


def relations_public_schema() -> dict[str, Any]:
    return {
        "entity": "analysis_relation",
        "fields": {
            "analysis_id": "int",
            "actor_a": "slug",
            "actor_b": "slug",
            "stance": "negative|positive|mixed|neutral",
            "score": "-100..+100",
            "tension": "0..100",
            "polarity": "-1..+1",
            "color": "red|green|yellow|neutral",
        },
        "graph": {
            "red": "درگیری / منفی",
            "green": "همسویی / مثبت",
            "yellow": "مختلط / زرد",
            "neutral": "خنثی",
        },
    }
