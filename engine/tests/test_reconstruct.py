from datetime import datetime, timedelta
from decimal import Decimal as D

import pytest

from coach_engine.classify import classify
from coach_engine.models import Fill
from coach_engine.reconstruct import build_trades
from coach_engine.timeutil import ET

T0 = datetime(2026, 3, 2, 9, 30, tzinfo=ET)
COMM = {"A": D("1")}


def mk(seq, account="A", symbol="MESH6", expiry="2026-03", **kw):
    """seq: list of (side, qty, price); timestamps advance one minute per fill."""
    out = []
    for i, (side, qty, price) in enumerate(seq):
        out.append(
            Fill(
                account=account, symbol=symbol, root="MES", expiry=expiry, side=side,
                qty=qty, price=D(price), ts=T0 + timedelta(minutes=i), **kw,
            )
        )
    return out


def test_simple_round_trip():
    trades, open_ = build_trades(mk([("B", 1, "5000.00"), ("S", 1, "5002.00")]), COMM)
    t, = trades
    assert (t.gross_usd, t.costs_usd, t.net_usd, t.outcome) == (D("10"), D("2"), D("8"), "win")
    assert t.direction == "long" and t.trading_day == T0.date() and not open_
    assert t.id == f"A|MES|2026-03|{T0.isoformat()}|0"


def test_short_round_trip_loss():
    t, = build_trades(mk([("S", 1, "5000"), ("B", 1, "5004")]), COMM)[0]
    assert t.direction == "short" and t.gross_usd == D("-20") and t.outcome == "loss"
    assert t.points_per_contract == D("-4")


def test_scale_in():
    t, = build_trades(mk([("B", 1, "5000"), ("B", 1, "4999"), ("S", 2, "5001")]), COMM)[0]
    assert t.max_qty == 2 and t.gross_usd == D("15") and t.costs_usd == D("4")
    assert t.net_usd == D("11") and t.points_per_contract == D("1.5") and len(t.legs) == 2


def test_added_to_loser():
    def flag(seq):
        t, = build_trades(mk(seq), COMM)[0]
        return t.added_to_loser

    assert flag([("B", 1, "5000"), ("B", 1, "4999"), ("S", 2, "5001")])      # long averaged down
    assert not flag([("B", 1, "5000"), ("B", 1, "5001"), ("S", 2, "5002")])  # long pyramided up
    assert flag([("S", 1, "5000"), ("S", 1, "5001"), ("B", 2, "4998")])      # short averaged up
    assert not flag([("S", 1, "5000"), ("S", 1, "4999"), ("B", 2, "4998")])  # short pyramided down
    assert not flag([("B", 2, "5000"), ("S", 2, "5001")])                    # no add


def test_reversal_splits_fill_and_commission():
    trades, open_ = build_trades(
        mk([("B", 1, "5000"), ("S", 2, "5001"), ("B", 1, "5003")]), COMM
    )
    t1, t2 = trades
    assert (t1.direction, t1.gross_usd, t1.costs_usd, t1.net_usd) == ("long", D("5"), D("2"), D("3"))
    assert (t2.direction, t2.gross_usd, t2.costs_usd, t2.net_usd) == ("short", D("-10"), D("2"), D("-12"))
    assert not open_
    assert t1.exit_ts == t2.entry_ts


def test_scratch():
    t, = build_trades(mk([("B", 1, "5000.00"), ("S", 1, "5000.25")]), COMM)[0]
    assert t.outcome == "scratch" and t.net_usd == D("-0.75")


def test_classify_boundaries():
    t, = build_trades(mk([("B", 1, "5000"), ("S", 1, "5000.40")]), COMM)[0]  # gross 2 == costs 2
    assert t.outcome == "scratch" == classify(t)
    t, = build_trades(mk([("B", 1, "5000"), ("S", 1, "5000.50")]), COMM)[0]  # gross 2.5
    assert classify(t) == "win"
    t, = build_trades(mk([("B", 1, "5000"), ("S", 1, "4999.50")]), COMM)[0]
    assert classify(t) == "loss"


def test_partial_fills_one_order_one_trade():
    fills = mk(
        [("B", 1, "5000"), ("B", 1, "5000"), ("B", 1, "5000"), ("S", 2, "5001"), ("S", 1, "5001")],
        order_id="o",
    )
    trades, _ = build_trades(fills, COMM)
    assert len(trades) == 1 and trades[0].max_qty == 3
    assert trades[0].gross_usd == D("15") and trades[0].costs_usd == D("6")


def test_open_position_at_end_reported_not_traded():
    trades, open_ = build_trades(
        mk([("B", 1, "5000"), ("S", 1, "5001"), ("B", 1, "5002")]), COMM
    )
    assert len(trades) == 1
    o, = open_
    assert (o.account, o.root, o.expiry, o.qty) == ("A", "MES", "2026-03", 1)
    assert o.since_ts == T0 + timedelta(minutes=2)


def test_open_short_is_negative():
    _, open_ = build_trades(mk([("S", 2, "5000")]), COMM)
    assert open_[0].qty == -2


def test_rollover_positions_are_separate():
    fills = mk([("B", 1, "5000")], symbol="MESH6", expiry="2026-03") + [
        Fill(account="A", symbol="MESM6", root="MES", expiry="2026-06", side="S", qty=1,
             price=D("5001"), ts=T0 + timedelta(minutes=1))
    ]
    trades, open_ = build_trades(fills, COMM)
    assert trades == []
    assert sorted((o.expiry, o.qty) for o in open_) == [("2026-03", 1), ("2026-06", -1)]


def test_accounts_are_separate():
    fills = mk([("B", 1, "5000")], account="A") + mk([("S", 1, "5001")], account="B")
    trades, open_ = build_trades(fills, {"A": D("1"), "B": D("1")})
    assert trades == [] and len(open_) == 2


def test_file_commission_overrides_account_default():
    fills = mk([("B", 1, "5000"), ("S", 1, "5002")])
    fills[0].commission = D("0.50")
    fills[1].commission = D("0.50")
    t, = build_trades(fills, COMM)[0]
    assert t.costs_usd == D("1.00") and t.net_usd == D("9.00")


def test_file_commission_split_on_reversal():
    fills = mk([("B", 1, "5000"), ("S", 2, "5001"), ("B", 1, "5003")])
    fills[1].commission = D("3")  # 1.5 per contract
    fills[0].commission = D("1")
    fills[2].commission = D("1")
    t1, t2 = build_trades(fills, COMM)[0]
    assert t1.costs_usd == D("2.5") and t2.costs_usd == D("2.5")


def test_missing_account_commission_raises():
    with pytest.raises(KeyError, match="account 'Z'"):
        build_trades(mk([("B", 1, "5000")], account="Z"), COMM)


def test_input_order_ties_and_sorting():
    f = mk([("B", 1, "5000"), ("S", 1, "5002")])
    trades, _ = build_trades(list(reversed(f)), COMM)
    assert len(trades) == 1 and trades[0].direction == "long"


def test_trading_day_from_entry_after_1800():
    fills = mk([("B", 1, "5000"), ("S", 1, "5002")])
    for x in fills:
        x.ts = x.ts.replace(hour=18, minute=5) + (x.ts - T0)
    t, = build_trades(fills, COMM)[0]
    assert t.trading_day == datetime(2026, 3, 3).date()


def test_same_entry_ts_gets_distinct_ids():
    # Identical timestamps: close-and-reopen yields two trades with the same entry_ts.
    f = [
        Fill(account="A", symbol="MESH6", root="MES", expiry="2026-03", side=side,
             qty=1, price=D(price), ts=T0)
        for side, price in [("B", "5000"), ("S", "5001"), ("B", "5000"), ("S", "5001")]
    ]
    trades, _ = build_trades(f, COMM)
    assert len(trades) == 2
    assert trades[0].entry_ts == trades[1].entry_ts
    assert sorted(t.id.rsplit("|", 1)[1] for t in trades) == ["0", "1"]
    assert len({t.id for t in trades}) == 2


def test_negative_fill_commission_raises():
    # A negative cost would make |gross| <= costs never true and net = gross - costs
    # add the fees back: every downstream number wrong with no warning.
    fills = mk([("B", 1, "5000"), ("S", 1, "5002")])
    fills[0].commission = D("0.50")
    fills[1].commission = D("-0.50")
    with pytest.raises(ValueError, match="negative cost"):
        build_trades(fills, COMM)


def test_negative_commission_per_side_raises():
    with pytest.raises(ValueError, match="negative cost"):
        build_trades(mk([("B", 1, "5000"), ("S", 1, "5002")]), {"A": D("-1")})


def test_zero_commission_is_allowed():
    t, = build_trades(mk([("B", 1, "5000"), ("S", 1, "5002")]), {"A": D("0")})[0]
    assert t.costs_usd == D(0) and t.net_usd == t.gross_usd == D(10)
