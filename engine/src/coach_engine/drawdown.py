"""Per-account drawdown on the realized balance (spec 9.1)."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from pydantic import BaseModel

from .models import AccountInfo, Trade


class DrawdownReport(BaseModel):
    max_dd_eod: Decimal
    max_dd_realized: Decimal
    est_intraday_trailing: Decimal | None
    is_estimate: bool
    breached: bool


def _max_dd(start: Decimal, balances: list[Decimal]) -> Decimal:
    peak = start
    worst = Decimal(0)
    for b in balances:
        peak = max(peak, b)
        worst = max(worst, peak - b)
    return worst


def account_drawdown(
    trades: list[Trade], info: AccountInfo, start_balance: Decimal
) -> DrawdownReport:
    mine = sorted((t for t in trades if t.account == info.account), key=lambda t: t.exit_ts)

    balance = start_balance
    realized: list[Decimal] = []
    for t in mine:
        balance += t.net_usd
        realized.append(balance)

    by_day: dict = defaultdict(lambda: Decimal(0))
    for t in mine:
        by_day[t.trading_day] += t.net_usd
    eod: list[Decimal] = []
    balance = start_balance
    for day in sorted(by_day):
        balance += by_day[day]
        eod.append(balance)

    dd_realized = _max_dd(start_balance, realized)
    dd_eod = _max_dd(start_balance, eod)
    trailing = info.drawdown_type == "intraday_trailing"
    est = dd_realized if trailing else None

    measure: Decimal | None = None
    if info.drawdown_type == "eod":
        measure = dd_eod
    elif trailing:
        measure = est
    elif info.drawdown_type == "static":
        measure = start_balance - min(realized, default=start_balance)
    breached = (
        info.drawdown_limit_usd is not None
        and measure is not None
        and measure >= info.drawdown_limit_usd
    )
    return DrawdownReport(
        max_dd_eod=dd_eod,
        max_dd_realized=dd_realized,
        est_intraday_trailing=est,
        is_estimate=trailing,
        breached=breached,
    )
