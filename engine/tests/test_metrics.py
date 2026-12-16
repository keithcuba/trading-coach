from datetime import date, datetime, timedelta
from decimal import Decimal as D

import pytest

from coach_engine.metrics import core_metrics
from coach_engine.models import Decision
from coach_engine.timeutil import ET

T0 = datetime(2026, 3, 2, 9, 31, 0, tzinfo=ET)


def dec(net, gross=None, costs="0", outcome=None, i=0, hold=60, day=date(2026, 3, 2), ppc=None, size="1"):
    net = D(str(net))
    gross = D(str(gross)) if gross is not None else net
    if outcome is None:
        outcome = "win" if net > 0 else "loss" if net < 0 else "scratch"
    entry = T0 + timedelta(minutes=10 * i)
    return Decision(
        id=f"D{i}", trade_ids=[f"T{i}"], accounts=["A"], root="MES", direction="long",
        entry_ts=entry, exit_ts=entry + timedelta(seconds=hold), trading_day=day,
        size=D(size), gross_usd=gross, costs_usd=D(costs), net_usd=net,
        points_per_contract=D(str(ppc)) if ppc is not None else net, outcome=outcome, n_in_day=1,
    )


def win(n, i=0):
    return dec(n, i=i)


def five():
    return [
        dec(30, i=0), dec(-10, i=1), dec(-10, i=2), dec(-10, i=3),
        dec("-0.75", gross="1.25", costs="2", outcome="scratch", i=4),
    ]


def test_five_decisions():
    m = core_metrics(five())
    assert m.n == 5 and m.n_wins == 1 and m.n_losses == 3 and m.n_scratches == 1
    assert m.win_rate == D("0.25") and m.rr_achieved == D("3") and m.breakeven_wr == D("0.25")
    assert m.net == D("-0.75") and m.expectancy == D("-0.15")
    assert m.profit_factor.quantize(D("0.0001")) == D("0.9756")
    assert m.max_drawdown == D("30.75") and m.longest_losing_streak == 3
    assert m.avg_win == D(30) and m.avg_loss == D(-10) and m.median_loss == D(-10)
    assert m.gross == D("1.25") and m.costs == D(2)
    assert m.cost_share_of_gross == D(2) / D("61.25")
    assert m.expectancy_per_contract == D("-0.15")
    assert m.median_hold_s == D(60) and m.trades_per_day == D(5)


def test_scratch_does_not_break_streak():
    ds = [dec(-10, i=0), dec("-0.5", gross="0.5", costs="1", outcome="scratch", i=1), dec(-10, i=2), dec(5, i=3), dec(-1, i=4)]
    assert core_metrics(ds).longest_losing_streak == 2


def test_streak_uses_exit_order():
    # list order gives a streak of 2, exit order (i=0,1,2) gives 1
    ds = [dec(-1, i=0), dec(-1, i=2), dec(5, i=1)]
    assert core_metrics(ds).longest_losing_streak == 1


def test_drawdown_uses_exit_order():
    # exit order: +20, -10, -10 -> running 20, 10, 0, drawdown 20 (list order would give 10)
    ds = [dec(-10, i=2), dec(20, i=0), dec(-10, i=1)]
    assert core_metrics(ds).max_drawdown == D(20)


def test_missing_outcome_raises():
    d = dec(5).model_copy(update={"outcome": None})
    with pytest.raises(ValueError):
        core_metrics([d])


def test_median_differs_from_mean():
    ds = [dec(-1, i=0), dec(-2, i=1), dec(-9, i=2), dec(2, i=3), dec(4, i=4), dec(12, i=5)]
    m = core_metrics(ds)
    assert m.median_loss == D(-2) and m.avg_loss == D(-4) and m.avg_loss_pts == D(-4)
    assert m.median_win == D(4) and m.avg_win == D(6) and m.avg_win_pts == D(6)


def test_no_losses_ratios_none():  # Review Focus 2
    m = core_metrics([win(10), win(5, i=1)])
    assert m.rr_achieved is None and m.breakeven_wr is None and m.profit_factor is None
    assert m.win_rate == D(1) and m.avg_loss is None and m.max_drawdown == D(0)


def test_no_wins():
    m = core_metrics([dec(-10), dec(-5, i=1)])
    assert m.rr_achieved is None and m.breakeven_wr is None and m.profit_factor is None
    assert m.win_rate == D(0) and m.avg_win is None and m.avg_win_pts is None
    assert m.max_drawdown == D(15)


def test_empty():
    m = core_metrics([])
    assert m.n == 0 and m.net == D(0) and m.max_drawdown == D(0) and m.longest_losing_streak == 0
    for f in ("win_rate", "avg_win", "avg_loss", "median_win", "median_loss", "avg_win_pts", "avg_loss_pts",
              "median_win_pts", "median_loss_pts", "rr_achieved", "breakeven_wr", "expectancy", "expectancy_per_contract", "profit_factor",
              "cost_share_of_gross", "trades_per_day", "median_hold_s"):
        assert getattr(m, f) is None, f


def test_all_scratch_win_rate_none():
    m = core_metrics([dec(-1, gross="0.5", costs="1.5", outcome="scratch")])
    assert m.win_rate is None and m.n_scratches == 1


def test_per_day_and_per_contract():
    ds = [dec(10, i=0, size="2"), dec(-4, i=1, size="2", day=date(2026, 3, 3), hold=120)]
    m = core_metrics(ds)
    assert m.trades_per_day == D(1) and m.expectancy_per_contract == D("1.5")
    assert m.median_hold_s == D(90) and m.avg_win_pts == D(10)


def test_median_points_per_contract():
    # Points per contract differ from dollars (2-lots, costs): medians come from the points.
    ds = [
        dec("38.76", ppc="4", size="2", i=0),       # wins: 4, 8.25, 10 pts -> median 8.25
        dec("81.26", ppc="8.25", size="2", i=1),
        dec("48.76", ppc="10", size="1", i=2),
        dec("-36.24", ppc="-3.5", size="2", i=3),   # losses: -3.5, -1, -4 pts -> median -3.5
        dec("-11.24", ppc="-1", size="2", i=4),
        dec("-21.24", ppc="-4", size="1", i=5),
        dec("-1.24", gross="0", costs="1.24", ppc="0", outcome="scratch", i=6),  # in neither
    ]
    m = core_metrics(ds)
    assert m.median_win_pts == D("8.25") and m.median_loss_pts == D("-3.5")
    assert m.avg_win_pts == D("22.25") / 3 and m.avg_loss_pts == D("-8.5") / 3
    assert m.median_win == D("48.76") and m.median_loss == D("-21.24")
    # an even count takes the mean of the middle two
    two = core_metrics([dec(5, ppc="1", i=0), dec(9, ppc="2.25", i=1)])
    assert two.median_win_pts == D("1.625") and two.median_loss_pts is None


def test_points_and_per_contract_figures_need_one_root():
    # MES and ES points (and contracts) are not the same unit: averaging them is meaningless.
    mes = [dec(20, ppc="4", i=0), dec(-10, ppc="-2", i=1)]
    es = dec(400, ppc="8", i=2).model_copy(update={"root": "ES"})
    m = core_metrics([*mes, es])
    for f in ("avg_win_pts", "avg_loss_pts", "median_win_pts", "median_loss_pts",
              "expectancy_per_contract"):
        assert getattr(m, f) is None, f
    # dollar figures still cover every decision
    assert m.net == D(410) and m.avg_win == D(210) and m.expectancy == D(410) / 3
    # one root: unchanged
    one = core_metrics(mes)
    assert (one.avg_win_pts, one.avg_loss_pts, one.median_win_pts, one.median_loss_pts) == (
        D(4), D(-2), D(4), D(-2))
    assert one.expectancy_per_contract == D(5)
