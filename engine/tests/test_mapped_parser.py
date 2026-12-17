from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from coach_engine.parsers.base import ColumnMap
from coach_engine.parsers.mapped import parse_mapped

FIX = Path(__file__).parent / "fixtures"



def test_mapped_parses_rows_and_flags_bad_ones(cmap):
    res = parse_mapped(FIX / "mapped_basic.csv", cmap, "America/New_York")
    assert len(res.fills) == 5
    assert res.unreadable_rows == [4]
    f = res.fills[0]
    assert (f.root, f.expiry, f.side, f.qty, f.price, f.fill_id) == ("MES", "2026-03", "B", 2, Decimal("5000.25"), "A1")
    assert f.ts.utcoffset() == timedelta(hours=-5)


def test_mapped_commission_missing_is_none(cmap):
    res = parse_mapped(FIX / "mapped_basic.csv", cmap, "America/New_York")
    assert res.fills[0].commission == Decimal("1.50")
    assert res.fills[2].commission is None


def test_ct_file_shift(cmap):
    et = parse_mapped(FIX / "mapped_basic.csv", cmap, "America/New_York")
    ct = parse_mapped(FIX / "mapped_basic.csv", cmap, "America/Chicago")
    assert len(et.fills) == len(ct.fills) == 5
    for a, b in zip(et.fills, ct.fills, strict=True):
        assert b.ts - a.ts == timedelta(hours=1)


def test_unknown_symbol_and_side_are_unreadable(cmap, tmp_path):
    p = tmp_path / "f.csv"
    p.write_text(
        "Account,Instrument,Action,Quantity,Fill Price,Time,Commission,ExecId\n"
        "A,ZZZ 03-26,Buy,1,1.0,2026-03-02 09:35:10,,1\n"
        "A,MES 03-26,Hold,1,1.0,2026-03-02 09:35:10,,2\n"
        "A,MES 03-26,Buy,1,1.0,2026-03-02 09:35:10,,3\n"
    )
    res = parse_mapped(p, cmap, "America/New_York")
    assert res.unreadable_rows == [1, 2]
    assert len(res.fills) == 1


def test_missing_column_raises(cmap, tmp_path):
    p = tmp_path / "f.csv"
    p.write_text("Account\nA\n")
    with pytest.raises(ValueError, match="Instrument"):
        parse_mapped(p, cmap, "America/New_York")


def test_column_map_loads_from_json(cmap):
    assert ColumnMap.model_validate_json(cmap.model_dump_json()) == cmap


def test_cluster_warning_added_when_first_entries_look_shifted(cmap, tmp_path):
    p = tmp_path / "f.csv"
    lines = ["Account,Instrument,Action,Quantity,Fill Price,Time,Commission,ExecId"]
    for d in range(2, 12):
        lines.append(f"A,MES 03-26,Buy,1,1.0,2026-03-{d:02d} 08:35:00,,{d}")
    p.write_text("\n".join(lines) + "\n")
    res = parse_mapped(p, cmap, "America/New_York")
    assert any("time zone" in w for w in res.warnings)


@pytest.mark.parametrize("qty", ["inf", "Infinity", "-inf", "nan", "sNaN"])
def test_non_finite_quantity_is_an_unreadable_row(cmap, tmp_path, qty):
    # Decimal("inf") passes the integral and > 0 checks; int() of it used to raise
    # OverflowError, which was not caught, so the whole run crashed.
    p = tmp_path / "f.csv"
    p.write_text(
        "Account,Instrument,Action,Quantity,Fill Price,Time,Commission,ExecId\n"
        f"A,MES 03-26,Buy,{qty},5000,2026-03-02 09:35:10,,1\n"
        "A,MES 03-26,Buy,1,5000,2026-03-02 09:35:11,,2\n"
    )
    res = parse_mapped(p, cmap, "America/New_York")
    assert res.unreadable_rows == [1]
    assert [f.fill_id for f in res.fills] == ["2"]
    assert "1 row(s) could not be read and were skipped." in res.warnings


@pytest.mark.parametrize("qty", ["1e999999999", "1000001"])
def test_absurd_quantity_is_an_unreadable_row(cmap, tmp_path, qty):
    # A finite but absurd quantity: int("1e999999999") would build a billion-digit
    # number and hang the run. Fills above MAX_QTY contracts are unreadable rows.
    p = tmp_path / "f.csv"
    p.write_text(
        "Account,Instrument,Action,Quantity,Fill Price,Time,Commission,ExecId\n"
        f"A,MES 03-26,Buy,{qty},5000,2026-03-02 09:35:10,,1\n"
        "A,MES 03-26,Buy,1000000,5000,2026-03-02 09:35:11,,2\n"
    )
    res = parse_mapped(p, cmap, "America/New_York")
    assert res.unreadable_rows == [1]
    assert [(f.fill_id, f.qty) for f in res.fills] == [("2", 1_000_000)]


def test_negative_commission_read_as_a_cost_with_a_warning(cmap, tmp_path):
    # Many exports show fees as negative debits. Read them as costs (abs) and say so.
    p = tmp_path / "f.csv"
    p.write_text(
        "Account,Instrument,Action,Quantity,Fill Price,Time,Commission,ExecId\n"
        "A,MES 03-26,Buy,1,5000.00,2026-03-02 09:35:10,-1.00,1\n"
        "A,MES 03-26,Sell,1,5000.25,2026-03-02 09:36:10,-1.00,2\n"
        "A,MES 03-26,Buy,1,5000.00,2026-03-02 09:40:10,1.00,3\n"
        "A,MES 03-26,Sell,1,5000.25,2026-03-02 09:41:10,0,4\n"
    )
    res = parse_mapped(p, cmap, "America/New_York")
    assert [f.commission for f in res.fills] == [Decimal("1.00"), Decimal("1.00"), Decimal("1.00"),
                                                 Decimal("0")]
    assert res.unreadable_rows == []
    assert "2 row(s) had a negative commission; read as a cost." in res.warnings


def test_negative_commission_probe_stays_a_scratch(cmap, tmp_path):
    # The review's probe: +1 tick gross ($1.25) against -1.00/side fees. Read as costs,
    # it is a scratch with net -0.75; read as negative it became a +3.25 win.
    from coach_engine.reconstruct import build_trades

    p = tmp_path / "f.csv"
    p.write_text(
        "Account,Instrument,Action,Quantity,Fill Price,Time,Commission,ExecId\n"
        "A,MES 03-26,Buy,1,5000.00,2026-03-02 09:35:10,-1.00,1\n"
        "A,MES 03-26,Sell,1,5000.25,2026-03-02 09:36:10,-1.00,2\n"
    )
    t, = build_trades(parse_mapped(p, cmap, "America/New_York").fills, {})[0]
    assert (t.gross_usd, t.costs_usd, t.net_usd, t.outcome) == (
        Decimal("1.25"), Decimal("2.00"), Decimal("-0.75"), "scratch")
