"""Time zone conversion and CME trading-day logic."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

SESSION_START = time(18, 0)
_MIN_COUNT = 5
_RATIO = 2
_FIRST_ENTRY_FROM = time(8, 0)
_FIRST_ENTRY_BEFORE = time(12, 0)


def to_eastern(naive_or_aware: datetime, source_tz: str) -> datetime:
    """Convert to America/New_York. Naive input is read in source_tz; aware input is converted directly."""
    if naive_or_aware.tzinfo is None:
        naive_or_aware = naive_or_aware.replace(tzinfo=ZoneInfo(source_tz))
    return naive_or_aware.astimezone(ET)


def trading_day(ts_et: datetime) -> date:
    """CME session date: 18:00 ET or later belongs to the next day; weekends roll to Monday."""
    if ts_et.tzinfo is None:
        raise ValueError("trading_day requires an aware datetime")
    ts_et = ts_et.astimezone(ET)
    day = ts_et.date()
    if ts_et.time() >= SESSION_START:
        day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def tz_cluster_warning(first_entries_et: list[datetime]) -> str | None:
    """Warn when daily first entries bunch an hour before or after the 09:30 open.

    Counts each day's first entry in [08:30, 09:30), [09:30, 10:30) and [10:30, 11:30) ET.
    Fires when an off-hour window has at least 2x the 09:30 window's count and at least 5 entries.
    Timestamps before 08:00 or at/after 12:00 ET are ignored when picking each day's first entry,
    so overnight fills do not hide the morning open. Naive datetimes raise ValueError.
    """
    firsts: dict[date, datetime] = {}
    for ts in first_entries_et:
        if ts.tzinfo is None:
            raise ValueError("tz_cluster_warning requires aware datetimes")
        ts = ts.astimezone(ET)
        if not (_FIRST_ENTRY_FROM <= ts.time() < _FIRST_ENTRY_BEFORE):
            continue
        if ts.date() not in firsts or ts < firsts[ts.date()]:
            firsts[ts.date()] = ts
    early = on_open = late = 0
    for ts in firsts.values():
        t = ts.time()
        if time(8, 30) <= t < time(9, 30):
            early += 1
        elif t < time(10, 30):
            if t >= time(9, 30):
                on_open += 1
        elif t < time(11, 30):
            late += 1
    if early >= _MIN_COUNT and early >= _RATIO * on_open:
        return (
            f"{early} of your daily first entries fall in the hour before the 09:30 ET open. "
            "The source time zone may be wrong by an hour (for example Central read as Eastern); please confirm it."
        )
    if late >= _MIN_COUNT and late >= _RATIO * on_open:
        return (
            f"{late} of your daily first entries fall in the hour after the usual 09:30 ET open window. "
            "The source time zone may be wrong by an hour (for example Eastern read as Central); please confirm it."
        )
    return None
