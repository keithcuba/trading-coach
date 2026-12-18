from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from coach_engine.parsers.base import PARSERS, detect
from coach_engine.parsers.tradovate import TradovateParser
from coach_engine.timeutil import ET

FIX = Path(__file__).parent / "fixtures"
SAMPLE = FIX / "tradovate_sample.csv"

# tests/fixtures/tradovate_sample.csv: 20 anonymized rows of a real Tradovate Fills
# export (account ACC1, ids renumbered, prices, timestamps and commissions kept).
# Its 8 round trips: 02-09 MESH6 1-lot short; 03-16 MESH6 then MESM6 1-lot shorts
# (rollover day); 03-20 MESM6 1-lot long; 04-20 MESM6 short 2+1 closed by buys of
# 1 and 2; 05-07 ESM6 2-lot long; 08-06 MESU6 long 2 scaled out 1+1; 11-27 MESZ6
# short 2+2 closed by one 4-lot buy.
HEADER = SAMPLE.read_text(encoding="utf-8").splitlines()[0]


def _row(**over: str) -> str:
    """One data row in the sample's column order: row 1 of the sample, with overrides."""
    cols = HEADER.split(",")
    first = SAMPLE.read_text(encoding="utf-8").splitlines()[1].split(",")
    vals = dict(zip(cols, first, strict=True))
    vals.update(over)
    return ",".join(vals[c] for c in cols)


def _write(tmp_path: Path, *rows: str) -> Path:
    p = tmp_path / "fills.csv"
    p.write_text("\n".join([HEADER, *rows]) + "\n", encoding="utf-8")
    return p


def test_sniff_true_on_sample_header():
    parser = TradovateParser()
    assert parser.sniff(HEADER.split(","))
    assert not parser.sniff(["Account", "Instrument", "Action", "Quantity", "Fill Price", "Time"])


def test_parse_sample_row_count_and_first_fill():
    res = TradovateParser().parse(SAMPLE, "UTC")
    assert len(res.fills) == 20
    assert res.unreadable_rows == []
    f = res.fills[0]
    # row 1: "2026-02-09 16:06:42.144Z", " Sell", 1, MESH6, "6984.00"
    assert (f.account, f.symbol, f.root, f.expiry) == ("ACC1", "MESH6", "MES", "2026-03")
    assert (f.side, f.qty, f.price) == ("S", 1, Decimal("6984.00"))
    assert f.ts == datetime(2026, 2, 9, 11, 6, 42, 144000, tzinfo=ET)
    assert f.ts.utcoffset() == timedelta(hours=-5)
    assert (f.fill_id, f.order_id) == ("1", "1")


def test_commission_column_or_none(tmp_path):
    fills = TradovateParser().parse(SAMPLE, "UTC").fills
    assert fills[0].commission == Decimal("0.3500")  # "0.35000000000000003", 1-lot MES
    assert str(fills[0].commission) == "0.3500"
    assert fills[8].commission == Decimal("0.7000")  # "0.7000000000000001", 2-lot MES
    assert fills[12].commission == Decimal("2.5800")  # "2.58", 2-lot ES
    assert fills[19].commission == Decimal("1.4000")  # "1.4000000000000001", 4-lot MES
    blank = TradovateParser().parse(_write(tmp_path, _row(commission="")), "UTC")
    assert blank.unreadable_rows == []
    assert blank.fills[0].commission is None


def test_default_tz():
    # Tradovate's _timestamp column is UTC (the "Z" suffix); the local Timestamp
    # column is a fixed UTC-5 clock and is not used for times.
    assert TradovateParser().default_tz == "UTC"
    assert TradovateParser().name == "tradovate"


def test_dst_fill_ts_is_utc_timestamp_in_et_not_local_column():
    res = TradovateParser().parse(SAMPLE, "UTC")
    f = res.fills[6]  # _timestamp 2026-03-20 13:39:44.336Z; local Timestamp 03/20/2026 08:39:44
    assert (f.symbol, f.side, f.price) == ("MESM6", "B", Decimal("6625.25"))
    assert f.ts == datetime(2026, 3, 20, 9, 39, 44, 336000, tzinfo=ET)
    assert f.ts.utcoffset() == timedelta(hours=-4)


def test_source_tz_is_ignored():
    utc = TradovateParser().parse(SAMPLE, "UTC").fills
    ct = TradovateParser().parse(SAMPLE, "America/Chicago").fills
    assert [f.ts for f in utc] == [f.ts for f in ct]


def test_local_clock_warning_only_when_local_column_differs(tmp_path):
    res = TradovateParser().parse(SAMPLE, "UTC")
    clock = [w for w in res.warnings if "clock" in w]
    # rows 3-17 fall in US daylight time (local column one hour behind ET)
    assert clock == ["15 of 20 rows show a platform clock 1 hour behind US Eastern time; "
                     "times here are Eastern, from the file's UTC timestamps."]
    assert "ACC1" not in clock[0]
    february = TradovateParser().parse(_write(tmp_path, _row()), "UTC")
    assert february.warnings == []


def test_inactive_rows_skipped_with_warning(tmp_path):
    p = _write(tmp_path, _row(), _row(_active="false", **{"Fill ID": "2", "_id": "2"}))
    res = TradovateParser().parse(p, "UTC")
    assert len(res.fills) == 1 and res.unreadable_rows == []
    assert "1 inactive row(s) were skipped." in res.warnings


def test_bad_rows_are_unreadable(tmp_path):
    p = _write(
        tmp_path,
        _row(Contract="ZZZH6"),
        _row(**{"B/S": " Hold"}),
        _row(_timestamp="not a time"),
        _row(Quantity="0"),
        _row(Price="abc"),
        _row(commission="nan"),
        _row(),
    )
    res = TradovateParser().parse(p, "UTC")
    assert res.unreadable_rows == [1, 2, 3, 4, 5, 6]
    assert len(res.fills) == 1
    assert "6 row(s) could not be read and were skipped." in res.warnings


def test_missing_column_raises(tmp_path):
    p = tmp_path / "f.csv"
    p.write_text("_timestamp,Fill ID,B/S,Contract,commission\n")
    with pytest.raises(ValueError, match="Account"):
        TradovateParser().parse(p, "UTC")


def test_registered_and_detected():
    assert any(p.name == "tradovate" for p in PARSERS)
    parser = detect(SAMPLE)
    assert parser is not None and parser.name == "tradovate"
