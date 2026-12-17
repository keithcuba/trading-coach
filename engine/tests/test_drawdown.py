from datetime import date, datetime, timedelta
from decimal import Decimal as D

from coach_engine.drawdown import account_drawdown
from coach_engine.models import AccountInfo, Trade
from coach_engine.timeutil import ET

T0 = datetime(2026, 3, 2, 10, 0, tzinfo=ET)


def mk(i, day, net):
    entry = T0 + timedelta(days=day, minutes=i)
    return Trade(
        id=f"t{i}", account="A", root="MES", expiry="2026-03", direction="long",
        entry_ts=entry, exit_ts=entry + timedelta(minutes=1), max_qty=1, legs=[],
        gross_usd=D(net), costs_usd=D(0), net_usd=D(net), points_per_contract=D(0),
        trading_day=date(2026, 3, 2 + day),
    )


# Realized balances from 1000: 1100, 1050, 950 | 970, 900 | 1000
# Day ends: 950, 900, 1000.  Realized DD: peak 1100 -> 900 = 200.  EOD DD: peak 1000 -> 900 = 100.
TRADES = [mk(0, 0, 100), mk(1, 0, -50), mk(2, 0, -100), mk(3, 1, 20), mk(4, 1, -70), mk(5, 2, 100)]


def info(dtype, limit=None):
    return AccountInfo(account="A", kind="eval", drawdown_type=dtype, drawdown_limit_usd=limit)


def test_intraday_trailing_marked_estimate():
    r = account_drawdown(TRADES, info("intraday_trailing"), D(1000))
    assert r.is_estimate is True
    assert r.max_dd_eod == D(100)
    assert r.max_dd_realized == D(200) and r.est_intraday_trailing == D(200)
    assert not r.breached


def test_eod_not_estimate():
    r = account_drawdown(TRADES, info("eod"), D(1000))
    assert r.is_estimate is False and r.est_intraday_trailing is None


def test_breach_uses_matching_measure():
    assert account_drawdown(TRADES, info("eod", D(100)), D(1000)).breached
    assert not account_drawdown(TRADES, info("eod", D(101)), D(1000)).breached
    assert account_drawdown(TRADES, info("intraday_trailing", D(200)), D(1000)).breached
    # static: start 1000 - lowest balance 900 = 100
    assert account_drawdown(TRADES, info("static", D(100)), D(1000)).breached
    assert not account_drawdown(TRADES, info("static", D(101)), D(1000)).breached


def test_no_limit_not_breached_and_ignores_other_accounts():
    other = mk(9, 0, -5000).model_copy(update={"account": "Z"})
    r = account_drawdown([*TRADES, other], info("eod"), D(1000))
    assert not r.breached and r.max_dd_realized == D(200)
