"""Pure remaining/overtime math so no-tech days don't show leftover daily limit."""

from __future__ import annotations

from datetime import datetime


def is_no_tech_day(gaming_days: list[int] | None, weekday: int | None = None) -> bool:
    """Return True when today's weekday is not in the configured tech days.

    Weekdays use Python's convention: Monday=0 ... Sunday=6.
    """
    days = {int(d) for d in (gaming_days or []) if 0 <= int(d) <= 6}
    if weekday is None:
        weekday = datetime.now().weekday()
    if not days:
        return False
    return int(weekday) not in days


def session_counts_toward_elapsed(started_at: str, reset_at: str | None) -> bool:
    """Today's sessions before a parent reset do not count toward elapsed time."""
    started = str(started_at or "").strip()
    if not started:
        return False
    cutoff = str(reset_at or "").strip()
    if not cutoff:
        return True
    return started >= cutoff


def day_time_status(
    elapsed_seconds: float,
    daily_limit_minutes: int,
    is_no_tech_day: bool,
) -> dict[str, float]:
    elapsed = max(0.0, float(elapsed_seconds or 0.0))
    if is_no_tech_day:
        return {
            "time_left_seconds": 0.0,
            "over_limit_seconds": elapsed,
            "raw_time_left_seconds": -elapsed,
        }
    limit = max(0.0, float(daily_limit_minutes or 0) * 60.0)
    raw = limit - elapsed
    return {
        "time_left_seconds": max(0.0, raw),
        "over_limit_seconds": max(0.0, -raw),
        "raw_time_left_seconds": raw,
    }
