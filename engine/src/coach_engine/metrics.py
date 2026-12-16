"""Core trader metrics over decisions. Pure Decimal arithmetic; undefined ratios are None."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from statistics import median

from pydantic import BaseModel

from coach_engine.models import Decision

ZERO = Decimal(0)


class CoreMetrics(BaseModel):
    """Core metrics over a set of decisions (spec 9.1, 9.2).

    cost_share_of_gross: total costs / sum over decisions of |gross P&L|. The
    denominator is the gross size of every decision's move, winners and losers
    alike, not gross profit and not net gross P&L (which can be near zero or
    negative). Read it as "costs took this share of the gross dollars traded",
    never as "this share of your gross profit".

    Points and per-contract figures (avg/median win/loss points,
    expectancy_per_contract) are None when the set spans more than one root:
    MES points and CL points, or MES and ES contracts, are different units. The
    per-root segments carry them.
    """

    n: int
    n_wins: int
    n_losses: int
    n_scratches: int
    # non-scratch
    win_rate: Decimal | None
    avg_win: Decimal | None
    avg_loss: Decimal | None
    median_win: Decimal | None
    median_loss: Decimal | None
    avg_win_pts: Decimal | None
    avg_loss_pts: Decimal | None
    median_win_pts: Decimal | None
    median_loss_pts: Decimal | None
    rr_achieved: Decimal | None
    breakeven_wr: Decimal | None
    # all decisions
    expectancy: Decimal | None
    expectancy_per_contract: Decimal | None
    profit_factor: Decimal | None
    net: Decimal
    gross: Decimal
    costs: Decimal
    cost_share_of_gross: Decimal | None
    """costs / sum(|gross|) over the decisions; see the class docstring."""
    # drawdown and pace
    max_drawdown: Decimal
    longest_losing_streak: int
    trades_per_day: Decimal | None
    median_hold_s: Decimal | None


def _avg(xs: list[Decimal]) -> Decimal | None:
    return sum(xs, ZERO) / len(xs) if xs else None


def _med(xs: list[Decimal]) -> Decimal | None:
    return Decimal(median(xs)) if xs else None


def _secs(td: timedelta) -> Decimal:
    return Decimal(td.days * 86400 + td.seconds) + Decimal(td.microseconds) / Decimal(10**6)


def _div(a: Decimal, b: Decimal) -> Decimal | None:
    return a / b if b != 0 else None


def core_metrics(ds: list[Decision], r_usd: Decimal | None = None) -> CoreMetrics:
    """r_usd is accepted for interface stability; no metric uses it yet."""
    if any(d.outcome is None for d in ds):
        raise ValueError("core_metrics requires every decision to have an outcome")
    n = len(ds)
    wins = [d for d in ds if d.outcome == "win"]
    losses = [d for d in ds if d.outcome == "loss"]
    n_scr = sum(1 for d in ds if d.outcome == "scratch")

    avg_win = _avg([d.net_usd for d in wins])
    avg_loss = _avg([d.net_usd for d in losses])
    both = avg_win is not None and avg_loss is not None
    rr = _div(avg_win, abs(avg_loss)) if both else None
    be = _div(abs(avg_loss), avg_win + abs(avg_loss)) if both else None

    net = sum((d.net_usd for d in ds), ZERO)
    gross = sum((d.gross_usd for d in ds), ZERO)
    costs = sum((d.costs_usd for d in ds), ZERO)
    pos = sum((d.net_usd for d in ds if d.net_usd > 0), ZERO)
    neg = sum((d.net_usd for d in ds if d.net_usd < 0), ZERO)

    cum = peak = max_dd = ZERO
    streak = longest = 0
    for d in sorted(ds, key=lambda x: x.exit_ts):
        cum += d.net_usd
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
        if d.outcome == "loss":
            streak += 1
            longest = max(longest, streak)
        elif d.outcome == "win":
            streak = 0

    days = len({d.trading_day for d in ds})
    one_root = len({d.root for d in ds}) <= 1

    def pts(xs: list[Decision], f: Callable[[list[Decimal]], Decimal | None]) -> Decimal | None:
        return f([d.points_per_contract for d in xs]) if one_root else None
    return CoreMetrics(
        n=n, n_wins=len(wins), n_losses=len(losses), n_scratches=n_scr,
        win_rate=_div(Decimal(len(wins)), Decimal(len(wins) + len(losses))),
        avg_win=avg_win, avg_loss=avg_loss,
        median_win=_med([d.net_usd for d in wins]), median_loss=_med([d.net_usd for d in losses]),
        avg_win_pts=pts(wins, _avg), avg_loss_pts=pts(losses, _avg),
        median_win_pts=pts(wins, _med), median_loss_pts=pts(losses, _med),
        rr_achieved=rr, breakeven_wr=be,
        expectancy=_div(net, Decimal(n)),
        expectancy_per_contract=_div(net, sum((d.size for d in ds), ZERO)) if one_root else None,
        profit_factor=_div(pos, abs(neg)) if pos > 0 and neg < 0 else None,
        net=net, gross=gross, costs=costs,
        cost_share_of_gross=_div(costs, sum((abs(d.gross_usd) for d in ds), ZERO)),
        max_drawdown=max_dd, longest_losing_streak=longest,
        trades_per_day=_div(Decimal(n), Decimal(days)),
        median_hold_s=_med([_secs(d.exit_ts - d.entry_ts) for d in ds]),
    )
