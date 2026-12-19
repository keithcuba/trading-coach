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
    # Set by true_r.match_stops when an order history holds this position's protective
    # stop (spec 6): the stop price that sets R (the first stop in force at entry, or a
    # wider one it was later moved to), the planned risk in dollars
    # (|average entry - stop| x point value x max_qty) and r_true = net / planned risk.
    stop_price: Decimal | None = None
    planned_risk_usd: Decimal | None = None
    r_true: Decimal | None = None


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


OrderType = Literal["market", "limit", "stop", "stop_limit", "trailing_stop", "other"]
OrderStatus = Literal["working", "filled", "cancelled", "rejected", "other"]
STOP_TYPES: frozenset[str] = frozenset({"stop", "stop_limit", "trailing_stop"})


class Order(BaseModel):
    """One row of an order-history export (parsers.orders), the canonical form.

    A row is one stop price in force from `placed_ts`: a stop the trader moved shows
    up as another row (a cancel/replace order, or a modify row with the same
    order_id) placed when the new price took effect. `stop_price` is set for every
    stop type. Times are tz-aware ET.
    """

    account: str
    symbol: str
    root: str
    expiry: str  # "YYYY-MM"
    side: Literal["B", "S"]
    type: OrderType
    stop_price: Decimal | None = None
    status: OrderStatus | None = None
    placed_ts: datetime
    cancelled_ts: datetime | None = None
    filled_ts: datetime | None = None
    order_id: str | None = None


class AccountInfo(BaseModel):
    account: str
    kind: Literal["sim", "eval", "funded", "live"]
    commission_per_side: Decimal | None = None
    drawdown_limit_usd: Decimal | None = None
    drawdown_type: Literal["eod", "intraday_trailing", "static"] | None = None
