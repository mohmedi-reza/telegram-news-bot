from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from src.situation.engine import ACTORS

# Lexicons for edge polarity (conflict vs cooperation / logistics)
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
)
COOP_MARKERS = (
    "گفتگو",
    "مذاکره",
    "توافق",
    "همکاری",
    "صلح",
    "دیپلماسی",
    "ceasefire",
    "talks",
    "deal",
    "alliance",
    "cooperation",
)


def _polarity(text: str) -> float:
    """Return -1..+1 (conflict .. cooperation)."""
    t = (text or "").lower()
    c = sum(1 for m in CONFLICT_MARKERS if m in t)
    p = sum(1 for m in COOP_MARKERS if m in t)
    if c == 0 and p == 0:
        return 0.0
    return max(-1.0, min(1.0, (p - c) / (p + c)))


def _label_conf(label: str) -> float:
    return {
        "verified": 1.0,
        "likely_true": 0.85,
        "unverified": 0.55,
        "opinion": 0.4,
        "likely_false": 0.3,
        "false": 0.2,
    }.get((label or "").lower(), 0.5)


def build_neural_graph(
    enriched: list[dict[str, Any]],
    *,
    actor_heat: dict[str, float],
    actor_count: dict[str, int],
) -> dict[str, Any]:
    """
    Match-engine graph: actors as neurons, co-occurrence analyses as synapses.
    Edge strength blends tension, trust, recency, and shared-event overlap.
    """
    # Per-pair accumulators
    raw_w: dict[tuple[str, str], float] = defaultdict(float)
    polarity_acc: dict[tuple[str, str], float] = defaultdict(float)
    conf_acc: dict[tuple[str, str], float] = defaultdict(float)
    event_ids: dict[tuple[str, str], list[int]] = defaultdict(list)
    shared_sets: dict[str, set[int]] = defaultdict(set)

    synapses: list[dict[str, Any]] = []

    for idx, item in enumerate(enriched):
        if not item.get("in_window"):
            continue
        actors = [a for a in (item.get("actors") or []) if a in ACTORS]
        if len(actors) < 2:
            continue
        aid = int(item.get("analysis_id") or 0)
        tension = float(item.get("item_tension") or 0)
        conf = _label_conf(str(item.get("label") or ""))
        # Recency: first items are newest
        recency = 1.0 / (1.0 + idx * 0.12)
        blob = " ".join(
            [
                str(item.get("summary_fa") or ""),
                str(item.get("title") or ""),
            ]
        )
        pol = _polarity(blob)
        pulse = tension * conf * recency

        for a in actors:
            shared_sets[a].add(aid)

        for i, a in enumerate(actors):
            for b in actors[i + 1 :]:
                pair = tuple(sorted((a, b)))
                raw_w[pair] += pulse
                polarity_acc[pair] += pol * pulse
                conf_acc[pair] += conf * pulse
                if aid:
                    event_ids[pair].append(aid)
                synapses.append(
                    {
                        "a": pair[0],
                        "b": pair[1],
                        "analysis_id": aid,
                        "tension": round(tension, 1),
                        "polarity": round(pol, 2),
                        "confidence": round(conf, 2),
                        "recency": round(recency, 3),
                        "title": (item.get("summary_fa") or "")[:100],
                        "ts": item.get("created_at"),
                    }
                )

    # Jaccard overlap boost between actor event sets
    def jaccard(a: str, b: str) -> float:
        sa, sb = shared_sets.get(a, set()), shared_sets.get(b, set())
        if not sa or not sb:
            return 0.0
        inter = len(sa & sb)
        union = len(sa | sb) or 1
        return inter / union

    edges: list[dict[str, Any]] = []
    for pair, w in raw_w.items():
        a, b = pair
        jac = jaccard(a, b)
        # Neural match score 0..100
        match = min(100.0, (w * 0.55) + (jac * 40.0) + (min(w, 30) * 0.2))
        pol_w = polarity_acc[pair] / (w or 1.0)
        conf_w = conf_acc[pair] / (w or 1.0)
        kind = (
            "conflict"
            if pol_w < -0.15
            else "cooperation"
            if pol_w > 0.15
            else "entangled"
        )
        edges.append(
            {
                "source": a,
                "target": b,
                "source_fa": ACTORS[a]["title_fa"],
                "target_fa": ACTORS[b]["title_fa"],
                "weight": round(w, 2),
                "match": round(match, 1),
                "polarity": round(pol_w, 3),
                "confidence": round(conf_w, 3),
                "jaccard": round(jac, 3),
                "kind": kind,
                "events": len(set(event_ids[pair])),
            }
        )

    if edges:
        mx = max(e["match"] for e in edges) or 1.0
        for e in edges:
            e["strength"] = round(100.0 * e["match"] / mx, 1)
    edges.sort(key=lambda e: -e["match"])

    # Nodes with activation = normalized heat + degree centrality
    degree = defaultdict(float)
    for e in edges:
        degree[e["source"]] += e["match"]
        degree[e["target"]] += e["match"]

    nodes = []
    for aid, meta in ACTORS.items():
        mentions = actor_count.get(aid, 0)
        heat = actor_heat.get(aid, 0.0)
        avg = (heat / mentions) if mentions else 0.0
        activation = min(100.0, avg * 0.65 + min(40.0, degree[aid] * 0.35))
        nodes.append(
            {
                "id": aid,
                "label": meta["title_fa"],
                "mentions": mentions,
                "heat": round(avg, 1),
                "activation": round(activation, 1),
                "degree": round(degree[aid], 1),
                "group": _cluster_hint(aid),
            }
        )
    nodes.sort(key=lambda n: -n["activation"])

    # Simple communities via greedy seed on strongest edges
    communities = _greedy_communities(nodes, edges)

    # Layout seeds (circle + small jitter by group) for client force sim
    layout = _seed_layout(nodes)

    # Top matches for UI callouts
    top_matches = [
        {
            "a": e["source_fa"],
            "b": e["target_fa"],
            "match": e["match"],
            "kind": e["kind"],
            "events": e["events"],
        }
        for e in edges[:6]
    ]

    return {
        "nodes": nodes,
        "edges": edges,
        "synapses": synapses[:40],
        "communities": communities,
        "layout": layout,
        "top_matches": top_matches,
        "stats": {
            "nodes_active": sum(1 for n in nodes if n["mentions"] > 0),
            "edges": len(edges),
            "synapses": len(synapses),
            "mean_match": round(
                sum(e["match"] for e in edges) / len(edges), 1
            )
            if edges
            else 0.0,
        },
    }


def _cluster_hint(aid: str) -> str:
    if aid in {"iran", "hormuz", "saudi"}:
        return "gulf"
    if aid in {"usa", "israel"}:
        return "west"
    if aid in {"russia", "china"}:
        return "east"
    return "other"


def _greedy_communities(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    parent = {n["id"]: n["id"] for n in nodes}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for e in edges:
        if e["match"] >= 35:
            union(e["source"], e["target"])

    buckets: dict[str, list[str]] = defaultdict(list)
    for n in nodes:
        if n["mentions"] <= 0:
            continue
        buckets[find(n["id"])].append(n["id"])

    out = []
    for i, (_root, members) in enumerate(buckets.items()):
        if len(members) < 2:
            continue
        out.append(
            {
                "id": f"c{i}",
                "members": members,
                "members_fa": [ACTORS[m]["title_fa"] for m in members],
                "size": len(members),
            }
        )
    out.sort(key=lambda c: -c["size"])
    return out


def _seed_layout(nodes: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    group_angle = {"gulf": -0.4, "west": 1.8, "east": 3.6, "other": 5.0}
    layout: dict[str, dict[str, float]] = {}
    by_group: dict[str, list[str]] = defaultdict(list)
    for n in nodes:
        by_group[n["group"]].append(n["id"])
    for g, ids in by_group.items():
        base = group_angle.get(g, 0.0)
        for i, nid in enumerate(ids):
            ang = base + (i - (len(ids) - 1) / 2) * 0.35
            r = 0.55 + (0.08 * (i % 3))
            layout[nid] = {
                "x": 0.5 + r * 0.38 * math.cos(ang),
                "y": 0.5 + r * 0.38 * math.sin(ang),
            }
    return layout
