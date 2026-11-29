"""Time helpers. All datetimes are stored in the DB as naive UTC; shown to people in IST."""
from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from app.config import get_settings


def local_tz() -> ZoneInfo:
    return ZoneInfo(get_settings().timezone)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def local_now() -> datetime:
    return datetime.now(local_tz())


def local_today() -> date:
    return local_now().date()


def to_local(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(local_tz())


def local_to_utc(dt: datetime) -> datetime:
    """Naive local (IST) datetime -> naive UTC."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=local_tz())
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def parse_any_datetime(value) -> datetime | None:
    """Parse an ISO datetime or epoch seconds from a webhook. Returns naive UTC."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, timezone.utc).replace(tzinfo=None)
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, OSError):
        return None
    if dt.tzinfo is None:  # assume local time if no zone given
        return local_to_utc(dt)
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def fmt_date(dt: datetime | date | None) -> str:
    if dt is None:
        return ""
    if isinstance(dt, datetime):
        dt = to_local(dt)
    return f"{dt.day} {dt.strftime('%B %Y')}"


def fmt_time(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return to_local(dt).strftime("%I:%M %p").lstrip("0")


def fmt_datetime(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return f"{fmt_date(dt)}, {fmt_time(dt)}"
