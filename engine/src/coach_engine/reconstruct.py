"""Rebuild trades (flat to flat) from fills, using FIFO lots per (account, root, expiry)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel

from .classify import classify
from .contracts import CONTRACT_SPECS
from .models import Direction, Fill, Leg, Trade
from .timeutil import trading_day


class OpenPosition(BaseModel):
    account: str
    root: str
    expiry: str
    qty: int  # signed: + long, - short
    since_ts: datetime


@dataclass
class _Lot:
    qty: int
    price: Decimal
    ts: datetime


@dataclass
class _State:
    lots: list[_Lot] = field(default_factory=list)
    direction: Direction | None = None
    entry_ts: datetime | None = None
    legs: list[Leg] = field(default_factory=list)
    costs: Decimal = Decimal(0)
    max_qty: int = 0
    added_to_loser: bool = False

    @property
    def qty(self) -> int:
        return sum(lot.qty for lot in self.lots)


def _fill_cost(f: Fill, per_side: dict[str, Decimal]) -> Decimal:
    """The fill's cost: its own commission, else the account's per-side rate x qty.

    A cost is never negative: with one, |gross| <= costs could never hold and
    net = gross - costs would add the fees back, so every result would be wrong.
    """
    if f.commission is not None:
        cost = f.commission
    elif f.account not in per_side:
        raise KeyError(
            f"No commission in fill and no commission_per_side set for account {f.account!r}"
        )
    else:
        cost = per_side[f.account] * f.qty
    if cost < 0:
        raise ValueError(f"negative cost {cost} on a fill at {f.ts.isoformat()}: costs must be >= 0")
    return cost


def build_trades(
    fills: list[Fill], commission_per_side: dict[str, Decimal]
) -> tuple[list[Trade], list[OpenPosition]]:
    ordered = sorted(fills, key=lambda f: f.ts)  # stable: ties keep input order
    states: dict[tuple[str, str, str], _State] = {}
    trades: list[Trade] = []
    id_counts: dict[str, int] = {}

    def finish(key: tuple[str, str, str], st: _State, exit_ts: datetime) -> None:
        account, root, expiry = key
        assert st.direction is not None and st.entry_ts is not None
        gross = sum((leg.gross_usd for leg in st.legs), Decimal(0))
        pts = sum(
            (
                (leg.exit_price - leg.entry_price)
                * (1 if st.direction == "long" else -1)
                * leg.qty
                for leg in st.legs
            ),
            Decimal(0),
        )
        prefix = f"{account}|{root}|{expiry}|{st.entry_ts.isoformat()}"
        n = id_counts.get(prefix, 0)
        id_counts[prefix] = n + 1
        t = Trade(
            id=f"{prefix}|{n}",
            account=account,
            root=root,
            expiry=expiry,
            direction=st.direction,
            entry_ts=st.entry_ts,
            exit_ts=exit_ts,
            max_qty=st.max_qty,
            legs=st.legs,
            gross_usd=gross,
            costs_usd=st.costs,
            net_usd=gross - st.costs,
            points_per_contract=pts / st.max_qty,
            trading_day=trading_day(st.entry_ts),
            added_to_loser=st.added_to_loser,
        )
        t.outcome = classify(t)
        trades.append(t)

    for f in ordered:
        if f.qty <= 0:
            raise ValueError(f"fill qty must be positive: {f!r}")
        key = (f.account, f.root, f.expiry)
        st = states.setdefault(key, _State())
        pv = CONTRACT_SPECS[f.root].point_value
        sign = 1 if f.side == "B" else -1
        total_cost = _fill_cost(f, commission_per_side)

        remaining = f.qty
        cur = st.qty if st.direction != "short" else -st.qty  # signed position before this fill
        if cur != 0 and (cur > 0) != (sign > 0):
            # Closing part (FIFO against existing lots).
            close_qty = min(remaining, abs(cur))
            st.costs += total_cost * close_qty / f.qty
            direction_sign = 1 if st.direction == "long" else -1
            need = close_qty
            while need > 0:
                lot = st.lots[0]
                take = min(need, lot.qty)
                gross = (f.price - lot.price) * take * pv * direction_sign
                st.legs.append(
                    Leg(
                        entry_ts=lot.ts,
                        exit_ts=f.ts,
                        entry_price=lot.price,
                        exit_price=f.price,
                        qty=take,
                        gross_usd=gross,
                    )
                )
                lot.qty -= take
                need -= take
                if lot.qty == 0:
                    st.lots.pop(0)
            remaining -= close_qty
            if not st.lots:
                finish(key, st, f.ts)
                st = states[key] = _State()
        if remaining > 0:
            open_cost = total_cost * remaining / f.qty
            if st.direction is None:
                st.direction = "long" if sign > 0 else "short"
                st.entry_ts = f.ts
            else:
                held = st.qty
                avg = sum((lot.price * lot.qty for lot in st.lots), Decimal(0)) / held
                # Adding while underwater: long below the average, short above it.
                worse = f.price < avg if st.direction == "long" else f.price > avg
                if worse:
                    st.added_to_loser = True
            st.costs += open_cost
            st.lots.append(_Lot(remaining, f.price, f.ts))
            st.max_qty = max(st.max_qty, st.qty)

    open_positions = [
        OpenPosition(
            account=k[0],
            root=k[1],
            expiry=k[2],
            qty=st.qty if st.direction == "long" else -st.qty,
            since_ts=st.entry_ts,
        )
        for k, st in states.items()
        if st.lots and st.entry_ts is not None
    ]
    trades.sort(key=lambda t: (t.entry_ts, t.id))
    return trades, open_positions
