from decimal import Decimal

import pytest

from coach_engine.contracts import CONTRACT_SPECS, UnknownSymbol, parse_symbol


@pytest.mark.parametrize("root,tick,tick_val,pv", [
    ("MES", "0.25", "1.25", "5"), ("ES", "0.25", "12.50", "50"),
    ("MNQ", "0.25", "0.50", "2"), ("NQ", "0.25", "5.00", "20"),
    ("MYM", "1", "0.50", "0.5"), ("YM", "1", "5.00", "5"),
    ("M2K", "0.1", "0.50", "5"), ("RTY", "0.1", "5.00", "50"),
    ("CL", "0.01", "10.00", "1000"), ("MCL", "0.01", "1.00", "100"),
    ("GC", "0.1", "10.00", "100"), ("MGC", "0.1", "1.00", "10"),
])
def test_contract_specs(root, tick, tick_val, pv):
    spec = CONTRACT_SPECS[root]
    assert spec.root == root
    assert spec.tick_size == Decimal(tick)
    assert spec.tick_value == Decimal(tick_val)
    assert spec.point_value == Decimal(pv)


def test_parse_symbol_variants():
    assert parse_symbol("MESH6") == ("MES", "2026-03")
    assert parse_symbol("MES 03-26") == ("MES", "2026-03")
    assert parse_symbol("MESM26") == ("MES", "2026-06")
    with pytest.raises(UnknownSymbol):
        parse_symbol("ZZZH6")


def test_parse_symbol_edge_cases():
    assert parse_symbol("M2KZ9") == ("M2K", "2029-12")
    assert parse_symbol("ESU0") == ("ES", "2020-09")
    assert parse_symbol("mesh6") == ("MES", "2026-03")
    assert parse_symbol("  NQ 12-27 ") == ("NQ", "2027-12")


@pytest.mark.parametrize("bad", ["", "MES", "MESH", "MESA6", "MES 13-26", "MESH666"])
def test_parse_symbol_rejects_garbage(bad):
    with pytest.raises(UnknownSymbol):
        parse_symbol(bad)


def test_unknown_symbol_is_value_error():
    assert issubclass(UnknownSymbol, ValueError)
