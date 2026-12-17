"""Contract specs and futures symbol parsing."""

from __future__ import annotations

import re
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class UnknownSymbol(ValueError):
    """Raised when a symbol cannot be parsed or its root is not supported."""


class ContractSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    root: str
    tick_size: Decimal
    tick_value: Decimal
    point_value: Decimal


def _spec(root: str, tick: str, tick_value: str, point_value: str) -> ContractSpec:
    return ContractSpec(
        root=root,
        tick_size=Decimal(tick),
        tick_value=Decimal(tick_value),
        point_value=Decimal(point_value),
    )


CONTRACT_SPECS: dict[str, ContractSpec] = {
    s.root: s
    for s in (
        _spec("MES", "0.25", "1.25", "5"),
        _spec("ES", "0.25", "12.50", "50"),
        _spec("MNQ", "0.25", "0.50", "2"),
        _spec("NQ", "0.25", "5.00", "20"),
        _spec("MYM", "1", "0.50", "0.5"),
        _spec("YM", "1", "5.00", "5"),
        _spec("M2K", "0.1", "0.50", "5"),
        _spec("RTY", "0.1", "5.00", "50"),
        _spec("CL", "0.01", "10.00", "1000"),
        _spec("MCL", "0.01", "1.00", "100"),
        _spec("GC", "0.1", "10.00", "100"),
        _spec("MGC", "0.1", "1.00", "10"),
    )
}

MONTH_CODES = "FGHJKMNQUVXZ"  # Jan..Dec

# Compact form: MESH6, MESM26. Non-greedy root so the month letter is the
# first one that leaves a valid year suffix.
_COMPACT = re.compile(rf"([A-Z0-9]+?)([{MONTH_CODES}])(\d{{1,2}})")
# NinjaTrader form: "MES 03-26"
_NINJA = re.compile(r"([A-Z0-9]+)\s+(\d{2})-(\d{2})")


def _year(digits: str) -> int:
    # One digit: 2020-2029. Two digits: 20YY.
    return 2020 + int(digits) if len(digits) == 1 else 2000 + int(digits)


def parse_symbol(symbol: str) -> tuple[str, str]:
    """Return (root, expiry "YYYY-MM") for a futures symbol."""
    text = symbol.strip().upper()
    if m := _NINJA.fullmatch(text):
        root, month, year = m.group(1), int(m.group(2)), _year(m.group(3))
        if not 1 <= month <= 12:
            raise UnknownSymbol(f"bad month in symbol: {symbol!r}")
    elif m := _COMPACT.fullmatch(text):
        root = m.group(1)
        month = MONTH_CODES.index(m.group(2)) + 1
        year = _year(m.group(3))
    else:
        raise UnknownSymbol(f"cannot parse symbol: {symbol!r}")
    if root not in CONTRACT_SPECS:
        raise UnknownSymbol(f"unknown root {root!r} in symbol: {symbol!r}")
    return root, f"{year:04d}-{month:02d}"
