"""True R from order history (spec 6, Task 29b).

match_stops() finds each trade's protective stop in an order history. A candidate is
an order on the trade's account, root and contract month, on the side opposite the
position (a sell stop under a long, a buy stop over a short), of a stop type
(models.STOP_TYPES), not rejected, with a stop price. Each order row is one stop
price in force from its placed_ts until it was cancelled, filled, or superseded by a
later row of the same order_id (a modify); a stop moved by cancel/replace is a new
order placed when the old one was cancelled.

1R is the first protective stop in force at entry (review ruling I3):
- a stop working at entry: placed at or before the entry, after the previous trade on
  that account and root exited (so not an earlier position's stop), and not cancelled
  or filled by the entry. This is how a bracket/OSO stop shows up: it is placed with
  the entry order, ms (market) or minutes (resting limit) before the fill (ruling I2).
  Of several stops working at entry, one still working at the exit wins over one
  pulled before it (M3): a stop counts as still working if it lasted until the exit
  (within SLACK: an OCO cancels just after the exit fill) or was replaced, within SLACK
  of its end, by a stop that did. Then the one placed nearest the entry.
- else the first stop placed after the entry (before the exit), even if it was later
  pulled or replaced: a tighter stop placed later is a tightening, whatever the gap.
Order files often stamp whole seconds while fills carry ms: a whole-second stop stamped
in the same second as both the previous exit and this entry counts as placed after
that exit (a sub-second re-entry). A stop stamped in an earlier second, or with a
sub-second stamp before the previous exit, is still the previous position's.
A stop later widened beyond that initial distance overrides it: R is the widest
distance of the stops placed while the position was open that were still working at
the exit (the protective chain). Tightening or trailing never changes R, so a trade
trailed to break-even or into profit keeps its original R. A stop widened and then
pulled with no replacement still working at the exit does not widen R (a known choice:
it filters a fat-fingered stop cancelled at once; a trader who widened and then went
naked carried more risk than R shows). A stop pulled outright still sets R when it was
the initial stop.

Unknown end (a cancelled order with no cancel time, as every cancelled row of a
Tradovate Orders export is; or a filled one with no fill time): it may have been
pulled at any moment, so it is taken as in force from its placement (it can be the
stop working at entry, or the first stop placed after it), but never as still working
at the exit, so it can't win the M3 preference or widen R. Placed before the entry, it
counts as working at entry only within the bracket window, SLACK before it (a bracket
stop sent with the entry order; whole-second stamps can read up to a second early):
one placed and pulled earlier (a cancelled stop entry order, a stale stop from before
the fills begin) may have been gone long before the entry, so it is ignored. That errs toward the
smaller, earlier R only where the history says nothing more; it never makes R larger
than a stop seen to be in force. A row marked modified (the export shows only the
order's final state after modifies it doesn't list) never sets R: its stop price is
where the stop ended, not where it started; the trade stays unmatched instead.

Known limitations:
- A flip (long to short in one fill) never matches a bracket placed with the flip
  order: the previous trade's exit equals the new entry, so the bracket reads as placed
  before it. The trade is left unmatched (coverage loss, not a wrong R).
- Scale-ins and multi-bracket ATMs are approximate: one stop covers the whole position,
  measured from the average entry x max_qty. Averaging down with a per-leg bracket
  further out reads as a widening, and an ATM with differing stops takes the surviving
  one. Both err toward a larger R (a smaller |r_true|).

Planned risk = |average entry price - stop| x point value x max_qty, the same per
contract basis as 1R everywhere else (segments.r_multiple); r_true = net / planned
risk. An initial stop at or through the average entry, never widened past it, leaves
no risk to measure: the trade stays unmatched.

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
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from statistics import median

from coach_engine.contracts import CONTRACT_SPECS
from coach_engine.models import STOP_TYPES, Decision, Order, Trade

MATCH_SHARE = Decimal("0.8")
SLACK = timedelta(seconds=2)  # an OCO cancel just after the exit; a cancel/replace gap;
# the bracket window for an unknown-end stop placed before the entry


def _usable(o: Order) -> bool:
    return o.type in STOP_TYPES and o.status != "rejected" and o.stop_price is not None


def has_usable_stop(orders: Sequence[Order]) -> bool:
    """Whether an order history holds any stop order match_stops could use."""
    return any(_usable(o) for o in orders)


@dataclass(frozen=True)
class _Row:
    order: Order
    end: datetime | None  # when this stop price stopped being in force; None: not known

    @property
    def ended_unseen(self) -> bool:
        """Cancelled or filled, at a time the history doesn't give (a Tradovate Orders
        export has no cancel time): see the module docstring's unknown-end rule."""
        return self.end is None and self.order.status in ("cancelled", "filled")

    @property
    def placed(self) -> datetime:
        return self.order.placed_ts


def _rows(orders: Sequence[Order]) -> list[_Row]:
    """Usable stop rows with their end: cancel, fill, or the next row of the same order."""
    nxt: dict[int, datetime] = {}
    by_id: dict[tuple[str, str], list[Order]] = defaultdict(list)
    for o in orders:
        if o.order_id is not None:
            by_id[(o.account, o.order_id)].append(o)
    for chain in by_id.values():
        chain.sort(key=lambda o: o.placed_ts)
        for a, b in pairwise(chain):
            nxt[id(a)] = b.placed_ts
    out = []
    for o in orders:
        if not _usable(o):
            continue
        ends = [x for x in (o.cancelled_ts, o.filled_ts, nxt.get(id(o))) if x is not None]
        out.append(_Row(o, min(ends) if ends else None))
    return out


def _avg_entry(t: Trade) -> Decimal:
    qty = sum(leg.qty for leg in t.legs)
    return sum((leg.entry_price * leg.qty for leg in t.legs), Decimal(0)) / qty


def _distance(t: Trade, r: _Row) -> Decimal:
    """Points from t's average entry to r's stop, positive on the losing side."""
    assert r.order.stop_price is not None
    sign = 1 if t.direction == "long" else -1
    return (_avg_entry(t) - r.order.stop_price) * sign


def _after_prev_exit(placed: datetime, prev_exit: datetime | None, entry: datetime) -> bool:
    """Whether a stop placed at `placed` is after the previous trade's exit (ruling I2).
    A whole-second order stamp in the same clock second as both the previous exit and
    this entry counts as after: the order file truncated a sub-second re-entry's time."""
    if prev_exit is None or placed > prev_exit:
        return True
    second = prev_exit.replace(microsecond=0)
    return placed.microsecond == 0 and placed == second == entry.replace(microsecond=0)


def _protective(t: Trade, rows: Sequence[_Row], prev_exit: datetime | None) -> _Row | None:
    """The stop that sets t's R (see the module docstring), or None."""
    side = "S" if t.direction == "long" else "B"
    mine = [r for r in rows
            if r.order.account == t.account and r.order.root == t.root
            and r.order.expiry == t.expiry and r.order.side == side and r.placed < t.exit_ts]
    carried: dict[int, bool] = {}

    def to_exit(r: _Row) -> bool:
        if id(r) not in carried:
            carried[id(r)] = False  # guards a cycle of same-time rows
            end = r.end
            if end is None:
                carried[id(r)] = not r.ended_unseen  # working (or no status): still in force
            else:
                carried[id(r)] = end >= t.exit_ts - SLACK or any(
                    abs(n.placed - end) <= SLACK and n.placed > r.placed and to_exit(n) for n in mine)
        return carried[id(r)]

    at_entry = [r for r in mine if r.placed <= t.entry_ts
                and _after_prev_exit(r.placed, prev_exit, t.entry_ts)
                and (r.end > t.entry_ts if r.end is not None
                     else not r.ended_unseen or t.entry_ts - r.placed <= SLACK)]
    opened = [r for r in mine if t.entry_ts < r.placed]
    if at_entry:  # in force together: prefer one still working at the exit (M3)
        initial = min(at_entry, key=lambda r: (not to_exit(r), abs(r.placed - t.entry_ts)))
    elif opened:  # the first stop placed after entry, even if later pulled or replaced
        initial = min(opened, key=lambda r: (r.placed, not to_exit(r)))
    else:
        return None
    widened = [r for r in opened if to_exit(r) and _distance(t, r) > _distance(t, initial)]
    return max(widened, key=lambda r: (_distance(t, r), r.placed)) if widened else initial


def match_stops(trades: Sequence[Trade], orders: Sequence[Order]) -> list[Trade]:
    """Copies of trades, in order, with stop_price / planned_risk_usd / r_true set
    where a protective stop matched (see the module docstring)."""
    by_key: dict[tuple[str, str], list[_Row]] = defaultdict(list)
    for r in _rows(orders):
        by_key[(r.order.account, r.order.root)].append(r)
    exits: dict[tuple[str, str], list[datetime]] = defaultdict(list)
    for t in trades:
        exits[(t.account, t.root)].append(t.exit_ts)
    out: list[Trade] = []
    for t in trades:
        key = (t.account, t.root)
        prev = max((x for x in exits[key] if x <= t.entry_ts), default=None)
        r = _protective(t, by_key.get(key, []), prev)
        if r is None or r.order.stop_price is None or r.order.modified:
            out.append(t)
            continue
        per_contract = _distance(t, r) * CONTRACT_SPECS[t.root].point_value
        if per_contract <= 0:
            out.append(t)
            continue
        risk = per_contract * t.max_qty
        out.append(t.model_copy(update={"stop_price": r.order.stop_price, "planned_risk_usd": risk,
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
