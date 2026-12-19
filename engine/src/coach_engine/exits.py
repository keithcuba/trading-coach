"""Exit classification from an order history (founder ruling: time held follows the
stop loss and the profit target, never a clock).

classify_exits() labels each closed trade by how its exit contracts were filled:

- stop: filled by a protective stop order (models.STOP_TYPES: stop, stop-limit,
  trailing stop), wherever it was by then (a stop trailed into profit still counts).
- target: filled by a limit order on the profit side of the trade's average entry
  that was already working before the exit: placed by the entry (within true_r.SLACK,
  as a bracket/OCO target is) or at least FLATTEN_WINDOW before the fill.
- manual: anything else: a market order, a limit placed at or just before the exit
  to flatten (inside FLATTEN_WINDOW), a limit on the losing side, any other type.

Linking an exit fill to its order: by order id when the fill carries one (Tradovate
fills have an `Order ID`) and the order history holds that id on the same account;
a modify chain (rows sharing an order id) takes its first placed time and the type
of the row in force at the fill. Without that link: an order on the same account,
root, contract month and side, not rejected, whose filled time is within
true_r.SLACK of the fill, the nearest; a tie between orders of different classes
links none. The order history has no quantity or limit-price column (parsers.orders),
so time and side are all the fallback can match on. A fill no order links to leaves
its trade unclassified (exit_kind None): the history may not cover it, and calling
it manual would be a guess.

A trade's exit contracts are its legs, grouped by exit time and price; each group is
the closing part of a fill (a flip fill also opens the next trade). Quantity-weighted:
exit_plan_share is the share of exit contracts filled at the stop or the target, and
exit_kind is "plan" (all of them), "manual" (none) or "mixed".

Nothing here says what a manual exit would have made had it been left to the stop or
the target: without the price path the engine can't know. exit_stats() reports
observed nets only.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal
from typing import Literal

from coach_engine.models import STOP_TYPES, Decision, ExitKind, Fill, Order, Trade
from coach_engine.true_r import SLACK, _avg_entry

FLATTEN_WINDOW = timedelta(seconds=5)  # a limit placed this close to its fill is a flatten
SHORT_HOLD = timedelta(minutes=1)  # segments' "<1m" hold key

ExitClass = Literal["stop", "target", "manual"]


def _chains(orders: Sequence[Order]) -> dict[tuple[str, str], list[Order]]:
    out: dict[tuple[str, str], list[Order]] = defaultdict(list)
    for o in orders:
        if o.order_id is not None:
            out[(o.account, o.order_id)].append(o)
    for chain in out.values():
        chain.sort(key=lambda o: o.placed_ts)
    return out


def _class(t: Trade, f: Fill, chain: list[Order]) -> ExitClass:
    """The exit class of fill f (closing trade t), filled by the order `chain`."""
    in_force = [o for o in chain if o.placed_ts <= f.ts] or chain
    otype = in_force[-1].type
    if otype in STOP_TYPES:
        return "stop"
    if otype == "limit":
        avg = _avg_entry(t)
        profit = f.price > avg if t.direction == "long" else f.price < avg
        placed = chain[0].placed_ts
        resting = placed <= t.entry_ts + SLACK or placed <= f.ts - FLATTEN_WINDOW
        if profit and resting:
            return "target"
    return "manual"


def _by_time(f: Fill, orders: Sequence[Order]) -> list[Order] | None:
    """The order filled within SLACK of f on its account, contract and side (nearest);
    None if none, or if the nearest are of different types."""
    near = [o for o in orders
            if o.account == f.account and o.root == f.root and o.expiry == f.expiry
            and o.side == f.side and o.status != "rejected" and o.filled_ts is not None
            and abs(o.filled_ts - f.ts) <= SLACK]
    if not near:
        return None
    best = min(abs(o.filled_ts - f.ts) for o in near if o.filled_ts is not None)
    tied = [o for o in near if o.filled_ts is not None and abs(o.filled_ts - f.ts) == best]
    if len({o.type for o in tied}) > 1:
        return None
    return [tied[0]]


def classify_exits(trades: Sequence[Trade], fills: Sequence[Fill],
                   orders: Sequence[Order]) -> list[Trade]:
    """Copies of trades, in order, with exit_kind / exit_plan_share set where every exit
    fill links to an order (see the module docstring)."""
    chains = _chains(orders)
    by_key: dict[tuple, list[Fill]] = defaultdict(list)
    for f in fills:
        by_key[(f.account, f.root, f.expiry, f.side, f.ts, f.price)].append(f)
    left: dict[int, int] = {id(f): f.qty for f in fills}  # closing qty not yet assigned
    out: list[Trade] = []
    for t in trades:
        side = "S" if t.direction == "long" else "B"
        groups: dict[tuple, int] = {}
        for leg in t.legs:
            k = (leg.exit_ts, leg.exit_price)
            groups[k] = groups.get(k, 0) + leg.qty
        qty: dict[ExitClass, int] = {"stop": 0, "target": 0, "manual": 0}
        known = True
        for (ts, price), need in groups.items():
            for f in by_key.get((t.account, t.root, t.expiry, side, ts, price), []):
                take = min(need, left[id(f)])
                if take <= 0:
                    continue
                left[id(f)] -= take
                need -= take
                chain = (chains.get((f.account, f.order_id)) if f.order_id is not None else None) \
                    or _by_time(f, orders)
                if chain is None:
                    known = False
                else:
                    qty[_class(t, f, chain)] += take
                if need == 0:
                    break
            if need > 0:
                known = False  # an exit fill not found (should not happen with build_trades' fills)
        if not known:
            out.append(t)
            continue
        total = sum(qty.values())
        plan = qty["stop"] + qty["target"]
        kind: ExitKind = "plan" if plan == total else "manual" if plan == 0 else "mixed"
        out.append(t.model_copy(update={"exit_kind": kind,
                                        "exit_plan_share": Decimal(plan) / Decimal(total)}))
    return out


# --- stats ------------------------------------------------------------------

def _share(k: int, n: int) -> Decimal | None:
    return None if n == 0 else Decimal(k) / Decimal(n)


def _win_rate(ds: Sequence[Decision]) -> Decimal | None:
    """Wins among non-scratch decisions, as metrics.core_metrics counts it."""
    wins = sum(d.outcome == "win" for d in ds)
    losses = sum(d.outcome == "loss" for d in ds)
    return _share(wins, wins + losses)


def kept_at_plan(d: Decision) -> bool | None:
    """Whether d kept exit_at_plan (every exit at the stop or the target); None if its
    exits are unclassified."""
    return None if d.exit_kind is None else d.exit_kind == "plan"


def short_hold(d: Decision) -> bool:
    return d.exit_ts - d.entry_ts < SHORT_HOLD


def group_stats(ds: Sequence[Decision]) -> dict[str, Decimal | int | None]:
    return {"n": len(ds), "net": sum((d.net_usd for d in ds), Decimal(0)) if ds else None,
            "win_rate": _win_rate(ds)}


def exit_stats(ds: Sequence[Decision]) -> dict[str, object]:
    """Counts, shares and observed nets of decisions by exit kind. "manual" groups the
    decisions with any manual exit (manual and mixed)."""
    classified = [d for d in ds if d.exit_kind is not None]
    plan = [d for d in classified if d.exit_kind == "plan"]
    manual = [d for d in classified if d.exit_kind != "plan"]
    short = [d for d in classified if short_hold(d)]
    short_manual = [d for d in short if d.exit_kind != "plan"]
    n = len(classified)
    return {
        "n_classified": n, "n_unclassified": len(ds) - n,
        "n_plan": len(plan), "n_manual": sum(d.exit_kind == "manual" for d in classified),
        "n_mixed": sum(d.exit_kind == "mixed" for d in classified),
        "plan_share": _share(len(plan), n), "manual_share": _share(len(manual), n),
        "plan": group_stats(plan), "manual": group_stats(manual),
        "short_hold": {"n": len(short), "n_manual": len(short_manual),
                       "manual_share": _share(len(short_manual), len(short))},
    }

