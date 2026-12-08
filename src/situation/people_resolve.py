"""
Canonical person profiles via Wikidata (human Q5 only).

Fixes common Situation-board bugs:
- LLM invents names not present in the source text
- OCR/near-miss names latch onto the wrong Wikipedia page
- Roles/avatars come from non-person or unrelated pages
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

_UA = (
    "TrustNewsBot/1.0 (https://github.com/mohmedi-reza/telegram-news-bot; "
    "situation-board person resolve; contact via GitHub issues)"
)

# Citizenship / country → Wikidata country QIDs (P27)
_COUNTRY_Q = {
    "usa": {"Q30"},
    "iran": {"Q794"},
    "israel": {"Q801"},
    "russia": {"Q159"},
    "ukraine": {"Q212"},
    "china": {"Q148"},
    "france": {"Q142"},
    "turkey": {"Q43"},
    "uk": {"Q145"},
    "germany": {"Q183"},
    "saudi": {"Q851"},
    "uae": {"Q878"},
    "qatar": {"Q846"},
    "iraq": {"Q796"},
    "syria": {"Q858"},
    "lebanon": {"Q822"},
    "palestine": {"Q219060", "Q23792"},
    "yemen": {"Q805"},
    "egypt": {"Q79"},
    "pakistan": {"Q843"},
    "india": {"Q668"},
    "north_korea": {"Q423"},
    "south_korea": {"Q884"},
    "japan": {"Q17"},
    "afghanistan": {"Q889"},
    "spain": {"Q29"},
    "poland": {"Q36"},
}

_ROLE_HINT = re.compile(
    r"(وزیر|رئیس|نخست|رهبر|سیاست|دیپلمات|نظامی|ژنرال|سرتیپ|سرهنگ|سرلشکر|"
    r"سخنگو|فرمانده|خاخام|سناتور|نماینده|president|minister|politician|"
    r"diplomat|general|colonel|brigadier|secretary|spokesman|spokesperson|"
    r"prime minister|ambassador)",
    re.I,
)
_NONPERSON_DESC = re.compile(
    r"(ژئو|توریسم|گردشگری|شهرستان|روستا|کوه|بیابان|فیلم|آلبوم|ترانه|"
    r"بازیگر(?![\s\u200c]*سیاسی)|هنرپیشه|geotourism|tourism|village|"
    r"mountain|album|film|song|disambiguation|list of|football club|"
    r"basketball|actor(?!\s+and\s+politician))",
    re.I,
)


def _client() -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(12.0, connect=5.0),
        headers={"User-Agent": _UA, "Accept": "application/json"},
        follow_redirects=True,
    )


def _norm(s: str) -> str:
    s = (s or "").casefold()
    s = s.replace("\u200c", "").replace("\u200d", "")
    s = re.sub(r"[^\w\u0600-\u06ff]+", "", s, flags=re.UNICODE)
    return s


def name_grounded_in_text(name_fa: str, name_en: str, text: str) -> bool:
    """
    Require the extracted name (or a strong token) to appear in the source.
    Blocks invented officials like a made-up Iraqi PM.
    """
    blob = _norm(text)
    if not blob:
        return False
    candidates: list[str] = []
    for raw in (name_fa, name_en):
        n = _norm(raw)
        if len(n) >= 3:
            candidates.append(n)
        # surname / last token (≥3)
        parts = re.split(r"[\s\u200c\-]+", (raw or "").strip())
        if parts:
            last = _norm(parts[-1])
            if len(last) >= 3:
                candidates.append(last)
            if len(parts) >= 2:
                first = _norm(parts[0])
                if len(first) >= 3:
                    candidates.append(first)
    # Prefer full-name hit; else require last-name hit of length ≥4
    for c in candidates:
        if len(c) >= 5 and c in blob:
            return True
    for c in candidates:
        if len(c) >= 4 and c in blob:
            return True
    return False


def _commons_thumb(filename: str, *, width: int = 320) -> str:
    fname = filename.strip().replace(" ", "_")
    return (
        f"https://commons.wikimedia.org/wiki/Special:FilePath/"
        f"{quote(fname, safe='()')}?width={int(width)}"
    )


def _label(ent: dict[str, Any], lang: str) -> str:
    try:
        return str(((ent.get("labels") or {}).get(lang) or {}).get("value") or "").strip()
    except Exception:
        return ""


def _desc(ent: dict[str, Any], lang: str) -> str:
    try:
        return str(
            ((ent.get("descriptions") or {}).get(lang) or {}).get("value") or ""
        ).strip()
    except Exception:
        return ""


def _claim_ids(ent: dict[str, Any], prop: str) -> set[str]:
    out: set[str] = set()
    for snak in (ent.get("claims") or {}).get(prop) or []:
        try:
            out.add(snak["mainsnak"]["datavalue"]["value"]["id"])
        except Exception:
            continue
    return out


def _p18_filename(ent: dict[str, Any]) -> str | None:
    images = (ent.get("claims") or {}).get("P18") or []
    if not images:
        return None
    try:
        filename = images[0]["mainsnak"]["datavalue"]["value"]
    except Exception:
        return None
    return filename if isinstance(filename, str) and filename else None


@dataclass
class ResolvedPerson:
    qid: str
    name_fa: str
    name_en: str
    role_fa: str
    avatar_url: str
    score: int


def _score_entity(
    ent: dict[str, Any],
    *,
    query: str,
    role_hint: str,
    country: str,
) -> int:
    claims = ent.get("claims") or {}
    if "Q5" not in _claim_ids(ent, "P31"):
        return -10_000

    score = 50  # human
    label_en = _label(ent, "en")
    label_fa = _label(ent, "fa")
    desc_en = _desc(ent, "en")
    desc_fa = _desc(ent, "fa")
    desc_all = f"{desc_en} {desc_fa}"

    if _NONPERSON_DESC.search(desc_all):
        score -= 80

    qn = _norm(query)
    for lab in (label_en, label_fa):
        ln = _norm(lab)
        if not ln:
            continue
        if ln == qn:
            score += 40
        elif qn and (qn in ln or ln in qn):
            score += 18

    if role_hint and _ROLE_HINT.search(role_hint):
        # boost overlapping political/military cues
        hint_tokens = [
            t for t in re.split(r"\s+", role_hint.casefold()) if len(t) >= 3
        ][:6]
        low = desc_all.casefold()
        hits = sum(1 for t in hint_tokens if t in low)
        score += min(24, hits * 6)
        if _ROLE_HINT.search(desc_all):
            score += 12

    if country:
        wanted = _COUNTRY_Q.get(country) or set()
        cit = _claim_ids(ent, "P27")
        if wanted and cit & wanted:
            score += 20
        elif wanted and cit and not (cit & wanted):
            score -= 15

    if _p18_filename(ent):
        score += 5
    if desc_fa or desc_en:
        score += 5
    return score


def resolve_wikidata_person(
    *,
    name_fa: str = "",
    name_en: str = "",
    role_hint: str = "",
    country: str = "",
    client: httpx.Client | None = None,
) -> ResolvedPerson | None:
    """Return best Wikidata human match, or None if confidence is low."""
    queries: list[str] = []
    for q in (name_en, name_fa):
        q = (q or "").strip()
        if q and q not in queries:
            queries.append(q)
    if not queries:
        return None

    own = client is None
    client = client or _client()
    try:
        best: ResolvedPerson | None = None
        for q in queries[:2]:
            lang = "fa" if any("\u0600" <= c <= "\u06FF" for c in q) else "en"
            r = client.get(
                "https://www.wikidata.org/w/api.php",
                params={
                    "action": "wbsearchentities",
                    "search": q,
                    "language": lang,
                    "uselang": lang,
                    "type": "item",
                    "limit": "5",
                    "format": "json",
                },
            )
            if r.status_code >= 400:
                continue
            hits = (r.json() or {}).get("search") or []
            if not hits and lang == "fa":
                r = client.get(
                    "https://www.wikidata.org/w/api.php",
                    params={
                        "action": "wbsearchentities",
                        "search": q,
                        "language": "en",
                        "uselang": "en",
                        "type": "item",
                        "limit": "5",
                        "format": "json",
                    },
                )
                if r.status_code < 400:
                    hits = (r.json() or {}).get("search") or []
            ids = [h["id"] for h in hits if h.get("id")][:5]
            if not ids:
                continue

            r2 = client.get(
                "https://www.wikidata.org/w/api.php",
                params={
                    "action": "wbgetentities",
                    "ids": "|".join(ids),
                    "props": "labels|descriptions|claims",
                    "languages": "en|fa",
                    "format": "json",
                },
            )
            if r2.status_code >= 400:
                continue
            entities = (r2.json() or {}).get("entities") or {}
            for eid in ids:
                ent = entities.get(eid) or {}
                if ent.get("missing") == "":
                    continue
                sc = _score_entity(
                    ent, query=q, role_hint=role_hint, country=country
                )
                if sc < 55:
                    continue
                name_en_r = _label(ent, "en") or name_en or q
                name_fa_r = _label(ent, "fa") or name_fa or name_en_r
                role = _desc(ent, "fa") or _desc(ent, "en") or ""
                if role and _NONPERSON_DESC.search(role):
                    continue
                fname = _p18_filename(ent)
                avatar = _commons_thumb(fname) if fname else ""
                cand = ResolvedPerson(
                    qid=eid,
                    name_fa=name_fa_r,
                    name_en=name_en_r,
                    role_fa=role[:120],
                    avatar_url=avatar,
                    score=sc,
                )
                if best is None or cand.score > best.score:
                    best = cand
        return best
    except Exception:
        logger.debug(
            "wikidata resolve failed fa=%s en=%s", name_fa, name_en, exc_info=True
        )
        return None
    finally:
        if own:
            client.close()


def canonicalize_person_dict(raw: dict[str, Any], *, text: str = "") -> dict[str, Any] | None:
    """
    Ground + resolve a planner person dict.
    Returns None if the mention should be dropped.
    """
    name_fa = str(raw.get("name_fa") or "").strip()
    name_en = str(raw.get("name_en") or "").strip()
    role = str(raw.get("role_fa") or raw.get("role") or "").strip()
    country = str(raw.get("country") or raw.get("country_actor_id") or "").strip()

    if not name_fa and not name_en:
        return None
    if text and not name_grounded_in_text(name_fa, name_en, text):
        logger.info(
            "drop ungrounded person fa=%r en=%r", name_fa, name_en
        )
        return None

    resolved = resolve_wikidata_person(
        name_fa=name_fa,
        name_en=name_en,
        role_hint=role,
        country=country,
    )
    out = {
        "name_fa": name_fa or name_en,
        "name_en": name_en,
        "country": country,
        "role_fa": role,
        "aliases": [a for a in (name_fa, name_en) if a],
    }
    if not resolved:
        # Keep grounded but unresolved mentions (seed alias match may still help)
        # Reject single-token Persian stubs without EN (e.g. «محجرانی» alone is ok if grounded)
        return out

    # Prefer Wikidata labels; keep original forms as aliases
    aliases = list(out["aliases"])
    for a in (name_fa, name_en, resolved.name_fa, resolved.name_en):
        if a and a not in aliases:
            aliases.append(a)
    out.update(
        {
            "name_fa": resolved.name_fa or out["name_fa"],
            "name_en": resolved.name_en or out["name_en"],
            "role_fa": resolved.role_fa or role,
            "aliases": aliases,
            "avatar_url": resolved.avatar_url,
            "wikidata_id": resolved.qid,
            "resolve_score": resolved.score,
        }
    )
    return out
