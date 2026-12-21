"""coach-engine command line.

    coach-engine analyze <csv...> [--platform mapped|auto|<name>] [--map map.json] [--tz <IANA>]
        [--commission <usd/side> | --commission ACC=<usd/side> ...]
        [--account-kind ACC=eval ...] [--stated-stop-pts 5 | --stated-stop-pts MES=5 ...]
        [--level-hint new|experienced] [--orders ORDERS.csv [--orders-map omap.json] [--orders-tz <IANA>]]
        [-o result.json]
    coach-engine report RESULT_JSON [--context C] [--previous R] [--model M] [--out PATH]
        (see coach_engine.report_cli)
    coach-engine compare RESULT_JSON [--model M ...] [--runs N] [--out golden/model_choice.md]
        (see coach_engine.compare)

--platform mapped (the default) needs --map and --tz. A named platform parser
(e.g. tradovate) or `auto` (pick each file's parser from its header) needs
neither; --tz defaults to the parser's own time zone, and a parser whose file
states its zone (tradovate: UTC timestamps) ignores it.

--orders adds an order-history export: each trade's protective stop is matched for
true R (true_r) and its exits classified (exits). A Tradovate Orders export,
recognised by its header, needs no map (parsers.orders.parse_tradovate_orders): its
times are read in --orders-tz when given, else in the zone its filled orders'
offsets from their fills give (by order id); if the fills join but fit no zone, the
orders are left out with a warning; with no fill to join, fixed UTC-5. Any other export needs
--orders-map (a column map) and --orders-tz (default --tz).

Files are parsed in order and deduped into one history. The full EngineResult
JSON goes to -o, or to stdout. Bad input exits with status 1 and a one-line
message on stderr; so do argparse usage errors (exit 2 is `report`'s "held").
"""

from __future__ import annotations

import argparse
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import get_args
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError

from coach_engine import compare, report_cli
from coach_engine.contracts import CONTRACT_SPECS
from coach_engine.ingest import dedupe
from coach_engine.models import AccountInfo, Fill, Order
from coach_engine.parsers.base import PARSERS, ColumnMap, ParseResult, detect
from coach_engine.parsers.mapped import parse_mapped
from coach_engine.parsers.orders import (
    OrderColumnMap,
    is_tradovate_orders,
    parse_orders,
    parse_tradovate_orders,
)
from coach_engine.result import WarningItem, analyze

ACCOUNT_KINDS: tuple[str, ...] = get_args(AccountInfo.model_fields["kind"].annotation)


class InputError(Exception):
    """Bad user input: reported as one line, exit status 1."""


def _decimal(text: str, what: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise InputError(f"bad {what}: {text!r} is not a number") from None
    if not value.is_finite() or value < 0:
        raise InputError(f"bad {what}: {text!r} must be a finite number >= 0")
    return value


def _pairs(items: list[str], what: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items:
        name, sep, value = item.rpartition("=")
        if not sep or not name.strip() or not value.strip():
            raise InputError(f"bad {what}: {item!r}, expected NAME=VALUE")
        out[name.strip()] = value.strip()
    return out


def _per_name_or_all(items: list[str], what: str) -> tuple[Decimal | None, dict[str, Decimal]]:
    """`--x 5` sets a default for every name; `--x NAME=5` sets one name."""
    default: Decimal | None = None
    named: list[str] = []
    for item in items:
        if "=" in item:
            named.append(item)
        else:
            default = _decimal(item, what)
    return default, {k: _decimal(v, what) for k, v in _pairs(named, what).items()}


def _parse_files(paths: list[Path], platform: str, map_path: Path | None,
                 tz: str | None) -> tuple[list[Fill], list[WarningItem]]:
    if platform == "mapped":
        if map_path is None:
            raise InputError("--map is required with --platform mapped")
        if tz is None:
            raise InputError("--tz is required with --platform mapped")
        mapped_tz = tz
        try:
            cmap = ColumnMap.model_validate_json(map_path.read_text(encoding="utf-8"))
        except OSError as e:
            raise InputError(f"cannot read map file {map_path}: {e.strerror}") from None
        except UnicodeDecodeError:
            raise InputError(f"bad map file {map_path}: not UTF-8 text") from None
        except ValidationError as e:
            raise InputError(f"bad map file {map_path}: {e.errors()[0]['msg']}") from None

        def parse(p: Path) -> ParseResult:
            return parse_mapped(p, cmap, mapped_tz)
    elif platform == "auto":
        def parse(p: Path) -> ParseResult:
            found = detect(p)
            if found is None:
                raise InputError(f"{p}: no platform parser recognises this file's header;"
                                 " use --platform mapped with --map")
            return found.parse(p, tz or found.default_tz)
    else:
        parser = next((p for p in PARSERS if p.name == platform), None)
        if parser is None:
            known = ", ".join(["mapped", "auto", *(p.name for p in PARSERS)])
            raise InputError(f"unknown platform {platform!r} (known: {known})")

        def parse(p: Path) -> ParseResult:
            return parser.parse(p, tz or parser.default_tz)

    fills: list[Fill] = []
    warnings: list[WarningItem] = []
    for path in paths:
        if not path.is_file():
            raise InputError(f"file not found: {path}")
        try:
            res = parse(path)
        except (OSError, UnicodeDecodeError) as e:
            raise InputError(f"cannot read {path}: {e}") from None
        except ValueError as e:
            raise InputError(f"{path}: {e}") from None
        warnings += [WarningItem(message=w, file=path.name) for w in res.warnings]
        fills, dropped = dedupe(fills, res.fills)
        if dropped:
            warnings.append(WarningItem(
                message=f"{dropped} duplicate fill(s) already loaded from an earlier file were skipped.",
                file=path.name))
    if not fills:
        raise InputError("no readable fills in the input")
    return fills, warnings


def _check_tz(tz: str | None) -> None:
    try:
        if tz is not None:
            ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise InputError(f"unknown time zone {tz!r} (use an IANA name such as America/New_York)") from None


# CLI advice appended to the engine's neutral order warnings, by warning code
_ORDERS_TZ_HINTS = {
    "orders_dropped": " Pass the order file's time zone (--orders-tz) to use them.",
    "tz_defaulted": " Pass the order file's time zone (--orders-tz) if that is wrong.",
    "dst_caveat": " Pass the order file's time zone (--orders-tz) to be sure.",
}


def _parse_orders(args: argparse.Namespace, fills: list) -> tuple[list[Order] | None, list[WarningItem]]:
    """The order history named by --orders, or None without one."""
    if args.orders is None:
        if args.orders_map or args.orders_tz:
            raise InputError("--orders-map and --orders-tz need --orders")
        return None, []
    path = Path(args.orders)
    if not path.is_file():
        raise InputError(f"file not found: {path}")
    try:
        tradovate = args.orders_map is None and is_tradovate_orders(path)
    except (OSError, UnicodeDecodeError) as e:
        raise InputError(f"cannot read {path}: {e}") from None
    if tradovate:
        try:
            res = parse_tradovate_orders(path, args.orders_tz, fills)
        except (OSError, UnicodeDecodeError) as e:
            raise InputError(f"cannot read {path}: {e}") from None
        except ValueError as e:
            raise InputError(f"{path}: {e}") from None
        return res.orders, [WarningItem(message=w + _ORDERS_TZ_HINTS.get(c, ""), file=path.name)
                            for w, c in zip(res.warnings, res.warning_codes, strict=True)]
    if args.orders_map is None:
        raise InputError("--orders-map is required with --orders (not a Tradovate Orders export)")
    map_path = Path(args.orders_map)
    try:
        cmap = OrderColumnMap.model_validate_json(map_path.read_text(encoding="utf-8"))
    except OSError as e:
        raise InputError(f"cannot read orders map file {map_path}: {e.strerror}") from None
    except UnicodeDecodeError:
        raise InputError(f"bad orders map file {map_path}: not UTF-8 text") from None
    except ValidationError as e:
        raise InputError(f"bad orders map file {map_path}: {e.errors()[0]['msg']}") from None
    tz = args.orders_tz or args.tz
    if tz is None:
        raise InputError("--orders-tz (or --tz) is required with --orders")
    try:
        res = parse_orders(path, cmap, tz)
    except (OSError, UnicodeDecodeError) as e:
        raise InputError(f"cannot read {path}: {e}") from None
    except ValueError as e:
        raise InputError(f"{path}: {e}") from None
    return res.orders, [WarningItem(message=w, file=path.name) for w in res.warnings]


def _positive(text: str | None, flag: str) -> Decimal | None:
    if text is None:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise InputError(f"bad {flag}: {text!r} is not a number") from None
    if not value.is_finite() or value <= 0:
        raise InputError(f"bad {flag}: must be above 0")
    return value


def _analyze(args: argparse.Namespace) -> str:
    _check_tz(args.tz)
    _check_tz(args.orders_tz)

    kinds = _pairs(args.account_kind, "account kind")
    for name, kind in kinds.items():
        if kind not in ACCOUNT_KINDS:
            raise InputError(f"bad account kind for {name}: {kind!r} (use one of {', '.join(ACCOUNT_KINDS)})")
    commission_default, commission_named = _per_name_or_all(args.commission, "commission")
    stop_default, stop_named = _per_name_or_all(args.stated_stop_pts, "stated stop")
    for root, pts in stop_named.items():
        if root not in CONTRACT_SPECS:
            raise InputError(f"bad stated stop: unknown root {root!r}")
        if pts <= 0:
            raise InputError(f"bad stated stop for {root}: must be above 0")
    if stop_default is not None and stop_default <= 0:
        raise InputError("bad stated stop: must be above 0")
    risk_usd = _positive(args.risk_usd, "--risk-usd")
    reward_r = _positive(args.reward_r, "--reward-r")

    fills, warnings = _parse_files([Path(p) for p in args.csv], args.platform,
                                   Path(args.map) if args.map else None, args.tz)
    orders, order_warnings = _parse_orders(args, fills)
    warnings += order_warnings
    names = sorted({f.account for f in fills})
    for flag, given in (("--account-kind", kinds), ("--commission", commission_named)):
        unknown = sorted(set(given) - set(names))
        if unknown:
            raise InputError(f"{flag} names account(s) not in the files: {', '.join(unknown)}")
    roots = {f.root for f in fills}
    untraded = sorted(set(stop_named) - roots)
    if untraded:
        raise InputError(f"--stated-stop-pts names root(s) not traded in the files: {', '.join(untraded)}"
                         f" (traded: {', '.join(sorted(roots))})")
    accounts = {a: AccountInfo(account=a, kind=kinds.get(a, "live")) for a in names}
    commission = {a: commission_named.get(a, commission_default) for a in names}
    commission = {a: v for a, v in commission.items() if v is not None}
    stops = {r: stop_named.get(r, stop_default) for r in roots}
    stops = {r: v for r, v in stops.items() if v is not None}

    try:
        result = analyze(fills, accounts, stated_stop_pts=stops or None, level_hint=args.level_hint,
                         commission_per_side=commission or None, input_warnings=warnings,
                         orders=orders, risk_per_trade_usd=risk_usd, reward_r=reward_r)
    except ValueError as e:
        raise InputError(str(e)) from None
    return result.to_json()


class _Parser(argparse.ArgumentParser):
    """Usage errors exit 1, like bad input (2 means a held report)."""

    def error(self, message: str):  # type: ignore[override]
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def build_parser() -> argparse.ArgumentParser:
    ap = _Parser(prog="coach-engine", description="Trading coach stats engine")
    sub = ap.add_subparsers(dest="command", required=True, parser_class=_Parser)
    a = sub.add_parser("analyze", help="fills CSV(s) -> EngineResult JSON")
    a.add_argument("csv", nargs="+", help="fills export(s), parsed then deduped in order")
    a.add_argument("--platform", default="mapped",
                   help="'mapped' (column map, the default), 'auto' (detect from the header)"
                        f" or a platform parser: {', '.join(p.name for p in PARSERS)}")
    a.add_argument("--map", help="column map JSON (required for --platform mapped)")
    a.add_argument("--tz", help="IANA time zone of the file's timestamps (required for --platform"
                                " mapped; platform parsers default to their own)")
    a.add_argument("--commission", action="append", default=[], metavar="USD|ACC=USD",
                   help="commission per side per contract, for fills without one; repeatable")
    a.add_argument("--account-kind", action="append", default=[], metavar="ACC=KIND",
                   help=f"account kind ({', '.join(ACCOUNT_KINDS)}); default live; repeatable")
    a.add_argument("--stated-stop-pts", action="append", default=[], metavar="PTS|ROOT=PTS",
                   help="intended stop in points, defines 1R; repeatable")
    a.add_argument("--risk-usd", metavar="USD",
                   help="intended risk per trade in dollars, whatever the size; defines 1R ahead of"
                        " --stated-stop-pts")
    a.add_argument("--reward-r", metavar="R", help="intended target as a multiple of 1R (2 = 2R)")
    a.add_argument("--level-hint", choices=["new", "experienced"])
    a.add_argument("--orders", metavar="ORDERS.csv",
                   help="order-history export: matches each trade's protective stop for true R")
    a.add_argument("--orders-map", help="order column map JSON (required with --orders unless"
                                      " it is a Tradovate Orders export)")
    a.add_argument("--orders-tz", help="IANA time zone of the order file's times (default --tz;"
                                     " a Tradovate Orders export: found from the fills, else UTC-5)")
    a.add_argument("-o", "--output", help="write the JSON here instead of stdout")
    report_cli.add_parser(sub)
    compare.add_parser(sub)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command != "analyze":
        return args.func(args)
    try:
        text = _analyze(args)
        if args.output:
            Path(args.output).write_text(text + "\n", encoding="utf-8")
        else:
            sys.stdout.write(text + "\n")
    except InputError as e:
        print(f"coach-engine: error: {e}", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"coach-engine: error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
