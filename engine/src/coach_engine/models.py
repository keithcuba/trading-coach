"""Core data models. All money and prices are Decimal; timestamps are tz-aware ET."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

Outcome = Literal["win", "loss", "scratch"]
ExitKind = Literal["plan", "manual", "mixed"]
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
    # Set by exits.classify_exits when an order history is given: how the position was
    # closed. "plan": every exit contract was filled by a protective stop or a resting
    # profit-side limit (a target); "manual": none was; "mixed": some of each. None: no
    # order history, or an exit fill whose order isn't in it. exit_plan_share: the
    # share of exit contracts filled at the stop or the target.
    exit_kind: ExitKind | None = None
    exit_plan_share: Decimal | None = None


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
    # From its trades' exit_kind (exits.decision_exit_kind): None unless every copy is classified.
    exit_kind: ExitKind | None = None


OrderType = Literal["market", "limit", "stop", "stop_limit", "trailing_stop", "other"]
OrderStatus = Literal["working", "filled", "cancelled", "rejected", "other"]
STOP_TYPES: frozenset[str] = frozenset({"stop", "stop_limit", "trailing_stop"})


class Order(BaseModel):
    """One row of an order-history export (parsers.orders), the canonical form.

    A row is one stop price in force from `placed_ts`. In a history with modify rows a
    stop the trader moved shows up as another row (a cancel/replace order, or a modify
    row with the same order_id) placed when the new price took effect; a Tradovate
    Orders export lists each order once, in its final state, so there only a
    cancel/replace shows (a modify is at most flagged by `modified`). `stop_price` is
    set for every stop type. Times are tz-aware ET. cancelled_ts None on a cancelled
    order means its cancel time is unknown (a Tradovate Orders export has no
    cancel-time column): true_r then never counts it as working at the exit, and
    counts it as working at entry only if placed within the bracket window of it.
    """

    account: str
    symbol: str
    root: str
    expiry: str  # "YYYY-MM"
    side: Literal["B", "S"]
    type: OrderType
    stop_price: Decimal | None = None
    limit_price: Decimal | None = None
    status: OrderStatus | None = None
    placed_ts: datetime
    cancelled_ts: datetime | None = None
    filled_ts: datetime | None = None
    order_id: str | None = None
    # True: the row is the order's final state after modifies the export does not list
    # (a Tradovate Orders row whose lastCommandId is not its own id), so stop_price is
    # where the stop ended, not where it started (true_r does not take R from it).
    modified: bool = False


class AccountInfo(BaseModel):
    account: str
    kind: Literal["sim", "eval", "funded", "live"]
    commission_per_side: Decimal | None = None
    drawdown_limit_usd: Decimal | None = None
    drawdown_type: Literal["eod", "intraday_trailing", "static"] | None = None
