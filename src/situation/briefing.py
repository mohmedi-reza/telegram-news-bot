from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from src.ai.client import LLMClient
from src.config import Settings
from src.db import get_db
from src.situation.engine import build_situation_report

logger = logging.getLogger(__name__)

BRIEFING_SYSTEM = """تو تحلیل‌گر ارشد ژئوپلیتیک برای Trust News هستی.
فقط بر اساس دادهٔ داده‌شده قضاوت کن؛ اغراق جنگی نکن.
خروجی را فقط JSON معتبر برگردان با کلیدهای:
headline_fa (رشته کوتاه),
narrative_fa (۲–۴ پاراگراف فارسی دقیق),
shifts_fa (آرایه ۳ تا ۵ نکتهٔ تغییر در ۲۴ ساعت),
hot_links_fa (آرایه پیوندهای داغ؛ هر مورد: {pair, why}),
risk_outlook_fa (یک پاراگراف چشم‌انداز ریسک),
confidence (عدد ۰ تا ۱۰۰؛ اعتماد به همین خلاصه بر اساس کیفیت شواهد).
"""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_briefings_table() -> None:
    db = get_db()
    with db.connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS situation_briefings (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              period_start TEXT NOT NULL,
              period_end TEXT NOT NULL,
              headline_fa TEXT,
              narrative_fa TEXT,
              shifts_json TEXT NOT NULL DEFAULT '[]',
              hot_links_json TEXT NOT NULL DEFAULT '[]',
              risk_outlook_fa TEXT,
              confidence INTEGER NOT NULL DEFAULT 0,
              graph_json TEXT NOT NULL DEFAULT '{}',
              situation_json TEXT NOT NULL DEFAULT '{}',
              model_used TEXT,
              created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_briefings_created "
            "ON situation_briefings(created_at DESC)"
        )


def latest_briefing() -> dict[str, Any] | None:
    ensure_briefings_table()
    db = get_db()
    with db.connect() as conn:
        row = conn.execute(
            """
            SELECT * FROM situation_briefings
            ORDER BY created_at DESC LIMIT 1
            """
        ).fetchone()
    if not row:
        return None
    return _row_to_dict(row)


def _row_to_dict(row: Any) -> dict[str, Any]:
    def _j(raw: str | None, default: Any):
        try:
            return json.loads(raw or (json.dumps(default)))
        except Exception:
            return default

    return {
        "id": row["id"],
        "period_start": row["period_start"],
        "period_end": row["period_end"],
        "headline_fa": row["headline_fa"],
        "narrative_fa": row["narrative_fa"],
        "shifts_fa": _j(row["shifts_json"], []),
        "hot_links_fa": _j(row["hot_links_json"], []),
        "risk_outlook_fa": row["risk_outlook_fa"],
        "confidence": row["confidence"],
        "graph": _j(row["graph_json"], {}),
        "situation_snapshot": {
            "escalation_pct": _j(row["situation_json"], {}).get("escalation_pct"),
            "band": _j(row["situation_json"], {}).get("band"),
            "sample_size": _j(row["situation_json"], {}).get("sample_size"),
        },
        "model_used": row["model_used"],
        "created_at": row["created_at"],
    }


def needs_fresh_briefing(*, max_age_hours: float = 24.0) -> bool:
    last = latest_briefing()
    if not last:
        return True
    try:
        created = datetime.fromisoformat(
            str(last["created_at"]).replace("Z", "+00:00")
        )
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
    except Exception:
        return True
    return (_utcnow() - created) >= timedelta(hours=max_age_hours)


def generate_daily_briefing(
    settings: Settings | None = None,
    *,
    force: bool = False,
    days: int = 1,
) -> dict[str, Any]:
    """
    Run once / 24h: AI synthesis over fact-checked window + neural graph.
    """
    ensure_briefings_table()
    if not force and not needs_fresh_briefing(max_age_hours=20.0):
        existing = latest_briefing()
        assert existing is not None
        existing["cached"] = True
        return existing

    settings = settings or Settings()
    report = build_situation_report(days=max(days, 1))
    # Prefer denser graph context from 7d while briefing focuses on 24h narrative
    week = build_situation_report(days=7)

    timeline = report.get("timeline") or []
    facts = []
    for t in timeline[:18]:
        facts.append(
            {
                "when": t.get("created_at"),
                "label": t.get("label"),
                "score": t.get("score"),
                "tension": t.get("item_tension"),
                "actors": t.get("actors"),
                "summary": (t.get("summary_fa") or "")[:220],
                "source": t.get("source_handle"),
            }
        )

    graph = week.get("graph") or {}
    user_payload = {
        "window_hours": 24,
        "escalation_pct_24h": report.get("escalation_pct"),
        "band": report.get("band_fa"),
        "label_counts": report.get("label_counts"),
        "top_matches": (graph.get("top_matches") or [])[:6],
        "communities": graph.get("communities") or [],
        "hormuz": report.get("hormuz"),
        "facts": facts,
        "instruction": (
            "narrative باید واقعی و متکی به facts باشد؛ "
            "اگر داده کم است صریحاً بگو سیگنال ضعیف است."
        ),
    }

    llm = LLMClient(settings)
    data, model = llm.chat_json(
        system=BRIEFING_SYSTEM,
        user=json.dumps(user_payload, ensure_ascii=False),
        temperature=0.25,
        max_tokens=1800,
    )

    now = _utcnow()
    try:
        from src.situation.window import window_start_utc

        period_start = window_start_utc(max(int(days), 1), now=now).isoformat()
    except Exception:
        period_start = (now - timedelta(days=1)).isoformat()
    period_end = now.isoformat()
    created = now.replace(microsecond=0).isoformat()

    headline = str(data.get("headline_fa") or "خلاصهٔ وضعیت ۲۴ ساعت")
    narrative = str(data.get("narrative_fa") or "")
    shifts = data.get("shifts_fa") or []
    hot = data.get("hot_links_fa") or []
    risk = str(data.get("risk_outlook_fa") or "")
    try:
        confidence = int(data.get("confidence") or 50)
    except Exception:
        confidence = 50
    confidence = max(0, min(100, confidence))

    db = get_db()
    with db.connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO situation_briefings(
              period_start, period_end, headline_fa, narrative_fa,
              shifts_json, hot_links_json, risk_outlook_fa, confidence,
              graph_json, situation_json, model_used, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                period_start,
                period_end,
                headline,
                narrative,
                json.dumps(shifts, ensure_ascii=False),
                json.dumps(hot, ensure_ascii=False),
                risk,
                confidence,
                json.dumps(graph, ensure_ascii=False),
                json.dumps(
                    {
                        "escalation_pct": report.get("escalation_pct"),
                        "band": report.get("band"),
                        "sample_size": report.get("sample_size"),
                    },
                    ensure_ascii=False,
                ),
                model,
                created,
            ),
        )
        briefing_id = int(cur.lastrowid)

    out = {
        "id": briefing_id,
        "period_start": period_start,
        "period_end": period_end,
        "headline_fa": headline,
        "narrative_fa": narrative,
        "shifts_fa": shifts,
        "hot_links_fa": hot,
        "risk_outlook_fa": risk,
        "confidence": confidence,
        "graph": graph,
        "situation_snapshot": {
            "escalation_pct": report.get("escalation_pct"),
            "band": report.get("band"),
            "sample_size": report.get("sample_size"),
        },
        "model_used": model,
        "created_at": created,
        "cached": False,
    }
    logger.info("Daily briefing #%s via %s conf=%s", briefing_id, model, confidence)
    return out
