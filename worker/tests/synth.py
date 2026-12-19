"""Golden-like synthetic Tradovate fills for the cycle replay (plan Task 26). Made up:
one MES account, one contract per trade, two to three round trips a day with the
founder-like pattern (early trades of the day win more, later ones lose). Never real
trader data.

    uv run python tests/synth.py   # rewrites web/e2e/fixtures/cycle-{1,2}.csv and exits-{1,2}-*.csv

upload 1: the first 20 decisions (September 2026, before the plan is adopted);
upload 2: the next 100 (from 2026-09-21, after ADOPTED_AT).
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

ACCOUNT = "SYN-CYCLE-EVAL-7"
ADOPTED_AT = datetime(2026, 9, 15, 12, 0, tzinfo=UTC)  # between the two uploads
HEADER = ["_id", "_orderId", "_contractId", "_timestamp", "_tradeDate", "_action", "_qty", "_price",
          "_active", "_accountId", "Fill ID", "Order ID", "Timestamp", "Date", "Account", "B/S",
          "Quantity", "Price", "_priceFormat", "_priceFormatType", "_tickSize", "Contract", "Product",
          "Product Description", "commission"]
FIXTURES = Path(__file__).resolve().parents[2] / "web" / "e2e" / "fixtures"


def _weekdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _points(day_i: int, k: int) -> float:
    """Exit minus entry in points for the k-th trade (0-based) of day day_i."""
    if k == 0:
        return 6.0 if day_i % 3 else -3.0
    if k == 1:
        return 3.0 if day_i % 2 else -2.5
    return -4.0 if (day_i + k) % 4 else 2.0


def decisions_per_day(n: int, per_day: int, third_every: int = 0) -> list[int]:
    """Trades per day adding up to n: per_day a day, plus a third trade every
    `third_every`-th day (a broken 2-trade cap)."""
    out: list[int] = []
    i = 0
    while sum(out) < n:
        k = per_day + (1 if third_every and i % third_every == third_every - 1 else 0)
        out.append(min(k, n - sum(out)))
        i += 1
    return out


def tradovate_csv(start: date, per_day: list[int], first_id: int = 1, day_offset: int = 0) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(HEADER)
    fid = first_id
    for i, (day, n) in enumerate(zip(_weekdays(start, len(per_day)), per_day, strict=True)):
        for k in range(n):
            # 09:35 ET + 30 min per trade; September-November 2026 is EDT (UTC-4)
            entry = datetime(day.year, day.month, day.day, 13, 35, tzinfo=UTC) + timedelta(minutes=30 * k)
            price = 5000 + (fid % 40) * 0.25
            exit_price = price + _points(i + day_offset, k)
            for action, side, px, ts in ((0, "Buy", price, entry), (1, "Sell", exit_price, entry + timedelta(minutes=4))):
                w.writerow([fid, fid, 1, ts.strftime("%Y-%m-%d %H:%M:%S.000Z"), day.isoformat(), action, 1,
                            f"{px:.2f}", "true", 1, 10000 + fid, 20000 + fid, "", "", ACCOUNT, f" {side}", 1,
                            f"{px:.2f}", -2, 0, 0.25, "MESZ6", "MES", "Synthetic", 0.62])
                fid += 1
    return buf.getvalue()


def cycle_uploads() -> tuple[str, str]:
    """(upload 1: 20 decisions before ADOPTED_AT, upload 2: the next 100 after it)."""
    first = tradovate_csv(date(2026, 9, 1), decisions_per_day(20, 3))
    second = tradovate_csv(date(2026, 9, 21), decisions_per_day(100, 2, third_every=5), first_id=1000, day_offset=7)
    return first, second


# --- fills with an orders export (exit discipline) -------------------------------
#
# Every trade enters with a market buy and rests a protective stop (STOP_PTS below)
# and a target limit (TARGET_PTS above) at entry. It exits at the target, at the
# stop, or by hand (a market sell; both resting orders cancelled). The fills carry
# the orders' Order IDs, so the engine links each exit to its order. The orders CSV
# is in the real Tradovate Orders export layout (one row per order in its final
# state, times on the export's fixed UTC-5 clock, no cancel time, cells with a
# leading space), with made-up values.

EXIT_ACCOUNT = "SYN-EXIT-EVAL-9"
STOP_PTS, TARGET_PTS = 4.0, 6.0
ORDERS_HEADER = ["orderId", "Account", "Order ID", "B/S", "Contract", "Product", "Product Description", "avgPrice",
                 "filledQty", "Fill Time", "lastCommandId", "Status", "_priceFormat", "_priceFormatType",
                 "_tickSize", "spreadDefinitionId", "Version ID", "Timestamp", "Date", "Quantity", "Text", "Type",
                 "Limit Price", "Stop Price", "decimalLimit", "decimalStop", "Filled Qty", "Avg Fill Price",
                 "decimalFillAvg", "Venue", "Notional Value", "Currency"]
ORDERS_CLOCK = timezone(timedelta(hours=-5))  # the export's fixed UTC-5 clock


def orders_row(o: int, side: str, typ: str, status: str, placed: datetime, *, filled: datetime | None = None,
               fill_px: float | None = None, stop_px: float | None = None, limit_px: float | None = None,
               account: str = EXIT_ACCOUNT, contract: str = "MESZ6", text: str = "DOM", qty: int = 1) -> list:
    """One row of a Tradovate Orders export (ORDERS_HEADER), placed/filled given in any zone."""
    def clock(ts: datetime) -> str:
        return ts.astimezone(ORDERS_CLOCK).strftime("%m/%d/%Y %H:%M:%S")

    def px(v: float | None, fmt: str = "{:.2f}") -> str:
        return fmt.format(v) if v is not None else ""

    done = filled is not None
    day = placed.astimezone(ORDERS_CLOCK)
    return [o, account, o, f" {side}", contract, "MES", "Micro E-mini S&P 500", px(fill_px, "{}") if done else "",
            qty if done else "", clock(filled) if done else "", o, f" {status}", -2, 0, 0.25, "", o, clock(placed),
            f"{day.month}/{day.day}/{day:%y}", qty, text, f" {typ}", px(limit_px), px(stop_px),
            px(limit_px, "{}"), px(stop_px, "{}"), qty if done else "", px(fill_px) if done else "",
            px(fill_px, "{}") if done else "", "", f"{(fill_px or 0) * 5 * qty:,.2f}" if done else "", "USD"]


def _exit_kind(n: int, manual_every: int) -> str:
    """The n-th trade's (0-based) exit."""
    if n % manual_every == manual_every - 1:
        return "manual"
    return "target" if n % 2 == 0 else "stop"


def exits_csvs(start: date, per_day: list[int], first_id: int, manual_every: int) -> tuple[str, str]:
    """(fills CSV, orders CSV) for per_day trades a day from `start`."""
    fbuf, obuf = io.StringIO(), io.StringIO()
    fw, ow = csv.writer(fbuf, lineterminator="\n"), csv.writer(obuf, lineterminator="\n")
    fw.writerow(HEADER)
    ow.writerow(ORDERS_HEADER)
    fid, oid = first_id, 50000 + first_id * 4
    utc = "%Y-%m-%d %H:%M:%S.000Z"
    for i, (day, n) in enumerate(zip(_weekdays(start, len(per_day)), per_day, strict=True)):
        for k in range(n):
            entry = datetime(day.year, day.month, day.day, 13, 35, tzinfo=UTC) + timedelta(minutes=30 * k)
            out_ts = entry + timedelta(minutes=4)
            price = 5000 + (fid % 40) * 0.25
            stop, target = price - STOP_PTS, price + TARGET_PTS
            kind = _exit_kind((fid - first_id) // 2, manual_every)
            e_id, s_id, t_id, m_id = oid, oid + 1, oid + 2, oid + 3
            oid += 4
            exit_price = {"target": target, "stop": stop, "manual": price + (1.0 if k % 2 else -1.5)}[kind]
            exit_id = {"target": t_id, "stop": s_id, "manual": m_id}[kind]

            ow.writerow(orders_row(e_id, "Buy", "Market", "Filled", entry, filled=entry, fill_px=price))
            ow.writerow(orders_row(s_id, "Sell", "Stop", "Filled" if kind == "stop" else "Canceled", entry,
                                   filled=out_ts if kind == "stop" else None, fill_px=stop, stop_px=stop))
            ow.writerow(orders_row(t_id, "Sell", "Limit", "Filled" if kind == "target" else "Canceled", entry,
                                   filled=out_ts if kind == "target" else None, fill_px=target, limit_px=target))
            if kind == "manual":
                ow.writerow(orders_row(m_id, "Sell", "Market", "Filled", out_ts, filled=out_ts,
                                       fill_px=exit_price, text="Exit"))
            for action, side, px, ts, o in ((0, "Buy", price, entry, e_id), (1, "Sell", exit_price, out_ts, exit_id)):
                fw.writerow([fid, o, 1, ts.strftime(utc), day.isoformat(), action, 1, f"{px:.2f}", "true", 1,
                             10000 + fid, o, "", "", EXIT_ACCOUNT, f" {side}", 1, f"{px:.2f}", -2, 0, 0.25,
                             "MESZ6", "MES", "Synthetic", 0.62])
                fid += 1
    return fbuf.getvalue(), obuf.getvalue()


def exits_uploads() -> tuple[tuple[str, str], tuple[str, str]]:
    """((fills, orders) of upload 1: 20 decisions before ADOPTED_AT, every third exit
    by hand), ((fills, orders) of upload 2: 30 decisions after it, every fifth by hand)."""
    first = exits_csvs(date(2026, 9, 1), decisions_per_day(20, 2), first_id=1, manual_every=3)
    second = exits_csvs(date(2026, 9, 21), decisions_per_day(30, 2), first_id=1000, manual_every=5)
    return first, second


if __name__ == "__main__":
    a, b = cycle_uploads()
    (FIXTURES / "cycle-1.csv").write_text(a)
    (FIXTURES / "cycle-2.csv").write_text(b)
    (f1, o1), (f2, o2) = exits_uploads()
    (FIXTURES / "exits-1-fills.csv").write_text(f1)
    (FIXTURES / "exits-1-orders.csv").write_text(o1)
    (FIXTURES / "exits-2-fills.csv").write_text(f2)
    (FIXTURES / "exits-2-orders.csv").write_text(o2)
