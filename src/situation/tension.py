"""
Trust-weighted geopolitical tension index.

Design:
  item_tension = clamp( severity(material, verbal) + theater ) × trust(label, confidence)
                 × polarity (escalation vs de-escalation / negation)

- Truth score is NOT severity. A verified flu story must not raise tension.
- Rhetoric about "حمله" that is negated ("نباید حمله کند") must not look like a strike.
- Aggregate is intensity-first: a flood of soft keyword hits must not pin the board
  at ~25% "watch" when median conflict is mild.
"""

from __future__ import annotations

import re
from typing import Any

# Material / kinetic conflict — high severity (longest phrases first)
MATERIAL_TERMS: tuple[tuple[str, float], ...] = (
    ("حمله ورید", 20.0),
    ("حملهٔ هوایی", 22.0),
    ("حمله هوایی", 22.0),
    ("حملات هوایی", 22.0),
    ("حملات موشکی", 22.0),
    ("حمله موشکی", 22.0),
    ("airstrike", 22.0),
    ("air strike", 22.0),
    ("بمباران", 24.0),
    ("تهاجم", 20.0),
    ("invasion", 20.0),
    ("انفجار", 16.0),
    ("درگیری مسلحانه", 18.0),
    ("درگیری", 9.0),
    ("شلیک", 12.0),
    ("حمله مشترک", 18.0),
    ("حملهٔ مشترک", 18.0),
    ("حملات", 8.0),
    ("حمله", 5.5),  # bare "attack" — needs kinetic context or stays soft
    ("attack", 6.0),
    ("strike", 6.0),
    ("موشک", 10.0),
    ("missile", 10.0),
    ("پهپاد", 8.0),
    ("جنگ تمام‌عیار", 22.0),
    ("جنگ", 5.0),  # bare "war" often rhetorical
    ("war", 5.0),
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
    ("تنش", 2.5),
    ("نفتکش", 4.0),
    ("ناوگروه", 4.5),
    ("carrier strike", 5.0),
    ("deterrence", 3.5),
)

# Softens / reverses polarity when news is restraint, denial, or non-event
DE_ESCALATION_TERMS: tuple[tuple[str, float], ...] = (
    ("آتش‌بس", 0.22),
    ("آتش بس", 0.22),
    ("ceasefire", 0.22),
    ("صلح", 0.35),
    ("کاهش تنش", 0.30),
    ("آرام‌سازی", 0.35),
    ("توقف حمله", 0.25),
    ("توقف حملات", 0.25),
    ("نباید حمله", 0.20),
    ("اجازه حمله ن", 0.22),
    ("عدم اعطای مجوز", 0.28),
    ("مجوز نداد", 0.28),
    ("گزارش نکرده", 0.18),
    ("تأیید نکرده", 0.20),
    ("تایید نکرده", 0.20),
    ("تأیید نشده", 0.28),
    ("تایید نشده", 0.28),
    ("denied", 0.22),
    ("not reported", 0.18),
    ("unconfirmed", 0.30),
    ("دیپلماسی", 0.45),
    ("مذاکره", 0.50),
    ("توافق", 0.55),
)

# Windowed negation around a hit (characters before the term)
_NEGATION_RE = re.compile(
    r"(نباید|نمی‌کند|نمیکند|نکرد|نخواهد|لغو|توقف|منع|بدون|جلوگیری|"
    r"should\s+not|won't|will\s+not|halt|stop|cancel|no\s+permission|"
    r"forbid|denied|against).{0,72}$",
    re.IGNORECASE | re.DOTALL,
)

# Kinetic context near bare attack/war words → restore full weight
_KINETIC_NEAR_RE = re.compile(
    r"(موشک|هوایی|بمب|انفجار|شلیک|پهپاد|توپخانه|حمله\s*ورید|"
    r"missile|airstrike|bombard|drone|artillery|shelling)",
    re.IGNORECASE,
)

FLASHPOINT_PAIRS: tuple[tuple[frozenset[str], float], ...] = (
    (frozenset({"iran", "israel"}), 12.0),
    (frozenset({"iran", "usa"}), 11.0),
    (frozenset({"israel", "lebanon"}), 8.0),
    (frozenset({"israel", "syria"}), 7.0),
    (frozenset({"israel", "palestine"}), 7.0),
    (frozenset({"usa", "houthis"}), 8.0),
    (frozenset({"saudi", "houthis"}), 9.0),
    (frozenset({"iran", "nato"}), 7.0),
)

# Board bands — aligned with per-item levels
BAND_THRESHOLDS = (
    (68.0, "critical", "بحرانی — درگیری مسلحانه یا سیگنال جنگی پرتکرار و معتبر"),
    (42.0, "elevated", "تنش — سیگنال درگیری واقعی بالاتر از سطح عادی"),
    (18.0, "watch", "تحت‌نظر — سیگنال محدود یا عمدتاً لفظی"),
    (0.0, "calm", "آرام — خبر تنش‌زای جدی دیده نمی‌شود"),
)

_LABEL_TRUST = {
    "verified": 1.0,
    "likely_true": 0.88,
    "unverified": 0.52,
    "opinion": 0.28,
    "likely_false": 0.16,
    "false": 0.08,
}

# Lone rhetorical stems — need kinetic neighborhood for full credit
_BARE_MATERIAL = frozenset({"حمله", "حملات", "جنگ", "war", "attack", "strike"})


def _clamp(n: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, n))


def match_weighted_terms(
    text: str,
    terms: tuple[tuple[str, float], ...],
    *,
    respect_negation: bool = False,
) -> tuple[float, list[str]]:
    """Sum weights for distinct term hits; longer phrases win overlapping stubs."""
    t = (text or "").lower()
    if not t:
        return 0.0, []
    used_spans: list[tuple[int, int]] = []
    hits: list[str] = []
    total = 0.0
    for term, weight in sorted(terms, key=lambda kv: (-len(kv[0]), -kv[1])):
        needle = term.lower()
        start = 0
        found_span: tuple[int, int] | None = None
        while True:
            idx = t.find(needle, start)
            if idx < 0:
                break
            end = idx + len(needle)
            overlap = any(not (end <= a or idx >= b) for a, b in used_spans)
            if not overlap:
                found_span = (idx, end)
                break
            start = idx + 1
        if not found_span:
            continue
        idx, end = found_span
        w = float(weight)
        if respect_negation:
            prefix = t[max(0, idx - 80) : idx]
            if _NEGATION_RE.search(prefix):
                # Negated attack/war mention → almost no kinetic credit
                w *= 0.12
            elif needle in _BARE_MATERIAL:
                window = t[max(0, idx - 48) : min(len(t), end + 48)]
                if not _KINETIC_NEAR_RE.search(window):
                    # Rhetoric / abstract mention without kinetic context
                    w *= 0.35
        used_spans.append((idx, end))
        total += w
        hits.append(term)
    return total, hits


def de_escalation_factor(text: str) -> tuple[float, list[str]]:
    """Return multiplier 0..1 from peace / restraint language (lowest wins)."""
    t = (text or "").lower()
    if not t:
        return 1.0, []
    factor = 1.0
    hits: list[str] = []
    for term, mul in DE_ESCALATION_TERMS:
        if term.lower() in t:
            factor = min(factor, mul)
            hits.append(term)
    return factor, hits


def signal_trust(*, label: str, confidence: int | float | None) -> float:
    """
    How much this fact-check may move the tension index.
    Separates evidentiary trust from conflict severity.
    """
    label_w = _LABEL_TRUST.get((label or "").lower().strip(), 0.40)
    try:
        conf = float(confidence if confidence is not None else 55)
    except (TypeError, ValueError):
        conf = 55.0
    conf = _clamp(conf) / 100.0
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
    mat_raw, mat_hits = match_weighted_terms(
        text, MATERIAL_TERMS, respect_negation=True
    )
    verb_raw, verb_hits = match_weighted_terms(text, VERBAL_TERMS)
    damp, damp_hits = de_escalation_factor(text)

    material = min(55.0, mat_raw)
    verbal = min(28.0, verb_raw)
    # When kinetic signals exist, verbal posture adds less (avoid double-count rhetoric).
    severity = material + verbal * (0.45 if material >= 8 else 1.0)
    severity = min(72.0, severity) * damp

    theater = 0.0
    theater_tags: list[str] = []
    if severity >= 10.0:
        if "hormuz" in actor_set:
            theater += 14.0
            theater_tags.append("hormuz")
        for pair, bonus in FLASHPOINT_PAIRS:
            if pair.issubset(actor_set):
                theater += bonus
                theater_tags.append("+".join(sorted(pair)))
        if len(actor_set) >= 3 and severity >= 16.0:
            theater += 5.0
            theater_tags.append("multi_actor")
        theater = min(28.0, theater) * (0.55 + 0.45 * damp)

    trust = signal_trust(label=label, confidence=confidence)
    # Clear kinetic phrases keep more weight even if confidence is mid-range
    kinetic_hits = [
        h
        for h in mat_hits
        if h
        in {
            "حملات موشکی",
            "حمله موشکی",
            "حمله هوایی",
            "حملهٔ هوایی",
            "حملات هوایی",
            "بمباران",
            "حمله ورید",
            "airstrike",
            "air strike",
            "تهاجم",
            "invasion",
            "درگیری مسلحانه",
        }
    ]
    if kinetic_hits and damp >= 0.85:
        severity = max(severity, 20.0)
        trust_eff = max(trust, 0.72)
    else:
        trust_eff = trust

    if severity < 8.0:
        # Non-conflict / soft / negated rhetoric: tiny residual only
        tension = min(6.0, severity * trust_eff)
    else:
        tension = _clamp((severity + theater) * trust_eff)

    return {
        "item_tension": round(tension, 1),
        "severity": round(severity, 1),
        "material": round(material, 1),
        "verbal": round(verbal, 1),
        "theater": round(theater, 1),
        "trust": round(trust, 3),
        "polarity": round(damp, 3),
        "material_hits": mat_hits,
        "verbal_hits": verb_hits,
        "deescalation_hits": damp_hits,
        "theater_tags": theater_tags,
        "escalation_terms": len(mat_hits) + len(verb_hits),
    }


def level_from_tension(tension: float) -> str:
    """Per-item band — same cut-points as board bands."""
    t = float(tension or 0)
    if t >= 68:
        return "critical"
    if t >= 42:
        return "elevated"
    if t >= 18:
        return "watch"
    return "calm"


def band_from_pct(pct: float) -> tuple[str, str]:
    for threshold, band, band_fa in BAND_THRESHOLDS:
        if pct >= threshold:
            return band, band_fa
    return "calm", BAND_THRESHOLDS[-1][2]


_RECENCY_HALF_LIFE_DAYS = 2.5


def _recency_weight(*, age_days: float | None, rank: int, window_days: float) -> float:
    """Time-based decay by real age (days), independent of selected window length."""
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
    Board-level escalation % from per-item tension rows.

    Intensity-first: soft keyword spam must not inflate conflict_share into a
    permanent ~25% "watch" floor. Real kinetic / high-trust signals dominate.
    """
    empty = {
        "mean_tension": 0.0,
        "median_tension": 0.0,
        "p75_tension": 0.0,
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
            "methodology": methodology_payload(empty, pct=0.0, band=band, band_fa=band_fa),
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
        mat = float(row.get("material") or 0.0)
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
        # Real conflict: meaningful severity after polarity, not every keyword tick
        conflict_flags.append(sev >= 12.0 or (mat >= 9.0 and t >= 14.0))

    wsum = sum(weights) or 1.0
    mean_trust = sum(tr * w for tr, w in zip(trusts, weights)) / wsum

    conflict_idx = [i for i, flag in enumerate(conflict_flags) if flag]
    conflict_w = sum(weights[i] for i in conflict_idx)
    conflict_share = 100.0 * conflict_w / wsum

    if conflict_idx:
        # Emphasize hotter, trusted items
        emph = [
            weights[i] * (1.0 + tensions[i] / 40.0) ** 1.15 for i in conflict_idx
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
        p75_i = int(round(0.75 * (len(ordered) - 1)))
        p75_tension = ordered[p75_i]
        hot_w = sum(weights[i] for i in conflict_idx if tensions[i] >= 36.0)
        hot_share = 100.0 * hot_w / wsum
    else:
        mean_tension = 0.0
        median_tension = 0.0
        p75_tension = 0.0
        mean_severity = 0.0
        hot_share = 0.0

    # Intensity-first + ACLED-style √ dampening on prevalence
    # √share compresses raw counts; scale keeps prevalence a supporting term.
    intensity = 0.50 * mean_tension + 0.30 * p75_tension + 0.20 * median_tension
    conflict_damp = (max(0.0, conflict_share) ** 0.5) * 2.8
    hot_damp = (max(0.0, hot_share) ** 0.5) * 2.8
    if intensity < 16.0:
        prevalence = 0.45 * conflict_damp + 0.25 * hot_damp
    elif intensity < 32.0:
        prevalence = 0.70 * conflict_damp + 0.45 * hot_damp
    else:
        prevalence = 0.85 * conflict_damp + 0.60 * hot_damp
    blended = intensity + prevalence

    n = len(item_rows)
    if n < 6:
        blended *= n / 6.0

    pct = round(_clamp(blended), 1)
    band, band_fa = band_from_pct(pct)

    size_part = min(1.0, n / 14.0)
    index_confidence = int(round(100.0 * (0.40 * size_part + 0.60 * mean_trust)))

    components = {
        "mean_tension": round(mean_tension, 1),
        "median_tension": round(median_tension, 1),
        "p75_tension": round(p75_tension, 1),
        "hot_share": round(hot_share, 1),
        "conflict_share": round(conflict_share, 1),
        "mean_severity": round(mean_severity, 1),
        "mean_trust": round(mean_trust, 3),
        "sample_size": n,
        "conflict_n": len(conflict_idx),
        "intensity": round(intensity, 1),
        "prevalence": round(prevalence, 1),
    }

    return {
        "escalation_pct": pct,
        "band": band,
        "band_fa": band_fa,
        "index_confidence": index_confidence,
        "components": components,
        "methodology": methodology_payload(components, pct=pct, band=band, band_fa=band_fa),
    }


def methodology_payload(
    components: dict[str, Any] | None = None,
    *,
    pct: float = 0.0,
    band: str = "calm",
    band_fa: str = "",
) -> dict[str, Any]:
    """
    Public, user-facing explanation of the Trust News tension engine.

    Grounded in established event-data practice:
    - Goldstein / CAMEO: Material vs Verbal conflict continuum
    - GDELT Atlas GPR: trust-weighted tension share, no fabricated zeros
    - ACLED Conflict Index: intensity + prevalence with √ dampening
    """
    c = components or {}
    return {
        "engine": "Trust Tension Engine v2",
        "version": "2.1",
        "score": pct,
        "band": band,
        "band_fa": band_fa,
        "title_fa": "جزئیات شاخص تنش",
        "subtitle_fa": "مقادیر محاسبه‌شده و منابع روش‌شناختی",
        "live": {
            "intensity": c.get("intensity"),
            "prevalence": c.get("prevalence"),
            "mean_tension": c.get("mean_tension"),
            "median_tension": c.get("median_tension"),
            "p75_tension": c.get("p75_tension"),
            "conflict_share": c.get("conflict_share"),
            "hot_share": c.get("hot_share"),
            "mean_trust": c.get("mean_trust"),
            "sample_size": c.get("sample_size"),
            "conflict_n": c.get("conflict_n"),
            "mean_severity": c.get("mean_severity"),
        },
        "live_labels_fa": {
            "intensity": "شدت ترکیبی",
            "prevalence": "شیوع کنترل‌شده",
            "mean_tension": "میانگین تنش درگیری",
            "median_tension": "میانه تنش",
            "p75_tension": "چارک بالای تنش (P75)",
            "conflict_share": "سهم خبرهای درگیری",
            "hot_share": "سهم خبرهای داغ",
            "mean_trust": "میانگین اعتماد",
            "sample_size": "تعداد خبر در بازه",
            "conflict_n": "تعداد خبر درگیری",
            "mean_severity": "میانگین شدت خام",
        },
        "refs": [
            {"name": "Goldstein 1992 — Conflict-Cooperation Scale (WEIS/CAMEO)"},
            {"name": "GDELT Atlas GPR — trust-weighted geopolitical tension share"},
            {"name": "ACLED Conflict Index — Deadliness · Danger · Diffusion · √ dampening"},
            {"name": "Caldara & Iacoviello GPR — news-based geopolitical risk tradition"},
        ],
    }
