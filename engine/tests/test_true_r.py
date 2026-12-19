"""Task 29b: true R from order history (spec 6). Synthetic data only."""

import itertools
import json
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from coach_engine.cli import main
from coach_engine.contracts import parse_symbol
from coach_engine.models import Fill, Order
from coach_engine.parsers.orders import OrderColumnMap, parse_orders
from coach_engine.reconstruct import build_trades
from coach_engine.result import Field, analyze
from coach_engine.timeutil import ET
from coach_engine.true_r import MATCH_SHARE, match_stops

FIX = Path(__file__).parent / "fixtures"
ACCT = "ALPHA-ACCT-55821"
T0 = datetime(2026, 3, 2, 9, 35, tzinfo=ET)
_FILL_N = itertools.count(1)


def fill(side, qty, price, ts, *, acct=ACCT, symbol="MES 03-26") -> Fill:
    root, expiry = parse_symbol(symbol)
    return Fill(account=acct, symbol=symbol, root=root, expiry=expiry, side=side, qty=qty,
                price=D(str(price)), ts=ts, commission=D("0.62") * qty, fill_id=f"FX-{next(_FILL_N):05d}")


def stop(side, price, placed, *, acct=ACCT, symbol="MES 03-26", type_="stop",
         status="working", order_id=None, cancelled=None, filled=None) -> Order:
    root, expiry = parse_symbol(symbol)
    return Order(account=acct, symbol=symbol, root=root, expiry=expiry, side=side, type=type_,
                 stop_price=D(str(price)) if price is not None else None, status=status,
                 placed_ts=placed, order_id=order_id, cancelled_ts=cancelled, filled_ts=filled)


def one_trade(fills):
    trades, open_pos = build_trades(fills, {})
    assert not open_pos and len(trades) == 1
    return trades[0]


def long_trade(entry=5000, exit_=5006, qty=1, start=T0, minutes=4, **kw):
    return one_trade([fill("B", qty, entry, start, **kw),
                      fill("S", qty, exit_, start + timedelta(minutes=minutes), **kw)])


# --- the brief's three ------------------------------------------------------------

def test_matched_stop_gives_r_true():
    t = long_trade()  # long 1 MES at 5000, out at 5006: net 6 x 5 - 1.24 = 28.76
    (m,) = match_stops([t], [stop("S", "4996", T0 + timedelta(seconds=2))])
    assert m.stop_price == D("4996")
    assert m.planned_risk_usd == D(20)  # 4 pts x $5 x 1 contract
    assert m.r_true == D("28.76") / D(20)
    assert isinstance(m.r_true, D) and isinstance(m.planned_risk_usd, D)


def test_unmatched_trade_has_no_r_true():
    t = long_trade()
    (m,) = match_stops([t], [])
    assert (m.stop_price, m.planned_risk_usd, m.r_true) == (None, None, None)
    # wrong side, wrong type, other account, other root, rejected: none of them is the stop
    orders = [
        stop("B", "4996", T0 + timedelta(seconds=2)),
        stop("S", "4996", T0 + timedelta(seconds=2), type_="limit"),
        stop("S", "4996", T0 + timedelta(seconds=2), acct="BRAVO-ACCT-90417"),
        stop("S", "21000", T0 + timedelta(seconds=2), symbol="MNQ 03-26"),
        stop("S", "4996", T0 + timedelta(seconds=2), status="rejected"),
    ]
    (m,) = match_stops([t], orders)
    assert m.r_true is None


def test_tightened_stop_keeps_the_initial_r():
    # ruling I3: 1R is the first protective stop in force at entry; tightening never changes it
    t = long_trade()
    orders = [
        stop("S", "4996", T0 + timedelta(seconds=2), order_id="O1", status="cancelled",
             cancelled=T0 + timedelta(minutes=1)),
        stop("S", "4998", T0 + timedelta(minutes=1), order_id="O2", status="cancelled",
             cancelled=T0 + timedelta(minutes=4)),
        # placed after the exit: not this trade's stop
        stop("S", "4990", T0 + timedelta(minutes=5), order_id="O3"),
    ]
    (m,) = match_stops([t], list(reversed(orders)))  # input order does not matter
    assert m.stop_price == D("4996")
    assert m.planned_risk_usd == D(20)
    assert m.r_true == D("28.76") / D(20)


def test_trailed_stop_does_not_inflate_r():
    # the review's example: long 5000, initial stop 4996 trailed to 4999, out at 5006 -> 1.44R, not 5.75R
    t = long_trade()
    orders = [stop("S", "4996", T0 + timedelta(seconds=2), order_id="O1"),
              stop("S", "4998", T0 + timedelta(minutes=1), order_id="O1"),
              stop("S", "4999", T0 + timedelta(minutes=2), order_id="O1")]
    (m,) = match_stops([t], orders)
    assert (m.stop_price, m.planned_risk_usd) == (D("4996"), D(20))
    assert m.r_true == D("28.76") / D(20)


def test_widened_stop_overrides_the_initial_r():
    # a modify shown as another row of the same order, at the time the new price took effect
    t = long_trade()
    orders = [stop("S", "4996", T0 + timedelta(seconds=2), order_id="O1"),
              stop("S", "4994", T0 + timedelta(minutes=1), order_id="O1")]
    (m,) = match_stops([t], orders)
    assert (m.stop_price, m.planned_risk_usd) == (D("4994"), D(30))  # 6 pts x $5
    # widened, then tightened again: R stays at the widest distance
    orders.append(stop("S", "4998", T0 + timedelta(minutes=2), order_id="O1"))
    (m,) = match_stops([t], orders)
    assert (m.stop_price, m.planned_risk_usd) == (D("4994"), D(30))
    # widened by cancel/replace (a new order id) counts the same way
    orders = [stop("S", "4996", T0 + timedelta(seconds=2), order_id="O1", status="cancelled",
                   cancelled=T0 + timedelta(minutes=1)),
              stop("S", "4993", T0 + timedelta(minutes=1), order_id="O2")]
    (m,) = match_stops([t], orders)
    assert (m.stop_price, m.planned_risk_usd) == (D("4993"), D(35))


def test_first_stop_after_entry_sets_r_even_if_pulled_and_replaced_later():
    # round-2 Important 1: no stop at entry -> R is the first stop placed after entry, not a
    # tighter one placed > SLACK after it was cancelled (a manual DOM cancel, then a new stop)
    t = long_trade()
    first = stop("S", "4996", T0 + timedelta(seconds=5), order_id="A", status="cancelled",
                 cancelled=T0 + timedelta(seconds=60))
    later = stop("S", "4999", T0 + timedelta(seconds=70), order_id="B")
    (m,) = match_stops([t], [later, first])
    assert (m.stop_price, m.planned_risk_usd) == (D("4996"), D(20))
    assert m.r_true == D("28.76") / D(20)


def test_stop_widened_then_pulled_does_not_widen_r():
    # round-2 Minor 5: a known choice; only a widened stop still working at the exit widens R
    t = long_trade()
    orders = [stop("S", "4996", T0 + timedelta(seconds=2), order_id="O1"),
              stop("S", "4990", T0 + timedelta(minutes=1), order_id="O1", status="cancelled",
                   cancelled=T0 + timedelta(minutes=2))]
    (m,) = match_stops([t], orders)
    assert (m.stop_price, m.planned_risk_usd) == (D("4996"), D(20))


# --- timing --------------------------------------------------------------------

def test_stop_gone_before_entry_or_placed_at_exit_not_matched():
    t = long_trade()
    cancelled_before = stop("S", "4996", T0 - timedelta(seconds=5), status="cancelled",
                            cancelled=T0 - timedelta(seconds=1))
    filled_before = stop("S", "4996", T0 - timedelta(seconds=5), status="filled",
                         filled=T0 - timedelta(seconds=1))
    at_exit = stop("S", "4996", T0 + timedelta(minutes=4))
    after = stop("S", "4996", T0 + timedelta(minutes=4, seconds=1))
    (m,) = match_stops([t], [cancelled_before, filled_before, at_exit, after])
    assert m.r_true is None
    at_entry = stop("S", "4996", T0)
    (m,) = match_stops([t], [at_entry])
    assert m.planned_risk_usd == D(20)


# ruling I2: a stop still working at entry, placed after the previous trade on that account
# and root exited, is the protective stop (a bracket/OSO stop is placed with the entry order)

def test_bracket_stop_placed_just_before_a_market_fill_matches():
    t = long_trade()
    (m,) = match_stops([t], [stop("S", "4996", T0 - timedelta(milliseconds=50))])
    assert (m.stop_price, m.planned_risk_usd) == (D("4996"), D(20))


def test_bracket_stop_placed_with_a_resting_limit_matches():
    t = long_trade()
    bracket = stop("S", "4996", T0 - timedelta(minutes=3), status="cancelled",
                   cancelled=T0 + timedelta(minutes=4))  # OCO-cancelled at the exit
    (m,) = match_stops([t], [bracket])
    assert m.planned_risk_usd == D(20)


def test_stale_stop_from_the_previous_position_does_not_match():
    first = long_trade(start=T0 - timedelta(minutes=10))  # out at T0 - 6 min
    second = long_trade()
    # placed during the first trade and never cancelled: it was the first trade's stop
    stale = stop("S", "4990", T0 - timedelta(minutes=9))
    m1, m2 = match_stops([first, second], [stale])
    assert m1.planned_risk_usd == D(50)  # 10 pts x $5: the first trade's own stop
    assert m2.r_true is None
    # a stop placed after the first trade exited, still working at the second's entry: matches
    fresh = stop("S", "4996", T0 - timedelta(minutes=1))
    _, m2 = match_stops([first, second], [stale, fresh])
    assert (m2.stop_price, m2.planned_risk_usd) == (D("4996"), D(20))


def test_whole_second_order_time_matches_a_sub_second_re_entry():
    # round-2 Minor 2: the order file has whole seconds, fills have ms. Out at :00.700, back in
    # at :00.900 with a bracket stamped :00 (before the previous exit): it is this trade's stop
    exit1 = T0 + timedelta(minutes=4, milliseconds=700)
    first = one_trade([fill("B", 1, 5000, T0), fill("S", 1, 5006, exit1)])
    entry2 = exit1 + timedelta(milliseconds=200)
    second = one_trade([fill("B", 1, 5006, entry2), fill("S", 1, 5010, entry2 + timedelta(minutes=3))])
    own = stop("S", "4996", T0 + timedelta(seconds=1), status="cancelled", cancelled=exit1)
    bracket = stop("S", "5002", T0 + timedelta(minutes=4))  # whole second, 0.7 s before exit1
    m1, m2 = match_stops([first, second], [own, bracket])
    assert (m1.stop_price, m1.planned_risk_usd) == (D("4996"), D(20))
    assert (m2.stop_price, m2.planned_risk_usd) == (D("5002"), D(20))
    # a sub-second stamp before the previous exit is still the previous position's (I2)
    precise = stop("S", "5002", exit1 - timedelta(milliseconds=300))
    _, m2 = match_stops([first, second], [own, precise])
    assert m2.r_true is None
    # and a whole-second stop from an earlier second of the previous trade stays stale
    stale = stop("S", "5002", T0 + timedelta(minutes=3, seconds=59))
    _, m2 = match_stops([first, second], [own, stale])
    assert m2.r_true is None


def test_previous_trade_on_another_account_does_not_block_a_bracket():
    other = long_trade(start=T0 - timedelta(minutes=10), acct="BRAVO-ACCT-90417")
    t = long_trade()
    early = stop("S", "4996", T0 - timedelta(minutes=9))  # before BRAVO's exit, ALPHA's account
    _, m = match_stops([other, t], [early])
    assert m.planned_risk_usd == D(20)


def test_pre_entry_stop_wins_over_a_later_tightened_one():
    t = long_trade()
    orders = [stop("S", "4996", T0 - timedelta(milliseconds=50), order_id="B1"),
              stop("S", "4999", T0 + timedelta(minutes=1), order_id="B1")]
    (m,) = match_stops([t], orders)
    assert (m.stop_price, m.planned_risk_usd) == (D("4996"), D(20))


# M3: of several candidate stops, prefer one still working at the exit

def test_stop_pulled_before_exit_loses_to_one_still_working():
    t = long_trade()
    pulled = stop("S", "4995", T0 - timedelta(seconds=1), status="cancelled",
                  cancelled=T0 + timedelta(minutes=2))  # cancelled, nothing replaced it
    working = stop("S", "4997", T0 - timedelta(seconds=2))
    (m,) = match_stops([t], [pulled, working])
    assert (m.stop_price, m.planned_risk_usd) == (D("4997"), D(15))


def test_cancel_replace_chain_counts_as_still_working():
    t = long_trade()
    replaced = stop("S", "4995", T0 - timedelta(seconds=1), status="cancelled",
                    cancelled=T0 + timedelta(minutes=1))
    replacement = stop("S", "4998", T0 + timedelta(minutes=1))  # tightened by cancel/replace
    pulled = stop("S", "4997", T0 - timedelta(seconds=2), status="cancelled",
                  cancelled=T0 + timedelta(minutes=2))
    (m,) = match_stops([t], [replaced, replacement, pulled])
    assert (m.stop_price, m.planned_risk_usd) == (D("4995"), D(25))


def test_oco_cancel_just_after_exit_is_still_working():
    t = long_trade()
    oco = stop("S", "4995", T0 - timedelta(seconds=1), status="cancelled",
               cancelled=T0 + timedelta(minutes=4, milliseconds=300))
    pulled = stop("S", "4997", T0 - timedelta(milliseconds=500), status="cancelled",
                  cancelled=T0 + timedelta(minutes=1))
    (m,) = match_stops([t], [oco, pulled])
    assert m.stop_price == D("4995")


def test_only_a_pulled_stop_still_counts():
    t = long_trade()
    pulled = stop("S", "4996", T0 + timedelta(seconds=2), status="cancelled",
                  cancelled=T0 + timedelta(minutes=2))
    (m,) = match_stops([t], [pulled])
    assert m.planned_risk_usd == D(20)


# M4: the stop must be on the trade's contract month, not only its root

def test_stop_on_another_contract_month_does_not_match():
    t = long_trade()
    (m,) = match_stops([t], [stop("S", "4996", T0 + timedelta(seconds=2), symbol="MES 06-26")])
    assert m.r_true is None
    (m,) = match_stops([t], [stop("S", "4996", T0 + timedelta(seconds=2), symbol="MES 06-26"),
                             stop("S", "4997", T0 + timedelta(seconds=3))])
    assert m.stop_price == D("4997")


def test_stop_trailed_to_break_even_keeps_its_original_r():
    # ruling I3: moved to break-even (or into profit) before the exit, the trade stays matched
    t = long_trade()
    orders = [stop("S", "4996", T0 + timedelta(seconds=2), order_id="O1"),
              stop("S", "5000", T0 + timedelta(minutes=2), order_id="O1"),
              stop("S", "5003", T0 + timedelta(minutes=3), order_id="O1")]
    (m,) = match_stops([t], orders)
    assert (m.stop_price, m.planned_risk_usd) == (D("4996"), D(20))
    assert m.r_true == D("28.76") / D(20)


def test_initial_stop_at_or_through_entry_is_no_planned_risk():
    t = long_trade()
    for price in ("5000", "5001"):
        (m,) = match_stops([t], [stop("S", price, T0 + timedelta(seconds=2))])
        assert (m.stop_price, m.planned_risk_usd, m.r_true) == (None, None, None)


# --- scale-in and partial fills ---------------------------------------------------

def test_scale_in_uses_the_positions_stop():
    # buy 1 at 5000, add 1 at 5002, partial exits 1 at 5008 and 1 at 5010: one trade, max qty 2
    fills = [fill("B", 1, 5000, T0), fill("B", 1, 5002, T0 + timedelta(minutes=1)),
             fill("S", 1, 5008, T0 + timedelta(minutes=3)), fill("S", 1, 5010, T0 + timedelta(minutes=4))]
    t = one_trade(fills)
    assert t.max_qty == 2
    # the stop was placed after the first fill and moved up after the add (one stop for the position)
    orders = [stop("S", "4996", T0 + timedelta(seconds=1), order_id="O1"),
              stop("S", "4997", T0 + timedelta(minutes=1, seconds=1), order_id="O1")]
    (m,) = match_stops([t], orders)
    # the initial stop sets R (ruling I3): average entry 5001, stop 4996: 5 pts x $5 x 2 contracts
    assert m.stop_price == D("4996")
    assert m.planned_risk_usd == D(50)
    assert m.r_true == t.net_usd / D(50)
    # moved down after the add (wider from the average entry): that wider stop is R
    orders = [stop("S", "4996", T0 + timedelta(seconds=1), order_id="O1"),
              stop("S", "4995", T0 + timedelta(minutes=1, seconds=1), order_id="O1")]
    (m,) = match_stops([t], orders)
    assert (m.stop_price, m.planned_risk_usd) == (D("4995"), D(60))


def test_short_trade_stop_is_a_buy_above():
    t = one_trade([fill("S", 2, 5000, T0), fill("B", 2, 4995, T0 + timedelta(minutes=2))])
    (m,) = match_stops([t], [stop("B", "5003.25", T0 + timedelta(seconds=1), type_="stop_limit")])
    assert m.planned_risk_usd == D("3.25") * 5 * 2
    assert m.r_true == t.net_usd / D("32.5")


def test_multi_root_matches_each_root_separately():
    es = long_trade()
    nq = long_trade(entry=21000, exit_=20990, symbol="MNQ 03-26", start=T0 + timedelta(minutes=10))
    orders = [stop("S", "4996", T0 + timedelta(seconds=2)),
              stop("S", "20980", T0 + timedelta(minutes=10, seconds=2), symbol="MNQ 03-26",
                   type_="trailing_stop")]
    m_es, m_nq = match_stops([es, nq], orders)
    assert m_es.planned_risk_usd == D(20)
    assert m_nq.planned_risk_usd == D(40)  # 20 pts x $2
    assert m_nq.r_true == nq.net_usd / D(40)


# --- parser --------------------------------------------------------------------

@pytest.fixture
def ocmap() -> OrderColumnMap:
    return OrderColumnMap(
        account="Account", symbol="Instrument", side="Action", type="Type", stop_price="Stop Price",
        placed="Placed", status="Status", cancelled="Cancelled", filled="Filled", order_id="OrderId",
        timestamp_format="%Y-%m-%d %H:%M:%S", side_values={"Buy": "B", "Sell": "S"},
        type_values={"Stop": "stop", "StopLimit": "stop_limit", "Limit": "limit", "Market": "market"},
        status_values={"Filled": "filled", "Cancelled": "cancelled", "Working": "working",
                       "Rejected": "rejected"},
    )


def test_parse_orders_fixture(ocmap):
    res = parse_orders(FIX / "orders_basic.csv", ocmap, "America/New_York")
    assert [o.order_id for o in res.orders] == ["O1", "O2", "O3", "O5", "O8"]
    o1 = res.orders[0]
    assert (o1.account, o1.root, o1.expiry, o1.side, o1.type, o1.status) == (
        "SIM1", "MES", "2026-03", "S", "stop", "filled")
    assert o1.stop_price == D("4996.25") and isinstance(o1.stop_price, D)
    assert o1.placed_ts == datetime(2026, 3, 2, 9, 35, 12, tzinfo=ET)
    assert o1.filled_ts == datetime(2026, 3, 2, 9, 41, 2, tzinfo=ET) and o1.cancelled_ts is None
    assert res.orders[1].stop_price is None and res.orders[1].type == "limit"
    assert res.orders[2].type == "stop_limit" and res.orders[2].cancelled_ts is not None
    assert res.orders[3].type == "other"  # an unmapped type is kept, never a stop
    assert res.orders[4].status == "rejected"
    # bad stop price, unknown side, a stop type without a stop price
    assert res.unreadable_rows == [4, 6, 7]
    assert res.warnings == ["3 order row(s) could not be read and were skipped."]


def test_parse_orders_missing_column(ocmap, tmp_path):
    p = tmp_path / "o.csv"
    p.write_text("Account,Instrument\nA,MES 03-26\n")
    with pytest.raises(ValueError, match="Columns not found"):
        parse_orders(p, ocmap, "America/New_York")


TRADOVATE_ORDERS_HEADER = "_timestamp,orderId,Account,Contract,B/S,Type,Stop Price,Status,Timestamp,Cancelled"


@pytest.fixture
def tradovate_ocmap() -> OrderColumnMap:
    # the map names the local Timestamp column for placed; a Tradovate export's UTC
    # _timestamp is used instead, like the fills parser does
    return OrderColumnMap(
        account="Account", symbol="Contract", side="B/S", type="Type", stop_price="Stop Price",
        placed="Timestamp", status="Status", cancelled="Cancelled", order_id="orderId",
        timestamp_format="%Y-%m-%d %H:%M:%S", side_values={"Buy": "B", "Sell": "S"},
        type_values={"Stop": "stop"}, status_values={"Canceled": "cancelled"},
    )


def test_tradovate_orders_read_utc_timestamp(tradovate_ocmap, tmp_path):
    # round-2 Minor 3: a Tradovate order export's _timestamp is UTC, whatever the tz given
    p = tmp_path / "Orders.csv"
    p.write_text(TRADOVATE_ORDERS_HEADER + "\n"
                 "2026-03-02 14:35:12.250Z,1,ACC1,MESH6,Sell,Stop,4996.25,Canceled,"
                 "2026-03-02 09:35:12,2026-03-02 14:41:02\n")
    for tz in ("UTC", "America/New_York"):
        (o,) = parse_orders(p, tradovate_ocmap, tz).orders
        assert o.placed_ts == datetime(2026, 3, 2, 9, 35, 12, 250000, tzinfo=ET)
    # other time columns default to UTC for a Tradovate export
    (o,) = parse_orders(p, tradovate_ocmap, None).orders
    assert o.cancelled_ts == datetime(2026, 3, 2, 9, 41, 2, tzinfo=ET)
    # a mapped (non-Tradovate) export still needs a time zone
    plain = tmp_path / "plain.csv"
    plain.write_text("orderId,Account,Contract,B/S,Type,Stop Price,Status,Timestamp,Cancelled\n")
    with pytest.raises(ValueError, match="time zone"):
        parse_orders(plain, tradovate_ocmap, None)


# --- analyze: the 80% rule ----------------------------------------------------------

def _history(n_days=6, per_day=(5, -4, -3), qty=1):
    """Long MES round trips, 30 min apart from 09:35, exit 4 min after entry; per_day in points."""
    fills, entries = [], []
    day = date(2026, 3, 2)
    for _ in range(n_days):
        for j, pts in enumerate(per_day):
            t = datetime(day.year, day.month, day.day, 9, 35, tzinfo=ET) + timedelta(minutes=30 * j)
            fills += [fill("B", qty, 5000, t), fill("S", qty, 5000 + pts, t + timedelta(minutes=4))]
            entries.append(t)
        day += timedelta(days=1)
        while day.weekday() >= 5:
            day += timedelta(days=1)
    return fills, entries


def _stops_for(entries, n, pts="2"):
    """A sell stop `pts` under 5000 for the first n entries, placed 1 s after entry."""
    return [stop("S", D(5000) - D(pts), t + timedelta(seconds=1)) for t in entries[:n]]


def test_share_threshold_is_80_percent():
    assert MATCH_SHARE == D("0.8")


def test_order_stop_used_at_80_percent():
    fills, entries = _history(n_days=5)  # 15 trades
    r = analyze(fills, {}, orders=_stops_for(entries, 12))  # 12/15 = 80%
    root_r = r.meta.r["MES"]
    assert root_r.source == "order_stop" and r.meta.r_source == "order_stop"
    assert root_r.usd == D(10) and isinstance(root_r.usd, D)  # median risk per contract: 2 pts x $5
    assert (root_r.n_matched, root_r.n_trades) == (12, 15)
    f = r.registry.fields
    assert f["meta.r_source"] == Field(value="order_stop", kind="text")
    assert f["meta.r.MES.source"] == Field(value="order_stop", kind="text")
    assert f["meta.r.MES.usd"] == Field(value=D(10), kind="usd")
    assert f["meta.r.MES.n_matched"] == Field(value=12, kind="count")
    assert f["meta.r.MES.n_trades"] == Field(value=15, kind="count")
    assert not any("order history" in w.message for w in r.warnings)


def test_existing_source_kept_below_80_percent():
    fills, entries = _history(n_days=5)
    r = analyze(fills, {}, orders=_stops_for(entries, 11))  # 11/15 < 80%
    root_r = r.meta.r["MES"]
    assert root_r.source == "median_loss" and r.meta.r_source == "median_loss"
    assert (root_r.n_matched, root_r.n_trades) == (11, 15)
    assert r.registry.fields["meta.r.MES.n_matched"] == Field(value=11, kind="count")
    stated = analyze(fills, {}, stated_stop_pts={"MES": D(3)}, orders=_stops_for(entries, 11))
    assert (stated.meta.r["MES"].source, stated.meta.r["MES"].usd) == ("stated", D(15))
    assert any("order history" in w.message and "11 of 15" in w.message for w in r.warnings)


def test_no_orders_leaves_r_untouched():
    fills, _ = _history(n_days=5)
    base = analyze(fills, {})
    assert base.meta.r["MES"].n_matched is None and "meta.r.MES.n_matched" not in base.registry.fields
    # I1: no n_matched / n_trades keys at all, in to_json or in llm_view
    assert "n_matched" not in base.to_json()
    assert json.loads(base.to_json())["meta"]["r"]["MES"] == {"usd": "18.74", "source": "median_loss"}
    assert base.llm_view()["meta"]["r"]["MES"] == {"usd": "18.74", "source": "median_loss"}
    assert base.meta.r["MES"].model_dump() == {"usd": D("18.74"), "source": "median_loss"}
    assert analyze(fills, {}, orders=[]).meta.r["MES"].source == "median_loss"


def test_bracket_stops_before_entry_switch_r_to_order_stop():
    fills, entries = _history(n_days=5)
    brackets = [stop("S", "4998", t - timedelta(milliseconds=50), status="cancelled",
                     cancelled=t + timedelta(minutes=4)) for t in entries]
    r = analyze(fills, {}, orders=brackets)
    assert r.meta.r["MES"].source == "order_stop"
    assert (r.meta.r["MES"].n_matched, r.meta.r["MES"].n_trades) == (15, 15)


@pytest.mark.parametrize("orders", [
    [],
    [stop("S", None, T0, type_="limit"), stop("S", "4990", T0, status="rejected")],
], ids=["empty", "no_usable_stop"])
def test_order_history_without_stops_warns_once(orders):
    # M5: one warning for the whole history, not one per root
    fills, entries = _history(n_days=5)
    nq = [fill("B", 1, 21000, entries[0] + timedelta(minutes=10), symbol="MNQ 03-26"),
          fill("S", 1, 20990, entries[0] + timedelta(minutes=12), symbol="MNQ 03-26")]
    r = analyze(fills + nq, {}, orders=orders)
    msgs = [w.message for w in r.warnings if "order history" in w.message]
    assert msgs == [("order history: it held no usable stop orders, so R keeps its existing "
                     "source on every root.")]
    assert r.meta.r["MES"].source == "median_loss"
    assert (r.meta.r["MES"].n_matched, r.meta.r["MES"].n_trades) == (0, 15)


def test_order_stop_beats_stated_stop():
    fills, entries = _history(n_days=5)
    r = analyze(fills, {}, stated_stop_pts={"MES": D(3)}, orders=_stops_for(entries, 15))
    assert r.meta.r["MES"].source == "order_stop" and r.meta.r_usd == D(10)
    assert r.meta.stated_stop_pts is None  # the stated stop is not the R in use


def test_segments_measure_each_decision_against_its_own_stop():
    # day: -3, +5, -4 pts (nets -16.24, 23.76, -21.24). Median-loss 1R is $18.74/contract, so
    # after the -3 trade the day is -0.87R: not down 1R. With 1-pt stops ($5 risk) it is -3.25R.
    fills, entries = _history(n_days=5, per_day=(-3, 5, -4))
    base = analyze(fills, {})
    assert base.meta.r["MES"].usd == D("18.74")
    assert "seg.day_state.day_down_1r" not in {s.ref for s in base.segments}
    r = analyze(fills, {}, orders=_stops_for(entries, 15, pts="1"))
    seg = {s.ref: s for s in r.segments}["seg.day_state.day_down_1r"]
    assert seg.metrics.n == 5
    # per-decision stops win over the root's median: a wide stop on the -3 trades keeps the day above -1R
    wide = [stop("S", "4990" if i % 3 == 0 else "4999", t + timedelta(seconds=1))
            for i, t in enumerate(entries)]
    r2 = analyze(fills, {}, orders=wide)
    assert r2.meta.r["MES"].usd == D(5)  # median of 50, 5, 5, ... per contract
    assert "seg.day_state.day_down_1r" not in {s.ref for s in r2.segments}


def test_multi_root_threshold_is_per_root():
    fills, entries = _history(n_days=5)
    nq_fills, nq_entries = [], []
    for i, t in enumerate(entries[:6]):
        t2 = t + timedelta(minutes=10)
        pts = -10 if i % 2 else 8
        nq_fills += [fill("B", 1, 21000, t2, symbol="MNQ 03-26"),
                     fill("S", 1, 21000 + pts, t2 + timedelta(minutes=2), symbol="MNQ 03-26")]
        nq_entries.append(t2)
    nq_stops = [stop("S", "20990", t + timedelta(seconds=1), symbol="MNQ 03-26") for t in nq_entries[:4]]
    r = analyze(fills + nq_fills, {}, orders=_stops_for(entries, 15) + nq_stops)
    assert r.meta.r["MES"].source == "order_stop"
    assert r.meta.r["MNQ"].source == "median_loss"  # 4/6 matched
    assert (r.meta.r["MNQ"].n_matched, r.meta.r["MNQ"].n_trades) == (4, 6)


def test_copied_trades_count_per_account():
    fills, entries = _history(n_days=5)
    copy = [f.model_copy(update={"account": "BRAVO-ACCT-90417", "ts": f.ts + timedelta(seconds=1),
                                 "fill_id": f"C{f.fill_id}"}) for f in fills]
    # stops on ALPHA only: 15 of 30 trades
    r = analyze(fills + copy, {}, orders=_stops_for(entries, 15))
    assert (r.meta.r["MES"].n_matched, r.meta.r["MES"].n_trades) == (15, 30)
    assert r.meta.r["MES"].source == "median_loss"


def test_starter_daily_stop_from_order_stop():
    fills, entries = _history(n_days=3)  # 9 decisions: level new
    r = analyze(fills, {}, orders=_stops_for(entries, 9))
    assert r.meta.level == "new" and r.meta.r_source == "order_stop"
    assert "starter.daily_stop.2" in {s.ref for s in r.starter}
    assert not any("starter plan has no daily stop" in w.message for w in r.warnings)


def test_llm_view_has_no_account_names_with_orders():
    fills, entries = _history(n_days=5)
    r = analyze(fills, {}, orders=_stops_for(entries, 11))
    assert ACCT not in json.dumps(r.llm_view())


# --- CLI -------------------------------------------------------------------------

FILL_MAP = {
    "account": "Account", "symbol": "Instrument", "side": "Action", "qty": "Quantity",
    "price": "Fill Price", "timestamp": "Time", "commission": "Commission",
    "timestamp_format": "%Y-%m-%d %H:%M:%S", "side_values": {"Buy": "B", "Sell": "S"},
}


def _write_cli_inputs(tmp_path, n_stops):
    fills, entries = _history(n_days=5)
    rows = ["Account,Instrument,Action,Quantity,Fill Price,Time,Commission"]
    rows += [f"{f.account},{f.symbol},{'Buy' if f.side == 'B' else 'Sell'},{f.qty},{f.price},"
             f"{f.ts:%Y-%m-%d %H:%M:%S},{f.commission}" for f in fills]
    (tmp_path / "fills.csv").write_text("\n".join(rows) + "\n")
    orows = ["OrderId,Account,Instrument,Action,Type,Stop Price,Status,Placed,Cancelled,Filled"]
    orows += [f"S{i},{ACCT},MES 03-26,Sell,Stop,4998,Cancelled,"
              f"{(t + timedelta(seconds=1)):%Y-%m-%d %H:%M:%S},,"
              for i, t in enumerate(entries[:n_stops])]
    (tmp_path / "orders.csv").write_text("\n".join(orows) + "\n")
    (tmp_path / "map.json").write_text(json.dumps(FILL_MAP))


def _cli(tmp_path, ocmap, capsys, *extra):
    (tmp_path / "omap.json").write_text(ocmap.model_dump_json())
    code = main(["analyze", str(tmp_path / "fills.csv"), "--map", str(tmp_path / "map.json"),
                 "--tz", "America/New_York", *extra])
    out, err = capsys.readouterr()
    return code, out, err


def test_cli_orders(tmp_path, ocmap, capsys):
    _write_cli_inputs(tmp_path, 15)
    code, out, err = _cli(tmp_path, ocmap, capsys, "--orders", str(tmp_path / "orders.csv"),
                          "--orders-map", str(tmp_path / "omap.json"))
    assert code == 0, err
    data = json.loads(out)
    assert data["meta"]["r_source"] == "order_stop"
    assert data["meta"]["r"]["MES"]["n_matched"] == 15


def test_cli_orders_needs_a_map(tmp_path, ocmap, capsys):
    _write_cli_inputs(tmp_path, 15)
    code, _, err = _cli(tmp_path, ocmap, capsys, "--orders", str(tmp_path / "orders.csv"))
    assert code == 1 and "--orders-map is required with --orders" in err
    code, _, err = _cli(tmp_path, ocmap, capsys, "--orders", str(tmp_path / "missing.csv"),
                        "--orders-map", str(tmp_path / "omap.json"))
    assert code == 1 and "file not found" in err


def test_cli_tradovate_orders_default_to_utc_not_tz(tmp_path, tradovate_ocmap, capsys):
    # round-2 Minor 3: fills read with --tz America/New_York; the Tradovate orders file's
    # times are UTC without --orders-tz (its local Timestamp column is on a Chicago clock)
    _write_cli_inputs(tmp_path, 0)
    _, entries = _history(n_days=5)
    utc = ZoneInfo("UTC")
    rows = [TRADOVATE_ORDERS_HEADER]
    rows += [f"{(t + timedelta(seconds=1)).astimezone(utc):%Y-%m-%d %H:%M:%S.000Z},S{i},{ACCT},MESH6,"
             f"Sell,Stop,4998,Canceled,{(t + timedelta(seconds=1, hours=-1)):%Y-%m-%d %H:%M:%S},"
             for i, t in enumerate(entries)]
    (tmp_path / "orders.csv").write_text("\n".join(rows) + "\n")
    (tmp_path / "omap.json").write_text(tradovate_ocmap.model_dump_json())
    code = main(["analyze", str(tmp_path / "fills.csv"), "--map", str(tmp_path / "map.json"),
                 "--tz", "America/New_York", "--orders", str(tmp_path / "orders.csv"),
                 "--orders-map", str(tmp_path / "omap.json")])
    out, err = capsys.readouterr()
    assert code == 0, err
    data = json.loads(out)
    assert data["meta"]["r_source"] == "order_stop"
    assert data["meta"]["r"]["MES"]["n_matched"] == 15


# --- docs (review Minor 1 and 2) ---------------------------------------------------

def test_system_prompt_describes_the_order_stop_source():
    from coach_engine.coach import starter
    system = (Path(starter.__file__).parent / "prompts" / "system.md").read_text()
    assert "order_stop" in system
    assert "stop orders" in system
    assert "order stop" in starter.__doc__ and "order stop" in starter.starter_rules.__doc__
