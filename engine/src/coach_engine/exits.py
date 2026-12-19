"""Exit classification from an order history (founder ruling: time held follows the
stop loss and the profit target, never a clock).

classify_exits() labels each closed trade by how its exit contracts were filled:

- stop: filled by a protective stop order (models.STOP_TYPES: stop, stop-limit,
  trailing stop), wherever it was by then (a stop trailed into profit still counts),
  unless it was dragged to the market (below).
- target: filled by a limit order on the profit side of the trade's average entry
  that was already working before the exit: placed by the entry (within true_r.SLACK,
  as a bracket/OCO target is) or at least FLATTEN_WINDOW before the fill, and placed
  after the previous trade on that account and root exited (true_r's previous-exit
  rule, whole-second stamps included): a limit left working from an earlier position
  is not this trade's target. A target first placed mid-trade, at least
  FLATTEN_WINDOW before it filled, counts as plan: a target the trader set and left.
- manual: anything else: a market order, a limit placed at or just before the exit
  to flatten (inside FLATTEN_WINDOW), a limit on the losing side, any other type,
  and a stop or target dragged to the market.

Dragged to the market (review I2): the row in force at the fill is a modify (a later
row of the same order id) placed inside FLATTEN_WINDOW of the fill that changed the
price. A limit modify always counts as a price change (the history has no limit-price
column); a stop modify with the same stop price does not (it changed the quantity).
Exempt, as a trail step: a trailing_stop order (its updates are automatic), or a
stop whose late move tightened it (up under a long, down over a short) after an
earlier move of the same order, placed before the window, tightened it too: the stop
was already being trailed. A first tightening inside the window, or a widening, is a
manual exit. Known gaps: a stop moved by cancel/replace (a new order id) placed
inside the window reads as a fresh stop, not a drag (it can't be told from a stop
placed just after a market entry and hit at once); a trader who drags a stop twice,
once early and once at the last second, reads as a trail. A Tradovate Orders export
lists each order once, in its final state (parsers.orders): it has no modify rows, so
a stop or target dragged to the market there reads as a stop or target exit, unless
the row is flagged modified (its final state follows modifies it doesn't list): that
fill's class can't be told, so it links to no class and the trade is unclassified.

Linking an exit fill to its order: by order id when the fill carries one (Tradovate
fills have an `Order ID`) and the order history holds that id on the same account.
Without that link: an order on the same account, root, contract month and side, not
rejected, whose filled time is within true_r.SLACK of the fill, the nearest; a
time-linked row with an order id brings its whole modify chain, so both links feed
the same rows to the one classifier (_class) and classify alike. A tie between
orders of different classes links none. The order history has no quantity or
limit-price column (parsers.orders), so time and side are all the fallback can match
on. A fill no order links to leaves its trade unclassified (exit_kind None): the
history may not cover it, and calling it manual would be a guess.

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
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Literal

from coach_engine.models import STOP_TYPES, Decision, ExitKind, Fill, Order, Trade
from coach_engine.true_r import SLACK, _after_prev_exit, _avg_entry

FLATTEN_WINDOW = timedelta(seconds=5)  # a limit placed, or an order modified, this close to its fill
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


def _protective_step(side: str, before: Order, after: Order) -> bool | None:
    """Whether moving a stop from `before` to `after` tightened it (up under a long's
    sell stop, down over a short's buy stop); None if a price is missing."""
    if before.stop_price is None or after.stop_price is None:
        return None
    return after.stop_price > before.stop_price if side == "S" else after.stop_price < before.stop_price


def _late_modify(f: Fill, chain: list[Order]) -> bool:
    """Whether the row in force at fill f is a modify (not the chain's first row) placed
    inside FLATTEN_WINDOW of the fill that changed the price. A stop row with the
    same stop price as the row before it changed something else (quantity): not a
    price change. A limit row always counts: the history has no limit-price column."""
    in_force = [o for o in chain if o.placed_ts <= f.ts]
    if len(in_force) < 2 or in_force[-1].placed_ts <= f.ts - FLATTEN_WINDOW:
        return False
    last, before = in_force[-1], in_force[-2]
    return not (last.type in STOP_TYPES and last.stop_price is not None
                and last.stop_price == before.stop_price)


def _trail_step(f: Fill, chain: list[Order]) -> bool:
    """Whether a late stop modify (see _late_modify) is a step of a trail: the order is
    a trailing stop (its updates are automatic), or the late move tightened the stop
    and an earlier move of the same order, placed before FLATTEN_WINDOW, tightened it
    too (the stop was already being trailed). A first tightening inside the window is
    a stop dragged to the market: a manual exit."""
    in_force = [o for o in chain if o.placed_ts <= f.ts]
    if in_force[-1].type == "trailing_stop":
        return True
    side = in_force[-1].side
    if not _protective_step(side, in_force[-2], in_force[-1]):
        return False
    return any(_protective_step(side, a, b) and b.placed_ts <= f.ts - FLATTEN_WINDOW
               for a, b in pairwise(in_force[:-1]))


def _class(t: Trade, f: Fill, chain: list[Order], prev_exit: datetime | None) -> ExitClass | None:
    """The exit class of fill f (closing trade t), filled by the order `chain` (its
    modify rows, oldest first). The only classifier: the order-id link and the time
    fallback both end here. prev_exit: the previous trade's exit on t's account and
    root (a target placed before it is the previous position's, ruling M4). None: a
    final-state row flagged modified, with no modify rows to tell a drag from a plan."""
    in_force = [o for o in chain if o.placed_ts <= f.ts] or chain
    if len(chain) == 1 and chain[0].modified:
        return None
    otype = in_force[-1].type
    late = _late_modify(f, chain)
    if otype in STOP_TYPES:
        return "manual" if late and not _trail_step(f, chain) else "stop"
    if otype == "limit" and not late:
        avg = _avg_entry(t)
        profit = f.price > avg if t.direction == "long" else f.price < avg
        placed = chain[0].placed_ts
        mine = _after_prev_exit(placed, prev_exit, t.entry_ts)
        resting = placed <= t.entry_ts + SLACK or placed <= f.ts - FLATTEN_WINDOW
        if profit and resting and mine:
            return "target"
    return "manual"


def _link(t: Trade, f: Fill, orders: Sequence[Order], chains: dict[tuple[str, str], list[Order]],
          prev_exit: datetime | None) -> ExitClass | None:
    """The class of exit fill f: by order id when the history holds f's order id on its
    account, else by time (an order on the same account, root, contract month and
    side, not rejected, filled within SLACK of f, the nearest). A time-linked row
    with an order id brings its whole modify chain, so both links see the same rows.
    None if nothing links, or the nearest orders differ in class."""
    if f.order_id is not None and (chain := chains.get((f.account, f.order_id))):
        return _class(t, f, chain, prev_exit)
    near = [o for o in orders
            if o.account == f.account and o.root == f.root and o.expiry == f.expiry
            and o.side == f.side and o.status != "rejected" and o.filled_ts is not None
            and abs(o.filled_ts - f.ts) <= SLACK]
    if not near:
        return None
    best = min(abs(o.filled_ts - f.ts) for o in near if o.filled_ts is not None)
    tied = [o for o in near if o.filled_ts is not None and abs(o.filled_ts - f.ts) == best]
    classes = {_class(t, f, (chains.get((o.account, o.order_id)) if o.order_id is not None else None)
                      or [o], prev_exit) for o in tied}
    return classes.pop() if len(classes) == 1 else None


def classify_exits(trades: Sequence[Trade], fills: Sequence[Fill],
                   orders: Sequence[Order]) -> list[Trade]:
    """Copies of trades, in order, with exit_kind / exit_plan_share set where every exit
    fill links to an order (see the module docstring)."""
    chains = _chains(orders)
    exits: dict[tuple[str, str], list[datetime]] = defaultdict(list)
    for t in trades:
        exits[(t.account, t.root)].append(t.exit_ts)
    by_key: dict[tuple, list[Fill]] = defaultdict(list)
    for f in fills:
        by_key[(f.account, f.root, f.expiry, f.side, f.ts, f.price)].append(f)
    left: dict[int, int] = {id(f): f.qty for f in fills}  # closing qty not yet assigned
    out: list[Trade] = []
    for t in trades:
        side = "S" if t.direction == "long" else "B"
        prev_exit = max((x for x in exits[(t.account, t.root)] if x <= t.entry_ts), default=None)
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
                cls = _link(t, f, orders, chains, prev_exit)
                if cls is None:
                    known = False
                else:
                    qty[cls] += take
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

