"""Tradovate Fills CSV export (Orders > Fills, exported to CSV).

Times come from `_timestamp`, which is UTC ("2026-02-09 16:06:42.144Z"), converted
to America/New_York. The file also has a local `Timestamp` column, but Tradovate
writes it on a fixed UTC-5 clock: it matches ET in winter and is an hour behind ET
during US daylight time, so it is only compared against, never used. Because the
file says its own time zone, `source_tz` is ignored, and no time zone cluster
warning is raised: the source zone cannot be wrong.

`commission` is the whole fill's commission as a float repr
("0.35000000000000003"); it is read as a Decimal rounded to 0.0001.
"""

from __future__ import annotations

import csv
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from pathlib import Path

from coach_engine.contracts import UnknownSymbol, parse_symbol
from coach_engine.models import Fill
from coach_engine.parsers.base import ParseResult
from coach_engine.parsers.mapped import MAX_QTY
from coach_engine.timeutil import ET

SNIFF_COLUMNS = ("_timestamp", "Fill ID", "B/S", "Contract", "commission")
REQUIRED_COLUMNS = ("_timestamp", "_active", "Account", "Fill ID", "Order ID", "B/S",
                    "Quantity", "Price", "Contract", "commission")
LOCAL_COLUMN = "Timestamp"  # platform clock, "02/09/2026 11:06:42"; only compared
LOCAL_FORMAT = "%m/%d/%Y %H:%M:%S"
SIDES = {"Buy": "B", "Sell": "S"}
COMMISSION_QUANTUM = Decimal("0.0001")


def _row_to_fill(row: dict[str, str]) -> tuple[Fill, bool]:
    """The row's fill, and whether its commission was negative (read as a cost)."""
    account = row["Account"].strip()
    if not account:
        raise ValueError("empty account")
    symbol = row["Contract"].strip()
    root, expiry = parse_symbol(symbol)  # raises UnknownSymbol (a ValueError)
    side = SIDES[row["B/S"].strip()]  # KeyError if neither Buy nor Sell
    qty_dec = Decimal(row["Quantity"].strip())
    if not qty_dec.is_finite() or not 0 < qty_dec <= MAX_QTY or qty_dec != qty_dec.to_integral_value():
        raise ValueError("bad quantity")
    price = Decimal(row["Price"].strip())
    if not price.is_finite():
        raise ValueError("bad price")
    utc = datetime.fromisoformat(row["_timestamp"].strip())
    if utc.tzinfo is None:
        utc = utc.replace(tzinfo=timezone.utc)  # the column is UTC even if the "Z" is lost
    commission = None
    negative = False
    raw = row["commission"].strip()
    if raw:
        commission = Decimal(raw)
        if not commission.is_finite():
            raise ValueError("bad commission")
        negative = commission < 0
        commission = abs(commission).quantize(COMMISSION_QUANTUM, rounding=ROUND_HALF_EVEN)
    fill = Fill(
        account=account,
        symbol=symbol,
        root=root,
        expiry=expiry,
        side=side,
        qty=int(qty_dec),
        price=price,
        ts=utc.astimezone(ET),
        commission=commission,
        fill_id=row["Fill ID"].strip() or None,
        order_id=row["Order ID"].strip() or None,
    )
    return fill, negative


def _local_offset(row: dict[str, str], ts_et: datetime) -> timedelta | None:
    """The platform clock minus ET for this row, or None if the local column is unreadable."""
    try:
        local = datetime.strptime(row.get(LOCAL_COLUMN, "").strip(), LOCAL_FORMAT)
    except ValueError:
        return None
    return local - ts_et.replace(tzinfo=None, microsecond=0)


def _clock_warning(offsets: list[timedelta], n_rows: int) -> str | None:
    off = Counter(o for o in offsets if o)
    if not off:
        return None
    n = sum(off.values())
    if len(off) == 1:
        (delta,) = off
        hours = abs(delta) / timedelta(hours=1)
        amount = f"{hours:g} hour{'' if hours == 1 else 's'}"
        how = f"{amount} {'behind' if delta < timedelta(0) else 'ahead of'}"
    else:
        how = "a different time from"
    return (f"{n} of {n_rows} rows show a platform clock {how} US Eastern time; "
            "times here are Eastern, from the file's UTC timestamps.")


class TradovateParser:
    name = "tradovate"
    default_tz = "UTC"

    def sniff(self, header: list[str]) -> bool:
        cols = {h.strip() for h in header}
        return all(c in cols for c in SNIFF_COLUMNS)

    def parse(self, path: Path, source_tz: str) -> ParseResult:
        """Parse a Tradovate Fills CSV. `source_tz` is ignored: `_timestamp` is UTC."""
        del source_tz
        result = ParseResult()
        n_negative = n_inactive = 0
        offsets: list[timedelta] = []
        with Path(path).open(newline="", encoding="utf-8-sig") as fh:
            reader = csv.reader(fh)
            header = [h.strip() for h in next(reader, [])]
            missing = [c for c in REQUIRED_COLUMNS if c not in header]
            if missing:
                raise ValueError(f"Columns not found in file: {', '.join(missing)}")
            index = {name: i for i, name in enumerate(header)}
            for n, cells in enumerate(reader, start=1):
                if not any(c.strip() for c in cells):
                    continue  # blank line
                row = {name: (cells[i] if i < len(cells) else "") for name, i in index.items()}
                if row["_active"].strip().lower() != "true":
                    n_inactive += 1
                    continue
                try:
                    fill, negative = _row_to_fill(row)
                except (ValueError, KeyError, InvalidOperation, UnknownSymbol):
                    result.unreadable_rows.append(n)
                    continue
                result.fills.append(fill)
                n_negative += negative
                offset = _local_offset(row, fill.ts)
                if offset is not None:
                    offsets.append(offset)
        if result.unreadable_rows:
            result.warnings.append(f"{len(result.unreadable_rows)} row(s) could not be read and were skipped.")
        if n_inactive:
            result.warnings.append(f"{n_inactive} inactive row(s) were skipped.")
        if n_negative:
            result.warnings.append(f"{n_negative} row(s) had a negative commission; read as a cost.")
        clock = _clock_warning(offsets, len(result.fills))
        if clock:
            result.warnings.append(clock)
        return result
