"""
Inclusive calendar-day windows for situation engines.

Rolling `now - N days` drops same-morning news on the boundary day
(e.g. UK–Iran items at 08:30 UTC vanished from a 7d board built at 10:13).
All situation loaders / filters should use these helpers.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_ts(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


# days=0 → تمام مدت (no lower bound beyond Unix-epoch calendar day)
ALL_TIME_DAYS = 0
_EPOCH_START = datetime(1970, 1, 1, tzinfo=timezone.utc)


def is_all_time(days: int | None) -> bool:
    try:
        return int(days or 0) <= 0
    except (TypeError, ValueError):
        return False


def window_start_utc(days: int, *, now: datetime | None = None) -> datetime:
    """
    Start of the UTC calendar day that is `days` days before `now`.

    Example: now=2026-12-08T10:13Z, days=7 → 2026-12-01T00:00:00Z
    so every item dated that morning stays inside the 7-day board.

    days<=0 means all-time → epoch start.
    """
    if is_all_time(days):
        return _EPOCH_START
    days = max(1, int(days))
    ref = now or utcnow()
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    else:
        ref = ref.astimezone(timezone.utc)
    return (ref - timedelta(days=days)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )


def load_since_utc(
    days: int,
    *,
    buffer_days: int = 1,
    now: datetime | None = None,
) -> datetime:
    """
    SQL lower bound: inclusive window start minus optional extra calendar days.

    Always at or before `window_start_utc(days)` so the DB fetch cannot
    miss the morning of the first in-window day.
    """
    if is_all_time(days):
        return _EPOCH_START
    days = max(1, int(days))
    buffer_days = max(0, int(buffer_days))
    return window_start_utc(days + buffer_days, now=now)


def in_window(
    ts: datetime | None,
    window_start: datetime,
    *,
    window_end: datetime | None = None,
) -> bool:
    if ts is None:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    if ts < window_start:
        return False
    if window_end is not None and ts > window_end:
        return False
    return True


def coverage_stats(
    timestamps: list[datetime],
    *,
    days: int,
    now: datetime | None = None,
    window_start: datetime | None = None,
) -> dict[str, Any]:
    """Describe how much of the requested calendar window has real data."""
    ref = now or utcnow()
    start = window_start or window_start_utc(days, now=ref)
    all_time = is_all_time(days)
    requested = 0 if all_time else max(1, int(days))
    if not timestamps:
        return {
            "requested_days": requested,
            "coverage_days": 0.0,
            "data_span_days": 0.0,
            "sample_size": 0,
            "partial": not all_time,
            "all_time": all_time,
            "oldest_at": None,
            "newest_at": None,
            "window_start": start.isoformat(),
            "window_end": ref.isoformat(),
        }
    oldest = min(timestamps)
    newest = max(timestamps)
    data_span_days = max(0.0, (newest - oldest).total_seconds() / 86400.0)
    # Coverage = how far back from now the oldest in-window item reaches,
    # capped by the requested window length (calendar-based).
    coverage_days = max(0.0, (ref - oldest).total_seconds() / 86400.0)
    expected_span = (
        coverage_days if all_time else max(0.0, (ref - start).total_seconds() / 86400.0)
    )
    return {
        "requested_days": requested if not all_time else round(coverage_days, 2),
        "coverage_days": round(
            coverage_days if all_time else min(coverage_days, expected_span + 0.01), 2
        ),
        "data_span_days": round(data_span_days, 2),
        "sample_size": len(timestamps),
        "partial": False if all_time else coverage_days + 0.5 < expected_span,
        "all_time": all_time,
        "oldest_at": oldest.isoformat(),
        "newest_at": newest.isoformat(),
        "window_start": start.isoformat(),
        "window_end": ref.isoformat(),
    }
