"""Backend-owned consultation follow-up deadline calculation."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.core.config import settings


def _next_workday_start(
    current: datetime,
    *,
    working_days: set[int],
    start_hour: int,
) -> datetime:
    candidate = current.replace(hour=start_hour, minute=0, second=0, microsecond=0)
    if current >= candidate:
        candidate += timedelta(days=1)
    while candidate.weekday() not in working_days:
        candidate += timedelta(days=1)
    return candidate


def consultation_deadline(now: datetime | None = None) -> datetime:
    """Add the configured SLA using Rentzy working hours only."""
    timezone = ZoneInfo(settings.CONSULTATION_TIMEZONE)
    current = now or datetime.now(timezone)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone)
    else:
        current = current.astimezone(timezone)

    working_days = {
        int(value.strip())
        for value in settings.CONSULTATION_WORKING_DAYS.split(",")
        if value.strip()
    }
    start_hour = settings.CONSULTATION_WORKDAY_START_HOUR
    end_hour = settings.CONSULTATION_WORKDAY_END_HOUR
    remaining = timedelta(hours=settings.CONSULTATION_RESPONSE_SLA_HOURS)

    while remaining > timedelta(0):
        start = current.replace(hour=start_hour, minute=0, second=0, microsecond=0)
        end = current.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(hours=end_hour)
        if current.weekday() not in working_days or current >= end:
            current = _next_workday_start(
                current, working_days=working_days, start_hour=start_hour,
            )
            continue
        if current < start:
            current = start
        available = end - current
        if remaining <= available:
            return current + remaining
        remaining -= available
        current = _next_workday_start(
            current, working_days=working_days, start_hour=start_hour,
        )
    return current


def consultation_follow_up(now: datetime | None = None) -> dict[str, Any]:
    """Return public SLA facts that a reply model may phrase but not alter."""
    deadline = consultation_deadline(now)
    start = settings.CONSULTATION_WORKDAY_START_HOUR
    end = settings.CONSULTATION_WORKDAY_END_HOUR
    return {
        "expected_contact_within_working_hours": settings.CONSULTATION_RESPONSE_SLA_HOURS,
        "expected_contact_deadline": deadline.isoformat(),
        "expected_contact_deadline_display": deadline.strftime("%H:%M ngày %d/%m/%Y"),
        "working_hours_display": f"{start:02d}:00–{end:02d}:00",
        "timezone": settings.CONSULTATION_TIMEZONE,
    }
