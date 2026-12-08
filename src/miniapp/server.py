from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from src.config import Settings
from src.db import get_db
from src.miniapp.auth import validate_init_data
from src.situation.engine import build_situation_report

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent.parent.parent / "miniapp" / "public"


def create_app() -> FastAPI:
    settings = Settings()
    app = FastAPI(title="Trust News Situation", version="1.0.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _auth(
        authorization: str | None,
        x_telegram_init_data: str | None,
        dev: bool,
    ) -> dict | None:
        # Local browser preview without Telegram
        if dev and not (authorization or x_telegram_init_data):
            return {"user": {"id": 0, "first_name": "Dev"}, "dev": True}
        raw = x_telegram_init_data
        if authorization and authorization.startswith("tma "):
            raw = authorization[4:].strip()
        if not raw:
            # Allow open read for channel-linked public board if configured soft
            if settings.miniapp_public_read:
                return {"user": None, "public": True}
            raise HTTPException(status_code=401, detail="Telegram auth required")
        try:
            return validate_init_data(raw, settings.telegram_bot_token)
        except ValueError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

    @app.get("/api/health")
    def health() -> dict:
        db = get_db()
        with db.connect() as conn:
            n = conn.execute("SELECT COUNT(*) AS c FROM analyses").fetchone()["c"]
        return {"ok": True, "analyses": n}

    @app.get("/api/situation")
    def situation(
        days: int = Query(14, ge=0, le=3650),  # 0 = تمام مدت
        dev: bool = Query(False),
        authorization: str | None = Header(default=None),
        x_telegram_init_data: str | None = Header(default=None),
    ) -> dict:
        _auth(authorization, x_telegram_init_data, dev)
        report = build_situation_report(days=days)
        report["auth_ok"] = True
        return report

    @app.get("/api/actors")
    def actors(
        active_only: bool = Query(False),
        dev: bool = Query(False),
        authorization: str | None = Header(default=None),
        x_telegram_init_data: str | None = Header(default=None),
    ) -> dict:
        """Actor registry: seed gazetteer + auto-activated from news."""
        _auth(authorization, x_telegram_init_data, dev)
        from src.situation.actors import actors_public_schema, load_actors_map

        catalog = load_actors_map(include_inactive=not active_only)
        items = list(catalog.values())
        if active_only:
            items = [a for a in items if a.get("active") or a.get("mention_count", 0) > 0]
        items.sort(key=lambda a: (-int(a.get("mention_count") or 0), a.get("title_fa") or ""))
        return {"schema": actors_public_schema(), "actors": items, "count": len(items)}

    @app.get("/api/people")
    def people(
        mentioned_only: bool = Query(False),
        dev: bool = Query(False),
        authorization: str | None = Header(default=None),
        x_telegram_init_data: str | None = Header(default=None),
    ) -> dict:
        """Person registry with avatars (Wikimedia or generated)."""
        _auth(authorization, x_telegram_init_data, dev)
        from src.situation.people import load_people_map, people_public_schema

        catalog = load_people_map()
        items = list(catalog.values())
        if mentioned_only:
            items = [p for p in items if int(p.get("mention_count") or 0) > 0]
        items.sort(
            key=lambda p: (-int(p.get("mention_count") or 0), p.get("name_fa") or "")
        )
        return {"schema": people_public_schema(), "people": items, "count": len(items)}

    @app.get("/api/briefing")
    def briefing(
        refresh: bool = Query(False),
        dev: bool = Query(False),
        authorization: str | None = Header(default=None),
        x_telegram_init_data: str | None = Header(default=None),
    ) -> dict:
        _auth(authorization, x_telegram_init_data, dev)
        from src.situation.briefing import generate_daily_briefing, latest_briefing

        if refresh:
            return generate_daily_briefing(settings, force=True)
        latest = latest_briefing()
        if latest:
            return latest
        return generate_daily_briefing(settings, force=False)

    @app.get("/api/news")
    def news(
        limit: int = Query(20, ge=1, le=50),
        dev: bool = Query(False),
        authorization: str | None = Header(default=None),
        x_telegram_init_data: str | None = Header(default=None),
    ) -> dict:
        _auth(authorization, x_telegram_init_data, dev)
        db = get_db()
        with db.connect() as conn:
            rows = conn.execute(
                """
                SELECT a.id, a.label, a.score, a.summary_fa, a.created_at,
                       p.url AS post_url, p.source_handle
                FROM analyses a
                JOIN posts p ON p.id = a.post_id
                ORDER BY a.created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return {"items": [dict(r) for r in rows]}

    if STATIC_DIR.exists():
        app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")

        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(STATIC_DIR / "index.html")

        @app.get("/{path:path}")
        def spa_fallback(path: str, request: Request):
            # API already defined; only fall back for SPA routes
            if path.startswith("api/"):
                raise HTTPException(404)
            candidate = STATIC_DIR / path
            if candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(STATIC_DIR / "index.html")

    return app


app = create_app()
