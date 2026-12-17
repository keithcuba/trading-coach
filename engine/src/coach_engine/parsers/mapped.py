"""Generic parser driven by a user-supplied ColumnMap."""

from __future__ import annotations

import csv
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from coach_engine.contracts import UnknownSymbol, parse_symbol
from coach_engine.models import Fill
from coach_engine.parsers.base import ColumnMap, ParseResult
from coach_engine.timeutil import ET, to_eastern, tz_cluster_warning

MAX_QTY = 1_000_000  # contracts in one fill; anything larger is not a real fill


def _required_columns(cmap: ColumnMap) -> list[str]:
    cols = [cmap.account, cmap.symbol, cmap.side, cmap.qty, cmap.price, cmap.timestamp]
    cols += [c for c in (cmap.commission, cmap.fill_id, cmap.order_id) if c]
    return cols


def _row_to_fill(row: dict[str, str], cmap: ColumnMap, source_tz: str) -> tuple[Fill, bool]:
    """The row's fill, and whether its commission was negative (read as a cost)."""
    account = row[cmap.account].strip()
    if not account:
        raise ValueError("empty account")
    symbol = row[cmap.symbol].strip()
    root, expiry = parse_symbol(symbol)  # raises UnknownSymbol (a ValueError)
    side = cmap.side_values[row[cmap.side].strip()]  # KeyError if unmapped
    qty_dec = Decimal(row[cmap.qty].strip())
    # finite and in range first: int() of inf raises OverflowError, and of 1e999999999 hangs
    if not qty_dec.is_finite() or not 0 < qty_dec <= MAX_QTY or qty_dec != qty_dec.to_integral_value():
        raise ValueError("bad quantity")
    price = Decimal(row[cmap.price].strip())
    if not price.is_finite():
        raise ValueError("bad price")
    ts = to_eastern(datetime.strptime(row[cmap.timestamp].strip(), cmap.timestamp_format), source_tz)
    commission = None
    negative = False
    if cmap.commission:
        raw = row[cmap.commission].strip()
        if raw:
            commission = Decimal(raw)
            if not commission.is_finite():
                raise ValueError("bad commission")
            # many exports show fees as negative debits: a fee is always a cost
            negative = commission < 0
            commission = abs(commission)
    fill_id = (row[cmap.fill_id].strip() or None) if cmap.fill_id else None
    order_id = (row[cmap.order_id].strip() or None) if cmap.order_id else None
    fill = Fill(
        account=account,
        symbol=symbol,
        root=root,
        expiry=expiry,
        side=side,
        qty=int(qty_dec),
        price=price,
        ts=ts,
        commission=commission,
        fill_id=fill_id,
        order_id=order_id,
    )
    return fill, negative


def parse_mapped(path: Path, cmap: ColumnMap, source_tz: str) -> ParseResult:
    result = ParseResult()
    n_negative = 0
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        header = [h.strip() for h in next(reader, [])]
        missing = [c for c in _required_columns(cmap) if c not in header]
        if missing:
            raise ValueError(f"Columns not found in file: {', '.join(missing)}")
        index = {name: i for i, name in enumerate(header)}
        for n, cells in enumerate(reader, start=1):
            if not any(c.strip() for c in cells):
                continue  # blank line
            row = {name: (cells[i] if i < len(cells) else "") for name, i in index.items()}
            try:
                fill, negative = _row_to_fill(row, cmap, source_tz)
            except (ValueError, KeyError, InvalidOperation, UnknownSymbol):
                result.unreadable_rows.append(n)
                continue
            result.fills.append(fill)
            n_negative += negative
    if result.unreadable_rows:
        result.warnings.append(f"{len(result.unreadable_rows)} row(s) could not be read and were skipped.")
    if n_negative:
        result.warnings.append(f"{n_negative} row(s) had a negative commission; read as a cost.")
    warning = tz_cluster_warning([f.ts.astimezone(ET) for f in result.fills])
    if warning:
        result.warnings.append(warning)
    return result
