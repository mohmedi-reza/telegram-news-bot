"""Orchestrate Epoch + Wikidata + Wikipedia into one country history payload."""

from __future__ import annotations

import logging
import time
from typing import Any

from src.history import epoch as epoch_mod
from src.history import wikidata as wd
from src.history import wikipedia as wiki

logger = logging.getLogger(__name__)

# Simple process cache: iso -> (expires_at, payload)
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL = 6 * 3600


def get_country_history(
    iso: str,
    *,
    lang: str = "fa",
    include_section_texts: bool = True,
    enrich_polity_labels: bool = True,
    rulers_limit: int = 200,
    polities_limit: int = 300,
    use_cache: bool = True,
) -> dict[str, Any]:
    iso_u = iso.strip().upper()
    if iso_u == "UK":
        iso_u = "GB"

    cache_key = f"{iso_u}:{lang}:{int(include_section_texts)}:{int(enrich_polity_labels)}"
    now = time.time()
    if use_cache and cache_key in _CACHE:
        exp, payload = _CACHE[cache_key]
        if exp > now:
            return payload

    errors: list[str] = []
    sources_used: list[str] = []

    # --- country meta ---
    meta = None
    try:
        meta = wd.country_meta(iso_u)
    except Exception as exc:
        errors.append(f"wikidata_meta: {exc}")
        logger.warning("country_meta failed: %s", exc)

    if not meta:
        meta = {
            "iso": iso_u,
            "qid": None,
            "name_fa": iso_u,
            "name_en": epoch_mod.epoch_country_name(iso_u),
            "capital_fa": None,
        }

    # --- ① Epoch polities ---
    polities: list[dict[str, Any]] = []
    try:
        polities = epoch_mod.polities_for_country(
            iso_u,
            country_en=meta.get("name_en"),
            limit=polities_limit,
        )
        if polities:
            sources_used.append("epoch")
    except Exception as exc:
        errors.append(f"epoch: {exc}")
        logger.warning("epoch failed: %s", exc)

    if enrich_polity_labels and polities:
        try:
            names = [p["name_en"] for p in polities if p.get("name_en")]
            # Enrich a capped sample (oldest + newest) to keep latency reasonable
            sample = _sample_names(names, cap=24)
            labels = wd.fa_labels_for_english_names(sample, limit=24)
            for p in polities:
                fa = labels.get(p["name_en"])
                if fa:
                    p["name_fa"] = fa
            if labels:
                sources_used.append("wikidata_labels")
        except Exception as exc:
            errors.append(f"polity_labels: {exc}")

    # --- ② Wikidata office holders + dynasty/Wikipedia monarch lists ---
    rulers: list[dict[str, Any]] = []
    try:
        from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout

        from src.history import monarchs as monarchs_mod

        offices: list[str] = []
        for key in ("head_of_state_office", "head_of_government_office"):
            if meta.get(key):
                offices.append(meta[key])
        offices.extend(wd.EXTRA_OFFICES.get(iso_u, []))

        def _fetch_office_rulers() -> list[dict[str, Any]]:
            return wd.rulers_for_country(iso_u, offices=offices, limit=rulers_limit)

        def _fetch_historical_rulers() -> list[dict[str, Any]]:
            return monarchs_mod.historical_rulers_for_country(
                iso_u,
                name_en=meta.get("name_en"),
                name_fa=meta.get("name_fa"),
            )

        office_rulers: list[dict[str, Any]] = []
        hist_rulers: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_office = pool.submit(_fetch_office_rulers)
            fut_hist = pool.submit(_fetch_historical_rulers)
            try:
                office_rulers = fut_office.result(timeout=28)
            except FuturesTimeout:
                errors.append("rulers: timeout")
                office_rulers = []
            try:
                hist_rulers = fut_hist.result(timeout=45)
            except FuturesTimeout:
                errors.append("historical_rulers: timeout")
                hist_rulers = []

        rulers = monarchs_mod.merge_rulers(hist_rulers, office_rulers)
        if office_rulers:
            sources_used.append("wikidata_rulers")
        if any(r.get("source") == "wikidata_dynasty" for r in hist_rulers):
            sources_used.append("wikidata_dynasties")
        if any(r.get("source") == "wikipedia_list" for r in hist_rulers):
            sources_used.append("wikipedia_monarchs")
    except Exception as exc:
        errors.append(f"rulers: {exc}")
        logger.warning("rulers failed: %s", exc)

    # --- ③ Wikipedia narrative (FA preferred) ---
    # Structure: top-level TOC sections = chronological periods
    # (prehistory → ancient → medieval → modern). Prefer FA; else EN.
    narrative: dict[str, Any] = {
        "lang": None,
        "title": None,
        "url": None,
        "summary": "",
        "description": "",
        "thumbnail": None,
        "fallback_from_en": False,
        "periods": [],
        "period_texts": [],
    }
    # Prefer local title map + «تاریخ {name}» guess — SPARQL sitelinks are slow/flaky
    guesses = wd.guess_history_titles(meta["name_fa"], meta["name_en"])
    FA_HISTORY_TITLES = {
        "US": "تاریخ ایالات متحده آمریکا",
        "IR": "تاریخ ایران",
        "FR": "تاریخ فرانسه",
        "CN": "تاریخ چین",
        "JP": "تاریخ ژاپن",
        "DE": "تاریخ آلمان",
        "GB": "تاریخ انگلستان",
        "RU": "تاریخ روسیه",
        "TR": "تاریخ ترکیه",
        "EG": "تاریخ مصر",
        "IN": "تاریخ هند",
        "IT": "تاریخ ایتالیا",
        "ES": "تاریخ اسپانیا",
        "BR": "تاریخ برزیل",
        "CA": "تاریخ کانادا",
        "AU": "تاریخ استرالیا",
        "MX": "تاریخ مکزیک",
        "KR": "تاریخ کره",
        "IQ": "تاریخ عراق",
        "AF": "تاریخ افغانستان",
        "PK": "تاریخ پاکستان",
        "SA": "تاریخ عربستان سعودی",
        "IL": "تاریخ اسرائیل",
    }
    EN_HISTORY_TITLES = {
        "US": "History of the United States",
        "IR": "History of Iran",
        "GB": "History of the United Kingdom",
        "RU": "History of Russia",
        "CN": "History of China",
        "KR": "History of Korea",
    }
    sitelinks: dict[str, str | None] = {
        "fa": FA_HISTORY_TITLES.get(iso_u),
        "en": EN_HISTORY_TITLES.get(iso_u),
    }

    try:
        resolved = wiki.resolve_history_page(
            fa_title=sitelinks.get("fa"),
            en_title=sitelinks.get("en"),
            guess_fa=guesses["fa"],
            guess_en=guesses["en"],
        )
        if resolved.get("title") and resolved.get("lang"):
            lang_w = resolved["lang"]
            title = resolved["title"]
            summ = wiki.summary(lang_w, title)
            periods = wiki.periods(lang_w, title)
            period_texts: list[dict[str, Any]] = []
            if include_section_texts and periods:
                period_texts = wiki.section_extracts(
                    lang_w, title, period_rows=periods
                )
                by_idx = {
                    str(t.get("index")): (t.get("text") or "")
                    for t in period_texts
                }
                by_title = {
                    str(t.get("title") or "").strip(): (t.get("text") or "")
                    for t in period_texts
                }
                for p in periods:
                    text = by_idx.get(str(p.get("index"))) or by_title.get(
                        str(p.get("title") or "").strip()
                    )
                    if text:
                        p["text"] = text
                # Single vague TOC row (e.g. just «تاریخ») → use lead summary
                if (
                    len(periods) == 1
                    and not (periods[0].get("text") or "").strip()
                    and (summ.get("extract") or "").strip()
                ):
                    periods[0]["text"] = (summ.get("extract") or "").strip()
                    period_texts = [
                        {
                            "title": periods[0].get("title"),
                            "text": periods[0]["text"],
                            "index": str(periods[0].get("index") or "1"),
                        }
                    ]
            narrative = {
                "lang": lang_w,
                "title": summ.get("title") or title,
                "url": summ.get("url"),
                "summary": summ.get("extract") or "",
                "description": summ.get("description") or "",
                "thumbnail": summ.get("thumbnail"),
                "qid": summ.get("qid"),
                "fallback_from_en": bool(resolved.get("fallback")),
                "periods": periods,
                "period_texts": period_texts,
            }
            sources_used.append(f"wikipedia:{lang_w}")
        else:
            errors.append("wikipedia: no history article found")
    except Exception as exc:
        errors.append(f"wikipedia: {exc}")
        logger.warning("wikipedia failed: %s", exc)

    # Attach polities into periods by year overlap when period has year bounds
    timeline = _build_timeline(narrative.get("periods") or [], polities, rulers)

    payload: dict[str, Any] = {
        "ok": True,
        "iso": iso_u,
        "lang": lang,
        "country": {
            "iso": iso_u,
            "qid": meta.get("qid"),
            "name_fa": meta.get("name_fa"),
            "name_en": meta.get("name_en"),
            "capital_fa": meta.get("capital_fa"),
        },
        "narrative": narrative,
        "polities": polities,
        "rulers": rulers,
        "timeline": timeline,
        "counts": {
            "polities": len(polities),
            "rulers": len(rulers),
            "periods": len(narrative.get("periods") or []),
        },
        "sources": sources_used,
        "errors": errors,
        "structure_note": (
            "ویکی‌پدیا تاریخ کشورها را در سکشن‌های سطح‌۱ به‌صورت بازه‌های زمانی "
            "(پیشاتاریخ → باستان → میانه → مدرن) سازمان می‌دهد؛ "
            "Epoch حکومت‌ها/اقوام را با سال شروع/پایان می‌دهد؛ "
            "Wikidata حاکمان را با برچسب فارسی و مدت تصدی."
        ),
    }

    _CACHE[cache_key] = (now + _CACHE_TTL, payload)
    return payload


def _sample_names(names: list[str], *, cap: int) -> list[str]:
    if len(names) <= cap:
        return names
    half = cap // 2
    head = names[:half]
    tail = names[-half:]
    seen = set()
    out: list[str] = []
    for n in head + tail:
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


def _build_timeline(
    periods: list[dict[str, Any]],
    polities: list[dict[str, Any]],
    rulers: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Nest polities/rulers under Wikipedia periods when years overlap; else bucket by century."""
    if not periods:
        return [
            {
                "title": "همه دوره‌ها",
                "start_year": None,
                "end_year": None,
                "polities": polities,
                "rulers": rulers,
            }
        ]

    used_polity: set[int] = set()
    used_ruler: set[int] = set()
    blocks: list[dict[str, Any]] = []

    for per in periods:
        ps, pe = per.get("start_year"), per.get("end_year")
        p_items = []
        r_items = []
        if ps is not None or pe is not None:
            for i, pol in enumerate(polities):
                if i in used_polity:
                    continue
                if _overlaps(pol.get("start_year"), pol.get("end_year"), ps, pe):
                    p_items.append(pol)
                    used_polity.add(i)
            for i, ru in enumerate(rulers):
                if i in used_ruler:
                    continue
                if _overlaps(ru.get("start_year"), ru.get("end_year"), ps, pe):
                    r_items.append(ru)
                    used_ruler.add(i)
        blocks.append(
            {
                "title": per.get("title"),
                "anchor": per.get("anchor"),
                "start_year": ps,
                "end_year": pe,
                "polities": p_items,
                "rulers": r_items,
            }
        )

    leftover_p = [p for i, p in enumerate(polities) if i not in used_polity]
    leftover_r = [r for i, r in enumerate(rulers) if i not in used_ruler]
    if leftover_p or leftover_r:
        blocks.append(
            {
                "title": "سایر / بدون بازهٔ مشخص در عنوان سکشن",
                "start_year": None,
                "end_year": None,
                "polities": leftover_p,
                "rulers": leftover_r,
            }
        )
    return blocks


def _overlaps(
    a0: int | None,
    a1: int | None,
    b0: int | None,
    b1: int | None,
) -> bool:
    """Year-range overlap; open-ended None treated as ±inf on the open side."""
    if a0 is None and a1 is None:
        return False
    if b0 is None and b1 is None:
        return True  # period has no bounds → don't auto-assign (handled by caller)
    lo_a = a0 if a0 is not None else -999999
    hi_a = a1 if a1 is not None else 999999
    lo_b = b0 if b0 is not None else -999999
    hi_b = b1 if b1 is not None else 999999
    return lo_a <= hi_b and lo_b <= hi_a
