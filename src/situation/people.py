"""
Person registry for Situation Board (distinct from geopolitical actors).

Schema (SQLite `situation_people`):
  id                 slug (trump, netanyahu, …)
  name_fa / name_en  display names
  country_actor_id   FK-ish to situation_actors.id
  country_fa         cached Persian country label
  role_fa            short role (رئیس‌جمهور، …)
  aliases_json       match needles
  avatar_url         Wikimedia thumbnail or empty
  avatar_source      null=not tried | wikimedia | generated
  source             seed | discovered
  mention_count      window hits
  first_seen_at / last_seen_at / updated_at
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from src.db import get_db

PEOPLE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS situation_people (
  id TEXT PRIMARY KEY,
  name_fa TEXT NOT NULL,
  name_en TEXT NOT NULL DEFAULT '',
  country_actor_id TEXT NOT NULL DEFAULT '',
  country_fa TEXT NOT NULL DEFAULT '',
  role_fa TEXT NOT NULL DEFAULT '',
  aliases_json TEXT NOT NULL DEFAULT '[]',
  avatar_url TEXT NOT NULL DEFAULT '',
  avatar_source TEXT,
  source TEXT NOT NULL DEFAULT 'seed',
  mention_count INTEGER NOT NULL DEFAULT 0,
  first_seen_at TEXT,
  last_seen_at TEXT,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_situation_people_country
  ON situation_people(country_actor_id);
CREATE INDEX IF NOT EXISTS idx_situation_people_mentions
  ON situation_people(mention_count);

CREATE TABLE IF NOT EXISTS analysis_people (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  analysis_id INTEGER NOT NULL REFERENCES analyses(id) ON DELETE CASCADE,
  person_id TEXT NOT NULL REFERENCES situation_people(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL,
  UNIQUE(analysis_id, person_id)
);
CREATE INDEX IF NOT EXISTS idx_analysis_people_analysis
  ON analysis_people(analysis_id);
CREATE INDEX IF NOT EXISTS idx_analysis_people_person
  ON analysis_people(person_id);
"""


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slug(raw: str) -> str:
    s = (raw or "").strip().lower()
    s = re.sub(r"[^a-z0-9_\u0600-\u06ff]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    # Prefer Latin slug when mixed — keep ascii portion
    ascii_part = re.sub(r"[^a-z0-9_]+", "_", s)
    ascii_part = re.sub(r"_+", "_", ascii_part).strip("_")
    if ascii_part and len(ascii_part) >= 2:
        return ascii_part[:64]
    # Fallback: transliterate-ish hash of Persian
    if not s:
        return ""
    return "p_" + re.sub(r"[^0-9a-z_]", "", s.encode("utf-8", "ignore").hex()[:24])


def _p(
    pid: str,
    name_fa: str,
    name_en: str,
    country: str,
    country_fa: str,
    role_fa: str,
    aliases: list[str],
) -> dict[str, Any]:
    return {
        "id": pid,
        "name_fa": name_fa,
        "name_en": name_en,
        "country_actor_id": country,
        "country_fa": country_fa,
        "role_fa": role_fa,
        "aliases": aliases,
        "source": "seed",
    }


SEED_PEOPLE: list[dict[str, Any]] = [
    _p("trump", "دونالد ترامپ", "Donald Trump", "usa", "آمریکا", "رئیس‌جمهور", [
        "ترامپ", "دونالد ترامپ", "trump", "donald trump",
    ]),
    _p("biden", "جو بایدن", "Joe Biden", "usa", "آمریکا", "رئیس‌جمهور سابق", [
        "بایدن", "جو بایدن", "biden", "joe biden",
    ]),
    _p("vance", "جی‌دی ونس", "JD Vance", "usa", "آمریکا", "معاون رئیس‌جمهور", [
        "ونس", "جی دی ونس", "جی‌دی ونس", "vance", "jd vance", "j.d. vance",
    ]),
    _p("netanyahu", "بنیامین نتانیاهو", "Benjamin Netanyahu", "israel", "اسرائیل", "نخست‌وزیر", [
        "نتانیاهو", "بنیامین نتانیاهو", "netanyahu", "benjamin netanyahu", "bibi",
    ]),
    _p("putin", "ولادیمیر پوتین", "Vladimir Putin", "russia", "روسیه", "رئیس‌جمهور", [
        "پوتین", "ولادیمیر پوتین", "putin", "vladimir putin",
    ]),
    _p("zelensky", "ولودیمیر زلنسکی", "Volodymyr Zelenskyy", "ukraine", "اوکراین", "رئیس‌جمهور", [
        "زلنسکی", "زلنسکیي", "ولودیمیر زلنسکی", "zelensky", "zelenskyy", "volodymyr zelensky",
    ]),
    _p("khamenei", "علی خامنه‌ای", "Ali Khamenei", "iran", "ایران", "رهبر", [
        "خامنه‌ای", "خامنه ای", "علی خامنه‌ای", "khamenei", "ali khamenei",
    ]),
    _p("pezeshkian", "مسعود پزشکیان", "Masoud Pezeshkian", "iran", "ایران", "رئیس‌جمهور", [
        "پزشکیان", "مسعود پزشکیان", "pezeshkian", "masoud pezeshkian",
    ]),
    _p("rezaee", "محسن رضایی", "Mohsen Rezaee", "iran", "ایران", "سیاستمدار", [
        "محسن رضایی", "رضایی", "mohsen rezaee", "mohsen rezai", "rezaee",
    ]),
    _p("macron", "امانوئل مکرون", "Emmanuel Macron", "france", "فرانسه", "رئیس‌جمهور", [
        "مکرون", "امانوئل مکرون", "macron", "emmanuel macron",
    ]),
    _p("erdogan", "رجب طیب اردوغان", "Recep Tayyip Erdoğan", "turkey", "ترکیه", "رئیس‌جمهور", [
        "اردوغان", "رجب طیب اردوغان", "erdogan", "erdoğan", "recep tayyip",
    ]),
    _p("xi_jinping", "شی جین‌پینگ", "Xi Jinping", "china", "چین", "رئیس‌جمهور", [
        "شی جین پینگ", "شی جین‌پینگ", "شی جینپینگ", "xi jinping", "xi jin ping",
    ]),
    _p("kim_jong_un", "کیم جونگ اون", "Kim Jong Un", "north_korea", "کره شمالی", "رهبر", [
        "کیم جونگ اون", "کیم جونگ‌اون", "کیم جونگ", "کیان جونگ اون", "کیان جونگ‌اون",
        "کیان جونگ‑اون", "kim jong un", "kim jong-un", "kim jongoun",
    ]),
    _p("modi", "نارندرا مودی", "Narendra Modi", "india", "هند", "نخست‌وزیر", [
        "مودی", "نارندرا مودی", "modi", "narendra modi",
    ]),
    _p("sisi", "عبدالفتاح السیسی", "Abdel Fattah el-Sisi", "egypt", "مصر", "رئیس‌جمهور", [
        "سیسی", "السیسی", "عبدالفتاح السیسی", "sisi", "el-sisi", "abdel fattah",
    ]),
    # Frequent in this corpus / West Asia military news
    _p("hegseth", "پیت هگست", "Pete Hegseth", "usa", "آمریکا", "وزیر دفاع", [
        "هگست", "هگسث", "پیت هگست", "hegseth", "pete hegseth",
    ]),
    _p("rubio", "مارکو روبیو", "Marco Rubio", "usa", "آمریکا", "وزیر خارجه", [
        "روبیو", "مارکو روبیو", "rubio", "marco rubio",
    ]),
    _p("gallant", "یوآو گالانت", "Yoav Gallant", "israel", "اسرائیل", "وزیر دفاع سابق", [
        "گالانت", "یوآو گالانت", "یوآو گالنت", "gallant", "yoav gallant",
    ]),
    _p("smotrich", "بتسلئیل سموتریچ", "Bezalel Smotrich", "israel", "اسرائیل", "وزیر دارایی", [
        "سموتریچ", "سموطریچ", "بتسلئیل سموتریچ", "smotrich", "bezalel smotrich",
    ]),
    _p("ben_gvir", "ایتامار بن‌گویر", "Itamar Ben-Gvir", "israel", "اسرائیل", "وزیر امنیت داخلی", [
        "بن گویر", "بن‌گویر", "ایتامار بن گویر", "ben-gvir", "ben gvir", "itamar ben-gvir",
    ]),
    _p("sanchez", "پدرو سانچز", "Pedro Sánchez", "spain", "اسپانیا", "نخست‌وزیر", [
        "سانچز", "سانچس", "پدرو سانچز", "sanchez", "sánchez", "pedro sanchez",
    ]),
    _p("starmer", "کیر استارمر", "Keir Starmer", "uk", "بریتانیا", "نخست‌وزیر", [
        "استارمر", "کیر استارمر", "کی‌یر استارمر", "starmer", "keir starmer",
    ]),
    _p("scholz", "اولاف شولتس", "Olaf Scholz", "germany", "آلمان", "صدر اعظم سابق", [
        "شولتس", "اولاف شولتس", "scholz", "olaf scholz",
    ]),
    _p("bagheri", "علی باقری", "Ali Bagheri", "iran", "ایران", "دیپلمات", [
        "علی باقری", "باقری کنی", "باقری", "ali bagheri", "bagheri",
    ]),
    _p("araqchi", "عباس عراقچی", "Abbas Araghchi", "iran", "ایران", "وزیر خارجه", [
        "عراقچی", "عباس عراقچی", "araghchi", "aragchi", "abbas araghchi",
    ]),
    _p("jalili", "سعید جلیلی", "Saeed Jalili", "iran", "ایران", "سیاستمدار", [
        "جلیلی", "سعید جلیلی", "jalili", "saeed jalili",
    ]),
    _p("larijani", "علی لاریجانی", "Ali Larijani", "iran", "ایران", "سیاستمدار", [
        "لاریجانی", "علی لاریجانی", "larijani", "ali larijani",
    ]),
    _p("scott_bessent", "اسکات بسنت", "Scott Bessent", "usa", "آمریکا", "وزیر خزانه‌داری", [
        "بسنت", "اسکات بسنت", "اسکندر بسنت", "scott bessent", "bessent",
        "scott bissant", "اسکات بیسانت",
    ]),
    _p("zarif", "محمدجواد ظریف", "Mohammad Javad Zarif", "iran", "ایران", "وزیر خارجه سابق", [
        "ظریف", "جواد ظریف", "محمدجواد ظریف", "محمد جواد ظریف",
        "zarif", "javad zarif", "mohammad javad zarif", "m.j. zarif",
    ]),
    _p("eisenkot", "گادی آیزنکوت", "Gadi Eisenkot", "israel", "اسرائیل", "رئیس سابق ستاد کل ارتش", [
        "آیزنکوت", "ایزنکوت", "گادی آیزنکوت", "گادی ایزنکوت",
        "eisenkot", "gadi eisenkot", "eisenkot",
    ]),
    _p("israel_katz", "اسرائیل کاتز", "Israel Katz", "israel", "اسرائیل", "وزیر خارجه", [
        "اسرائیل کاتز", "israel katz",
    ]),
    _p("herzog", "اسحاق هرتزوگ", "Isaac Herzog", "israel", "اسرائیل", "رئیس‌جمهور", [
        "هرتزوگ", "اسحاق هرتزوگ", "herzog", "isaac herzog",
    ]),
    _p("amichai_eliyahu", "امیچای الیاهو", "Amichai Eliyahu", "israel", "اسرائیل", "وزیر میراث", [
        "الیاهو", "امیچای الیاهو", "امیخای الیاهو", "amichai eliyahu", "amihai eliyahu",
    ]),
    _p("mohajerani", "فاطمه مهاجرانی", "Fatemeh Mohajerani", "iran", "ایران", "سخنگوی دولت", [
        "مهاجرانی", "فاطمه مهاجرانی", "محجرانی", "mohajerani", "fatemeh mohajerani",
    ]),
    _p("yahya_saree", "یحیی سریع", "Yahya Saree", "yemen", "یمن", "سخنگوی نظامی حوثی", [
        "یحیی سریع", "یحیی ساری", "yahya saree", "yahya sari", "yehya saree",
    ]),
]


# Country string from LLM → actor id
_COUNTRY_ALIASES: dict[str, str] = {
    "usa": "usa", "us": "usa", "america": "usa", "united states": "usa",
    "آمریکا": "usa", "ایالات متحده": "usa",
    "iran": "iran", "ایران": "iran",
    "israel": "israel", "اسرائیل": "israel",
    "russia": "russia", "روسیه": "russia",
    "ukraine": "ukraine", "اوکراین": "ukraine",
    "china": "china", "چین": "china",
    "france": "france", "فرانسه": "france",
    "turkey": "turkey", "türkiye": "turkey", "ترکیه": "turkey",
    "uk": "uk", "britain": "uk", "united kingdom": "uk", "بریتانیا": "uk", "انگلیس": "uk",
    "germany": "germany", "آلمان": "germany",
    "saudi": "saudi", "saudi arabia": "saudi", "عربستان": "saudi",
    "uae": "uae", "emirates": "uae", "امارات": "uae",
    "qatar": "qatar", "قطر": "qatar",
    "iraq": "iraq", "عراق": "iraq",
    "syria": "syria", "سوریه": "syria",
    "lebanon": "lebanon", "لبنان": "lebanon",
    "palestine": "palestine", "فلسطین": "palestine",
    "yemen": "yemen", "یمن": "yemen",
    "egypt": "egypt", "مصر": "egypt",
    "pakistan": "pakistan", "پاکستان": "pakistan",
    "india": "india", "هند": "india", "هندوستان": "india",
    "north korea": "north_korea", "کره شمالی": "north_korea",
    "south korea": "south_korea", "کره جنوبی": "south_korea",
    "japan": "japan", "ژاپن": "japan",
    "afghanistan": "afghanistan", "افغانستان": "afghanistan",
}


def normalize_country_actor_id(raw: str | None) -> str:
    if not raw:
        return ""
    key = str(raw).strip().lower()
    if key in _COUNTRY_ALIASES:
        return _COUNTRY_ALIASES[key]
    # Already an actor id?
    slug = re.sub(r"[^a-z0-9_]+", "_", key).strip("_")
    return _COUNTRY_ALIASES.get(slug, slug)


def ensure_people_schema() -> None:
    db = get_db()
    with db.connect() as conn:
        conn.executescript(PEOPLE_TABLE_SQL)
        now = _utcnow()
        for p in SEED_PEOPLE:
            row = conn.execute(
                "SELECT id, avatar_url, avatar_source FROM situation_people WHERE id=?",
                (p["id"],),
            ).fetchone()
            aliases_json = json.dumps(p["aliases"], ensure_ascii=False)
            if row:
                # Do NOT clobber enriched Wikipedia/LLM roles with seed defaults
                conn.execute(
                    """
                    UPDATE situation_people SET
                      name_fa=?, name_en=?, country_actor_id=?, country_fa=?,
                      role_fa=CASE
                        WHEN TRIM(COALESCE(role_fa, '')) = '' THEN ?
                        ELSE role_fa
                      END,
                      aliases_json=?, source=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        p["name_fa"],
                        p["name_en"],
                        p["country_actor_id"],
                        p["country_fa"],
                        p["role_fa"],
                        aliases_json,
                        p["source"],
                        now,
                        p["id"],
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO situation_people(
                      id, name_fa, name_en, country_actor_id, country_fa, role_fa,
                      aliases_json, avatar_url, avatar_source, source,
                      mention_count, updated_at
                    ) VALUES (?,?,?,?,?,?,?,'',NULL,?,0,?)
                    """,
                    (
                        p["id"],
                        p["name_fa"],
                        p["name_en"],
                        p["country_actor_id"],
                        p["country_fa"],
                        p["role_fa"],
                        aliases_json,
                        p["source"],
                        now,
                    ),
                )


def _row_to_meta(row: Any) -> dict[str, Any]:
    aliases = json.loads(row["aliases_json"] or "[]")
    return {
        "id": row["id"],
        "name_fa": row["name_fa"],
        "name_en": row["name_en"] or "",
        "country_actor_id": row["country_actor_id"] or "",
        "country_fa": row["country_fa"] or "",
        "role_fa": row["role_fa"] or "",
        "aliases": aliases,
        "avatar_url": row["avatar_url"] or "",
        "avatar_source": row["avatar_source"],
        "source": row["source"] or "seed",
        "mention_count": int(row["mention_count"] or 0),
        "first_seen_at": row["first_seen_at"],
        "last_seen_at": row["last_seen_at"],
    }


def load_people_map() -> dict[str, dict[str, Any]]:
    ensure_people_schema()
    db = get_db()
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM situation_people ORDER BY name_fa"
        ).fetchall()
    return {r["id"]: _row_to_meta(r) for r in rows}


_LETTER = r"0-9A-Za-z\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF"


def _alias_in_text(text: str, needle: str) -> bool:
    needle = (needle or "").lower().strip()
    if len(needle) < 2:
        return False
    if needle.isascii() and " " not in needle and len(needle) <= 4:
        return bool(
            re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", text)
        )
    return bool(
        re.search(
            rf"(?<![{_LETTER}]){re.escape(needle)}(?![{_LETTER}])",
            text,
        )
    )


def match_people(
    text: str,
    people: dict[str, dict[str, Any]] | None = None,
) -> list[str]:
    """Return person ids mentioned in text."""
    catalog = people or load_people_map()
    t = (text or "").lower()
    if not t.strip():
        return []
    hits: list[str] = []
    for pid, meta in catalog.items():
        for alias in meta.get("aliases") or []:
            if _alias_in_text(t, str(alias)):
                hits.append(pid)
                break
    return hits


def upsert_person(
    *,
    person_id: str | None = None,
    name_fa: str,
    name_en: str = "",
    country_actor_id: str = "",
    country_fa: str = "",
    role_fa: str = "",
    aliases: list[str] | None = None,
    source: str = "discovered",
) -> str | None:
    """Insert or refresh a person. Returns canonical id."""
    ensure_people_schema()
    name_fa = (name_fa or "").strip()
    name_en = (name_en or "").strip()
    if not name_fa and not name_en:
        return None

    country_actor_id = normalize_country_actor_id(country_actor_id)
    if not country_fa and country_actor_id:
        try:
            from src.situation.actors import load_actors_map

            actors = load_actors_map()
            country_fa = (actors.get(country_actor_id) or {}).get("title_fa") or ""
        except Exception:
            country_fa = country_fa or ""

    pid = (person_id or "").strip() or _slug(name_en or name_fa)
    if not pid:
        return None

    alias_list = list(aliases or [])
    for a in (name_fa, name_en):
        if a and a not in alias_list:
            alias_list.append(a)
    # Dedupe case-insensitively
    seen: set[str] = set()
    clean_aliases: list[str] = []
    for a in alias_list:
        s = str(a).strip()
        if not s:
            continue
        k = s.lower()
        if k in seen:
            continue
        seen.add(k)
        clean_aliases.append(s)

    now = _utcnow()
    db = get_db()
    with db.connect() as conn:
        # Merge into existing by id or overlapping alias
        existing = conn.execute(
            "SELECT * FROM situation_people WHERE id=?", (pid,)
        ).fetchone()
        if not existing:
            for row in conn.execute("SELECT * FROM situation_people").fetchall():
                existing_aliases = {
                    str(x).lower()
                    for x in json.loads(row["aliases_json"] or "[]")
                }
                existing_aliases.add((row["name_fa"] or "").lower())
                existing_aliases.add((row["name_en"] or "").lower())
                if any(a.lower() in existing_aliases for a in clean_aliases):
                    existing = row
                    pid = row["id"]
                    break

        if existing:
            old_aliases = json.loads(existing["aliases_json"] or "[]")
            merged = list(old_aliases)
            for a in clean_aliases:
                if a.lower() not in {x.lower() for x in merged}:
                    merged.append(a)
            conn.execute(
                """
                UPDATE situation_people SET
                  name_fa=COALESCE(NULLIF(?, ''), name_fa),
                  name_en=COALESCE(NULLIF(?, ''), name_en),
                  country_actor_id=COALESCE(NULLIF(?, ''), country_actor_id),
                  country_fa=COALESCE(NULLIF(?, ''), country_fa),
                  role_fa=COALESCE(NULLIF(?, ''), role_fa),
                  aliases_json=?,
                  last_seen_at=?,
                  updated_at=?
                WHERE id=?
                """,
                (
                    name_fa,
                    name_en,
                    country_actor_id,
                    country_fa,
                    role_fa,
                    json.dumps(merged, ensure_ascii=False),
                    now,
                    now,
                    pid,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO situation_people(
                  id, name_fa, name_en, country_actor_id, country_fa, role_fa,
                  aliases_json, avatar_url, avatar_source, source,
                  mention_count, first_seen_at, last_seen_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,'',NULL,?,0,?,?,?)
                """,
                (
                    pid,
                    name_fa or name_en,
                    name_en,
                    country_actor_id,
                    country_fa,
                    role_fa,
                    json.dumps(clean_aliases, ensure_ascii=False),
                    source,
                    now,
                    now,
                    now,
                ),
            )
    return pid


def link_analysis_people(analysis_id: int, person_ids: list[str]) -> None:
    if not analysis_id or not person_ids:
        return
    ensure_people_schema()
    now = _utcnow()
    db = get_db()
    with db.connect() as conn:
        for pid in set(person_ids):
            if not pid:
                continue
            conn.execute(
                """
                INSERT OR IGNORE INTO analysis_people(analysis_id, person_id, created_at)
                VALUES (?,?,?)
                """,
                (int(analysis_id), pid, now),
            )
            row = conn.execute(
                "SELECT first_seen_at FROM situation_people WHERE id=?",
                (pid,),
            ).fetchone()
            if not row:
                continue
            first = row["first_seen_at"] or now
            conn.execute(
                """
                UPDATE situation_people SET
                  first_seen_at=?, last_seen_at=?, updated_at=?
                WHERE id=?
                """,
                (first, now, now, pid),
            )


def observe_people(counts: dict[str, int], *, at: str | None = None) -> None:
    if not counts:
        return
    ensure_people_schema()
    ts = at or _utcnow()
    db = get_db()
    with db.connect() as conn:
        for pid, count in counts.items():
            if int(count) <= 0:
                continue
            row = conn.execute(
                "SELECT first_seen_at FROM situation_people WHERE id=?",
                (pid,),
            ).fetchone()
            if not row:
                continue
            first = row["first_seen_at"] or ts
            conn.execute(
                """
                UPDATE situation_people SET
                  mention_count=?, first_seen_at=?, last_seen_at=?, updated_at=?
                WHERE id=?
                """,
                (int(count), first, ts, ts, pid),
            )


# نقش‌های تهی/کلی که باید با سوابق ویکی جایگزین شوند
_WEAK_ROLES = {
    "",
    "شخص مورد اشاره",
    "اشاره شده",
    "شخصیت",
    "فرد",
    "شخص",
    "مهمان",
    "میزبان",
    "سخنران",
    "سخنران اصلی",
    "سخن‌گو",
    "حاضر",
    "unknown",
    "n/a",
    "na",
}


def is_weak_role(role_fa: str | None) -> bool:
    s = re.sub(r"\s+", " ", str(role_fa or "").strip())
    if not s:
        return True
    if s.lower() in _WEAK_ROLES or s in _WEAK_ROLES:
        return True
    # نقش‌های خیلی کلی تک‌کلمه‌ای
    if s in {"سیاستمدار", "دیپلمات", "نظامی", "مقام", "مقامات"}:
        return True
    return False


def normalize_role_fa(role_fa: str | None) -> str:
    s = re.sub(r"\s+", " ", str(role_fa or "").strip())
    if is_weak_role(s):
        return ""
    return s[:120]


def set_person_avatar(
    person_id: str,
    *,
    avatar_url: str,
    avatar_source: str,
) -> None:
    ensure_people_schema()
    now = _utcnow()
    db = get_db()
    with db.connect() as conn:
        conn.execute(
            """
            UPDATE situation_people SET
              avatar_url=?, avatar_source=?, updated_at=?
            WHERE id=?
            """,
            (avatar_url or "", avatar_source, now, person_id),
        )


def set_person_role(person_id: str, role_fa: str) -> None:
    """Overwrite role with a concrete background/title string."""
    ensure_people_schema()
    role = re.sub(r"\s+", " ", str(role_fa or "").strip())[:120]
    if not role:
        return
    now = _utcnow()
    db = get_db()
    with db.connect() as conn:
        conn.execute(
            """
            UPDATE situation_people SET
              role_fa=?, updated_at=?
            WHERE id=?
            """,
            (role, now, person_id),
        )


def delete_person(person_id: str) -> bool:
    """Remove a bad/spurious person and their analysis links."""
    pid = (person_id or "").strip()
    if not pid:
        return False
    ensure_people_schema()
    db = get_db()
    with db.connect() as conn:
        exists = conn.execute(
            "SELECT 1 FROM situation_people WHERE id=?", (pid,)
        ).fetchone()
        if not exists:
            return False
        conn.execute("DELETE FROM analysis_people WHERE person_id=?", (pid,))
        conn.execute("DELETE FROM situation_people WHERE id=?", (pid,))
    return True


def people_needing_role(*, limit: int = 40) -> list[dict[str, Any]]:
    """People with empty/generic roles — prioritize frequent mentions."""
    ensure_people_schema()
    catalog = load_people_map()
    weak = [p for p in catalog.values() if is_weak_role(p.get("role_fa"))]
    weak.sort(key=lambda p: -int(p.get("mention_count") or 0))
    return weak[: max(0, int(limit))]


def people_needing_avatar(*, limit: int = 20) -> list[dict[str, Any]]:
    """People where avatar lookup has not been attempted yet."""
    ensure_people_schema()
    db = get_db()
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT * FROM situation_people
            WHERE avatar_source IS NULL
            ORDER BY mention_count DESC, updated_at DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
    return [_row_to_meta(r) for r in rows]


def linked_people_for_analyses(
    analysis_ids: list[int],
) -> dict[int, list[str]]:
    if not analysis_ids:
        return {}
    ensure_people_schema()
    db = get_db()
    out: dict[int, list[str]] = {int(i): [] for i in analysis_ids}
    with db.connect() as conn:
        placeholders = ",".join("?" * len(analysis_ids))
        rows = conn.execute(
            f"""
            SELECT analysis_id, person_id FROM analysis_people
            WHERE analysis_id IN ({placeholders})
            """,
            [int(i) for i in analysis_ids],
        ).fetchall()
    for r in rows:
        aid = int(r["analysis_id"])
        out.setdefault(aid, []).append(r["person_id"])
    return out


def register_people_from_analysis(
    analysis_id: int,
    people: list[dict[str, Any]] | None,
    *,
    text: str = "",
) -> list[str]:
    """
    Upsert people extracted by the planner and link to analysis.
    Ground names in source text + canonicalize via Wikidata when possible.
    Also match seed aliases in text as a backstop.
    """
    ensure_people_schema()
    ids: list[str] = []
    try:
        from src.situation.people_resolve import canonicalize_person_dict
    except Exception:  # pragma: no cover
        canonicalize_person_dict = None  # type: ignore

    for raw in people or []:
        if not isinstance(raw, dict):
            continue
        canon = None
        if canonicalize_person_dict is not None:
            try:
                canon = canonicalize_person_dict(raw, text=text or "")
            except Exception:
                canon = None
        payload = canon if canon is not None else raw
        if canon is None and canonicalize_person_dict is not None:
            # Explicit drop (ungrounded)
            continue
        name_fa = str(payload.get("name_fa") or "").strip()
        name_en = str(payload.get("name_en") or "").strip()
        if not name_fa and not name_en:
            continue
        country = normalize_country_actor_id(
            str(payload.get("country") or payload.get("country_actor_id") or "")
        )
        aliases = [
            str(a).strip()
            for a in (payload.get("aliases") or [name_fa, name_en])
            if str(a).strip()
        ]
        pid = upsert_person(
            name_fa=name_fa or name_en,
            name_en=name_en,
            country_actor_id=country,
            role_fa=normalize_role_fa(
                str(payload.get("role_fa") or payload.get("role") or "")
            ),
            aliases=aliases,
            source="discovered",
        )
        if not pid:
            continue
        ids.append(pid)
        # Apply Wikidata portrait/role when resolver found a confident human
        avatar = str(payload.get("avatar_url") or "").strip()
        if avatar and payload.get("wikidata_id"):
            try:
                set_person_avatar(pid, avatar_url=avatar, avatar_source="wikimedia")
            except Exception:
                pass
        role = str(payload.get("role_fa") or "").strip()
        if role and payload.get("wikidata_id"):
            try:
                set_person_role(pid, role[:120])
            except Exception:
                pass

    if text:
        for pid in match_people(text):
            if pid not in ids:
                ids.append(pid)

    link_analysis_people(analysis_id, ids)

    # Kick off avatar fetch for new people (lazy, capped)
    try:
        from src.situation.people_photos import ensure_avatars_for, ensure_roles_for

        ensure_avatars_for(ids, limit=5)
        ensure_roles_for(ids, limit=5)
    except Exception:
        pass

    return ids


def people_public_schema() -> dict[str, Any]:
    return {
        "entity": "situation_person",
        "fields": {
            "id": "string slug",
            "name_fa": "string",
            "name_en": "string",
            "country_actor_id": "actor slug",
            "country_fa": "string",
            "role_fa": "string",
            "aliases": "string[]",
            "avatar_url": "url or empty",
            "avatar_source": "null | wikimedia | generated",
            "source": "seed | discovered",
            "mention_count": "int",
        },
    }
