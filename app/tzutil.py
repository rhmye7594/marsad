"""Time zones in one place: everything is stored in UTC and shown in Cairo time.

The platform runs on servers that keep UTC, and PostgreSQL hands timestamps back
as UTC instants. Displaying those raw clock values as if they were Cairo time is
what made a late-evening article look like it was published the day before, so
every user-facing timestamp goes through :func:`fmt_cairo`.
"""
from __future__ import annotations

import datetime as dt
from typing import Optional

try:  # the zone database ships with the OS on our hosts, but stay safe
    from zoneinfo import ZoneInfo

    CAIRO_TZ: dt.tzinfo = ZoneInfo("Africa/Cairo")
except Exception:  # pragma: no cover - only on a host without tzdata
    CAIRO_TZ = dt.timezone(dt.timedelta(hours=2))

UTC = dt.timezone.utc
MISSING = "غير متاح"


def as_utc(value: Optional[dt.datetime]) -> Optional[dt.datetime]:
    """Return the value as an aware UTC datetime (naive values are taken as UTC)."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def to_cairo(value: Optional[dt.datetime]) -> Optional[dt.datetime]:
    """Return the value as an aware Cairo datetime."""
    value = as_utc(value)
    return None if value is None else value.astimezone(CAIRO_TZ)


def fmt_cairo(value: Optional[dt.datetime], fmt: str = "%Y-%m-%d %H:%M", missing: str = MISSING) -> str:
    """Format an instant for the interface in Cairo time, or ``غير متاح``."""
    local = to_cairo(value)
    return missing if local is None else local.strftime(fmt)


#: How long an article counts as current. The interface, the alerts and the
#: notification centre all use this one number: anything published before it is
#: history, kept for search but never presented as fresh news or a fresh alert.
LIVE_WINDOW_HOURS = 24


def live_window_start(now: Optional[dt.datetime] = None) -> dt.datetime:
    """The oldest publication instant that still counts as current (UTC)."""
    moment = as_utc(now) if now is not None else dt.datetime.now(UTC)
    return moment - dt.timedelta(hours=LIVE_WINDOW_HOURS)


def is_live(published_at: Optional[dt.datetime], now: Optional[dt.datetime] = None) -> bool:
    """True when ``published_at`` falls inside the live window.

    A missing date counts as current: the item has just been discovered and
    nothing shows it is old.
    """
    moment = as_utc(published_at)
    if moment is None:
        return True
    return moment >= live_window_start(now)


def cairo_now() -> dt.datetime:
    return dt.datetime.now(CAIRO_TZ)


def cairo_day_start(days_back: int = 0) -> dt.datetime:
    """Midnight in Cairo, ``days_back`` days ago, as an aware datetime."""
    today = cairo_now().replace(hour=0, minute=0, second=0, microsecond=0)
    return today - dt.timedelta(days=days_back)
