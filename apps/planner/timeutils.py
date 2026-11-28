"""Planner time helpers. Dates and times are shown in PLANNER_TIME_ZONE; datetimes are stored in UTC."""

from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone


def planner_tz() -> ZoneInfo:
    return ZoneInfo(settings.PLANNER_TIME_ZONE)


def to_local(value: datetime) -> datetime:
    return value.astimezone(planner_tz())


def local_today(now: datetime | None = None) -> date:
    return to_local(now or timezone.now()).date()


def local_to_utc(day: date, at: time) -> datetime:
    """A wall-clock date and time in the planner time zone, as an aware UTC datetime."""
    return datetime.combine(day, at, tzinfo=planner_tz()).astimezone(dt_timezone.utc)


def day_bounds(day: date) -> tuple[datetime, datetime]:
    """Start (inclusive) and end (exclusive) of a planner calendar day, in UTC."""
    return local_to_utc(day, time.min), local_to_utc(day + timedelta(days=1), time.min)


def overlap_seconds(start: datetime, end: datetime, lo: datetime, hi: datetime) -> int:
    """Seconds of [start, end) that fall inside [lo, hi)."""
    seconds = (min(end, hi) - max(start, lo)).total_seconds()
    return max(0, int(seconds))
