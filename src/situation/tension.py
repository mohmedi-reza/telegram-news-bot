"""
Trust-weighted geopolitical tension index.

Design (inspired by conflict-event indices, adapted to fact-checked Telegram news):

  item_tension = clamp( severity(material, verbal) + theater ) × trust(label, confidence)

- Truth score is NOT severity. A verified flu story must not raise tension.
- Trust dampens false / weak claims so war rumors barely move the index.
- Aggregate blends intensity + prevalence, with sample-size damping and median
  stability so a few hot posts cannot alone declare "war".
"""

from __future__ import annotations

from typing import Any

# Material / kinetic conflict — high severity (longest phrases first for matching)
MATERIAL_TERMS: tuple[tuple[str, float], ...] = (
    ("حمله ورید", 11.0),
    ("حملهٔ هوایی", 11.0),
    ("حمله هوایی", 11.0),
    ("airstrike", 11.0),
    ("air strike", 11.0),
    ("بمباران", 12.0),
    ("تهاجم", 12.0),
    ("invasion", 12.0),
    ("انفجار", 10.0),
    ("درگیری", 8.5),
    ("شلیک", 8.0),
    ("حمله", 9.0),
    ("attack", 9.0),
    ("strike", 8.0),
    ("موشک", 7.0),
    ("missile", 7.0),
    ("پهپاد", 5.5),
    ("جنگ", 10.0),
    ("war", 10.0),
)

# Verbal / posture / coercive — medium severity
VERBAL_TERMS: tuple[tuple[str, float], ...] = (
    ("آماده باش", 6.0),
    ("آماده‌باش", 6.0),
    ("بسته شدن", 4.5),
    ("تهدید", 5.5),
    ("threat", 5.5),
    ("تحریم", 4.0),
    ("sanction", 4.0),
    ("escalation", 5.0),
    ("تنش", 3.0),
    ("نفتکش", 4.0),
    ("ناوگروه", 4.5),
    ("carrier strike", 5.0),
    ("deterrence", 3.5),
)

# Flashpoint bonuses — only applied when there is real conflict severity
FLASHPOINT_PAIRS: tuple[tuple[frozenset[str], float], ...] = (
    (frozenset({"iran", "israel"}), 12.0),
    (frozenset({"iran", "usa"}), 11.0),
    (frozenset({"israel", "lebanon"}), 8.0),
    (frozenset({"israel", "syria"}), 7.0),
    (frozenset({"usa", "houthis"}), 8.0),
    (frozenset({"iran", "nato"}), 7.0),
)

BAND_THRESHOLDS = (
    (70.0, "critical", "بحرانی — سیگنال درگیری سنگین و پرتکرار"),
    (48.0, "elevated", "تنش — سیگنال درگیری بالاتر از سطح عادی"),
    (22.0, "watch", "تحت‌نظر — سیگنال پراکنده یا ضعیف"),
    (0.0, "calm", "آرام — خبر تنش‌زای جدی دیده نمی‌شود"),
)

_LABEL_TRUST = {
    "verified": 1.0,
    "likely_true": 0.88,
    "unverified": 0.58,
    "opinion": 0.34,
    "likely_false": 0.20,
    "false": 0.10,
}


def _clamp(n: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, n))


def match_weighted_terms(text: str, terms: tuple[tuple[str, float], ...]) -> tuple[float, list[str]]:
    """Sum weights for distinct term hits; longer phrases win overlapping English stubs."""
    t = (text or "").lower()
    if not t:
        return 0.0, []
    used_spans: list[tuple[int, int]] = []
    hits: list[str] = []
    total = 0.0
    for term, weight in sorted(terms, key=lambda kv: (-len(kv[0]), -kv[1])):
        needle = term.lower()
        start = 0
        found = False
        while True:
            idx = t.find(needle, start)
            if idx < 0:
                break
            end = idx + len(needle)
            overlap = any(not (end <= a or idx >= b) for a, b in used_spans)
            if not overlap:
                used_spans.append((idx, end))
                found = True
                break
            start = idx + 1
        if found:
            total += weight
            hits.append(term)
    return total, hits


def signal_trust(*, label: str, confidence: int | float | None) -> float:
    """
    How much this fact-check may move the tension index.
    Separates evidentiary trust from conflict severity.
    """
    label_w = _LABEL_TRUST.get((label or "").lower().strip(), 0.45)
    try:
        conf = float(confidence if confidence is not None else 55)
    except (TypeError, ValueError):
        conf = 55.0
    conf = _clamp(conf) / 100.0
    # Confidence never fully zeros a verified signal, nor fully trusts a weak one.
    conf_w = 0.40 + 0.60 * conf
    return _clamp(label_w * conf_w, 0.05, 1.0)


def score_item_tension(
    *,
    text: str,
    actors: list[str],
    label: str,
    confidence: int | float | None,
) -> dict[str, Any]:
    """
    Per-news tension contribution 0..100 with transparent breakdown.
    """
    actor_set = {a for a in actors if a}
    mat_raw, mat_hits = match_weighted_terms(text, MATERIAL_TERMS)
    verb_raw, verb_hits = match_weighted_terms(text, VERBAL_TERMS)

    material = min(55.0, mat_raw)
    verbal = min(28.0, verb_raw)
    # When kinetic signals exist, verbal posture adds less (avoid double-count rhetoric).
    severity = material + verbal * (0.55 if material >= 8 else 1.0)
    severity = min(72.0, severity)

    theater = 0.0
    theater_tags: list[str] = []
    if severity >= 8.0:
        if "hormuz" in actor_set:
            theater += 14.0
            theater_tags.append("hormuz")
        for pair, bonus in FLASHPOINT_PAIRS:
            if pair.issubset(actor_set):
                theater += bonus
                theater_tags.append("+".join(sorted(pair)))
        if len(actor_set) >= 3 and severity >= 14.0:
            theater += 5.0
            theater_tags.append("multi_actor")
        theater = min(28.0, theater)

    trust = signal_trust(label=label, confidence=confidence)
    if severity < 6.0:
        # Non-conflict / soft news: tiny residual only
        tension = min(8.0, severity * trust)
    else:
        tension = _clamp((severity + theater) * trust)

    return {
        "item_tension": round(tension, 1),
        "severity": round(severity, 1),
        "material": round(material, 1),
        "verbal": round(verbal, 1),
        "theater": round(theater, 1),
        "trust": round(trust, 3),
        "material_hits": mat_hits,
        "verbal_hits": verb_hits,
        "theater_tags": theater_tags,
        "escalation_terms": len(mat_hits) + len(verb_hits),
    }


def level_from_tension(tension: float) -> str:
    t = float(tension or 0)
    if t >= 70:
        return "critical"
    if t >= 50:
        return "elevated"
    if t >= 28:
        return "watch"
    return "calm"


def band_from_pct(pct: float) -> tuple[str, str]:
    for threshold, band, band_fa in BAND_THRESHOLDS:
        if pct >= threshold:
            return band, band_fa
    return "calm", BAND_THRESHOLDS[-1][2]


# Absolute calendar half-life so 7/14/30 differ by membership, not by
# rescaling the same recent posts when history is still short.
_RECENCY_HALF_LIFE_DAYS = 2.5


def _recency_weight(*, age_days: float | None, rank: int, window_days: float) -> float:
    """
    Time-based decay by real age (days), independent of selected window length.

    Window only decides which items are included; identical membership →
    identical weights. Rank is a fallback when timestamps are missing.
    """
    window_days = max(1.0, float(window_days))
    if age_days is None:
        age_days = (rank / max(1, rank + 5)) * window_days
    age_days = max(0.0, float(age_days))
    return max(0.08, 0.5 ** (age_days / _RECENCY_HALF_LIFE_DAYS))


def aggregate_escalation(
    item_rows: list[dict[str, Any]],
    *,
    window_days: float = 7.0,
) -> dict[str, Any]:
    """
    Build board-level escalation % from per-item tension rows.

    Each row needs: item_tension, severity, trust; optional age_days.
    Intensity is computed on conflict-bearing items only so soft news
    does not dilute the index; prevalence uses the full window.
    """
    empty = {
        "mean_tension": 0.0,
        "median_tension": 0.0,
        "hot_share": 0.0,
        "conflict_share": 0.0,
        "mean_severity": 0.0,
        "mean_trust": 0.0,
        "sample_size": 0,
        "conflict_n": 0,
    }
    if not item_rows:
        band, band_fa = band_from_pct(0.0)
        return {
            "escalation_pct": 0.0,
            "band": band,
            "band_fa": band_fa,
            "index_confidence": 0,
            "components": empty,
        }

    tensions: list[float] = []
    trusts: list[float] = []
    severities: list[float] = []
    weights: list[float] = []
    conflict_flags: list[bool] = []

    for i, row in enumerate(item_rows):
        t = float(row.get("item_tension") or 0.0)
        trust = float(row.get("trust") if row.get("trust") is not None else 0.55)
        sev = float(row.get("severity") or 0.0)
        age = row.get("age_days")
        try:
            age_f = float(age) if age is not None else None
        except (TypeError, ValueError):
            age_f = None
        recency = _recency_weight(age_days=age_f, rank=i, window_days=window_days)
        w = max(0.05, trust * recency)
        tensions.append(t)
        trusts.append(trust)
        severities.append(sev)
        weights.append(w)
        conflict_flags.append(sev >= 6.0 or t >= 5.0)

    wsum = sum(weights) or 1.0
    mean_trust = sum(tr * w for tr, w in zip(trusts, weights)) / wsum

    conflict_idx = [i for i, flag in enumerate(conflict_flags) if flag]
    conflict_w = sum(weights[i] for i in conflict_idx)
    conflict_share = 100.0 * conflict_w / wsum

    if conflict_idx:
        # Emphasize hotter items so a few sharp signals are not drowned
        # by many mild keyword hits.
        emph = [
            weights[i] * (1.0 + tensions[i] / 45.0) for i in conflict_idx
        ]
        e_sum = sum(emph) or 1.0
        mean_tension = sum(tensions[i] * emph[j] for j, i in enumerate(conflict_idx)) / e_sum
        mean_severity = (
            sum(severities[i] * emph[j] for j, i in enumerate(conflict_idx)) / e_sum
        )
        ordered = sorted(tensions[i] for i in conflict_idx)
        mid = len(ordered) // 2
        if len(ordered) % 2:
            median_tension = ordered[mid]
        else:
            median_tension = 0.5 * (ordered[mid - 1] + ordered[mid])
        hot_w = sum(weights[i] for i in conflict_idx if tensions[i] >= 28.0)
        hot_share = 100.0 * hot_w / wsum
    else:
        mean_tension = 0.0
        median_tension = 0.0
        mean_severity = 0.0
        hot_share = 0.0

    # Intensity among conflict news + how widespread conflict coverage is
    blended = 0.60 * mean_tension + 0.25 * conflict_share + 0.15 * hot_share
    blended = 0.85 * blended + 0.15 * median_tension

    n = len(item_rows)
    baseline = 14.0
    if n < 8:
        damp = n / 8.0
        blended = baseline * (1.0 - damp) + blended * damp

    pct = round(_clamp(blended), 1)
    band, band_fa = band_from_pct(pct)

    size_part = min(1.0, n / 12.0)
    index_confidence = int(round(100.0 * (0.45 * size_part + 0.55 * mean_trust)))

    return {
        "escalation_pct": pct,
        "band": band,
        "band_fa": band_fa,
        "index_confidence": index_confidence,
        "components": {
            "mean_tension": round(mean_tension, 1),
            "median_tension": round(median_tension, 1),
            "hot_share": round(hot_share, 1),
            "conflict_share": round(conflict_share, 1),
            "mean_severity": round(mean_severity, 1),
            "mean_trust": round(mean_trust, 3),
            "sample_size": n,
            "conflict_n": len(conflict_idx),
        },
    }
