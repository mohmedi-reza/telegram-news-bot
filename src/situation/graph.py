from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from src.situation.actors import load_actors_map
from src.situation.relations import (
    CONFLICT_MARKERS,
    COOP_MARKERS,
    SAME_POLITY_PAIRS,
    THEATER_ACTORS,
    stance_color,
    stance_to_kind,
)
from src.situation.tension import level_from_tension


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


def _edge_kind(pol_w: float) -> str:
    if pol_w < -0.15:
        return "conflict"
    if pol_w > 0.15:
        return "cooperation"
    if abs(pol_w) < 0.05:
        return "neutral"
    return "entangled"


def _pair_key(a: str, b: str) -> tuple[str, str]:
    return tuple(sorted((a, b)))  # type: ignore[return-value]


def build_neural_graph(
    enriched: list[dict[str, Any]],
    *,
    actor_heat: dict[str, float],
    actor_count: dict[str, int],
    actors_catalog: dict[str, dict[str, Any]] | None = None,
    pair_stances: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Many-to-many match graph: actors as neurons.
    Edge color/stance comes from persisted bilateral news scores when available.
    """
    actors_meta = actors_catalog or load_actors_map()
    stances = pair_stances or {}
    raw_w: dict[tuple[str, str], float] = defaultdict(float)
    polarity_acc: dict[tuple[str, str], float] = defaultdict(float)
    conf_acc: dict[tuple[str, str], float] = defaultdict(float)
    event_ids: dict[tuple[str, str], list[int]] = defaultdict(list)
    shared_sets: dict[str, set[int]] = defaultdict(set)
    actor_pol: dict[str, float] = defaultdict(float)
    actor_pol_w: dict[str, float] = defaultdict(float)

    synapses: list[dict[str, Any]] = []

    for idx, item in enumerate(enriched):
        if not item.get("in_window"):
            continue
        actors = [
            a
            for a in (item.get("actors") or [])
            if a in actors_meta and a not in THEATER_ACTORS
        ]
        if not actors:
            continue
        aid = int(item.get("analysis_id") or 0)
        tension = float(item.get("item_tension") or 0)
        conf = _label_conf(str(item.get("label") or ""))
        recency = 1.0 / (1.0 + idx * 0.12)
        blob = " ".join(
            [
                str(item.get("summary_fa") or ""),
                str(item.get("title") or ""),
            ]
        )
        pol = _polarity(blob)
        pulse = max(0.05, tension * conf * recency)
        rel_by_pair = {
            _pair_key(r["actor_a"], r["actor_b"]): r
            for r in (item.get("relations") or [])
        }

        for a in actors:
            if aid:
                shared_sets[a].add(aid)
            actor_pol[a] += pol * pulse
            actor_pol_w[a] += pulse

        # Complete clique inside each multi-actor event (many-to-many direct)
        if len(actors) < 2:
            continue
        for i, a in enumerate(actors):
            for b in actors[i + 1 :]:
                if frozenset({a, b}) in SAME_POLITY_PAIRS:
                    continue
                pair = _pair_key(a, b)
                rel = rel_by_pair.get(pair) or {}
                # Prefer bilateral scorer polarity; never invent conflict from raw text alone
                if rel:
                    pair_pol = float(rel.get("polarity") or 0)
                    pair_tension = float(rel.get("tension") or tension)
                else:
                    pair_pol = 0.0
                    pair_tension = float(tension)
                raw_w[pair] += pulse
                polarity_acc[pair] += pair_pol * pulse
                conf_acc[pair] += conf * pulse
                if aid:
                    event_ids[pair].append(aid)
                syn_stance = rel.get("stance") or "neutral"
                synapses.append(
                    {
                        "a": pair[0],
                        "b": pair[1],
                        "analysis_id": aid,
                        "tension": round(pair_tension, 1),
                        "polarity": round(pair_pol, 2),
                        "score": rel.get("score"),
                        "stance": syn_stance,
                        "color": rel.get("color") or stance_color(syn_stance),
                        "kind": stance_to_kind(syn_stance),
                        "confidence": round(conf, 2),
                        "recency": round(recency, 3),
                        "title": (item.get("summary_fa") or "")[:100],
                        "ts": item.get("created_at"),
                    }
                )

    def jaccard(a: str, b: str) -> float:
        sa, sb = shared_sets.get(a, set()), shared_sets.get(b, set())
        if not sa or not sb:
            return 0.0
        inter = len(sa & sb)
        union = len(sa | sb) or 1
        return inter / union

    def actor_avg_pol(aid: str) -> float:
        w = actor_pol_w.get(aid) or 0.0
        return (actor_pol.get(aid, 0.0) / w) if w else 0.0

    def actor_heat_avg(aid: str) -> float:
        mentions = actor_count.get(aid, 0) or 0
        if mentions <= 0:
            return 0.0
        return float(actor_heat.get(aid, 0.0)) / mentions

    edges_by_pair: dict[tuple[str, str], dict[str, Any]] = {}

    def _apply_stance(edge: dict[str, Any], pair: tuple[str, str]) -> None:
        mode = edge.get("mode") or "direct"
        events = int(edge.get("events") or 0)
        agg = stances.get(pair)
        # Inferred field/bridge with no shared news must stay neutral gray
        if mode != "direct" and events <= 0 and not agg:
            edge["stance"] = "neutral"
            edge["color"] = "neutral"
            edge["kind"] = "neutral"
            edge["relation_score"] = 0.0
            edge["tension"] = 0.0
            edge["polarity"] = 0.0
            edge["inferred"] = True
            return
        if not agg:
            if mode != "direct":
                edge["stance"] = "neutral"
                edge["color"] = "neutral"
                edge["kind"] = "neutral"
                edge["relation_score"] = 0.0
                edge["tension"] = 0.0
                edge["polarity"] = 0.0
                edge["inferred"] = True
                return
            kind = edge.get("kind") or "neutral"
            edge["stance"] = {
                "conflict": "negative",
                "cooperation": "positive",
                "entangled": "mixed",
                "neutral": "neutral",
            }.get(kind, "neutral")
            edge["color"] = stance_color(edge["stance"])
            edge["relation_score"] = round(float(edge.get("polarity") or 0) * 100, 1)
            edge["tension"] = round(abs(float(edge.get("polarity") or 0)) * 50, 1)
            return
        edge["stance"] = agg["stance"]
        edge["color"] = agg["color"]
        edge["kind"] = stance_to_kind(agg["stance"])
        edge["relation_score"] = agg["score"]
        edge["tension"] = agg["tension"]
        edge["polarity"] = agg["polarity"]
        edge["events"] = max(edge.get("events") or 0, agg.get("events") or 0)
        edge["n_pos"] = agg.get("n_pos")
        edge["n_neg"] = agg.get("n_neg")
        ids = list(agg.get("analysis_ids") or [])
        if ids:
            prev = list(edge.get("analysis_ids") or [])
            edge["analysis_ids"] = list(dict.fromkeys([*prev, *ids]))

    # 1) Direct co-occurrence edges
    for pair, w in raw_w.items():
        a, b = pair
        jac = jaccard(a, b)
        match = min(100.0, (w * 0.55) + (jac * 40.0) + (min(w, 30) * 0.2))
        pol_w = polarity_acc[pair] / (w or 1.0)
        conf_w = conf_acc[pair] / (w or 1.0)
        aids = list(dict.fromkeys(event_ids.get(pair) or []))
        edge = {
            "source": a,
            "target": b,
            "source_fa": actors_meta[a]["title_fa"],
            "target_fa": actors_meta[b]["title_fa"],
            "weight": round(w, 2),
            "match": round(match, 1),
            "polarity": round(pol_w, 3),
            "confidence": round(conf_w, 3),
            "jaccard": round(jac, 3),
            "kind": _edge_kind(pol_w),
            "events": len(aids) or len(set(event_ids[pair])),
            "analysis_ids": aids,
            "mode": "direct",
        }
        _apply_stance(edge, pair)
        edges_by_pair[pair] = edge

    active = [aid for aid, n in actor_count.items() if n > 0 and aid in actors_meta]
    # Field mesh only among top actors — avoids complete-graph spaghetti
    top_active = sorted(active, key=lambda a: (-actor_count.get(a, 0), -actor_heat.get(a, 0)))[:10]
    top_set = set(top_active)

    # Neighbor index for bridges
    neighbors: dict[str, set[str]] = defaultdict(set)
    for a, b in edges_by_pair:
        neighbors[a].add(b)
        neighbors[b].add(a)

    # 2) Bridge + 3) Field — many-to-many without forcing every weak pair
    for i, a in enumerate(active):
        for b in active[i + 1 :]:
            pair = _pair_key(a, b)
            if pair in edges_by_pair:
                continue

            common = neighbors[a] & neighbors[b]
            bridge_match = 0.0
            if common:
                strengths = []
                for c in common:
                    e1 = edges_by_pair.get(_pair_key(a, c))
                    e2 = edges_by_pair.get(_pair_key(b, c))
                    if e1 and e2:
                        strengths.append(min(e1["match"], e2["match"]))
                if strengths:
                    bridge_match = (sum(strengths) / len(strengths)) * 0.62

            ha, hb = actor_heat_avg(a), actor_heat_avg(b)
            pa, pb = actor_avg_pol(a), actor_avg_pol(b)
            jac = jaccard(a, b)
            field_match = min(
                72.0,
                (math.sqrt(max(ha, 0.0) * max(hb, 0.0)) * 0.55)
                + (abs(pa * pb) * 18.0)
                + (jac * 28.0)
                + (min(actor_count.get(a, 0), actor_count.get(b, 0)) * 3.0),
            ) * 0.55

            # Require real signal: bridge, shared events, or both in top cohort
            allow_field = (
                jac > 0
                or (a in top_set and b in top_set and field_match >= 16)
            )

            if bridge_match >= field_match and bridge_match >= 18:
                match = bridge_match
                mode = "bridge"
                pol_w = (pa + pb) / 2.0
            elif allow_field and field_match >= 16:
                match = field_match
                mode = "field"
                pol_w = (pa + pb) / 2.0
            else:
                continue

            shared_ids = sorted(shared_sets.get(a, set()) & shared_sets.get(b, set()))
            edge = {
                "source": a,
                "target": b,
                "source_fa": actors_meta[a]["title_fa"],
                "target_fa": actors_meta[b]["title_fa"],
                "weight": round(match * 0.35, 2),
                "match": round(match, 1),
                "polarity": round(pol_w, 3),
                "confidence": round(
                    min(
                        1.0,
                        0.35
                        + 0.15 * len(common)
                        + 0.2 * jac
                        + 0.1 * min(actor_count.get(a, 0), actor_count.get(b, 0)),
                    ),
                    3,
                ),
                "jaccard": round(jac, 3),
                "kind": _edge_kind(pol_w),
                "events": len(shared_ids),
                "analysis_ids": shared_ids,
                "mode": mode,
            }
            _apply_stance(edge, pair)
            edges_by_pair[pair] = edge

    edges = list(edges_by_pair.values())

    # Direction: only conflict/mixed with evidence get an arrow.
    # Cooperation / neutral stay undirected (alphabetical endpoints).
    for e in edges:
        a, b = e["source"], e["target"]
        stance = e.get("stance") or "neutral"
        mode = e.get("mode") or "direct"
        events = int(e.get("events") or 0)
        if stance in {"negative", "mixed"} and mode == "direct" and events > 0:
            score_a = actor_heat_avg(a) * 0.7 + actor_count.get(a, 0) * 3.0
            score_b = actor_heat_avg(b) * 0.7 + actor_count.get(b, 0) * 3.0
            # Hotter / more-mentioned actor as pressure source (weak prior)
            if score_b > score_a:
                a, b = b, a
            e["directed"] = True
        else:
            a, b = sorted((a, b))
            e["directed"] = False
        e["source"] = a
        e["target"] = b
        e["source_fa"] = actors_meta[a]["title_fa"]
        e["target_fa"] = actors_meta[b]["title_fa"]

    if edges:
        mx = max(e["match"] for e in edges) or 1.0
        for e in edges:
            # Keep direct edges visually dominant
            scale = 1.0 if e["mode"] == "direct" else 0.82 if e["mode"] == "bridge" else 0.7
            e["strength"] = round(100.0 * e["match"] / mx * scale, 1)
    edges.sort(key=lambda e: (-(1 if e["mode"] == "direct" else 0), -e["match"]))

    # Authoritative pair → news for timeline drill-down
    items_by_id: dict[int, dict[str, Any]] = {}
    for item in enriched:
        if not item.get("in_window"):
            continue
        aid = int(item.get("analysis_id") or 0)
        if aid:
            items_by_id[aid] = item

    for e in edges:
        pair = _pair_key(e["source"], e["target"])
        aids = list(dict.fromkeys([*(e.get("analysis_ids") or []), *(event_ids.get(pair) or [])]))
        agg = stances.get(pair) or {}
        for aid in agg.get("analysis_ids") or []:
            if aid not in aids:
                aids.append(int(aid))
        news: list[dict[str, Any]] = []
        for aid in aids:
            it = items_by_id.get(int(aid))
            if not it:
                continue
            news.append(
                {
                    "analysis_id": int(aid),
                    "title": (it.get("summary_fa") or it.get("title") or "")[:160]
                    or "بدون عنوان",
                    "summary_fa": it.get("summary_fa") or "",
                    "context_fa": it.get("context_fa") or "",
                    "text": it.get("text") or "",
                    "ts": it.get("created_at"),
                    "telegram_url": it.get("post_url"),
                    "band": level_from_tension(float(it.get("item_tension") or 0)),
                    "item_tension": round(float(it.get("item_tension") or 0), 1),
                    "image_url": it.get("image_url"),
                    "source_handle": it.get("source_handle"),
                    "actors": list(it.get("actors") or []),
                    "people": list(it.get("people") or []),
                    "label": it.get("label"),
                }
            )
        news.sort(key=lambda n: str(n.get("ts") or ""))
        e["analysis_ids"] = aids
        e["news"] = news
        e["events"] = max(int(e.get("events") or 0), len(aids), len(news))

    degree: dict[str, float] = defaultdict(float)
    for e in edges:
        degree[e["source"]] += e["match"]
        degree[e["target"]] += e["match"]

    nodes = []
    # Auto board: only actors that appeared in this news window
    for aid, mentions in actor_count.items():
        if mentions <= 0:
            continue
        meta = actors_meta.get(aid) or {"title_fa": aid, "flag": "•", "flag_code": ""}
        heat = actor_heat.get(aid, 0.0)
        avg = (heat / mentions) if mentions else 0.0
        activation = min(100.0, avg * 0.65 + min(40.0, degree[aid] * 0.35))
        nodes.append(
            {
                "id": aid,
                "label": meta.get("title_fa") or aid,
                "flag": meta.get("flag", ""),
                "flag_code": meta.get("flag_code", ""),
                "kind": meta.get("kind", "state"),
                "region": meta.get("region", "other"),
                "mentions": mentions,
                "heat": round(avg, 1),
                "activation": round(activation, 1),
                "degree": round(degree[aid], 1),
                "group": meta.get("region") or _cluster_hint(aid),
            }
        )
    nodes.sort(key=lambda n: -n["activation"])

    communities = _greedy_communities(nodes, edges)
    layout = _seed_layout(nodes)

    # UI callouts: prefer direct many-to-many links
    direct_first = [e for e in edges if e["mode"] == "direct"] + [
        e for e in edges if e["mode"] != "direct"
    ]
    top_matches = [
        {
            "a": e["source_fa"],
            "b": e["target_fa"],
            "match": e["match"],
            "kind": e["kind"],
            "events": e["events"],
            "mode": e["mode"],
        }
        for e in direct_first[:8]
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
            "edges_direct": sum(1 for e in edges if e["mode"] == "direct"),
            "edges_bridge": sum(1 for e in edges if e["mode"] == "bridge"),
            "edges_field": sum(1 for e in edges if e["mode"] == "field"),
            "synapses": len(synapses),
            "mean_match": round(
                sum(e["match"] for e in edges) / len(edges), 1
            )
            if edges
            else 0.0,
        },
    }


def _cluster_hint(aid: str) -> str:
    if aid in {"iran", "hormuz", "saudi", "uae", "qatar", "iraq", "houthis"}:
        return "gulf"
    if aid in {"usa", "israel"}:
        return "west"
    if aid in {"russia", "china"}:
        return "east"
    if aid in {"turkey", "syria", "lebanon"}:
        return "levant"
    if aid in {"pakistan"}:
        return "south"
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

    labels = {n["id"]: n.get("label") or n["id"] for n in nodes}
    out = []
    for i, (_root, members) in enumerate(buckets.items()):
        if len(members) < 2:
            continue
        out.append(
            {
                "id": f"c{i}",
                "members": members,
                "members_fa": [labels.get(m, m) for m in members],
                "size": len(members),
            }
        )
    out.sort(key=lambda c: -c["size"])
    return out


def _geo_xy(lat: float, lng: float) -> dict[str, float]:
    """Equirectangular projection → normalized 0..1 (matches world-map.svg)."""
    x = (float(lng) + 180.0) / 360.0
    y = (90.0 - float(lat)) / 180.0
    return {
        "x": max(0.02, min(0.98, x)),
        "y": max(0.04, min(0.96, y)),
        "lat": float(lat),
        "lng": float(lng),
    }


def _seed_layout(nodes: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """
    Place actors at capital / theater lat/lng (plus normalized x/y for legacy).
    Client Leaflet map pins markers with these coordinates.
    """
    # Geographic anchors — prefer country visual centers (inside borders), not
    # coastal capitals that hug the edge of large states on a world basemap.
    geo: dict[str, tuple[float, float]] = {
        "usa": (39.5, -98.0),
        "uk": (54.0, -2.5),
        "france": (46.6, 2.5),
        "germany": (51.2, 10.4),
        "spain": (40.2, -3.7),
        "russia": (61.5, 90.0),
        "ukraine": (49.0, 31.5),
        "poland": (52.1, 19.4),
        "belarus": (53.7, 28.0),
        "turkey": (39.0, 35.2),
        "syria": (35.0, 38.5),
        "lebanon": (33.9, 35.8),
        "israel": (31.5, 35.0),
        "palestine": (31.9, 35.2),
        "jordan": (31.2, 36.5),
        "iraq": (33.2, 43.7),
        "iran": (32.5, 53.5),
        "saudi": (23.9, 44.5),
        "qatar": (25.3, 51.2),
        "uae": (23.8, 54.3),
        "kuwait": (29.3, 47.5),
        "bahrain": (26.0, 50.5),
        "oman": (21.5, 57.0),
        "yemen": (15.5, 47.5),
        "houthis": (15.35, 44.2),
        # Strait of Hormuz narrows (water between Iran & Musandam)
        "hormuz": (26.5667, 56.25),
        "egypt": (26.8, 30.8),
        "sudan": (15.5, 30.0),
        "libya": (27.0, 17.0),
        "pakistan": (30.0, 69.0),
        "india": (22.0, 79.0),
        "afghanistan": (33.9, 66.0),
        "china": (35.9, 103.8),
        "japan": (36.5, 138.0),
        "north_korea": (40.0, 127.0),
        "south_korea": (36.4, 128.0),
        "azerbaijan": (40.3, 47.7),
        "armenia": (40.2, 44.9),
        "hamas": (31.5, 34.47),
        "hezbollah": (33.85, 35.55),
        "nato": (50.8503, 4.3517),  # Brussels HQ
        "eu": (50.1, 9.2),  # Central Europe between FR/DE
    }
    layout: dict[str, dict[str, float]] = {}
    unknown = [n for n in nodes if n["id"] not in geo]
    for n in nodes:
        if n["id"] in geo:
            lat, lng = geo[n["id"]]
            layout[n["id"]] = _geo_xy(lat, lng)
    # Unknown actors: slight jitter near region centroids so the map stays readable
    region_anchor = {
        "gulf": (26.0, 50.0),
        "levant": (33.5, 36.0),
        "europe": (50.0, 10.0),
        "west": (38.0, -90.0),
        "east": (35.0, 120.0),
        "south": (28.0, 70.0),
        "other": (20.0, 0.0),
    }
    for i, n in enumerate(unknown):
        region = str(n.get("region") or n.get("group") or "other")
        lat0, lng0 = region_anchor.get(region, region_anchor["other"])
        ang = (i / max(1, len(unknown))) * 6.2832
        lat = lat0 + 6.0 * math.sin(ang)
        lng = lng0 + 8.0 * math.cos(ang)
        layout[n["id"]] = _geo_xy(lat, lng)
    return layout
