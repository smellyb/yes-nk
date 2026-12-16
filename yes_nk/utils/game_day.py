"""Single source for the NIKKE game-day boundary.

NIKKE (国服 / 国际服) refreshes daily content at 04:00 UTC+8 (= 05:00 UTC+9,
no DST), and weekly content refreshes at the same hour on Monday.  Every
module that needs the game day, week, month or the next reset anchor imports
from here so the boundary can never drift between ledger modules.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import time

GAME_TZ = timezone(timedelta(hours=8))
# Backwards-compatible alias used by older YES-NK modules/tests.
BEIJING_TZ = GAME_TZ
DAILY_REFRESH_HOUR = 4  # NIKKE daily reset 04:00 UTC+8 (= 05:00 UTC+9)
WEEKLY_REFRESH_WEEKDAY = 0  # Monday


def _to_game(ts: float | None) -> datetime:
    return datetime.fromtimestamp(time.time() if ts is None else float(ts), tz=GAME_TZ)


def day_start_ts(ts: float | None = None) -> float:
    """Timestamp of the 04:00 UTC+8 reset that starts ``ts``'s game day."""
    moment = _to_game(ts)
    anchor = moment.replace(hour=DAILY_REFRESH_HOUR, minute=0, second=0, microsecond=0)
    if moment < anchor:
        anchor -= timedelta(days=1)
    return anchor.timestamp()


def game_day_key(ts: float | None = None) -> str:
    """``YYYY-MM-DD`` of the game day ``ts`` belongs to (04:00 boundary)."""
    return _to_game(day_start_ts(ts)).date().isoformat()


def week_start_ts(ts: float | None = None) -> float:
    """Timestamp of the Monday 04:00 UTC+8 reset that starts ``ts``'s week."""
    day_start = _to_game(day_start_ts(ts))
    monday = day_start - timedelta(days=day_start.weekday())
    return monday.timestamp()


def month_start_ts(ts: float | None = None) -> float:
    """Timestamp of the 1st 04:00 UTC+8 reset that starts ``ts``'s game month."""
    moment = _to_game(ts)
    anchor = moment.replace(day=1, hour=DAILY_REFRESH_HOUR, minute=0, second=0, microsecond=0)
    if moment < anchor:
        previous = anchor - timedelta(days=1)
        anchor = previous.replace(
            day=1, hour=DAILY_REFRESH_HOUR, minute=0, second=0, microsecond=0
        )
    return anchor.timestamp()


def next_daily_reset_ts(ts: float | None = None) -> float:
    """The next 04:00 UTC+8 reset strictly after ``ts``."""
    moment = _to_game(ts)
    anchor = moment.replace(hour=DAILY_REFRESH_HOUR, minute=0, second=0, microsecond=0)
    if anchor <= moment:
        anchor += timedelta(days=1)
    return anchor.timestamp()


def next_weekly_reset_ts(ts: float | None = None) -> float:
    """The next Monday 04:00 UTC+8 reset strictly after ``ts``."""
    moment = _to_game(ts)
    anchor = moment.replace(hour=DAILY_REFRESH_HOUR, minute=0, second=0, microsecond=0)
    if anchor <= moment:
        anchor += timedelta(days=1)
    while anchor.weekday() != WEEKLY_REFRESH_WEEKDAY:
        anchor += timedelta(days=1)
    return anchor.timestamp()


__all__ = [
    "BEIJING_TZ",
    "DAILY_REFRESH_HOUR",
    "GAME_TZ",
    "day_start_ts",
    "game_day_key",
    "month_start_ts",
    "next_daily_reset_ts",
    "next_weekly_reset_ts",
    "week_start_ts",
]
