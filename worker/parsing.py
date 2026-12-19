"""Uploaded CSVs -> fills (and an optional orders export -> orders), using the
engine's parsers and dedupe (no engine logic here).

Shared by POST /preview and POST /analyze. Parser choice mirrors the CLI's
--platform: 'mapped' (a ColumnMap), 'auto' (detect each file from its header) or a
registered parser's name.
"""

from __future__ import annotations

import csv
import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from coach_engine.ingest import dedupe
from coach_engine.models import STOP_TYPES, Fill, Order
from coach_engine.parsers.base import PARSERS, ColumnMap, ParseResult, detect
from coach_engine.parsers.mapped import parse_mapped
from coach_engine.parsers.orders import TRADOVATE_ORDERS_SIGNATURE, parse_tradovate_orders
from coach_engine.timeutil import ET, tz_cluster_warning

log = logging.getLogger("worker.parsing")
MAPPED_DEFAULT_TZ = "America/New_York"  # a ColumnMap names no zone; ET is the stored zone


class BadInput(ValueError):
    """The request can't be parsed as given (HTTP 422)."""


@dataclass
class NeedsMapping(Exception):
    """No parser recognises this file: the client shows the column mapper."""
    file: str
    header: list[str]

    def response(self) -> dict:
        required = [n for n, f in ColumnMap.model_fields.items() if f.is_required()]
        optional = [n for n, f in ColumnMap.model_fields.items() if not f.is_required()]
        return {"status": "needs_mapping", "file": self.file, "header": self.header,
                "map_fields": {"required": required, "optional": optional}}


@dataclass
class Parsed:
    platform: str  # a parser name, 'mapped', or 'auto' when files differ
    default_tz: str
    source_tz: str
    fills: list[Fill]  # merged across files, deduped, sorted by time
    files: list[dict] = field(default_factory=list)  # [{"file", "platform"}] in upload order
    unreadable_rows: list[dict] = field(default_factory=list)  # [{"file", "rows"}]
    warnings: list[dict] = field(default_factory=list)  # [{"message", "file"}], cluster warning left out
    tz_warning: str | None = None


def check_tz(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise BadInput(f"unknown time zone {name!r} (use an IANA name such as America/New_York)") from None
    return name


def _header(name: str, path: Path) -> list[str]:
    try:
        with path.open(newline="", encoding="utf-8-sig") as fh:
            return [h.strip() for h in next(csv.reader(fh), [])]
    except UnicodeDecodeError:
        raise BadInput(f"{name}: not UTF-8 text") from None
    except csv.Error:
        raise BadInput(f"{name}: not a readable CSV") from None


def parse_uploads(files: list[tuple[str, Path]], platform: str, source_tz: str | None,
                  column_map: ColumnMap | None) -> Parsed:
    """Parse files (display name, path) in order and dedupe them into one history.

    Raises NeedsMapping for a file no parser recognises (platform 'auto'), BadInput
    for anything else the client must fix.
    """
    if not files:
        raise BadInput("no files uploaded")
    if source_tz is not None:
        check_tz(source_tz)
    if platform == "mapped" or column_map is not None:
        if column_map is None:
            raise BadInput("platform 'mapped' needs a column_map")
        tz = source_tz or MAPPED_DEFAULT_TZ
        chosen = [("mapped", MAPPED_DEFAULT_TZ, lambda p, cm=column_map, z=tz: parse_mapped(p, cm, z))
                  for _ in files]
    elif platform == "auto":
        chosen = []
        for name, path in files:
            try:
                found = detect(path)
            except UnicodeDecodeError:
                raise BadInput(f"{name}: not UTF-8 text") from None
            except csv.Error:
                raise BadInput(f"{name}: not a readable CSV") from None
            if found is None:
                raise NeedsMapping(file=name, header=_header(name, path))
            chosen.append((found.name, found.default_tz,
                           lambda p, f=found: f.parse(p, source_tz or f.default_tz)))
    else:
        parser = next((p for p in PARSERS if p.name == platform), None)
        if parser is None:
            known = ", ".join(["mapped", "auto", *(p.name for p in PARSERS)])
            raise BadInput(f"unknown platform {platform!r} (known: {known})")
        chosen = [(parser.name, parser.default_tz, lambda p: parser.parse(p, source_tz or parser.default_tz))
                  for _ in files]

    names = {c[0] for c in chosen}
    default_tz = chosen[0][1]
    # one value the web can store in uploads.platform: 'auto' for a mixed upload
    out = Parsed(platform=names.pop() if len(names) == 1 else "auto", default_tz=default_tz,
                 source_tz=source_tz or default_tz, fills=[],
                 files=[{"file": name, "platform": c[0]} for (name, _), c in zip(files, chosen, strict=True)])
    for (name, path), (chosen_name, _, parse) in zip(files, chosen, strict=True):
        try:
            res: ParseResult = parse(path)
        except UnicodeDecodeError:
            raise BadInput(f"{name}: not UTF-8 text") from None
        except csv.Error:
            raise BadInput(f"{name}: not a readable CSV") from None
        except ValueError as e:  # missing columns and the like
            raise BadInput(f"{name}: {e}") from None
        except Exception as e:  # noqa: BLE001 - an engine surprise is the file's problem, not a 500
            # type only: engine messages can hold rows of the file
            log.warning("parser %s failed on an upload: %s", chosen_name, type(e).__name__)
            raise BadInput(f"{name}: could not be read") from None
        # the parser's own cluster warning (engine timeutil) is shown once, on its own
        cluster = tz_cluster_warning([f.ts.astimezone(ET) for f in res.fills])
        for w in res.warnings:
            if cluster is not None and w == cluster:
                out.tz_warning = out.tz_warning or w
            else:
                out.warnings.append({"message": w, "file": name})
        if res.unreadable_rows:
            out.unreadable_rows.append({"file": name, "rows": res.unreadable_rows})
        out.fills, dropped = dedupe(out.fills, res.fills)
        if dropped:
            out.warnings.append({"message": f"{dropped} duplicate fill(s) already loaded from an earlier "
                                            "file were skipped.", "file": name})
    return out


# --- order-history exports (optional, beside the fills) ------------------------

# A Tradovate Orders export (the platform's own layout, engine parsers/orders.py
# parse_tradovate_orders), the one order format the upload takes, recognised by its
# header (TRADOVATE_ORDERS_SIGNATURE). Its local times are placed in a zone found from
# the fills uploaded with it (joined by order id), else fixed UTC-5 when no fill joins.
# When the joined fills fit no zone its orders are left out (none kept, source_tz None,
# a warning) rather than read in a zone the data contradicts.


@dataclass
class ParsedOrders:
    file: str
    orders: list[Order]
    unreadable_rows: list[int] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)  # [{"message", "file"}]
    source_tz: str | None = None  # the zone the order times were read in

    def summary(self) -> dict:
        return {"file": self.file, "n_orders": len(self.orders),
                "n_stop_orders": sum(1 for o in self.orders if o.type in STOP_TYPES),
                "accounts": sorted({o.account for o in self.orders}),
                "unreadable_rows": self.unreadable_rows, "source_tz": self.source_tz,
                "warnings": [w["message"] for w in self.warnings]}


# web advice appended to the engine's neutral order warnings, by warning code
WEB_ORDERS_TZ_ADVICE = (" Set Tradovate's display time zone to your usual zone, export the Orders "
                        "again, and upload it with the fills from the same export.")
_ORDERS_TZ_CODES = {"orders_dropped", "tz_defaulted", "dst_caveat"}


def parse_orders_upload(name: str, path: Path, fills: list[Fill] | None = None) -> ParsedOrders:
    """Parse an orders export (display name, path), with the fills uploaded beside it
    (to find its time zone). Raises BadInput for a file that isn't a Tradovate Orders
    export or holds no readable order. Orders whose zone the fills contradict come
    back as no orders with the engine's warning (source_tz None)."""
    header = _header(name, path)
    if any(c not in header for c in TRADOVATE_ORDERS_SIGNATURE):
        raise BadInput(f"{name}: not a Tradovate orders export")
    try:
        res = parse_tradovate_orders(path, None, fills)
    except UnicodeDecodeError:
        raise BadInput(f"{name}: not UTF-8 text") from None
    except csv.Error:
        raise BadInput(f"{name}: not a readable CSV") from None
    except ValueError as e:
        raise BadInput(f"{name}: {e}") from None
    except Exception as e:  # noqa: BLE001 - as for fills: the file's problem, not a 500
        log.warning("orders parser failed on an upload: %s", type(e).__name__)
        raise BadInput(f"{name}: could not be read") from None
    if not res.orders and res.source_tz is not None:
        raise BadInput(f"{name}: no readable orders")
    # no orders and no zone: the fills joined but contradict every zone, so the engine
    # left the orders out with a warning (never guessing UTC-5); the upload goes on
    return ParsedOrders(file=name, orders=res.orders, unreadable_rows=res.unreadable_rows,
                        warnings=[{"message": w + (WEB_ORDERS_TZ_ADVICE if c in _ORDERS_TZ_CODES else ""), "file": name}
                                  for w, c in zip(res.warnings, res.warning_codes, strict=True)],
                        source_tz=res.source_tz)


def _order_state(rows: list[Order]) -> tuple[bool, datetime, int]:
    """How far one upload's rows of one order got: terminal (filled, cancelled or
    rejected) beats working, then the latest time any row shows (placed, filled or
    cancelled), then the number of rows (a longer modify chain)."""
    terminal = any(o.status in ("filled", "cancelled", "rejected") or o.filled_ts is not None
                   or o.cancelled_ts is not None for o in rows)
    latest = max(t for o in rows for t in (o.placed_ts, o.filled_ts, o.cancelled_ts) if t is not None)
    return (terminal, latest, len(rows))


def merge_orders(batches: list[list[Order]]) -> list[Order]:
    """Upload batches (in upload order) -> one order history.

    A row with a Tradovate order id: per (account, order id), the rows of the one
    upload that shows the latest state of that order are kept (_order_state; a tie
    goes to the later upload), all of them, since an order's modify rows share its
    id. So a working order exported again once it filled or was cancelled is
    replaced by its final state, whichever upload came first, and never kept twice.
    A row without an order id: a row equal to one an earlier upload already holds is
    the same order exported again and is dropped; copies within one upload are kept
    (as engine ingest.dedupe treats fills)."""
    by_id: dict[tuple[str, str], list[tuple[int, Order]]] = {}
    seen: Counter[str] = Counter()
    out: list[Order] = []
    for i, batch in enumerate(batches):
        mine: Counter[str] = Counter()
        for o in batch:
            if o.order_id is not None:
                by_id.setdefault((o.account, o.order_id), []).append((i, o))
                continue
            key = o.model_dump_json()
            mine[key] += 1
            if mine[key] > seen[key]:
                out.append(o)
        for key, n in mine.items():
            seen[key] = max(seen[key], n)
    for rows in by_id.values():
        per_upload: dict[int, list[Order]] = {}
        for i, o in rows:
            per_upload.setdefault(i, []).append(o)
        best = max(per_upload, key=lambda i: (*_order_state(per_upload[i]), i))
        out.extend(per_upload[best])
    return sorted(out, key=lambda o: o.placed_ts)
