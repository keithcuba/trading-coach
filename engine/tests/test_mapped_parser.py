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
