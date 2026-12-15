from datetime import date, datetime

import pytest

from coach_engine.timeutil import ET, to_eastern, trading_day, tz_cluster_warning


def test_chicago_to_eastern_across_dst():
    assert to_eastern(datetime(2026, 3, 9, 8, 30), "America/Chicago") == datetime(2026, 3, 9, 9, 30, tzinfo=ET)
    assert to_eastern(datetime(2026, 1, 5, 8, 30), "America/Chicago") == datetime(2026, 1, 5, 9, 30, tzinfo=ET)


def test_to_eastern_aware_input_ignores_source_tz():
    aware = datetime(2026, 1, 5, 14, 30, tzinfo=ET)
    assert to_eastern(aware, "America/Chicago") == aware


def test_trading_day_overnight():
    assert trading_day(datetime(2026, 3, 2, 19, 0, tzinfo=ET)) == date(2026, 3, 3)
    assert trading_day(datetime(2026, 3, 2, 17, 59, tzinfo=ET)) == date(2026, 3, 2)
    assert trading_day(datetime(2026, 3, 6, 18, 30, tzinfo=ET)) == date(2026, 3, 9)  # Friday evening -> Monday session


def test_trading_day_weekend_and_boundary():
    assert trading_day(datetime(2026, 3, 8, 19, 0, tzinfo=ET)) == date(2026, 3, 9)  # Sunday evening open
    assert trading_day(datetime(2026, 3, 7, 12, 0, tzinfo=ET)) == date(2026, 3, 9)  # Saturday
    assert trading_day(datetime(2026, 3, 2, 18, 0, tzinfo=ET)) == date(2026, 3, 3)  # exactly 18:00


def test_trading_day_rejects_naive():
    with pytest.raises(ValueError):
        trading_day(datetime(2026, 3, 2, 12, 0))


def test_cluster_warning_fires_when_shifted_an_hour():
    early = [datetime(2026, 3, d, 8, 35, tzinfo=ET) for d in range(2, 20)]  # looks like CT read as ET
    assert "hour" in tz_cluster_warning(early)


def test_cluster_warning_silent_on_normal_open():
    assert tz_cluster_warning([datetime(2026, 3, d, 9, 33, tzinfo=ET) for d in range(2, 20)]) is None


def test_cluster_warning_empty_and_thin():
    assert tz_cluster_warning([]) is None
    assert tz_cluster_warning([datetime(2026, 3, d, 8, 35, tzinfo=ET) for d in range(2, 6)]) is None  # only 4


def test_cluster_warning_ignores_overnight_fills_before_picking_first_entry():
    # An overnight fill each day must not hide the 08:35 first entry (nor count as the first entry).
    ts = []
    for d in range(2, 20):
        ts.append(datetime(2026, 3, d, 2, 0, tzinfo=ET))
        ts.append(datetime(2026, 3, d, 8, 35, tzinfo=ET))
    assert "hour" in tz_cluster_warning(ts)


def test_cluster_warning_ignores_afternoon_only_days():
    assert tz_cluster_warning([datetime(2026, 3, d, 13, 0, tzinfo=ET) for d in range(2, 20)]) is None


def test_cluster_warning_rejects_naive():
    with pytest.raises(ValueError):
        tz_cluster_warning([datetime(2026, 3, 2, 8, 35)])
