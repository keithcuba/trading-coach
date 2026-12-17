"""Core data models. All money and prices are Decimal; timestamps are tz-aware ET."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

Outcome = Literal["win", "loss", "scratch"]
Direction = Literal["long", "short"]


class Fill(BaseModel):
    account: str
    symbol: str
    root: str
    expiry: str  # "YYYY-MM"
    side: Literal["B", "S"]
    qty: int
    price: Decimal
    ts: datetime  # tz-aware, America/New_York
    commission: Decimal | None = None
    fill_id: str | None = None
    order_id: str | None = None


class Leg(BaseModel):
    entry_ts: datetime
    exit_ts: datetime
    entry_price: Decimal
    exit_price: Decimal
    qty: int
    gross_usd: Decimal


class Trade(BaseModel):
    id: str
    account: str
    root: str
    expiry: str
    direction: Direction
    entry_ts: datetime
    exit_ts: datetime
    max_qty: int
    legs: list[Leg]
    gross_usd: Decimal
    costs_usd: Decimal
    net_usd: Decimal
    points_per_contract: Decimal
    trading_day: date
    outcome: Outcome | None = None
    added_to_loser: bool = False


class Decision(BaseModel):
    id: str
    trade_ids: list[str]
    accounts: list[str]
    root: str
    direction: Direction
    entry_ts: datetime
    exit_ts: datetime
    trading_day: date
    size: Decimal
    gross_usd: Decimal
    costs_usd: Decimal
    net_usd: Decimal
    points_per_contract: Decimal
    outcome: Outcome | None = None
    n_in_day: int
    added_to_loser: bool = False


class AccountInfo(BaseModel):
    account: str
    kind: Literal["sim", "eval", "funded", "live"]
    commission_per_side: Decimal | None = None
    drawdown_limit_usd: Decimal | None = None
    drawdown_type: Literal["eod", "intraday_trailing", "static"] | None = None
