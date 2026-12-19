"""Order-history parser, driven by a user-supplied OrderColumnMap (spec 6: optional
order-history export, to recover planned stops).

No platform's order export is documented in the repo yet, so this is the mapped
path only: an OrderColumnMap (loadable from JSON) names the CSV columns of the
canonical models.Order and maps the file's side, type and status words onto it.

- side_values: the file's words for buy and sell -> "B" / "S". Any other side makes
  the row unreadable.
- type_values: the file's order types -> models.OrderType. An unmapped type is kept
  as "other", which is never a protective stop.
- status_values (with a status column): -> models.OrderStatus; unmapped -> "other".
  Only "rejected" changes matching: a rejected order never protected anything.
- A stop type with no readable stop price makes the row unreadable; other types may
  leave the stop price blank.
- placed (required), cancelled and filled are read with timestamp_format in source_tz
  (cancelled_format / filled_format, when set, for that column) and stored in ET; a
  blank cancelled / filled time is None.
- A Tradovate export (its header has a `_timestamp` column, as the fills export does)
  states its zone: placed comes from `_timestamp`, read as UTC like parsers.tradovate
  does ("2026-02-09 16:06:42.144Z"), whatever column the map names and whatever
  source_tz is given. Its other mapped time columns default to UTC (source_tz None);
  any other export needs source_tz.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from coach_engine.contracts import UnknownSymbol, parse_symbol
from coach_engine.models import STOP_TYPES, Order, OrderStatus, OrderType
from coach_engine.timeutil import to_eastern


class OrderColumnMap(BaseModel):
    """Maps CSV header names to Order fields. Loadable from JSON (orders_map.json)."""

    account: str
    symbol: str
    side: str
    type: str
    stop_price: str
    placed: str
    status: str | None = None
    cancelled: str | None = None
    filled: str | None = None
    order_id: str | None = None
    timestamp_format: str  # strptime format, for every time column without its own below
    cancelled_format: str | None = None  # the cancelled column's own format, if it differs
    filled_format: str | None = None  # the filled column's own format, if it differs
    side_values: dict[str, Literal["B", "S"]]
    type_values: dict[str, OrderType]
    status_values: dict[str, OrderStatus] = Field(default_factory=dict)


class OrderParseResult(BaseModel):
    orders: list[Order] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    unreadable_rows: list[int] = Field(default_factory=list)  # 1-based data rows, header excluded


TRADOVATE_UTC_COLUMN = "_timestamp"


def _header(path: Path) -> list[str]:
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        return [h.strip() for h in next(csv.reader(fh), [])]


def is_tradovate_export(path: Path) -> bool:
    """Whether an order file is a Tradovate export (its times are UTC)."""
    return TRADOVATE_UTC_COLUMN in _header(path)


def _utc_time(raw: str) -> datetime:
    utc = datetime.fromisoformat(raw.strip())
    if utc.tzinfo is None:
        utc = utc.replace(tzinfo=timezone.utc)  # the column is UTC even if the "Z" is lost
    return to_eastern(utc, "UTC")


def _columns(cmap: OrderColumnMap) -> list[str]:
    cols = [cmap.account, cmap.symbol, cmap.side, cmap.type, cmap.stop_price, cmap.placed]
    return cols + [c for c in (cmap.status, cmap.cancelled, cmap.filled, cmap.order_id) if c]


def _time(raw: str, cmap: OrderColumnMap, source_tz: str, fmt: str | None = None) -> datetime:
    return to_eastern(datetime.strptime(raw.strip(), fmt or cmap.timestamp_format), source_tz)


def _optional_time(row: dict[str, str], col: str | None, cmap: OrderColumnMap,
                   source_tz: str, fmt: str | None = None) -> datetime | None:
    if not col or not row[col].strip():
        return None
    return _time(row[col], cmap, source_tz, fmt)


def _row_to_order(row: dict[str, str], cmap: OrderColumnMap, source_tz: str,
                  tradovate: bool = False) -> Order:
    account = row[cmap.account].strip()
    if not account:
        raise ValueError("empty account")
    symbol = row[cmap.symbol].strip()
    root, expiry = parse_symbol(symbol)  # raises UnknownSymbol (a ValueError)
    side = cmap.side_values[row[cmap.side].strip()]  # KeyError if unmapped
    otype: OrderType = cmap.type_values.get(row[cmap.type].strip(), "other")
    raw_stop = row[cmap.stop_price].strip()
    stop_price = Decimal(raw_stop) if raw_stop else None
    if stop_price is not None and (not stop_price.is_finite() or stop_price <= 0):
        raise ValueError("bad stop price")
    if otype in STOP_TYPES and stop_price is None:
        raise ValueError("stop order without a stop price")
    status: OrderStatus | None = None
    if cmap.status:
        status = cmap.status_values.get(row[cmap.status].strip(), "other")
    order_id = (row[cmap.order_id].strip() or None) if cmap.order_id else None
    placed = (_utc_time(row[TRADOVATE_UTC_COLUMN]) if tradovate
              else _time(row[cmap.placed], cmap, source_tz))
    return Order(
        account=account, symbol=symbol, root=root, expiry=expiry, side=side, type=otype,
        stop_price=stop_price, status=status, placed_ts=placed,
        cancelled_ts=_optional_time(row, cmap.cancelled, cmap, source_tz, cmap.cancelled_format),
        filled_ts=_optional_time(row, cmap.filled, cmap, source_tz, cmap.filled_format), order_id=order_id,
    )


def parse_orders(path: Path, cmap: OrderColumnMap, source_tz: str | None) -> OrderParseResult:
    """Parse an order export. source_tz None: UTC for a Tradovate export, else an error."""
    result = OrderParseResult()
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        header = [h.strip() for h in next(reader, [])]
        tradovate = TRADOVATE_UTC_COLUMN in header
        if source_tz is None:
            if not tradovate:
                raise ValueError("the order file's time zone is needed (--orders-tz)")
            source_tz = "UTC"
        missing = [c for c in _columns(cmap) if c not in header]
        if missing:
            raise ValueError(f"Columns not found in file: {', '.join(missing)}")
        index = {name: i for i, name in enumerate(header)}
        for n, cells in enumerate(reader, start=1):
            if not any(c.strip() for c in cells):
                continue  # blank line
            row = {name: (cells[i] if i < len(cells) else "") for name, i in index.items()}
            try:
                result.orders.append(_row_to_order(row, cmap, source_tz, tradovate))
            except (ValueError, KeyError, InvalidOperation, UnknownSymbol):
                result.unreadable_rows.append(n)
    if result.unreadable_rows:
        result.warnings.append(
            f"{len(result.unreadable_rows)} order row(s) could not be read and were skipped.")
    return result
