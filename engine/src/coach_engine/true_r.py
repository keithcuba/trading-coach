"""True R from order history (spec 6, Task 29b).

match_stops() finds each trade's protective stop in an order history: an order on
the same account and root, on the side opposite the position (a sell stop under a
long, a buy stop over a short), of a stop type (models.STOP_TYPES), not rejected,
and placed while the position was open: at or after the entry, before the exit. A
stop the trader moved shows up as another row placed later (models.Order), so the
last one placed before the exit is the stop that counts. One stop covers the whole
position, scale-ins included.

Planned risk = |average entry price - stop| x point value x max_qty, the same per
contract basis as 1R everywhere else (segments.r_multiple); r_true = net / planned
risk. A last stop at or through the average entry (moved to break-even or into
profit) leaves no risk to measure: the trade stays unmatched.

order_stop_r() lifts that to the R the rest of the engine uses. Scope is the root,
because 1R is set per root (result._root_r): when at least MATCH_SHARE of a root's
trades (decisions' trades: sim accounts are left out) matched, that root's R source
becomes "order_stop", each decision with a matched trade is measured against its
own planned risk per contract (the mean over its matched copies), and the root's 1R
(meta.r.<root>.usd, used for its unmatched decisions) is the median of those.
Below MATCH_SHARE the root keeps its existing source.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from statistics import median

from coach_engine.contracts import CONTRACT_SPECS
from coach_engine.models import STOP_TYPES, Decision, Order, Trade

MATCH_SHARE = Decimal("0.8")


def _avg_entry(t: Trade) -> Decimal:
    qty = sum(leg.qty for leg in t.legs)
    return sum((leg.entry_price * leg.qty for leg in t.legs), Decimal(0)) / qty


def _protective(t: Trade, orders: Sequence[Order]) -> Order | None:
    """The last stop placed while t was open, on t's account and root, opposite side."""
    side = "S" if t.direction == "long" else "B"
    found = [o for o in orders
             if o.account == t.account and o.root == t.root and o.side == side
             and o.type in STOP_TYPES and o.status != "rejected" and o.stop_price is not None
             and t.entry_ts <= o.placed_ts < t.exit_ts]
    return max(found, key=lambda o: o.placed_ts) if found else None


def match_stops(trades: Sequence[Trade], orders: Sequence[Order]) -> list[Trade]:
    """Copies of trades, in order, with stop_price / planned_risk_usd / r_true set
    where a protective stop matched (see the module docstring)."""
    by_key: dict[tuple[str, str], list[Order]] = defaultdict(list)
    for o in orders:
        by_key[(o.account, o.root)].append(o)
    out: list[Trade] = []
    for t in trades:
        o = _protective(t, by_key.get((t.account, t.root), []))
        if o is None or o.stop_price is None:
            out.append(t)
            continue
        sign = 1 if t.direction == "long" else -1
        per_contract = (_avg_entry(t) - o.stop_price) * sign * CONTRACT_SPECS[t.root].point_value
        if per_contract <= 0:
            out.append(t)
            continue
        risk = per_contract * t.max_qty
        out.append(t.model_copy(update={"stop_price": o.stop_price, "planned_risk_usd": risk,
                                        "r_true": t.net_usd / risk}))
    return out


@dataclass
class RootStops:
    n_trades: int = 0
    n_matched: int = 0
    by_decision: dict[str, Decimal] = field(default_factory=dict)  # decision id -> risk per contract

    @property
    def qualifies(self) -> bool:
        return self.n_trades > 0 and Decimal(self.n_matched) >= MATCH_SHARE * self.n_trades

    @property
    def root_r(self) -> Decimal:
        """Median planned risk per contract over the root's matched decisions."""
        return Decimal(median(self.by_decision.values()))


def order_stop_r(ds: Sequence[Decision], trades: Sequence[Trade]) -> dict[str, RootStops]:
    """Per root: how many of its decisions' trades matched a stop, and each matched
    decision's planned risk per contract."""
    by_id = {t.id: t for t in trades}
    out: dict[str, RootStops] = {}
    for d in ds:
        rs = out.setdefault(d.root, RootStops())
        mine = [by_id[i] for i in d.trade_ids]
        matched = [t for t in mine if t.planned_risk_usd is not None]
        rs.n_trades += len(mine)
        rs.n_matched += len(matched)
        if matched:
            per_contract = [t.planned_risk_usd / t.max_qty for t in matched
                            if t.planned_risk_usd is not None]
            rs.by_decision[d.id] = sum(per_contract, Decimal(0)) / len(per_contract)
    return out
