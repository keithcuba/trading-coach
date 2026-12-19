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
- Every time column is read in source_tz (required).

A Tradovate Orders export (the platform's own layout, recognised by its header:
is_tradovate_orders) needs no map: parse_tradovate_orders() reads it directly. See
that function for its columns and its time zone.
"""

from __future__ import annotations

import csv
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from coach_engine.contracts import UnknownSymbol, parse_symbol
from coach_engine.models import STOP_TYPES, Fill, Order, OrderStatus, OrderType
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
    # a stable code per warning, parallel to `warnings` (the text is neutral: callers
    # add surface-specific advice by code, e.g. the CLI's --orders-tz hint)
    warning_codes: list[str] = Field(default_factory=list)
    unreadable_rows: list[int] = Field(default_factory=list)  # 1-based data rows, header excluded
    source_tz: str | None = None  # the zone the times were read in


def _header(path: Path) -> list[str]:
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        return [h.strip() for h in next(csv.reader(fh), [])]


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


def _row_to_order(row: dict[str, str], cmap: OrderColumnMap, source_tz: str) -> Order:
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
    placed = _time(row[cmap.placed], cmap, source_tz)
    return Order(
        account=account, symbol=symbol, root=root, expiry=expiry, side=side, type=otype,
        stop_price=stop_price, status=status, placed_ts=placed,
        cancelled_ts=_optional_time(row, cmap.cancelled, cmap, source_tz, cmap.cancelled_format),
        filled_ts=_optional_time(row, cmap.filled, cmap, source_tz, cmap.filled_format), order_id=order_id,
    )


def parse_orders(path: Path, cmap: OrderColumnMap, source_tz: str | None) -> OrderParseResult:
    """Parse an order export through a column map; its times are in source_tz."""
    result = OrderParseResult()
    if source_tz is None:
        raise ValueError("the order file's time zone is needed (--orders-tz)")
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        header = [h.strip() for h in next(reader, [])]
        missing = [c for c in _columns(cmap) if c not in header]
        if missing:
            raise ValueError(f"Columns not found in file: {', '.join(missing)}")
        index = {name: i for i, name in enumerate(header)}
        for n, cells in enumerate(reader, start=1):
            if not any(c.strip() for c in cells):
                continue  # blank line
            row = {name: (cells[i] if i < len(cells) else "") for name, i in index.items()}
            try:
                result.orders.append(_row_to_order(row, cmap, source_tz))
            except (ValueError, KeyError, InvalidOperation, UnknownSymbol):
                result.unreadable_rows.append(n)
    if result.unreadable_rows:
        result.warnings.append(
            f"{len(result.unreadable_rows)} order row(s) could not be read and were skipped.")
    return result


# --- Tradovate Orders export (the platform's own layout) -------------------------
#
# One row per order, in its final state: no `_timestamp`, no cancel time and no
# modify rows (Version ID and lastCommandId equal orderId on every row of the real
# export checked; a row whose lastCommandId differs is marked modified=True, see
# models.Order). Cells carry a leading space (" Sell", " Filled", " Stop").
#
# - placed = Timestamp, filled = Fill Time ("MM/DD/YYYY HH:MM:SS", whole seconds),
#   cancelled = None always (the export has no such column).
# - stop price: decimalStop, else Stop Price; limit price: decimalLimit, else Limit Price.
# - Type / Status words: TRADOVATE_TYPES / TRADOVATE_STATUSES (an unknown word -> "other").
#   Expired reads as cancelled: an order that ended unfilled, at a time not given.
#
# Time zone: the local columns are not UTC. In the real export checked (632 orders,
# Feb-Dec 2026) Fill Time is exactly the fills export's local Timestamp, which is
# `_timestamp` (UTC) minus 5 hours all year, DST or not: a fixed UTC-5 zone. That is
# Tradovate's display zone for the account, which a user can change, so the zone is
# found from the fills when they are given: each filled order joined to its fills by
# order id gives its own offset (Fill Time - fill UTC time, to the minute); one offset
# shared by >= 90% -> that fixed zone, else a named zone whose DST pattern fits, else
# the orders are dropped with a warning (parse_tradovate_orders). With no fill to join:
# TRADOVATE_ORDERS_TZ, with a warning.

WARN_ORDERS_DROPPED = "orders_dropped"  # fills contradict every zone: orders left out
WARN_TZ_DEFAULTED = "tz_defaulted"  # nothing to check against: read as UTC-5
WARN_DST_CAVEAT = "dst_caveat"  # a fixed zone fits, a DST zone might too
WARN_ROWS_SKIPPED = "rows_skipped"

TRADOVATE_ORDERS_SIGNATURE = ("orderId", "Order ID", "Account", "B/S", "Contract", "Type",
                              "Status", "Timestamp", "Fill Time", "Stop Price")
TRADOVATE_ORDERS_TZ = "Etc/GMT+5"  # fixed UTC-5 (POSIX sign: Etc/GMT+5 is 5 h behind UTC)
TRADOVATE_TIME_FORMATS = ("%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M:%S.%f", "%m/%d/%Y %I:%M:%S %p",
                          "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f")
TRADOVATE_SIDES: dict[str, Literal["B", "S"]] = {"Buy": "B", "Sell": "S"}
TRADOVATE_TYPES: dict[str, OrderType] = {
    "Market": "market", "Limit": "limit", "Stop": "stop", "StopLimit": "stop_limit",
    "Stop Limit": "stop_limit", "TrailingStop": "trailing_stop", "Trailing Stop": "trailing_stop",
    "TrailingStopLimit": "trailing_stop", "Trailing Stop Limit": "trailing_stop",
    "MIT": "other", "QTS": "other"}
TRADOVATE_STATUSES: dict[str, OrderStatus] = {
    "Filled": "filled", "Canceled": "cancelled", "Cancelled": "cancelled", "Expired": "cancelled",
    "Working": "working", "PendingNew": "working", "PendingReplace": "working",
    "PendingCancel": "working", "Suspended": "working", "Rejected": "rejected"}
# named zones tried by zone_from_offsets when no one fixed offset fits (a clock that
# follows DST, or a part-hour offset), the default first (a tie goes to the earlier one)
TZ_CANDIDATES = (TRADOVATE_ORDERS_TZ, "America/New_York", "America/Chicago", "America/Denver",
                 "America/Los_Angeles", "UTC", "Etc/GMT+6", "Etc/GMT+4", "Europe/London",
                 "Europe/Berlin", "Asia/Tokyo", "Australia/Sydney", "Asia/Kolkata")
TZ_MATCH = timedelta(seconds=2)  # Fill Time is whole seconds; a fill's _timestamp carries ms
TZ_MIN_SHARE = 0.9  # of the joined orders an offset or zone must fit


def is_tradovate_orders(path: Path) -> bool:
    """Whether a file is a Tradovate Orders export (by its header signature)."""
    header = set(_header(path))
    return all(c in header for c in TRADOVATE_ORDERS_SIGNATURE)


def _naive_time(raw: str) -> datetime:
    raw = raw.strip()
    for fmt in TRADOVATE_TIME_FORMATS:
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            pass
    raise ValueError(f"unreadable time {raw!r}")


def _price(row: dict[str, str], decimal_col: str, col: str) -> Decimal | None:
    raw = (row.get(decimal_col) or "").strip() or (row.get(col) or "").strip()
    if not raw:
        return None
    p = Decimal(raw.replace(",", ""))
    if not p.is_finite() or p <= 0:
        raise ValueError("bad price")
    return p


class _RawOrder(BaseModel):
    """A Tradovate row read but not yet placed in a zone (naive local times)."""

    fields: dict
    placed: datetime
    filled: datetime | None


def _read_tradovate_row(row: dict[str, str]) -> _RawOrder:
    account = row["Account"]
    if not account:
        raise ValueError("empty account")
    symbol = row["Contract"]
    root, expiry = parse_symbol(symbol)
    side = TRADOVATE_SIDES[row["B/S"]]
    otype: OrderType = TRADOVATE_TYPES.get(row["Type"], "other")
    status: OrderStatus = TRADOVATE_STATUSES.get(row["Status"], "other")
    stop_price = _price(row, "decimalStop", "Stop Price")
    limit_price = _price(row, "decimalLimit", "Limit Price")
    if otype in STOP_TYPES and stop_price is None:
        raise ValueError("stop order without a stop price")
    oid = row.get("orderId") or row.get("Order ID") or None
    last = row.get("lastCommandId") or None
    filled = _naive_time(row["Fill Time"]) if row["Fill Time"] else None
    return _RawOrder(fields=dict(account=account, symbol=symbol, root=root, expiry=expiry, side=side,
                                 type=otype, stop_price=stop_price, limit_price=limit_price,
                                 status=status, order_id=oid,
                                 modified=bool(oid and last and last != oid)),
                     placed=_naive_time(row["Timestamp"]), filled=filled)


def _fixed_zone(minutes: int) -> str | None:
    """The fixed zone name for a whole-hour UTC offset (local - UTC, in minutes):
    Etc/GMT+N is N hours BEHIND UTC (POSIX sign). None for a part-hour offset."""
    if minutes == 0:
        return "UTC"
    if minutes % 60 or not -12 * 60 <= minutes <= 14 * 60:
        return None
    return f"Etc/GMT{-minutes // 60:+d}"


def _zone_offset(naive: datetime, tz: str) -> int:
    """tz's UTC offset, in minutes, at local time `naive`."""
    off = naive.replace(tzinfo=ZoneInfo(tz)).utcoffset()
    assert off is not None
    return round(off.total_seconds() / 60)


def joined_offsets(fill_times: dict[tuple[str, str], datetime],
                   fills: Sequence[Fill]) -> dict[tuple[str, str], int | None]:
    """Per filled order joined to its fills (by account and order id): the offset, in
    minutes, of its naive Fill Time from UTC (Fill Time - the fill's UTC time, rounded
    to the minute). Any fill of the order may be the one Fill Time shows (first or
    last of a multi-fill order): the one nearest a whole minute is used. None for an
    order whose fills are all more than TZ_MATCH off a whole minute (no clean match)."""
    best: dict[tuple[str, str], timedelta] = {}
    for f in fills:
        k = (f.account, f.order_id or "")
        if f.order_id is None or k not in fill_times:
            continue
        delta = fill_times[k] - f.ts.astimezone(timezone.utc).replace(tzinfo=None)
        resid = abs(delta - timedelta(minutes=round(delta.total_seconds() / 60)))
        if k not in best or resid < abs(best[k] - timedelta(minutes=round(best[k].total_seconds() / 60))):
            best[k] = delta
    out: dict[tuple[str, str], int | None] = {}
    for k, delta in best.items():
        minutes = round(delta.total_seconds() / 60)
        out[k] = minutes if abs(delta - timedelta(minutes=minutes)) <= TZ_MATCH else None
    return out


def zone_from_offsets(fill_times: dict[tuple[str, str], datetime],
                      offsets: dict[tuple[str, str], int | None]) -> str | None:
    """The zone of the orders' clock, from joined_offsets (non-empty):
    1. at least TZ_MIN_SHARE of the joined orders agree on one offset: that fixed
       offset (Etc/GMT+N, any whole hour: Phoenix's UTC-7 included), or for a part-hour
       offset the first TZ_CANDIDATES zone matching TZ_MIN_SHARE of them;
    2. else a TZ_CANDIDATES zone whose offset, DST included, matches each order's own
       offset for at least TZ_MIN_SHARE of them (a clock that follows DST);
    3. else None: the joined data contradicts every zone tried."""
    n = len(offsets)
    counts = Counter(v for v in offsets.values() if v is not None)
    if counts:
        modal, k = counts.most_common(1)[0]
        if k >= TZ_MIN_SHARE * n and (fixed := _fixed_zone(modal)) is not None:
            return fixed
    for tz in TZ_CANDIDATES:
        hits = sum(v is not None and _zone_offset(fill_times[key], tz) == v for key, v in offsets.items())
        if hits >= TZ_MIN_SHARE * n:
            return tz
    return None


def infer_orders_tz(fill_times: dict[tuple[str, str], datetime], fills: Sequence[Fill]) -> str | None:
    """The zone the orders' naive Fill Times are in, found from the fills they join
    (joined_offsets, then zone_from_offsets). None when no fill joins or no zone fits."""
    offsets = joined_offsets(fill_times, fills)
    return zone_from_offsets(fill_times, offsets) if offsets else None


def _dst_caveat(tz: str, fill_times: dict[tuple[str, str], datetime],
                offsets: dict[tuple[str, str], int | None], placed: Sequence[datetime]) -> str | None:
    """A warning when a fixed zone was chosen but a DST zone fits the joined orders just
    as well and would read other orders (outside the joined dates) an hour apart: the
    fills cover too little of the year to tell the two clocks apart (review minor 2)."""
    if not tz.startswith("Etc/") and tz != "UTC":
        return None
    if not fill_times:
        return None
    fixed = _zone_offset(next(iter(fill_times.values())), tz)  # fixed zones have no year
    for cand in TZ_CANDIDATES:
        if cand.startswith("Etc/") or cand == "UTC":
            continue
        if all(v is None or _zone_offset(fill_times[k], cand) == v for k, v in offsets.items()) and any(
                _zone_offset(p, cand) != fixed for p in placed):
            return (f"The order file's times were read as {tz} (fixed), from fills that cover only part "
                    f"of the year; if its clock follows daylight saving ({cand}), the orders outside "
                    "the fills' dates are an hour off.")
    return None


def parse_tradovate_orders(path: Path, source_tz: str | None = None,
                           fills: Sequence[Fill] | None = None) -> OrderParseResult:
    """Parse a Tradovate Orders export (see the block comment above).

    source_tz given: its times are read in that zone (an override). Else the zone is
    found from the filled orders joined to `fills` (joined_offsets, zone_from_offsets).
    No fill joins (or no fills): TRADOVATE_ORDERS_TZ, with a warning. Fills join but
    contradict every zone: no orders at all (orders=[], source_tz None), with a warning
    asking for the zone: a wrong zone would attach stops to the wrong trades.
    The zone used is in the result's source_tz."""
    result = OrderParseResult()
    raws: list[_RawOrder] = []
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        header = [h.strip() for h in next(reader, [])]
        missing = [c for c in TRADOVATE_ORDERS_SIGNATURE if c not in header]
        if missing:
            raise ValueError(f"Columns not found in file: {', '.join(missing)}")
        for n, cells in enumerate(reader, start=1):
            if not any(c.strip() for c in cells):
                continue
            row = {name: (cells[i].strip() if i < len(cells) else "") for i, name in enumerate(header)}
            try:
                raws.append(_read_tradovate_row(row))
            except (ValueError, KeyError, InvalidOperation, UnknownSymbol):
                result.unreadable_rows.append(n)
    tz = source_tz
    if tz is None:
        times = {(r.fields["account"], r.fields["order_id"]): r.filled for r in raws
                 if r.filled is not None and r.fields["order_id"]}
        offsets = joined_offsets(times, fills or [])
        # no joined order, or none with a fill within TZ_MATCH of a whole minute: nothing usable
        if not any(v is not None for v in offsets.values()):  # nothing to check against: Tradovate's usual zone, with a warning
            tz = TRADOVATE_ORDERS_TZ
            why = ("no fills to check them against" if not fills
                   else "none of its filled orders matched the fills by order id and time")
            result.warnings.append(
                f"The order file's times were read as UTC-5 (Tradovate's usual export zone): {why}. "
                "That may be wrong if the account's display zone was changed.")
            result.warning_codes.append(WARN_TZ_DEFAULTED)
        else:
            tz = zone_from_offsets(times, offsets)
            if tz is None:  # the joined fills contradict every zone: never guess
                result.warnings.append(
                    f"The order file's times don't match the fills in any one time zone "
                    f"({len(offsets)} filled orders checked), so its {len(raws)} orders were left "
                    "out of this analysis. The order file's time zone is needed to use them.")
                result.warning_codes.append(WARN_ORDERS_DROPPED)
                if result.unreadable_rows:
                    result.warnings.append(f"{len(result.unreadable_rows)} order row(s) could not be "
                                           "read and were skipped.")
                    result.warning_codes.append(WARN_ROWS_SKIPPED)
                return result
            caveat = _dst_caveat(tz, times, offsets, [r.placed for r in raws])
            if caveat:
                result.warnings.append(caveat)
                result.warning_codes.append(WARN_DST_CAVEAT)
    result.source_tz = tz
    for r in raws:
        result.orders.append(Order(**r.fields, placed_ts=to_eastern(r.placed, tz),
                                   filled_ts=to_eastern(r.filled, tz) if r.filled else None))
    if result.unreadable_rows:
        result.warnings.append(
            f"{len(result.unreadable_rows)} order row(s) could not be read and were skipped.")
        result.warning_codes.append(WARN_ROWS_SKIPPED)
    return result
