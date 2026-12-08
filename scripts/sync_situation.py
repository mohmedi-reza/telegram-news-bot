#!/usr/bin/env python3
"""Export situation snapshots (+ optional briefing) and POST to Mini App ingest."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx

from src.config import Settings
from src.situation.briefing import generate_daily_briefing, latest_briefing
from src.situation.engine import build_situation_report


def main() -> int:
    settings = Settings()
    # Mirror remote person portraits into static assets once (client never re-fetches Wikimedia)
    try:
        from src.situation.people_photos import mirror_avatars_for_catalog

        mirrored = mirror_avatars_for_catalog(limit=100)
        print(
            f"avatars mirrored ok={mirrored.get('ok')} "
            f"skip={mirrored.get('skip')} fail={mirrored.get('fail')}"
        )
    except Exception as exc:
        print(f"avatars mirror skipped: {exc}")

    snapshots = {}
    for d in (7, 14, 30, 0):
        key = "all" if d == 0 else str(d)
        snapshots[key] = build_situation_report(days=d)
        label = "all" if d == 0 else f"{d}d"
        print(
            f"snapshot {label} pct={snapshots[key].get('escalation_pct')} "
            f"edges={len((snapshots[key].get('graph') or {}).get('edges') or [])}"
        )

    briefing = None
    if "--briefing" in sys.argv or os.environ.get("SYNC_BRIEFING") == "1":
        force = "--force" in sys.argv
        briefing = generate_daily_briefing(settings, force=force)
        # strip heavy graph duplicate for KV
        briefing = {k: v for k, v in briefing.items() if k != "graph"}
        print(f"briefing #{briefing.get('id')} cached={briefing.get('cached')}")
    else:
        briefing = latest_briefing()
        if briefing:
            briefing = {k: v for k, v in briefing.items() if k != "graph"}

    out_dir = ROOT / "miniapp" / "public" / "data"
    out_dir.mkdir(parents=True, exist_ok=True)
    for k, v in snapshots.items():
        # keys: "7" | "14" | "30" | "all"
        (out_dir / f"situation-{k}.json").write_text(
            json.dumps(v, ensure_ascii=False), encoding="utf-8"
        )

    # Client map key from .env (Carto basemap — visible in browser by design)
    assets_dir = ROOT / "miniapp" / "public" / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    carto_key = (settings.carto_map_key or "").strip()
    (assets_dir / "map-config.js").write_text(
        "window.TRUST_CARTO_MAP_KEY = "
        + json.dumps(carto_key, ensure_ascii=False)
        + ";\nwindow.TRUST_MAP_CONFIG = { cartoKey: window.TRUST_CARTO_MAP_KEY };\n",
        encoding="utf-8",
    )
    print(f"map-config.js carto_key={'set' if carto_key else 'empty'}")

    ingest = (settings.miniapp_ingest_url or settings.miniapp_url or "").rstrip("/")
    secret = settings.miniapp_ingest_secret or ""
    if ingest and secret:
        url = ingest if ingest.endswith("/api/ingest") else f"{ingest}/api/ingest"
        payload: dict = {"snapshots": snapshots}
        if briefing:
            payload["briefing"] = briefing
        if "--assets" in sys.argv:
            public = ROOT / "miniapp" / "public"
            payload["assets"] = {
                "/": {
                    "type": "text/html; charset=utf-8",
                    "body": (public / "index.html").read_text(encoding="utf-8"),
                },
                "/assets/app.css": {
                    "type": "text/css; charset=utf-8",
                    "body": (public / "assets" / "app.css").read_text(encoding="utf-8"),
                },
                "/assets/app.js": {
                    "type": "application/javascript; charset=utf-8",
                    "body": (public / "assets" / "app.js").read_text(encoding="utf-8"),
                },
                "/assets/graph.js": {
                    "type": "application/javascript; charset=utf-8",
                    "body": (public / "assets" / "graph.js").read_text(encoding="utf-8"),
                },
                "/assets/map-config.js": {
                    "type": "application/javascript; charset=utf-8",
                    "body": (public / "assets" / "map-config.js").read_text(encoding="utf-8"),
                },
            }
        r = httpx.post(
            url,
            headers={"Authorization": f"Bearer {secret}"},
            json=payload,
            timeout=120.0,
        )
        print(f"ingest {r.status_code} {r.text[:200]}")
        r.raise_for_status()
    else:
        print("skip remote ingest (set MINIAPP_URL/MINIAPP_INGEST_URL + MINIAPP_INGEST_SECRET)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
