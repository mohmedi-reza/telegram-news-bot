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
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from src.db import get_db

# —— Lexicons (phrase-aware; ASCII markers use word boundaries) ——
CONFLICT_MARKERS = (
    "جنگ",
    "حمله",
    "تهاجم",
    "بمباران",
    "درگیری",
    "تهدید",
    "تنش",
    "تحریم",
    "انفجار",
    "موشک",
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
    "آتش‌بس",
    "آتش بس",
    "ceasefire",
    "talks",
    "deal",
    "cooperation",
    "diplomacy",
)
JOINT_MARKERS = (
    "حمله مشترک",
    "حملهٔ مشترک",
    "عملیات مشترک",
    "همکاری نظامی",
    "رزمایش مشترک",
    "ائتلاف نظامی",
    "پیمان دفاعی",
    "joint strike",
    "joint attack",
    "joint operation",
    "military alliance",
    "allied forces",
)
FRICTION_MARKERS = (
    "نباید حمله",
    "چراغ سبز نداده",
    "بدون مجوز",
    "بدون هماهنگی",
    "مخالفت کرد",
    "مخالفت کرده",
    "فشار آورد",
    "سرپیچی",
    "تمرد",
    "خلاف میل",
    "بدون آمریکا",
    "بدون موافقت",
    "تعویق",
    "تعلیق همکاری",
    "قطع همکاری",
    "عدم همکاری",
    "must not",
    "without us consent",
    "without american",
    "defies",
    "defied",
    "restrain",
    "blocks",
    "blocked",
    "did not authorize",
    "didn't authorize",
    "no green light",
)
NEGATION_TOKENS = (
    "عدم",
    "بدون",
    "نه",
    "نمی",
    "نمى",
    "نه تنها",
    "not",
    "no",
    "without",
    "non-",
)

# Situational blocs — same-side vs opposite-side scoring
BLOC_WEST = frozenset(
    {
        "usa",
        "israel",
        "uk",
        "nato",
        "france",
        "germany",
        "eu",
        "saudi",
        "uae",
        "bahrain",
        "kuwait",
        "qatar",
        "oman",
        "jordan",
        "egypt",
        "ukraine",
        "poland",
        "japan",
        "south_korea",
        "turkey",
        "spain",
    }
)
BLOC_AXIS = frozenset(
    {
        "iran",
        "russia",
        "china",
        "houthis",
        "north_korea",
        "belarus",
        "hezbollah",
        "hamas",
        # lebanon: often Hezbollah theater; soft via pair rules
        "lebanon",
    }
)
# Geography / venues — never bilateral parties
THEATER_ACTORS = frozenset({"hormuz"})
# Same polity / nested actors — skip as a bilateral edge
SAME_POLITY_PAIRS = frozenset(
    {
        frozenset({"houthis", "yemen"}),
        frozenset({"lebanon", "hezbollah"}),
        frozenset({"palestine", "hamas"}),
    }
)
# Hard structural conflict (always negative when co-mentioned with conflict lexicon)
HARD_CONFLICT_PAIRS = frozenset(
    {
        frozenset({"russia", "ukraine"}),
        frozenset({"israel", "palestine"}),
        frozenset({"israel", "lebanon"}),
        frozenset({"israel", "iran"}),
        frozenset({"usa", "iran"}),
        frozenset({"saudi", "houthis"}),
        frozenset({"usa", "houthis"}),
        frozenset({"usa", "russia"}),
        frozenset({"nato", "russia"}),
    }
)
# Hard structural allies (default positive unless intra-bloc friction)
HARD_ALLY_PAIRS = frozenset(
    {
        frozenset({"usa", "israel"}),
        frozenset({"usa", "uk"}),
        frozenset({"usa", "nato"}),
        frozenset({"uk", "nato"}),
        frozenset({"usa", "ukraine"}),
        frozenset({"nato", "ukraine"}),
        frozenset({"eu", "ukraine"}),
        frozenset({"usa", "saudi"}),
        frozenset({"usa", "uae"}),
        frozenset({"saudi", "uae"}),
        frozenset({"saudi", "bahrain"}),
        frozenset({"usa", "japan"}),
        frozenset({"usa", "south_korea"}),
        frozenset({"russia", "belarus"}),
        frozenset({"iran", "houthis"}),
        frozenset({"iran", "lebanon"}),
        frozenset({"russia", "china"}),
        frozenset({"iran", "russia"}),
        frozenset({"china", "north_korea"}),
        frozenset({"russia", "north_korea"}),
    }
)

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


def _pair_set(a: str, b: str) -> frozenset[str]:
    return frozenset({a, b})


def _ascii_word(text: str, word: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", text))


def _marker_hits(text: str, markers: tuple[str, ...]) -> list[str]:
    t = (text or "").lower()
    hits: list[str] = []
    for m in markers:
        ml = m.lower()
        if ml.isascii() and " " not in ml and len(ml) <= 12:
            if _ascii_word(t, ml):
                hits.append(m)
        elif ml in t:
            # Avoid جنگنده ← جنگ, حمایتیان ← حمایت when marker is short FA stem
            if ml in {"جنگ", "حمایت"} and re.search(rf"{re.escape(ml)}[ندهی‌اای]", t):
                # still count if exact token also exists elsewhere
                if not re.search(rf"(?<!\w){re.escape(ml)}(?!\w)", t):
                    continue
            hits.append(m)
    return hits


def _negated(text: str, marker: str) -> bool:
    t = (text or "").lower()
    ml = marker.lower()
    idx = t.find(ml)
    if idx < 0:
        return False
    window = t[max(0, idx - 18) : idx]
    return any(tok in window for tok in NEGATION_TOKENS)


def _text_polarity(text: str) -> float:
    """Return -1..+1 with light intensity (not binary ±1 from a single hit)."""
    c_hits = [h for h in _marker_hits(text, CONFLICT_MARKERS) if not _negated(text, h)]
    p_hits = [h for h in _marker_hits(text, COOP_MARKERS) if not _negated(text, h)]
    # Negated coop ("عدم همکاری") counts as conflict signal
    for h in _marker_hits(text, COOP_MARKERS):
        if _negated(text, h):
            c_hits.append(f"¬{h}")
    c, p = len(c_hits), len(p_hits)
    if c == 0 and p == 0:
        return 0.0
    raw = (p - c) / (p + c)
    # Soft intensity: more hits → closer to ±1, one hit stays mild
    intensity = min(1.0, 0.35 + 0.2 * (p + c))
    return max(-1.0, min(1.0, raw * intensity))


def _stance_from_score(score: float, tension: float) -> str:
    if abs(score) < 12 and tension < 25:
        return "neutral"
    if score <= -20:
        return "negative"
    if score >= 20:
        return "positive"
    return "mixed"


def _label_trust(label: str | None, confidence: float | None = None) -> float:
    table = {
        "verified": 1.0,
        "likely_true": 0.85,
        "unverified": 0.55,
        "opinion": 0.4,
        "likely_false": 0.2,
        "false": 0.12,
    }
    base = table.get((label or "").lower().strip(), 0.5)
    try:
        conf = float(confidence if confidence is not None else 55) / 100.0
    except (TypeError, ValueError):
        conf = 0.55
    conf = max(0.0, min(1.0, conf))
    return max(0.08, min(1.0, base * (0.45 + 0.55 * conf)))


def _joint_hit(text: str) -> bool:
    return bool(_marker_hits(text, JOINT_MARKERS))


def _friction_hit(text: str) -> bool:
    return bool(_marker_hits(text, FRICTION_MARKERS))


def _should_skip_pair(a: str, b: str) -> bool:
    if a in THEATER_ACTORS or b in THEATER_ACTORS:
        return True
    return _pair_set(a, b) in SAME_POLITY_PAIRS


def score_pair_in_news(
    *,
    actor_a: str,
    actor_b: str,
    actors: list[str],
    text: str,
    item_tension: float,
    label_conf: float = 0.55,
    label: str | None = None,
) -> dict[str, Any] | None:
    """
    Score bilateral relation implied by one news item.
    Example: conflict news with iran+usa+israel →
      usa–israel positive (alignment), usa–iran / israel–iran negative.
    Returns None when the pair should not be scored (theater / same polity).
    """
    a, b = _pair_key(actor_a, actor_b)
    if _should_skip_pair(a, b):
        return None

    base = _text_polarity(text)
    present = set(actors)
    tension = float(item_tension or 0)
    score = base * 48.0
    ctx: dict[str, Any] = {"base_polarity": round(base, 3)}
    joint = _joint_hit(text)
    friction = _friction_hit(text)
    trust = _label_trust(label, label_conf * 100 if label_conf <= 1 else label_conf)

    a_west, b_west = a in BLOC_WEST, b in BLOC_WEST
    a_axis, b_axis = a in BLOC_AXIS, b in BLOC_AXIS
    has_west = bool(present & BLOC_WEST)
    has_axis = bool(present & BLOC_AXIS)
    cross_theater = has_west and has_axis
    hard_ally = _pair_set(a, b) in HARD_ALLY_PAIRS
    hard_enemy = _pair_set(a, b) in HARD_CONFLICT_PAIRS
    same_west = a_west and b_west
    same_axis = a_axis and b_axis
    cross_bloc = (a_west and b_axis) or (a_axis and b_west)

    # —— Structural enemies ——
    if hard_enemy and (base < 0.15 or tension >= 8 or cross_theater):
        # Diplomacy between enemies can soften but rarely flips green alone
        if base > 0.2 and not joint:
            score = max(-18.0, score - 8)
            ctx["opposition"] = "hard_softened"
            ctx["diplomacy"] = True
        else:
            penalty = 34 + min(28, tension * 0.35)
            score = min(score, 0) - penalty
            ctx["opposition"] = "hard"

    # —— Same bloc facing the other camp → default alignment ——
    elif same_west and cross_theater:
        if friction:
            # Intra-alliance dispute while third party present
            score = score * 0.5 - 12 - min(18, tension * 0.2)
            ctx["intra_bloc_friction"] = True
            ctx["alignment"] = "west_bloc_friction"
        else:
            boost = 28 + min(22, tension * 0.3) + (12 if joint else 0)
            # Conflict lexicon about the third party must not flip allies red
            score = max(8.0, abs(min(score, 0)) * 0.1 + boost)
            ctx["alignment"] = "west_bloc"
            ctx["vs"] = sorted(present & BLOC_AXIS)
            if joint:
                ctx["joint"] = True
    elif same_axis and cross_theater:
        if friction:
            score = score * 0.5 - 10 - min(14, tension * 0.2)
            ctx["intra_bloc_friction"] = True
            ctx["alignment"] = "axis_bloc_friction"
        else:
            boost = 24 + min(18, tension * 0.28) + (10 if joint else 0)
            score = max(6.0, abs(min(score, 0)) * 0.1 + boost)
            ctx["alignment"] = "axis_bloc"
            ctx["vs"] = sorted(present & BLOC_WEST)
            if joint:
                ctx["joint"] = True

    # —— Cross-bloc (not already hard-enemy handled) ——
    elif cross_bloc and (cross_theater or base < -0.05 or tension >= 12):
        if base > 0.15:
            # Real diplomacy / talks between camps — do NOT force deep red
            score = score * 0.7 - 8
            ctx["opposition"] = "cross_diplomacy"
            ctx["diplomacy"] = True
        else:
            penalty = 28 + min(28, tension * 0.3)
            score = min(score, 0) - penalty
            ctx["opposition"] = True

    # —— Hard allies without opposite camp in the story ——
    elif hard_ally or (same_west and (joint or base > 0.05 or friction)):
        if friction and not joint:
            score = min(score, 0) - 18 - min(16, tension * 0.25)
            ctx["intra_bloc_friction"] = True
            ctx["alignment"] = "ally_friction"
        else:
            boost = 20 + (14 if joint else 0) + (8 if hard_ally else 0)
            score = max(score, 0) + boost
            ctx["alignment"] = "west_pair" if same_west or hard_ally else "pair"
            if joint:
                ctx["joint"] = True
    elif same_axis and (joint or base > 0.05 or hard_ally):
        if friction and not joint:
            score = min(score, 0) - 14
            ctx["intra_bloc_friction"] = True
        else:
            boost = 16 + (10 if joint else 0)
            score = max(score, 0) + boost
            ctx["alignment"] = "axis_pair"
    elif base < -0.05:
        # Same-bloc pairs: lexicon alone should not paint deep red
        if same_west or same_axis or hard_ally:
            score = max(score - 6, -12.0)
            ctx["same_bloc_lexicon_cap"] = True
        else:
            score -= 8
    elif base > 0.05:
        score += 8

    # Low-trust / false claims should not swing the board hard
    score *= 0.55 + 0.45 * trust
    if (label or "").lower() in {"false", "likely_false"} and ctx.get("alignment"):
        # Debunked alliance stories: shrink toward neutral
        score *= 0.35
        ctx["low_trust_shrink"] = True

    score = max(-100.0, min(100.0, score))
    link_tension = min(
        100.0,
        tension * 0.7
        + abs(score) * 0.22
        + (16 if ctx.get("opposition") else 0)
        + (10 if ctx.get("intra_bloc_friction") else 0),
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
        "trust": round(trust, 3),
    }


def score_news_relations(
    *,
    actors: list[str],
    text: str,
    item_tension: float,
    label_conf: float = 0.55,
    label: str | None = None,
) -> list[dict[str, Any]]:
    actors = [a for a in actors if a and a not in THEATER_ACTORS]
    # Dedup preserve order
    seen: set[str] = set()
    ordered: list[str] = []
    for a in actors:
        if a in seen:
            continue
        seen.add(a)
        ordered.append(a)
    if len(ordered) < 2:
        return []
    out: list[dict[str, Any]] = []
    for i, a in enumerate(ordered):
        for b in ordered[i + 1 :]:
            row = score_pair_in_news(
                actor_a=a,
                actor_b=b,
                actors=ordered,
                text=text,
                item_tension=item_tension,
                label_conf=label_conf,
                label=label,
            )
            if row:
                out.append(row)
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
        lambda: {
            "score": 0.0,
            "tension": 0.0,
            "w": 0.0,
            "events": 0.0,
            "ids": [],
            "pos_w": 0.0,
            "neg_w": 0.0,
            "n_pos": 0,
            "n_neg": 0,
            "n_neu": 0,
        }
    )
    for r in relation_rows:
        key = _pair_key(r["actor_a"], r["actor_b"])
        s = float(r.get("score") or 0)
        if abs(s) < 6:
            # Near-zero lexicon noise — count lightly, don't steer color
            w = 0.25 * float(r.get("trust") or 0.55)
        else:
            trust = float(r.get("trust") or 0.55)
            w = (trust**2) * (1.0 + min(abs(s), 60.0) / 120.0)
        if w <= 0:
            continue
        acc[key]["score"] += s * w
        acc[key]["tension"] += float(r.get("tension") or 0) * w
        acc[key]["w"] += w
        acc[key]["events"] += 1
        if s >= 12:
            acc[key]["pos_w"] += w
            acc[key]["n_pos"] += 1
        elif s <= -12:
            acc[key]["neg_w"] += w
            acc[key]["n_neg"] += 1
        else:
            acc[key]["n_neu"] += 1
        aid = r.get("analysis_id")
        if aid is not None:
            acc[key]["ids"].append(int(aid))

    out: dict[tuple[str, str], dict[str, Any]] = {}
    for key, v in acc.items():
        w = v["w"] or 1.0
        score = v["score"] / w
        tension = v["tension"] / w
        pos_w, neg_w = float(v["pos_w"]), float(v["neg_w"])
        both = pos_w + neg_w
        if both > 0 and min(pos_w, neg_w) / both >= 0.28 and min(pos_w, neg_w) >= 0.35:
            stance = "mixed"
        else:
            stance = _stance_from_score(score, tension)
        # Single thin event → mute strong colors unless hard structural
        if int(v["events"]) == 1 and abs(score) < 35 and stance in {"negative", "positive"}:
            if _pair_set(key[0], key[1]) not in HARD_CONFLICT_PAIRS | HARD_ALLY_PAIRS:
                stance = "mixed" if abs(score) >= 12 else "neutral"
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
            "n_pos": int(v["n_pos"]),
            "n_neg": int(v["n_neg"]),
            "n_neu": int(v["n_neu"]),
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


def infer_direction(
    *,
    actor_a: str,
    actor_b: str,
    text: str,
    stance: str,
) -> dict[str, Any]:
    """
    Lightweight agent→target vote for conflict edges.
    Cooperation/neutral stay undirected.
    """
    if stance not in {"negative", "mixed"}:
        return {"directed": False, "agent": None, "target": None, "confidence": 0.0}
    t = (text or "").lower()
    # First mention wins as a weak prior
    ia = t.find(actor_a)
    ib = t.find(actor_b)
    # Prefer FA titles aren't available here — use slug only as weak signal
    agent, target = actor_a, actor_b
    if 0 <= ib < ia or ia < 0 <= ib:
        agent, target = actor_b, actor_a
    action = (
        "حمله",
        "زد",
        "بمباران",
        "تهدید",
        "تحریم",
        "حمله کرد",
        "attack",
        "strike",
        "sanctioned",
        "bombed",
    )
    conf = 0.35
    # If action verb appears closer after agent mention, bump confidence
    for verb in action:
        pos = t.find(verb)
        if pos < 0:
            continue
        agent_pos = t.find(agent) if agent in t else -1
        if 0 <= agent_pos < pos:
            conf = max(conf, 0.55)
            break
    return {
        "directed": conf >= 0.5,
        "agent": agent,
        "target": target,
        "confidence": round(conf, 2),
    }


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
        "blocs": {
            "west": sorted(BLOC_WEST),
            "axis": sorted(BLOC_AXIS),
        },
    }
