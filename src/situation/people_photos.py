"""
Cheap automatic person portraits from the free Wikimedia stack.

Goal: official-ish portraits with very few HTTP calls (no API key).

Preferred path (usually 2 requests):
  1) Wikidata wbsearchentities → wbgetentities → claim P18 (Commons image)
  2) Wikipedia REST summary thumbnail as fallback (exact / opensearch title)

Results cached on situation_people.avatar_* so Situation rebuilds stay free.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

import httpx

from src.situation.people import set_person_avatar

logger = logging.getLogger(__name__)

# Local disk cache for miniapp (served as static files — no Wikimedia on open)
_AVATAR_DIR = (
    Path(__file__).resolve().parent.parent.parent / "miniapp" / "public" / "assets" / "avatars"
)
_LOCAL_AVATAR_URL_PREFIX = "./assets/avatars/"

_UA = (
    "TrustNewsBot/1.0 (https://github.com/mohmedi-reza/telegram-news-bot; "
    "situation-board person portraits; contact via GitHub issues)"
)

_OFFICIAL_HINT = re.compile(
    r"(official|presidential|portrait|prime[\s_-]?minister|"
    r"head[\s_-]?of[\s_-]?state|secretary|minister|"
    r"رئیس|پرتره|رسمی)",
    re.I,
)
_BAD_IMAGE = re.compile(
    r"(logo|map|flag|coat[\s_-]?of[\s_-]?arms|icon|\.svg|"
    r"signature|autograph|stamp|diagram|chart)",
    re.I,
)


def _client() -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(12.0, connect=5.0),
        headers={"User-Agent": _UA, "Accept": "application/json"},
        follow_redirects=True,
    )


def _primary_queries(person: dict[str, Any]) -> list[str]:
    """At most a few high-signal queries — English full name first."""
    out: list[str] = []
    seen: set[str] = set()

    def add(raw: str | None, *, min_len: int = 2) -> None:
        s = (raw or "").strip()
        if len(s) < min_len:
            return
        key = s.lower()
        if key in seen:
            return
        seen.add(key)
        out.append(s)

    add(person.get("name_en"))
    add(person.get("name_fa"))
    # One longer alias if different from names
    aliases = sorted(
        (str(a).strip() for a in (person.get("aliases") or []) if str(a).strip()),
        key=len,
        reverse=True,
    )
    for a in aliases:
        if a.lower() in {(person.get("name_en") or "").lower(), (person.get("name_fa") or "").lower()}:
            continue
        if len(a) >= 5:
            add(a)
            break
    return out[:3]


def _score_image_name(name_or_url: str) -> int:
    name = unquote(name_or_url.rsplit("/", 1)[-1])
    score = 0
    if _OFFICIAL_HINT.search(name):
        score += 40
    if _BAD_IMAGE.search(name):
        score -= 80
    if re.search(r"\.(jpe?g|png|webp)(?:$|\?)", name, re.I):
        score += 5
    if "cropped" in name.lower():
        score += 8
    return score


def _thumb_size(url: str, *, width: int = 320) -> str:
    if not url:
        return url
    return re.sub(r"/\d+px-", f"/{int(width)}px-", url, count=1)


def _commons_thumb(filename: str, *, width: int = 320) -> str:
    fname = filename.strip().replace(" ", "_")
    return (
        f"https://commons.wikimedia.org/wiki/Special:FilePath/"
        f"{quote(fname, safe='()')}?width={int(width)}"
    )


def wikipedia_opensearch(
    query: str,
    *,
    lang: str = "en",
    client: httpx.Client | None = None,
    limit: int = 1,
) -> list[str]:
    query = (query or "").strip()
    if not query:
        return []
    own = client is None
    client = client or _client()
    try:
        r = client.get(
            f"https://{lang}.wikipedia.org/w/api.php",
            params={
                "action": "opensearch",
                "search": query,
                "limit": str(limit),
                "namespace": "0",
                "format": "json",
            },
        )
        if r.status_code >= 400:
            return []
        data = r.json()
        if isinstance(data, list) and len(data) >= 2 and isinstance(data[1], list):
            return [str(t) for t in data[1] if t]
    except Exception:
        logger.debug("opensearch failed %s %s", lang, query, exc_info=True)
    finally:
        if own:
            client.close()
    return []


def wikipedia_summary_image(
    title: str,
    *,
    lang: str = "en",
    client: httpx.Client | None = None,
) -> str | None:
    title = (title or "").strip()
    if not title:
        return None
    own = client is None
    client = client or _client()
    try:
        r = client.get(
            f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/"
            f"{quote(title.replace(' ', '_'), safe='')}"
        )
        if r.status_code >= 400:
            return None
        data = r.json()
        if data.get("type") == "disambiguation":
            return None
        desc = str(data.get("description") or "").lower()
        if any(x in desc for x in ("disambiguation", "list of", "film", "album", "song")):
            return None
        thumb = (data.get("thumbnail") or {}).get("source")
        if isinstance(thumb, str) and thumb.startswith("http"):
            if _score_image_name(thumb) < -40:
                return None
            return _thumb_size(thumb, width=320)
        original = (data.get("originalimage") or {}).get("source")
        if isinstance(original, str) and original.startswith("http"):
            if _score_image_name(original) < -40:
                return None
            return original
    except Exception:
        logger.debug("summary image failed %s %s", lang, title, exc_info=True)
    finally:
        if own:
            client.close()
    return None


def wikidata_person_image(
    query: str,
    *,
    client: httpx.Client | None = None,
) -> str | None:
    """Search Wikidata → P18 Commons image (best official portrait source)."""
    query = (query or "").strip()
    if not query:
        return None
    own = client is None
    client = client or _client()
    try:
        lang = "fa" if any("\u0600" <= c <= "\u06FF" for c in query) else "en"
        r = client.get(
            "https://www.wikidata.org/w/api.php",
            params={
                "action": "wbsearchentities",
                "search": query,
                "language": lang,
                "uselang": lang,
                "type": "item",
                "limit": "3",
                "format": "json",
            },
        )
        if r.status_code >= 400:
            return None
        hits = (r.json() or {}).get("search") or []
        if not hits and lang == "fa":
            r = client.get(
                "https://www.wikidata.org/w/api.php",
                params={
                    "action": "wbsearchentities",
                    "search": query,
                    "language": "en",
                    "uselang": "en",
                    "type": "item",
                    "limit": "3",
                    "format": "json",
                },
            )
            if r.status_code < 400:
                hits = (r.json() or {}).get("search") or []
        ids = [h["id"] for h in hits if h.get("id")][:3]
        if not ids:
            return None

        r2 = client.get(
            "https://www.wikidata.org/w/api.php",
            params={
                "action": "wbgetentities",
                "ids": "|".join(ids),
                "props": "claims|descriptions",
                "languages": "en",
                "format": "json",
            },
        )
        if r2.status_code >= 400:
            return None
        entities = (r2.json() or {}).get("entities") or {}

        best_file: str | None = None
        best_score = -10_000
        for eid in ids:
            ent = entities.get(eid) or {}
            claims = ent.get("claims") or {}
            is_human = False
            for snak in claims.get("P31") or []:
                try:
                    if snak["mainsnak"]["datavalue"]["value"]["id"] == "Q5":
                        is_human = True
                        break
                except Exception:
                    continue
            desc = ""
            try:
                desc = ((ent.get("descriptions") or {}).get("en") or {}).get("value") or ""
            except Exception:
                desc = ""
            desc_l = desc.lower()
            political = any(
                w in desc_l
                for w in (
                    "politician",
                    "president",
                    "minister",
                    "leader",
                    "general",
                    "prime minister",
                    "king",
                    "secretary",
                    "diplomat",
                )
            )
            images = claims.get("P18") or []
            if not images:
                continue
            try:
                filename = images[0]["mainsnak"]["datavalue"]["value"]
            except Exception:
                continue
            if not isinstance(filename, str) or not filename:
                continue
            score = _score_image_name(filename)
            if is_human:
                score += 50
            elif not political:
                # Non-human / unclear → skip unless very official-looking file
                if score < 40:
                    continue
            if political:
                score += 20
            if score > best_score:
                best_score = score
                best_file = filename

        if not best_file or best_score < 0:
            return None
        return _commons_thumb(best_file, width=320)
    except Exception:
        logger.debug("wikidata image failed for %s", query, exc_info=True)
        return None
    finally:
        if own:
            client.close()


def lookup_wikipedia_thumbnail(title: str, *, lang: str = "en") -> str | None:
    """Back-compat helper."""
    return wikipedia_summary_image(title, lang=lang)


def resolve_avatar_url(person: dict[str, Any]) -> str | None:
    """
    Find one good portrait URL with a hard budget of ~4 HTTP calls.
    Order: Wikidata P18 → Wikipedia summary (exact) → opensearch+summary.
    """
    queries = _primary_queries(person)
    if not queries:
        return None

    with _client() as client:
        # 1) Wikidata — usually the official Commons portrait (2 API calls)
        for q in queries[:2]:
            url = wikidata_person_image(q, client=client)
            if url:
                return url

        # 2) Direct Wikipedia summary on English / FA name (1 call each max)
        name_en = (person.get("name_en") or "").strip()
        if name_en:
            url = wikipedia_summary_image(name_en, lang="en", client=client)
            if url:
                return url
        name_fa = (person.get("name_fa") or "").strip()
        if name_fa and name_fa != name_en:
            url = wikipedia_summary_image(name_fa, lang="fa", client=client)
            if url:
                return url

        # 3) One opensearch disambiguation (en, then fa if needed)
        for q in queries[:2]:
            lang = "fa" if any("\u0600" <= c <= "\u06FF" for c in q) else "en"
            titles = wikipedia_opensearch(q, lang=lang, client=client, limit=1)
            for title in titles[:1]:
                if title == name_en or title == name_fa:
                    continue
                url = wikipedia_summary_image(title, lang=lang, client=client)
                if url:
                    return url
            if lang == "en" and name_fa:
                titles = wikipedia_opensearch(q if q == name_fa else name_fa, lang="fa", client=client, limit=1)
                for title in titles[:1]:
                    url = wikipedia_summary_image(title, lang="fa", client=client)
                    if url:
                        return url
    return None


_ROLE_PERSONISH = re.compile(
    r"(وزیر|رئیس|نخست[\s\-‌]?وزیر|رهبر|سیاست|دیپلمات|نظامی|ژنرال|سناتور|"
    r"نماینده|سخنگو|فرمانده|استاندار|شهردار|خاخام|امام|ولی[\s\-‌]?فقیه|"
    r"president|minister|politician|diplomat|general|secretary|senator|"
    r"ambassador|governor|mayor|prime minister|king|queen|emir|sheikh|"
    r"born\s+\d{3,4}|زاده)",
    re.I,
)
_ROLE_NONPERSON = re.compile(
    r"(ژئو|توریسم|گردشگری|تشکیل شده|شهرستان|روستا|کوه|بیابان|جزیره|"
    r"فیلم|آلبوم|ترانه|بازی|نرم[\s\-‌]?افزار|شرکت|حزب فقط|"
    r"geotourism|tourism|village|mountain|desert|album|film|song|"
    r"disambiguation|list of|wikimedia|wikipedia)",
    re.I,
)


def _plausible_person_role(desc: str) -> bool:
    s = re.sub(r"\s+", " ", (desc or "").strip())
    if len(s) < 3:
        return False
    if _ROLE_NONPERSON.search(s):
        return False
    # Long definitional prose without a person/office cue is usually a wrong page
    if len(s) > 48 and not _ROLE_PERSONISH.search(s):
        return False
    return True


def _summary_description(
    title: str,
    *,
    lang: str,
    client: httpx.Client,
) -> str | None:
    title = (title or "").strip()
    if not title:
        return None
    try:
        r = client.get(
            f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/"
            f"{quote(title.replace(' ', '_'), safe='')}"
        )
        if r.status_code >= 400:
            return None
        data = r.json()
        if data.get("type") == "disambiguation":
            return None
        desc = re.sub(r"\s+", " ", str(data.get("description") or "").strip())
        if not desc:
            # First sentence of extract as soft fallback
            extract = re.sub(r"\s+", " ", str(data.get("extract") or "").strip())
            if extract:
                desc = re.split(r"(?<=[.!?؟])\s+", extract, maxsplit=1)[0].strip()
        if not desc or not _plausible_person_role(desc):
            return None
        return desc[:120]
    except Exception:
        logger.debug("summary description failed %s %s", lang, title, exc_info=True)
        return None


def resolve_role_fa(person: dict[str, Any]) -> str | None:
    """
    Concrete background/title from Wikipedia (prefer FA description).
    Example: «وزیر خزانه‌داری ایالات متحده آمریکا از ۲۰۲۵»
    """
    queries = _primary_queries(person)
    name_en = (person.get("name_en") or "").strip()
    name_fa = (person.get("name_fa") or "").strip()
    if not queries and not (name_en or name_fa):
        return None

    with _client() as client:
        # 1) FA Wikipedia — best for UI copy
        tried: set[str] = set()
        for q in [name_fa, name_en, *queries]:
            if not q:
                continue
            key = f"fa:{q.lower()}"
            if key in tried:
                continue
            tried.add(key)
            if any("\u0600" <= c <= "\u06FF" for c in q):
                desc = _summary_description(q, lang="fa", client=client)
                if desc:
                    return desc
            titles = wikipedia_opensearch(q, lang="fa", client=client, limit=1)
            for title in titles[:1]:
                desc = _summary_description(title, lang="fa", client=client)
                if desc:
                    return desc

        # 2) English Wikipedia description
        for q in [name_en, name_fa, *queries]:
            if not q:
                continue
            key = f"en:{q.lower()}"
            if key in tried:
                continue
            tried.add(key)
            if not any("\u0600" <= c <= "\u06FF" for c in q):
                desc = _summary_description(q, lang="en", client=client)
                if desc:
                    return desc
            titles = wikipedia_opensearch(q, lang="en", client=client, limit=1)
            for title in titles[:1]:
                desc = _summary_description(title, lang="en", client=client)
                if desc:
                    return desc
    return None


def _role_quality(role: str) -> int:
    from src.situation.people import is_weak_role

    s = re.sub(r"\s+", " ", (role or "").strip())
    if not s or is_weak_role(s):
        return 0
    score = min(40, len(s))
    if _ROLE_PERSONISH.search(s):
        score += 20
    # Prefer concrete offices over vague demonyms
    if re.search(r"(وزیر|رئیس|نخست|سخنگو|فرمانده|دبیر|معاون)", s):
        score += 25
    if re.fullmatch(r"(افسر|سیاست[\u200c\s\-]*مدار|دیپلمات|نظامی)(\s+\S+)?", s):
        score -= 20
    return score


def ensure_role(person: dict[str, Any], *, force: bool = False) -> str:
    from src.situation.people import is_weak_role, set_person_role
    from src.situation.people_resolve import resolve_wikidata_person

    current = (person.get("role_fa") or "").strip()
    if not force and not is_weak_role(current):
        return current
    pid = person.get("id")
    if not pid:
        return current
    current_q = _role_quality(current)

    # Prefer Wikidata human description (avoids wrong Wikipedia pages)
    resolved = resolve_wikidata_person(
        name_fa=str(person.get("name_fa") or ""),
        name_en=str(person.get("name_en") or ""),
        role_hint=current,
        country=str(person.get("country_actor_id") or ""),
    )
    if resolved and resolved.role_fa and _plausible_person_role(resolved.role_fa):
        new_role = resolved.role_fa
        # Don't downgrade a concrete office title to a vague demonym
        if _role_quality(new_role) + (5 if force and is_weak_role(current) else 0) < current_q:
            new_role = current
        else:
            set_person_role(pid, new_role)
        if resolved.avatar_url and not (person.get("avatar_url") or "").strip():
            set_person_avatar(
                pid, avatar_url=resolved.avatar_url, avatar_source="wikimedia"
            )
        # Keep canonical EN/FA labels when seed/discovered names were noisy
        if resolved.name_en or resolved.name_fa:
            try:
                from src.situation.people import upsert_person

                upsert_person(
                    person_id=pid,
                    name_fa=resolved.name_fa or person.get("name_fa") or "",
                    name_en=resolved.name_en or person.get("name_en") or "",
                    country_actor_id=str(person.get("country_actor_id") or ""),
                    role_fa=new_role if _role_quality(new_role) >= current_q else "",
                    aliases=[
                        a
                        for a in (
                            person.get("name_fa"),
                            person.get("name_en"),
                            resolved.name_fa,
                            resolved.name_en,
                            *(person.get("aliases") or []),
                        )
                        if a
                    ],
                    source=str(person.get("source") or "discovered"),
                )
            except Exception:
                pass
        return new_role or current

    role = resolve_role_fa(person)
    if role and _role_quality(role) > current_q:
        set_person_role(pid, role)
        return role
    return current


def ensure_roles_for(
    person_ids: list[str] | None = None,
    *,
    limit: int = 12,
    force: bool = False,
) -> dict[str, int]:
    """Fill weak/generic roles from Wikipedia backgrounds."""
    from src.situation.people import is_weak_role, load_people_map, people_needing_role

    catalog = load_people_map()
    if force and person_ids:
        pending = [catalog[i] for i in person_ids if i in catalog]
    elif person_ids:
        pending = [
            catalog[i]
            for i in person_ids
            if i in catalog and (force or is_weak_role(catalog[i].get("role_fa")))
        ]
    else:
        pending = people_needing_role(limit=limit)

    ok = fail = 0
    for person in pending[:limit]:
        try:
            before = (person.get("role_fa") or "").strip()
            after = ensure_role(person, force=force or is_weak_role(before))
            if after and after != before and not is_weak_role(after):
                ok += 1
            elif is_weak_role(after):
                fail += 1
        except Exception:
            logger.exception("Role ensure failed for %s", person.get("id"))
            fail += 1
    return {"tried": min(limit, len(pending)), "ok": ok, "fail": fail}


def avatar_dir() -> Path:
    _AVATAR_DIR.mkdir(parents=True, exist_ok=True)
    return _AVATAR_DIR


def local_avatar_file(person_id: str) -> Path | None:
    """Return existing mirrored file for person, if any."""
    pid = re.sub(r"[^a-zA-Z0-9_-]+", "_", (person_id or "").strip())
    if not pid:
        return None
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        path = avatar_dir() / f"{pid}{ext}"
        if path.is_file() and path.stat().st_size > 200:
            return path
    return None


def public_avatar_url(person_id: str, remote_url: str = "") -> str:
    """Prefer local static avatar; fall back to remote Wikimedia URL."""
    local = local_avatar_file(person_id)
    if local:
        return f"{_LOCAL_AVATAR_URL_PREFIX}{local.name}"
    return (remote_url or "").strip()


def mirror_avatar_to_disk(person_id: str, url: str) -> str | None:
    """
    Download remote portrait once into miniapp/public/assets/avatars/.
    Returns relative public URL, or None on failure.
    """
    pid = re.sub(r"[^a-zA-Z0-9_-]+", "_", (person_id or "").strip())
    url = (url or "").strip()
    if not pid or not url.startswith("http"):
        return None
    existing = local_avatar_file(pid)
    if existing:
        return f"{_LOCAL_AVATAR_URL_PREFIX}{existing.name}"

    # Guess extension
    lower = url.lower().split("?", 1)[0]
    ext = ".jpg"
    for cand in (".png", ".webp", ".jpeg", ".jpg"):
        if cand in lower:
            ext = ".jpg" if cand == ".jpeg" else cand
            break
    dest = avatar_dir() / f"{pid}{ext}"
    try:
        with _client() as client:
            r = client.get(url)
            if r.status_code >= 400 or not r.content or len(r.content) < 200:
                return None
            ctype = (r.headers.get("content-type") or "").lower()
            if "png" in ctype:
                dest = avatar_dir() / f"{pid}.png"
            elif "webp" in ctype:
                dest = avatar_dir() / f"{pid}.webp"
            dest.write_bytes(r.content)
        return f"{_LOCAL_AVATAR_URL_PREFIX}{dest.name}"
    except Exception:
        logger.debug("mirror avatar failed for %s", pid, exc_info=True)
        return None


def mirror_avatars_for_catalog(*, limit: int = 80) -> dict[str, int]:
    """Mirror remote avatars that are not yet on disk (for sync / CLI)."""
    from src.situation.people import load_people_map

    catalog = load_people_map()
    people = sorted(
        catalog.values(),
        key=lambda p: -int(p.get("mention_count") or 0),
    )
    ok = skip = fail = 0
    for person in people[:limit]:
        pid = person.get("id") or ""
        remote = (person.get("avatar_url") or "").strip()
        if local_avatar_file(pid):
            skip += 1
            continue
        if not remote.startswith("http"):
            fail += 1
            continue
        if mirror_avatar_to_disk(pid, remote):
            ok += 1
        else:
            fail += 1
    return {"ok": ok, "skip": skip, "fail": fail, "tried": ok + skip + fail}


def ensure_avatar(person: dict[str, Any], *, force: bool = False) -> str:
    pid = person.get("id")
    if not pid:
        return ""
    # Prefer already-mirrored local file
    local = local_avatar_file(pid)
    if local and not force:
        return f"{_LOCAL_AVATAR_URL_PREFIX}{local.name}"
    if not force and person.get("avatar_source") is not None:
        remote = person.get("avatar_url") or ""
        if remote.startswith("http"):
            mirrored = mirror_avatar_to_disk(pid, remote)
            if mirrored:
                return mirrored
        return remote
    url = resolve_avatar_url(person)
    if url:
        set_person_avatar(pid, avatar_url=url, avatar_source="wikimedia")
        mirrored = mirror_avatar_to_disk(pid, url)
        return mirrored or url
    set_person_avatar(pid, avatar_url="", avatar_source="generated")
    return ""


def ensure_avatars_for(
    person_ids: list[str],
    *,
    limit: int = 8,
    force: bool = False,
) -> None:
    from src.situation.people import load_people_map, people_needing_avatar

    catalog = load_people_map()
    if force and person_ids:
        pending = [catalog[i] for i in person_ids if i in catalog]
    else:
        pending = [
            catalog[i]
            for i in person_ids
            if i in catalog and catalog[i].get("avatar_source") is None
        ]
        if not pending:
            pending = people_needing_avatar(limit=limit)

    for person in pending[:limit]:
        try:
            ensure_avatar(person, force=force)
        except Exception:
            logger.exception("Avatar ensure failed for %s", person.get("id"))
            pid = person.get("id")
            if pid and not force:
                set_person_avatar(pid, avatar_url="", avatar_source="generated")


def refresh_missing_avatars(*, limit: int = 20) -> dict[str, Any]:
    """Re-try people stuck without a photo after resolver improvements."""
    from src.situation.people import load_people_map

    catalog = load_people_map()
    stuck = [
        p
        for p in catalog.values()
        if not (p.get("avatar_url") or "").strip()
    ]
    stuck.sort(key=lambda p: -int(p.get("mention_count") or 0))
    ok = fail = 0
    for person in stuck[:limit]:
        url = ensure_avatar(person, force=True)
        if url:
            ok += 1
        else:
            fail += 1
    return {
        "tried": min(limit, len(stuck)),
        "ok": ok,
        "fail": fail,
        "pending": max(0, len(stuck) - limit),
    }
