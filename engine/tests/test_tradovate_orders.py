"""The real Tradovate Orders export layout (parsers.orders.parse_tradovate_orders) and
how true_r treats what it lacks (no cancel time, final state only). Synthetic data
only: the rows mirror the export's columns with invented values."""

import csv
import io
import json
from datetime import datetime, timedelta
from decimal import Decimal as D
from zoneinfo import ZoneInfo

import pytest

from coach_engine.cli import main
from coach_engine.contracts import parse_symbol
from coach_engine.exits import classify_exits
from coach_engine.models import Fill, Order
from coach_engine.parsers.orders import (
    TRADOVATE_ORDERS_TZ,
    infer_orders_tz,
    is_tradovate_orders,
    parse_tradovate_orders,
)
from coach_engine.reconstruct import build_trades
from coach_engine.timeutil import ET
from coach_engine.true_r import match_stops

HEADER = ("orderId,Account,Order ID,B/S,Contract,Product,Product Description,avgPrice,filledQty,"
          "Fill Time,lastCommandId,Status,_priceFormat,_priceFormatType,_tickSize,"
          "spreadDefinitionId,Version ID,Timestamp,Date,Quantity,Text,Type,Limit Price,Stop Price,"
          "decimalLimit,decimalStop,Filled Qty,Avg Fill Price,decimalFillAvg,Venue,Notional Value,"
          "Currency").split(",")
ACCT = "SYN-ORD-30417"
UTC = ZoneInfo("UTC")
UTC5 = ZoneInfo("Etc/GMT+5")


def local(dt: datetime, tz=UTC5) -> str:
    return dt.astimezone(tz).strftime("%m/%d/%Y %H:%M:%S")


def row(oid, side, type_, status, placed: datetime, *, filled: datetime | None = None, stop="",
        limit="", price="", qty=1, contract="MESZ6", text="DOM", last=None, tz=UTC5,
        decimal_stop=None) -> dict:
    """One export row; times are aware datetimes written on the file's clock (tz)."""
    is_filled = filled is not None
    return {
        "orderId": oid, "Account": ACCT, "Order ID": oid, "B/S": f" {side}", "Contract": contract,
        "Product": "MES", "Product Description": "Micro E-mini S&P 500",
        "avgPrice": price if is_filled else "", "filledQty": qty if is_filled else "",
        "Fill Time": local(filled, tz) if is_filled else "", "lastCommandId": last or oid,
        "Status": f" {status}", "_priceFormat": "-2", "_priceFormatType": "0", "_tickSize": "0.25",
        "spreadDefinitionId": "", "Version ID": oid, "Timestamp": local(placed, tz),
        "Date": f"{placed.month}/{placed.day}/26", "Quantity": qty, "Text": text, "Type": f" {type_}",
        "Limit Price": limit, "Stop Price": stop, "decimalLimit": limit,
        "decimalStop": stop if decimal_stop is None else decimal_stop,
        "Filled Qty": qty if is_filled else "", "Avg Fill Price": price if is_filled else "",
        "decimalFillAvg": price if is_filled else "", "Venue": "",
        "Notional Value": "39,000.00" if is_filled else "", "Currency": "USD",
    }


def write(path, rows) -> None:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=HEADER, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    path.write_text(buf.getvalue())


def fill(side, qty, price, ts, oid, symbol="MESZ6") -> Fill:
    root, expiry = parse_symbol(symbol)
    return Fill(account=ACCT, symbol=symbol, root=root, expiry=expiry, side=side, qty=qty,
                price=D(str(price)), ts=ts, commission=D("0.35") * qty, order_id=oid,
                fill_id=f"F{oid}")


# summer (US daylight time): the fixed UTC-5 clock is an hour behind ET here
T0 = datetime(2026, 9, 1, 13, 35, 0, 120000, tzinfo=UTC)  # 09:35:00.12 ET


def _trade_rows(tz=UTC5):
    return [
        row("101", "Buy", "Market", "Filled", T0, filled=T0, price="7800.0", tz=tz),
        row("102", "Sell", "Stop", "Filled", T0 + timedelta(seconds=20),
            filled=T0 + timedelta(minutes=3), stop="7796.00", price="7796.0", tz=tz),
        row("103", "Sell", "Limit", "Canceled", T0 + timedelta(seconds=30), limit="7810.00", tz=tz),
    ]


def _trade_fills():
    return [fill("B", 1, 7800, T0, "101"), fill("S", 1, 7796, T0 + timedelta(minutes=3), "102")]


# --- parsing ---------------------------------------------------------------------

def test_real_layout_is_detected_and_read(tmp_path):
    p = tmp_path / "Orders.csv"
    write(p, [
        *_trade_rows(),
        row("104", "Buy", "StopLimit", "Expired", T0, stop="7790.00", limit="7790.50"),
        row("105", "Sell", "TrailingStop", "Working", T0, stop="7795.00"),
        row("106", "Sell", "Stop", "Rejected", T0, stop="7799.00"),
        row("107", "Sell", "MIT", "Weird", T0, limit="7805.00"),
        row("108", "Sell", "Stop", "Canceled", T0, stop="7790.00", decimal_stop=""),  # Stop Price only
        row("109", "Sell", "Stop", "Canceled", T0, stop="7791.00", last="999"),  # modified
    ])
    assert is_tradovate_orders(p)
    res = parse_tradovate_orders(p, None, _trade_fills())
    assert res.unreadable_rows == [] and res.warnings == []
    assert res.source_tz == TRADOVATE_ORDERS_TZ
    o = {x.order_id: x for x in res.orders}
    assert len(o) == 9
    m = o["101"]
    assert (m.account, m.symbol, m.root, m.expiry, m.side, m.type, m.status) == (
        ACCT, "MESZ6", "MES", "2026-12", "B", "market", "filled")
    assert m.placed_ts == m.filled_ts == datetime(2026, 9, 1, 9, 35, tzinfo=ET)  # whole seconds
    assert m.cancelled_ts is None and m.stop_price is None and not m.modified
    s = o["102"]
    assert (s.side, s.type, s.stop_price, s.status) == ("S", "stop", D("7796.00"), "filled")
    assert s.placed_ts == datetime(2026, 9, 1, 9, 35, 20, tzinfo=ET)
    assert s.filled_ts == datetime(2026, 9, 1, 9, 38, tzinfo=ET)
    assert (o["103"].type, o["103"].status, o["103"].limit_price) == ("limit", "cancelled", D("7810.00"))
    assert o["103"].cancelled_ts is None and o["103"].filled_ts is None  # no cancel time in the export
    assert (o["104"].type, o["104"].status, o["104"].stop_price) == ("stop_limit", "cancelled", D("7790.00"))
    assert (o["105"].type, o["105"].status) == ("trailing_stop", "working")
    assert o["106"].status == "rejected"
    assert (o["107"].type, o["107"].status) == ("other", "other")
    assert o["108"].stop_price == D("7790.00")
    assert o["109"].modified and not o["108"].modified


def test_unreadable_rows_are_counted(tmp_path):
    p = tmp_path / "Orders.csv"
    write(p, [
        row("1", "Buy", "Market", "Filled", T0, filled=T0, price="7800.0"),
        row("2", "Sell", "Stop", "Canceled", T0),  # a stop without a stop price
        row("3", "Short", "Market", "Filled", T0, filled=T0, price="7800.0"),  # unknown side
        row("4", "Buy", "Market", "Filled", T0, filled=T0, price="1.0", contract="ZZZZ6"),
        {**row("5", "Buy", "Market", "Filled", T0, filled=T0, price="7800.0"), "Timestamp": "soon"},
    ])
    res = parse_tradovate_orders(p, "Etc/GMT+5")
    assert [o.order_id for o in res.orders] == ["1"]
    assert res.unreadable_rows == [2, 3, 4, 5]
    assert res.warnings == ["4 order row(s) could not be read and were skipped."]


def test_old_synthetic_layout_and_other_files_are_not_tradovate_orders(tmp_path):
    old = tmp_path / "old.csv"
    old.write_text("_timestamp,Order ID,Account,Contract,B/S,Type,Stop Price,Limit Price,Quantity,"
                   "Status,Fill Time,Cancelled Time\n")
    assert not is_tradovate_orders(old)
    with pytest.raises(ValueError, match="Columns not found"):
        parse_tradovate_orders(old, "UTC")


# --- time zone --------------------------------------------------------------------

def test_zone_is_inferred_from_the_fills_fixed_utc5_not_eastern(tmp_path):
    # in September a fixed UTC-5 clock and America/New_York differ by an hour
    p = tmp_path / "Orders.csv"
    write(p, _trade_rows())
    res = parse_tradovate_orders(p, None, _trade_fills())
    assert res.source_tz == "Etc/GMT+5" and res.warnings == []
    assert res.orders[0].placed_ts == datetime(2026, 9, 1, 9, 35, tzinfo=ET)


def test_zone_follows_a_dst_clock_when_the_file_uses_one(tmp_path):
    # orders in February and September on an Eastern clock: only America/New_York
    # matches both (fixed UTC-5 fits February only, fixed UTC-4 September only)
    winter = T0.replace(month=2, day=3, hour=14)
    rows = [*_trade_rows(tz=ET), row("201", "Buy", "Market", "Filled", winter, filled=winter,
                                     price="7000.0", tz=ET)]
    p = tmp_path / "Orders.csv"
    write(p, rows)
    res = parse_tradovate_orders(p, None, [*_trade_fills(), fill("B", 1, 7000, winter, "201")])
    assert res.source_tz == "America/New_York"
    assert res.orders[0].placed_ts == datetime(2026, 9, 1, 9, 35, tzinfo=ET)


def test_zone_override_wins(tmp_path):
    p = tmp_path / "Orders.csv"
    write(p, _trade_rows(tz=ET))
    res = parse_tradovate_orders(p, "America/New_York", _trade_fills())
    assert res.source_tz == "America/New_York" and res.warnings == []
    assert res.orders[0].placed_ts == datetime(2026, 9, 1, 9, 35, tzinfo=ET)


def test_zone_defaults_to_utc5_with_a_warning(tmp_path):
    p = tmp_path / "Orders.csv"
    write(p, _trade_rows())
    res = parse_tradovate_orders(p)  # no fills to check against
    assert res.source_tz == TRADOVATE_ORDERS_TZ and "UTC-5" in res.warnings[0]
    # fills that don't join (other order ids): the default, and a warning
    other = [f.model_copy(update={"order_id": "x" + f.order_id}) for f in _trade_fills()]
    res = parse_tradovate_orders(p, None, other)
    assert res.source_tz == TRADOVATE_ORDERS_TZ and "UTC-5" in res.warnings[0]


def test_infer_needs_most_fills_to_agree():
    naive = {(ACCT, str(i)): datetime(2026, 9, 1, 8, 35 + i) for i in range(10)}
    fills = [fill("B", 1, 7800, (t.replace(tzinfo=UTC5)), oid) for (_, oid), t in naive.items()]
    assert infer_orders_tz(naive, fills) == "Etc/GMT+5"
    bad = [f.model_copy(update={"ts": f.ts + timedelta(minutes=7)}) if i < 2 else f
           for i, f in enumerate(fills)]
    assert infer_orders_tz(naive, bad) is None  # 8 of 10 under TZ_MIN_SHARE
    assert infer_orders_tz(naive, []) is None


def test_zone_is_any_fixed_offset_the_fills_agree_on(tmp_path):
    # Phoenix (fixed UTC-7, not a candidate zone): the offset comes from the data
    p = tmp_path / "Orders.csv"
    write(p, _trade_rows(tz=ZoneInfo("America/Phoenix")))
    res = parse_tradovate_orders(p, None, _trade_fills())
    assert res.source_tz == "Etc/GMT+7" and res.warnings == []
    assert res.orders[0].placed_ts == datetime(2026, 9, 1, 9, 35, tzinfo=ET)


def test_zone_with_a_part_hour_offset_uses_a_named_zone(tmp_path):
    p = tmp_path / "Orders.csv"
    write(p, _trade_rows(tz=ZoneInfo("Asia/Kolkata")))
    res = parse_tradovate_orders(p, None, _trade_fills())
    assert res.source_tz == "Asia/Kolkata"
    assert res.orders[0].placed_ts == datetime(2026, 9, 1, 9, 35, tzinfo=ET)


def test_orders_are_dropped_when_joined_fills_contradict_every_zone(tmp_path):
    # review I2: the fills join but their offsets scatter (no zone fits 90%): the
    # file's orders are left out with a warning, never read as UTC-5
    rows = [row(str(300 + i), "Buy", "Market", "Filled", T0 + timedelta(minutes=i),
                filled=T0 + timedelta(minutes=i), price="7800.0", tz=ZoneInfo(tz))
            for i, tz in enumerate(["Etc/GMT+5", "Etc/GMT+7", "Asia/Tokyo", "Europe/Berlin"])]
    fills = [fill("B", 1, 7800, T0 + timedelta(minutes=i), str(300 + i)) for i in range(4)]
    p = tmp_path / "Orders.csv"
    write(p, rows)
    res = parse_tradovate_orders(p, None, fills)
    assert res.orders == [] and res.source_tz is None
    assert len(res.warnings) == 1 and "left out" in res.warnings[0]
    assert "--orders-tz" not in res.warnings[0] and res.warning_codes == ["orders_dropped"]
    # the override still reads them
    assert len(parse_tradovate_orders(p, "Etc/GMT+5", fills).orders) == 4


def test_zone_defaults_to_utc5_when_no_order_filled(tmp_path):
    # review minor 1: fills given but no filled order rows to join: the default, warned
    p = tmp_path / "Orders.csv"
    write(p, [row("401", "Sell", "Stop", "Canceled", T0, stop="7790.00")])
    res = parse_tradovate_orders(p, None, _trade_fills())
    assert res.source_tz == TRADOVATE_ORDERS_TZ and "UTC-5" in res.warnings[0]


def test_zone_defaults_to_utc5_when_every_joined_offset_misses_the_match(tmp_path):
    # review minor 1: every joined order's fill is 30 s off a whole minute (outside the
    # 2 s match): no usable offset, so it behaves as no joined fills: UTC-5, warned
    p = tmp_path / "Orders.csv"
    write(p, _trade_rows())
    skewed = [f.model_copy(update={"ts": f.ts + timedelta(seconds=30)}) for f in _trade_fills()]
    res = parse_tradovate_orders(p, None, skewed)
    assert res.source_tz == TRADOVATE_ORDERS_TZ and res.orders
    assert res.warning_codes == ["tz_defaulted"] and "UTC-5" in res.warnings[0]
    assert "--orders-tz" not in res.warnings[0]


def test_zone_matches_any_fill_of_a_multi_fill_order(tmp_path):
    # review minor 3: Fill Time may show an order's last fill, not its first
    last = T0 + timedelta(seconds=40)
    p = tmp_path / "Orders.csv"
    write(p, [row("501", "Buy", "Market", "Filled", T0, filled=last, price="7800.0", qty=2)])
    fills = [fill("B", 1, 7800, T0, "501"), fill("B", 1, 7800, last + timedelta(milliseconds=300), "501")]
    res = parse_tradovate_orders(p, None, fills)
    assert res.source_tz == "Etc/GMT+5"


def test_fixed_zone_from_part_year_fills_warns_about_dst(tmp_path):
    # review minor 2: winter-only fills on an Eastern clock fit fixed UTC-5 exactly as
    # well as America/New_York; a summer order in the file would differ by an hour
    winter = T0.replace(month=2, day=3, hour=14)
    rows = [row("601", "Buy", "Market", "Filled", winter, filled=winter, price="7000.0", tz=ET),
            row("602", "Sell", "Stop", "Canceled", T0, stop="7790.00", tz=ET)]
    p = tmp_path / "Orders.csv"
    write(p, rows)
    res = parse_tradovate_orders(p, None, [fill("B", 1, 7000, winter, "601")])
    assert res.source_tz == "Etc/GMT+5"
    assert len(res.warnings) == 1 and "America/New_York" in res.warnings[0]
    # all orders inside the fills' regime: no caveat
    write(p, rows[:1])
    assert parse_tradovate_orders(p, None, [fill("B", 1, 7000, winter, "601")]).warnings == []


# --- true R and exits with the export's gaps ----------------------------------------

def _order(side, type_, placed, *, stop=None, status="filled", filled=None, oid=None, modified=False):
    root, expiry = parse_symbol("MESZ6")
    return Order(account=ACCT, symbol="MESZ6", root=root, expiry=expiry, side=side, type=type_,
                 stop_price=D(str(stop)) if stop is not None else None, status=status,
                 placed_ts=placed, filled_ts=filled, order_id=oid, modified=modified)


E = datetime(2026, 9, 1, 9, 35, tzinfo=ET)


def _long(exit_price=7806, minutes=10):
    fills = [fill("B", 1, 7800, E, "e"), fill("S", 1, exit_price, E + timedelta(minutes=minutes), "x")]
    trades, _ = build_trades(fills, {})
    return trades[0], fills


def test_cancelled_stop_without_cancel_time_never_widens_r():
    # the trader's stop at 7796 (4 pts) stays on; a wider 7790 stop placed later was
    # cancelled at a time the export doesn't give. Without that time it can't be shown
    # still working at the exit, so R stays 4 pts (it used to read as in force: 10 pts).
    t, _ = _long()
    orders = [_order("S", "stop", E + timedelta(seconds=10), stop=7796, status="working"),
              _order("S", "stop", E + timedelta(minutes=2), stop=7790, status="cancelled")]
    (m,) = match_stops([t], orders)
    assert m.stop_price == D("7796") and m.planned_risk_usd == D(20)


def test_cancelled_stop_without_cancel_time_can_be_the_initial_stop():
    # the usual DOM pattern: market entry, stop placed seconds later, cancelled when the
    # trader flattens by hand
    t, _ = _long(exit_price=7810)
    (m,) = match_stops([t], [_order("S", "stop", E + timedelta(seconds=12), stop=7797,
                                    status="cancelled")])
    assert m.stop_price == D("7797") and m.planned_risk_usd == D(15)


def test_cancelled_stop_long_before_entry_does_not_protect_the_trade():
    # review I1 probe: a long exits 10:00; a sell-stop ENTRY order at 7790 is placed at
    # 10:05 and cancelled (no cancel time); a market long at 7800 at 10:30 has no stop.
    # The cancelled order was pulled at some unknown time, very likely long before the
    # entry, so it can't be the trade's stop: the trade stays unmatched.
    t0 = datetime(2026, 9, 1, 9, 50, tzinfo=ET)
    e2 = datetime(2026, 9, 1, 10, 30, tzinfo=ET)
    fills = [fill("B", 1, 7800, t0, "a"), fill("S", 1, 7802, t0 + timedelta(minutes=10), "b"),
             fill("B", 1, 7800, e2, "c"), fill("S", 1, 7810, e2 + timedelta(minutes=10), "d")]
    trades, _ = build_trades(fills, {})
    orders = [_order("S", "stop", datetime(2026, 9, 1, 10, 5, tzinfo=ET), stop=7790,
                     status="cancelled")]
    first, second = match_stops(trades, orders)
    assert second.stop_price is None and second.r_true is None
    assert first.r_true is None


def test_cancelled_stop_placed_with_the_entry_bracket_still_protects():
    # an unknown-end stop stamped within the bracket window (true_r.SLACK) before the
    # entry is the bracket's stop: whole-second stamps can read up to a second early
    t, _ = _long(exit_price=7810)
    (m,) = match_stops([t], [_order("S", "stop", E - timedelta(seconds=1), stop=7797,
                                    status="cancelled")])
    assert m.stop_price == D("7797")
    (m,) = match_stops([t], [_order("S", "stop", E - timedelta(seconds=30), stop=7797,
                                    status="cancelled")])
    assert m.stop_price is None


def test_working_stop_beats_an_unknown_end_stop_at_entry():
    # two stops in force at entry (a bracket and a stale cancelled one placed later):
    # the one seen to last to the exit sets R (M3), not the one with an unknown end
    t, _ = _long()
    orders = [_order("S", "stop", E - timedelta(seconds=1), stop=7795, status="working"),
              _order("S", "stop", E, stop=7798, status="cancelled")]
    (m,) = match_stops([t], orders)
    assert m.stop_price == D("7795")


def test_modified_final_state_stop_does_not_set_r():
    t, _ = _long()
    (m,) = match_stops([t], [_order("S", "stop", E + timedelta(seconds=5), stop=7799,
                                    status="cancelled", modified=True)])
    assert m.r_true is None


def test_exits_link_real_layout_rows_by_order_id():
    t, fills = _long(exit_price=7796, minutes=3)
    orders = [_order("B", "market", E, filled=E, oid="e"),
              _order("S", "stop", E + timedelta(seconds=20), stop=7796,
                     filled=E + timedelta(minutes=3), oid="x")]
    (m,) = classify_exits([t], fills, orders)
    assert m.exit_kind == "plan"


def test_a_filled_modified_stop_leaves_the_exit_unclassified():
    # review minor 4: a final-state row flagged modified may have been dragged to the
    # market; with no modify rows to tell, the exit isn't called plan
    t, fills = _long(exit_price=7796, minutes=3)
    orders = [_order("B", "market", E, filled=E, oid="e"),
              _order("S", "stop", E + timedelta(seconds=20), stop=7796,
                     filled=E + timedelta(minutes=3), oid="x", modified=True)]
    (m,) = classify_exits([t], fills, orders)
    assert m.exit_kind is None


# --- CLI ------------------------------------------------------------------------------

FILLS_HEADER = "_timestamp,_active,Account,Fill ID,Order ID,B/S,Quantity,Price,Contract,commission"


def _cli_inputs(tmp_path, n_days=5):
    """Five days of three long MES 1-lots, each with a stop placed 10 s after entry."""
    frows, orows, n = [FILLS_HEADER], [], 0
    for d in range(n_days):
        for j in range(3):
            entry = datetime(2026, 9, 1 + d, 13, 35, tzinfo=UTC) + timedelta(minutes=30 * j)
            out = entry + timedelta(minutes=4)
            px = 7800 + (5 if j == 0 else -4)
            n += 1
            e, s = f"{n}1", f"{n}2"
            frows += [f"{entry:%Y-%m-%d %H:%M:%S}.250Z,true,{ACCT},F{e},{e},Buy,1,7800.00,MESZ6,0.35",
                      f"{out:%Y-%m-%d %H:%M:%S}.250Z,true,{ACCT},F{s},{s},Sell,1,{px}.00,MESZ6,0.35"]
            orows += [row(e, "Buy", "Market", "Filled", entry, filled=entry, price="7800.0"),
                      row(s, "Sell", "Stop" if j else "Market", "Filled", entry + timedelta(seconds=10),
                          filled=out, stop="" if j == 0 else "7796.00", price=f"{px}.0")]
            if j == 0:
                orows.append(row(f"{n}3", "Sell", "Stop", "Canceled", entry + timedelta(seconds=10),
                                 stop="7796.00"))
    (tmp_path / "fills.csv").write_text("\n".join(frows) + "\n")
    write(tmp_path / "Orders.csv", orows)


def test_cli_reads_the_real_layout_without_a_map(tmp_path, capsys):
    _cli_inputs(tmp_path)
    code = main(["analyze", str(tmp_path / "fills.csv"), "--platform", "tradovate",
                 "--orders", str(tmp_path / "Orders.csv")])
    out, err = capsys.readouterr()
    assert code == 0, err
    data = json.loads(out)
    assert data["meta"]["r_source"] == "order_stop"
    assert data["meta"]["r"]["MES"]["n_matched"] == 15
    assert data["exits"]["n_classified"] == 15 and data["exits"]["n_plan"] == 10


def test_cli_appends_the_orders_tz_hint(tmp_path, capsys):
    _cli_inputs(tmp_path)
    # fills whose order ids join nothing: the UTC-5 default warning, with the CLI's hint
    f = tmp_path / "fills.csv"
    lines = f.read_text().splitlines()
    f.write_text("\n".join(lines[:1] + [",".join(c[:4] + ["x" + c[4]] + c[5:])
                                        for c in (ln.split(",") for ln in lines[1:])]) + "\n")
    code = main(["analyze", str(tmp_path / "fills.csv"), "--platform", "tradovate",
                 "--orders", str(tmp_path / "Orders.csv")])
    out, err = capsys.readouterr()
    assert code == 0, err
    msgs = [w["message"] for w in json.loads(out)["warnings"]]
    assert any("UTC-5" in m and "--orders-tz" in m for m in msgs), msgs


def test_cli_orders_tz_overrides(tmp_path, capsys):
    _cli_inputs(tmp_path)
    # read as Eastern, every order lands an hour early, before its trade: the matches go
    code = main(["analyze", str(tmp_path / "fills.csv"), "--platform", "tradovate",
                 "--orders", str(tmp_path / "Orders.csv"), "--orders-tz", "America/New_York"])
    out, err = capsys.readouterr()
    assert code == 0, err
    data = json.loads(out)
    assert data["meta"]["r_source"] != "order_stop"
    # 5 of 15 still match, by the fixture's 30-min grid: each day's first trade picks up
    # the third trade's stop, which reads as placed 10 s into it (an hour early)
    assert data["meta"]["r"]["MES"]["n_matched"] == 5
