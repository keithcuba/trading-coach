from datetime import date, datetime, timedelta
from decimal import Decimal as D

from coach_engine.decisions import group_decisions
from coach_engine.models import AccountInfo, Trade
from coach_engine.timeutil import ET

T0 = datetime(2026, 3, 2, 9, 31, 0, tzinfo=ET)
ACC = {a: AccountInfo(account=a, kind="live") for a in "ABC"}


def mk(account, entry=T0, direction="long", net="8", gross="10", costs="2", ppc="2", qty=1,
       root="MES", day=date(2026, 3, 2), n=0):
    return Trade(
        id=f"{account}|{root}|{entry.isoformat()}|{n}", account=account, root=root,
        expiry="2026-03", direction=direction, entry_ts=entry,
        exit_ts=entry + timedelta(minutes=4), max_qty=qty, legs=[],
        gross_usd=D(gross), costs_usd=D(costs), net_usd=D(net),
        points_per_contract=D(ppc), trading_day=day,
    )


def test_copies_collapse():
    a = mk("A")
    b = mk("B", entry=T0 + timedelta(seconds=2), net="5.5", gross="7.5", ppc="1.5")
    d, = group_decisions([b, a], ACC)
    assert d.net_usd == D("6.75")
    assert d.points_per_contract == D("1.75")
    assert d.accounts == ["A", "B"]
    assert d.id == f"D|{a.id}" and d.entry_ts == T0 and d.outcome == "win"
    assert d.exit_ts == b.exit_ts and d.size == D(1)


def test_6s_apart_not_grouped():
    ds = group_decisions([mk("A"), mk("B", entry=T0 + timedelta(seconds=6))], ACC)
    assert len(ds) == 2


def test_5s_inclusive_grouped():
    assert len(group_decisions([mk("A"), mk("B", entry=T0 + timedelta(seconds=5))], ACC)) == 1


def test_opposite_direction_not_grouped():
    assert len(group_decisions([mk("A"), mk("B", direction="short")], ACC)) == 2


def test_same_account_not_grouped_twice():
    ds = group_decisions([mk("A"), mk("A", entry=T0 + timedelta(seconds=1), n=1)], ACC)
    assert len(ds) == 2


def test_partial_copy_averages_over_accounts_reached():
    ts = [mk("A", net="10"), mk("B", net="20", entry=T0 + timedelta(seconds=1))]
    d, = group_decisions(ts, ACC)  # account C never took it
    assert d.net_usd == D("15") and d.accounts == ["A", "B"]


def test_sim_excluded_by_default():
    accts = {**ACC, "S": AccountInfo(account="S", kind="sim")}
    ts = [mk("A"), mk("S", entry=T0 + timedelta(seconds=1))]
    d, = group_decisions(ts, accts)
    assert d.accounts == ["A"]
    d2, = group_decisions(ts, accts, include_sim=True)
    assert d2.accounts == ["A", "S"]


def test_unknown_account_treated_live():
    d, = group_decisions([mk("Z")], {})
    assert d.accounts == ["Z"]


def test_n_in_day_counts_decisions():
    t2 = T0 + timedelta(hours=1)
    ts = [mk("A"), mk("B", entry=T0 + timedelta(seconds=1)), mk("A", entry=t2, root="MNQ", n=1)]
    ds = group_decisions(ts, ACC)
    assert [d.n_in_day for d in ds] == [1, 2]


def test_scratch_and_added_to_loser():
    a = mk("A", gross="1", costs="2", net="-1")
    b = mk("B", gross="1", costs="2", net="-1", entry=T0 + timedelta(seconds=1))
    b.added_to_loser = True
    d, = group_decisions([a, b], ACC)
    assert d.outcome == "scratch" and d.added_to_loser


def test_decisions_use_the_shared_outcome_rule():
    from coach_engine import classify, decisions

    assert decisions.outcome is classify.outcome
    assert classify.outcome(D("1.24"), D("1.24"), D("0")) == "scratch"  # |gross| == costs
    assert classify.outcome(D("-1.24"), D("1.24"), D("-2.48")) == "scratch"
    assert classify.outcome(D("1.25"), D("1.24"), D("0.01")) == "win"
    assert classify.outcome(D("-1.25"), D("1.24"), D("-2.49")) == "loss"
    # averaged copies: (+3 gross, 2 costs) and (+1 gross, 2 costs) average to a scratch
    a = mk("A", gross="3", costs="2", net="1")
    b = mk("B", entry=T0 + timedelta(seconds=1), gross="1", costs="2", net="-1")
    d, = group_decisions([a, b], ACC)
    assert (d.gross_usd, d.costs_usd, d.outcome) == (D(2), D(2), "scratch")
