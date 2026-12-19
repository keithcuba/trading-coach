"""Golden-like synthetic Tradovate fills for the cycle replay (plan Task 26). Made up:
one MES account, one contract per trade, two to three round trips a day with the
founder-like pattern (early trades of the day win more, later ones lose). Never real
trader data.

    uv run python tests/synth.py   # rewrites web/e2e/fixtures/cycle-{1,2}.csv

upload 1: the first 20 decisions (September 2026, before the plan is adopted);
upload 2: the next 100 (from 2026-09-21, after ADOPTED_AT).
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, date, datetime, timedelta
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


if __name__ == "__main__":
    a, b = cycle_uploads()
    (FIXTURES / "cycle-1.csv").write_text(a)
    (FIXTURES / "cycle-2.csv").write_text(b)
