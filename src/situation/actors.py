"""
Dynamic geopolitical actor registry.

Schema (SQLite `situation_actors`):
  id            canonical slug (ukraine, iran, houthis, …)
  title_fa      Persian display name
  title_en      English display name
  flag_code     ISO 3166-1 alpha-2 or special token (hormuz)
  flag_emoji    fallback glyph
  kind          state | nonstate | theater
  region        gulf | west | east | europe | levant | south | other
  aliases_json  JSON string[] — match needles (fa/en)
  source        seed | discovered
  active        1 once seen in news (or always-on seed core)
  mention_count cumulative hits from situation builds
  first_seen_at ISO timestamp
  last_seen_at  ISO timestamp
  updated_at    ISO timestamp

Matching: any alias substring (case-insensitive) in analysis blob.
Actors appear on the board only when mentioned in the window; the
gazetteer is large so new countries (Ukraine, …) light up automatically
when the news mentions them — no code change required for known seeds.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from src.db import get_db

# —— Seed gazetteer (canonical geopolitical cast) ——
# Keep aliases specific enough to avoid false positives (e.g. "us" alone).

def _a(
    id: str,
    title_fa: str,
    title_en: str,
    flag_code: str,
    flag: str,
    aliases: list[str],
    *,
    kind: str = "state",
    region: str = "other",
) -> dict[str, Any]:
    return {
        "id": id,
        "title_fa": title_fa,
        "title_en": title_en,
        "flag_code": flag_code,
        "flag": flag,
        "kind": kind,
        "region": region,
        "aliases": aliases,
        "source": "seed",
    }


SEED_ACTORS: list[dict[str, Any]] = [
    # Core Gulf / West Asia
    _a("iran", "ایران", "Iran", "ir", "🇮🇷", ["ایران", "تهران", "سپاه", "ایرانی", "پاسداران", "محسن رضایی", "iran", "tehran", "irgc", "iranian"], region="gulf"),
    _a("saudi", "عربستان", "Saudi Arabia", "sa", "🇸🇦", ["عربستان", "سعودی", "ریاض", "saudi", "riyadh"], region="gulf"),
    _a("uae", "امارات", "UAE", "ae", "🇦🇪", ["امارات", "ابوظبی", "دبی", "uae", "emirates", "abu dhabi", "dubai"], region="gulf"),
    # Avoid bare «قطر» (also means diameter / caliber) — require Doha or Latin
    _a("qatar", "قطر", "Qatar", "qa", "🇶🇦", ["کشور قطر", "دولت قطر", "دوحه", "qatar", "doha"], region="gulf"),
    _a("iraq", "عراق", "Iraq", "iq", "🇮🇶", ["عراق", "بغداد", "حشد", "iraq", "baghdad", "pmf"], region="gulf"),
    _a("kuwait", "کویت", "Kuwait", "kw", "🇰🇼", ["کویت", "kuwait"], region="gulf"),
    _a("bahrain", "بحرین", "Bahrain", "bh", "🇧🇭", ["بحرین", "bahrain"], region="gulf"),
    # Avoid «دریای عمان» false hit — require Muscat / Sultanate / Latin
    _a("oman", "عمان", "Oman", "om", "🇴🇲", ["سلطنت عمان", "مسقط", "کشور عمان", "oman", "muscat"], region="gulf"),
    _a("yemen", "یمن", "Yemen", "ye", "🇾🇪", ["یمن", "صنعاء", "yemen", "sanaa", "sana'a"], region="gulf"),
    _a("houthis", "حوثی‌ها", "Houthis", "ye", "🇾🇪", ["حوثی", "حوثی‌ها", "انصارالله", "houthis", "houthi", "ansarallah"], kind="nonstate", region="gulf"),
    _a("hormuz", "تنگه هرمز", "Strait of Hormuz", "hormuz", "⚓", ["تنگه هرمز", "هرمز", "خلیج فارس", "strait of hormuz", "hormuz", "persian gulf"], kind="theater", region="gulf"),
    # Levant
    _a("israel", "اسرائیل", "Israel", "il", "🇮🇱", ["اسرائیل", "اسرائیلی", "تل‌آویو", "تل اویو", "نتانیاهو", "israel", "israeli", "tel aviv", "idf", "netanyahu"], region="levant"),
    _a("palestine", "فلسطین", "Palestine", "ps", "🇵🇸", ["فلسطین", "غزه", "رفح", "palestine", "gaza", "palestinian"], region="levant"),
    _a("hamas", "حماس", "Hamas", "ps", "🇵🇸", ["حماس", "hamas"], kind="nonstate", region="levant"),
    _a("lebanon", "لبنان", "Lebanon", "lb", "🇱🇧", ["لبنان", "بیروت", "lebanon", "beirut"], region="levant"),
    _a("hezbollah", "حزب‌الله", "Hezbollah", "lb", "🇱🇧", ["حزب‌الله", "حزب الله", "hezbollah"], kind="nonstate", region="levant"),
    _a("syria", "سوریه", "Syria", "sy", "🇸🇾", ["سوریه", "دمشق", "syria", "damascus"], region="levant"),
    _a("jordan", "اردن", "Jordan", "jo", "🇯🇴", ["اردن", "عمان اردن", "jordan", "amman"], region="levant"),
    # West
    _a("usa", "آمریکا", "United States", "us", "🇺🇸", ["آمریکا", "ایالات متحده", "واشنگتن", "آمریکایی", "ترامپ", "سنتکام", "usa", "united states", "washington", "pentagon", "trump", "بنتاگون", "white house", "centcom"], region="west"),
    _a("uk", "بریتانیا", "United Kingdom", "gb", "🇬🇧", ["بریتانیا", "انگلیس", "لندن", "britain", "united kingdom", "london", "uk government"], region="west"),
    _a("france", "فرانسه", "France", "fr", "🇫🇷", ["فرانسه", "پاریس", "france", "paris", "macron"], region="europe"),
    _a("germany", "آلمان", "Germany", "de", "🇩🇪", ["آلمان", "برلین", "germany", "berlin", "scholz"], region="europe"),
    _a("nato", "ناتو", "NATO", "nato", "🟦", ["ناتو", "nato", "north atlantic"], kind="nonstate", region="west"),
    _a("eu", "اتحادیه اروپا", "European Union", "eu", "🇪🇺", ["اتحادیه اروپا", "european union", "brussels"], kind="nonstate", region="europe"),
    # East / Eurasia
    _a("russia", "روسیه", "Russia", "ru", "🇷🇺", ["روسیه", "روسی", "مسکو", "پوتین", "russia", "russian", "moscow", "putin", "کرملین", "kremlin"], region="east"),
    _a("china", "چین", "China", "cn", "🇨🇳", ["چین", "چینی", "پکن", "china", "chinese", "beijing", "xi jinping"], region="east"),
    _a("north_korea", "کره شمالی", "North Korea", "kp", "🇰🇵", ["کره شمالی", "پیونگ‌یانگ", "north korea", "pyongyang", "kim jong"], region="east"),
    _a("south_korea", "کره جنوبی", "South Korea", "kr", "🇰🇷", ["کره جنوبی", "south korea", "seoul"], region="east"),
    _a("japan", "ژاپن", "Japan", "jp", "🇯🇵", ["ژاپن", "توکیو", "japan", "tokyo"], region="east"),
    # South / Central Asia
    _a("pakistan", "پاکستان", "Pakistan", "pk", "🇵🇰", ["پاکستان", "اسلام‌آباد", "اسلام اباد", "pakistan", "islamabad", "ispr"], region="south"),
    _a("india", "هند", "India", "in", "🇮🇳", ["هندوستان", "دهلی نو", "دهلی‌نو", "india", "new delhi", "modi"], region="south"),
    _a("afghanistan", "افغانستان", "Afghanistan", "af", "🇦🇫", ["افغانستان", "کابل", "طالبان", "afghanistan", "kabul", "taliban"], region="south"),
    _a("turkey", "ترکیه", "Turkey", "tr", "🇹🇷", ["ترکیه", "آنکارا", "اردوغان", "turkey", "türkiye", "ankara", "erdogan"], region="levant"),
    # Europe conflict theater — drop bare «کیف» (also wallet/bag)
    _a("ukraine", "اوکراین", "Ukraine", "ua", "🇺🇦", ["اوکراین", "اوکراینی", "کی‌یف", "ukraine", "ukrainian", "kyiv", "kiev", "zelensky", "زلنسکی"], region="europe"),
    _a("poland", "لهستان", "Poland", "pl", "🇵🇱", ["لهستان", "ورشو", "poland", "warsaw"], region="europe"),
    _a("belarus", "بلاروس", "Belarus", "by", "🇧🇾", ["بلاروس", "مینسک", "belarus", "minsk"], region="europe"),
    # Africa / other frequent
    _a("egypt", "مصر", "Egypt", "eg", "🇪🇬", ["مصر", "قاهره", "egypt", "cairo", "sisi"], region="other"),
    _a("sudan", "سودان", "Sudan", "sd", "🇸🇩", ["سودان", "خارطوم", "sudan", "khartoum"], region="other"),
    _a("libya", "لیبی", "Libya", "ly", "🇱🇾", ["لیبی", "طرابلس", "libya", "tripoli"], region="other"),
    _a("azerbaijan", "آذربایجان", "Azerbaijan", "az", "🇦🇿", ["آذربایجان", "باکو", "azerbaijan", "baku"], region="other"),
    _a("armenia", "ارمنستان", "Armenia", "am", "🇦🇲", ["ارمنستان", "ایروان", "armenia", "yerevan"], region="other"),
    _a("spain", "اسپانیا", "Spain", "es", "🇪🇸", ["اسپانیا", "مادرید", "spain", "madrid", "sanchez", "سانچز"], region="europe"),
]


ACTOR_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS situation_actors (
  id TEXT PRIMARY KEY,
  title_fa TEXT NOT NULL,
  title_en TEXT NOT NULL DEFAULT '',
  flag_code TEXT NOT NULL DEFAULT '',
  flag_emoji TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'state',
  region TEXT NOT NULL DEFAULT 'other',
  aliases_json TEXT NOT NULL DEFAULT '[]',
  source TEXT NOT NULL DEFAULT 'seed',
  active INTEGER NOT NULL DEFAULT 0,
  mention_count INTEGER NOT NULL DEFAULT 0,
  first_seen_at TEXT,
  last_seen_at TEXT,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_situation_actors_active ON situation_actors(active);
CREATE INDEX IF NOT EXISTS idx_situation_actors_mentions ON situation_actors(mention_count);
"""


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_actor_schema() -> None:
    db = get_db()
    with db.connect() as conn:
        conn.executescript(ACTOR_TABLE_SQL)
        # Seed / refresh catalog rows (aliases may grow over time)
        now = _utcnow()
        for a in SEED_ACTORS:
            row = conn.execute(
                "SELECT id FROM situation_actors WHERE id=?", (a["id"],)
            ).fetchone()
            payload = (
                a["title_fa"],
                a["title_en"],
                a["flag_code"],
                a["flag"],
                a["kind"],
                a["region"],
                json.dumps(a["aliases"], ensure_ascii=False),
                a["source"],
                now,
            )
            if row:
                conn.execute(
                    """
                    UPDATE situation_actors SET
                      title_fa=?, title_en=?, flag_code=?, flag_emoji=?,
                      kind=?, region=?, aliases_json=?, source=?, updated_at=?
                    WHERE id=?
                    """,
                    (*payload, a["id"]),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO situation_actors(
                      id, title_fa, title_en, flag_code, flag_emoji,
                      kind, region, aliases_json, source, active,
                      mention_count, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,0,0,?)
                    """,
                    (a["id"], *payload),
                )


def _row_to_meta(row: Any) -> dict[str, Any]:
    aliases = json.loads(row["aliases_json"] or "[]")
    return {
        "id": row["id"],
        "title_fa": row["title_fa"],
        "title_en": row["title_en"] or "",
        "flag_code": row["flag_code"] or "",
        "flag": row["flag_emoji"] or "",
        "kind": row["kind"] or "state",
        "region": row["region"] or "other",
        "aliases": aliases,
        "keywords": aliases,  # back-compat with old engine field name
        "source": row["source"] or "seed",
        "active": bool(row["active"]),
        "mention_count": int(row["mention_count"] or 0),
    }


def load_actors_map(*, include_inactive: bool = True) -> dict[str, dict[str, Any]]:
    """Full registry for matching. Matching uses all seeds; board filters by mentions."""
    ensure_actor_schema()
    db = get_db()
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM situation_actors ORDER BY title_fa"
        ).fetchall()
    out = {r["id"]: _row_to_meta(r) for r in rows}
    if not include_inactive:
        out = {k: v for k, v in out.items() if v["active"] or v["mention_count"] > 0}
    return out


_LETTER = r"0-9A-Za-z\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF"


def _alias_in_text(text: str, needle: str) -> bool:
    """Substring match with letter boundaries — avoids هند⊂خواهند, سئول⊂مسئولان."""
    needle = (needle or "").lower().strip()
    if len(needle) < 2:
        return False
    if needle.isascii() and " " not in needle and len(needle) <= 4:
        return bool(
            re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", text)
        )
    # Persian/English tokens: require non-letter (or edges) around alias
    return bool(
        re.search(
            rf"(?<![{_LETTER}]){re.escape(needle)}(?![{_LETTER}])",
            text,
        )
    )


# Contexts that look like an alias but are not the country
_FALSE_CONTEXT = (
    (re.compile(r"دریای\s*عمان"), "oman"),
    (re.compile(r"خلیج\s*عمان"), "oman"),
    (re.compile(r"قطر\s*\d"), "qatar"),  # caliber e.g. قطر ۷۰
    (re.compile(r"قطر\s*راکت"), "qatar"),
    (re.compile(r"کیف\s*پول"), "ukraine"),
    (re.compile(r"کیف\s*دستی"), "ukraine"),
)


def match_actors(text: str, actors: dict[str, dict[str, Any]] | None = None) -> list[str]:
    """Return actor ids mentioned in text (stable order by seed then id)."""
    catalog = actors or load_actors_map()
    t = (text or "").lower()
    if not t.strip():
        return []
    blocked = {aid for rx, aid in _FALSE_CONTEXT if rx.search(t)}
    # If Oman only appears inside «دریای عمان» / Gulf of Oman, skip
    if "oman" in blocked and not any(
        x in t for x in ("مسقط", "سلطنت عمان", "کشور عمان", "oman", "muscat")
    ):
        pass  # keep blocked
    elif "oman" in blocked:
        blocked.discard("oman")
    hits: list[str] = []
    for aid, meta in catalog.items():
        if aid in blocked:
            # Allow if a strong unambiguous alias still matches
            strong = {
                "qatar": ("دوحه", "qatar", "doha", "کشور قطر", "دولت قطر"),
                "oman": ("مسقط", "oman", "muscat", "سلطنت عمان", "کشور عمان"),
                "ukraine": ("اوکراین", "ukraine", "kyiv", "kiev", "زلنسکی", "zelensky", "کی‌یف"),
            }.get(aid, ())
            if not any(_alias_in_text(t, s) for s in strong):
                continue
        aliases = meta.get("aliases") or meta.get("keywords") or []
        for alias in aliases:
            if _alias_in_text(t, str(alias)):
                hits.append(aid)
                break
    return hits


def observe_actors(
    actor_ids: list[str] | dict[str, int],
    *,
    at: str | None = None,
) -> None:
    """
    Mark actors active when seen in a situation build.
    Does NOT increment mention_count on every API rebuild (that was inflating).
    If a dict is passed, mention_count is set to that window's counts.
    """
    if not actor_ids:
        return
    ensure_actor_schema()
    ts = at or _utcnow()
    if isinstance(actor_ids, dict):
        counts = {k: int(v) for k, v in actor_ids.items() if int(v) > 0}
    else:
        counts = {aid: None for aid in set(actor_ids)}
    db = get_db()
    with db.connect() as conn:
        for aid, count in counts.items():
            row = conn.execute(
                "SELECT first_seen_at FROM situation_actors WHERE id=?", (aid,)
            ).fetchone()
            if not row:
                continue
            first = row["first_seen_at"] or ts
            if count is None:
                conn.execute(
                    """
                    UPDATE situation_actors SET
                      active=1,
                      first_seen_at=?,
                      last_seen_at=?,
                      updated_at=?
                    WHERE id=?
                    """,
                    (first, ts, ts, aid),
                )
            else:
                conn.execute(
                    """
                    UPDATE situation_actors SET
                      active=1,
                      mention_count=?,
                      first_seen_at=?,
                      last_seen_at=?,
                      updated_at=?
                    WHERE id=?
                    """,
                    (count, first, ts, ts, aid),
                )


def register_discovered_actor(
    *,
    actor_id: str,
    title_fa: str,
    title_en: str = "",
    flag_code: str = "",
    flag: str = "•",
    aliases: list[str] | None = None,
    kind: str = "state",
    region: str = "other",
) -> None:
    """Upsert an actor discovered outside the seed list (future AI extract)."""
    ensure_actor_schema()
    aid = re.sub(r"[^a-z0-9_]+", "_", actor_id.lower()).strip("_")
    if not aid:
        return
    now = _utcnow()
    aliases = aliases or [title_fa, title_en]
    aliases = [a for a in aliases if a]
    db = get_db()
    with db.connect() as conn:
        existing = conn.execute(
            "SELECT id FROM situation_actors WHERE id=?", (aid,)
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE situation_actors SET
                  title_fa=?, title_en=?, flag_code=?, flag_emoji=?,
                  kind=?, region=?,
                  aliases_json=?,
                  active=1, last_seen_at=?, updated_at=?
                WHERE id=?
                """,
                (
                    title_fa,
                    title_en,
                    flag_code,
                    flag,
                    kind,
                    region,
                    json.dumps(aliases, ensure_ascii=False),
                    now,
                    now,
                    aid,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO situation_actors(
                  id, title_fa, title_en, flag_code, flag_emoji,
                  kind, region, aliases_json, source, active,
                  mention_count, first_seen_at, last_seen_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?, 'discovered', 1, 1, ?, ?, ?)
                """,
                (
                    aid,
                    title_fa,
                    title_en,
                    flag_code,
                    flag,
                    kind,
                    region,
                    json.dumps(aliases, ensure_ascii=False),
                    now,
                    now,
                    now,
                ),
            )


def actors_public_schema() -> dict[str, Any]:
    """Document schema for API / miniapp consumers."""
    return {
        "entity": "situation_actor",
        "fields": {
            "id": "string slug",
            "title_fa": "string",
            "title_en": "string",
            "flag_code": "iso2 | special",
            "flag": "emoji fallback",
            "kind": "state | nonstate | theater",
            "region": "gulf | west | east | europe | levant | south | other",
            "aliases": "string[]",
            "source": "seed | discovered",
            "active": "bool — seen in news",
            "mention_count": "int",
        },
        "graph_rule": "nodes = actors with mentions>0 in window; edges = many-to-many co-occurrence + field links",
    }
