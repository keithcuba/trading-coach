"""The trader's own risk plan: 1R as they define it, and the reward they aim for.

The trader sets their risk in one of two ways, and optionally a target in R:

- dollars per trade (basis "usd"): 1R is that amount for the whole position, whatever
  its size. $200 is 4 points on 1 ES and 2 points on 2 ES. A decision's result in R is
  net / risk (segments.RBasis.per_trade).
- points (basis "points"): 1R is stop x point value x size, the stated stop. The stop
  stays put and the dollars at risk grow with the size.
- reward_r: the target as a multiple of that 1R (1, 2, 3, ...). Given alone (basis
  "record") it is measured in the 1R the record gives (order stops or median loss);
  nothing is said then about losses beyond a risk the trader never set.

Dollars win when both are given. Either one wins over the 1R read from an order
history: R is the trader's own yardstick, and their order stops are compared with it.

Results in R are net of costs, as everywhere else. Whether a trade reached its target
or lost more than its risk is judged on the gross result, since the stop and the
target are prices, and with TOLERANCE_R of room for slippage: at 2R a trade counts as
having reached its target from 1.9R, and as a loss beyond risk below -1.1R.

sizes says what the plan means at each size the trader traded most: the stop in points,
the dollars that stop risks, and the target in points. On basis "usd" the stop is
rounded down to a tick (it never risks more than the plan) and the target up to one
(reaching it pays at least the target); on basis "points" both are the trader's own
points, as given. Decisions whose copies differ in size are left out.

Everything is counted in decisions: a trade copied across accounts is one, and its
stop counts as wider than the plan when any copy's was. "Reached the target" is about
the whole position: a trade scaled out on the way counts by what it made in all.

It describes the record against the trader's own numbers. It never proposes a stop, a
target or a size.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from pydantic import BaseModel
from pydantic import Field as PydField

from coach_engine.contracts import CONTRACT_SPECS
from coach_engine.ids import safe_token
from coach_engine.models import Decision, Trade
from coach_engine.segments import RByRoot, r_multiple, risk_of

TOLERANCE_R = Decimal("0.1")
MAX_SIZES = 6

Basis = Literal["usd", "points", "record"]


class RiskSizeOut(BaseModel):
    ref: str  # "risk.size.<root>.<contracts>"
    root: str
    contracts: int
    n: int  # decisions at this size
    stop_pts: Decimal
    risk_usd: Decimal  # what that stop risks on the whole position
    target_pts: Decimal | None


class RiskOut(BaseModel):
    """The trader's risk plan and how the record compares (module docstring)."""
    ref: str = "risk"
    basis: Basis
    risk_usd: Decimal | None  # basis usd: dollars per trade
    stop_pts: Decimal | None  # basis points: the primary root's stated stop
    reward_r: Decimal | None
    target_usd: Decimal | None  # basis usd: risk x reward
    target_pts: Decimal | None  # basis points: stop x reward
    target_breakeven_wr: Decimal | None  # 1 / (1 + reward): before costs, every win at the target
    tolerance_r: Decimal = TOLERANCE_R
    n: int  # decisions measured
    net_r: Decimal | None
    expectancy_r: Decimal | None
    avg_win_r: Decimal | None
    avg_loss_r: Decimal | None  # negative
    worst_r: Decimal | None  # the worst decision
    n_wins: int
    n_at_target: int | None  # wins whose whole position made the target
    at_target_share: Decimal | None  # of wins
    n_losses: int
    n_over_risk: int | None  # losses beyond 1R; None on basis record
    over_risk_share: Decimal | None  # of losses
    n_stops: int | None  # decisions with a matched stop order; None without an order history
    n_stops_over_risk: int | None  # of those, any copy's stop placed further away than the plan
    sizes: list[RiskSizeOut] = PydField(default_factory=list)


def check_positive(value: Decimal | None, name: str) -> None:
    if value is not None and (not isinstance(value, Decimal) or not value.is_finite() or value <= 0):
        raise ValueError(f"{name} must be a positive number, not {value!r}")


def _dec(x: Fraction) -> Decimal:
    return Decimal(x.numerator) / Decimal(x.denominator)


def _mean(xs: Sequence[Fraction]) -> Decimal | None:
    return _dec(sum(xs, Fraction(0)) / len(xs)) if xs else None


def _share(k: int, n: int) -> Decimal | None:
    return Decimal(k) / Decimal(n) if n else None


def ticks(usd: Decimal, root: str, contracts: int, *, up: bool = False) -> Decimal:
    """usd as points on `contracts` of root, rounded down (or up) to a tick."""
    spec = CONTRACT_SPECS[root]
    whole, rest = divmod(usd, spec.tick_value * contracts)
    return (whole + (1 if up and rest else 0)) * spec.tick_size


def _sizes(ds: Sequence[Decision], qty: dict[str, int], risk_usd: Decimal | None, stops: dict[str, Decimal],
           reward_r: Decimal | None) -> list[RiskSizeOut]:
    counts = Counter((d.root, int(d.size)) for d in ds if all(qty[i] == d.size for i in d.trade_ids))
    top = sorted(counts, key=lambda k: (-counts[k], k))[:MAX_SIZES]
    out = []
    for root, contracts in sorted(top):
        if risk_usd is not None:
            stop = ticks(risk_usd, root, contracts)
            target = ticks(risk_usd * reward_r, root, contracts, up=True) if reward_r else None
        else:
            stop = stops[root]
            target = stop * reward_r if reward_r else None
        out.append(RiskSizeOut(
            ref=f"risk.size.{safe_token(root)}.{contracts}", root=root, contracts=contracts,
            n=counts[(root, contracts)], stop_pts=stop, target_pts=target,
            risk_usd=stop * CONTRACT_SPECS[root].point_value * contracts))
    return out


def risk_report(ds: Sequence[Decision], r: RByRoot, primary: str, *, risk_usd: Decimal | None,
                stated_stop_pts: dict[str, Decimal] | None, reward_r: Decimal | None,
                trades: Sequence[Trade], with_orders: bool) -> RiskOut | None:
    """The trader's plan against their record; None when they defined none of it.
    r is the 1R in use (analyze's RBasis); trades hold their matched stops when an
    order history was given (with_orders)."""
    stops = {} if risk_usd is not None else dict(stated_stop_pts or {})
    if risk_usd is None and not stops and reward_r is None:
        return None
    basis: Basis = "usd" if risk_usd is not None else "points" if stops else "record"
    # points given for some roots only: the others have no plan to compare with
    mine = [d for d in ds if basis != "points" or d.root in stops]
    pairs = [(d, x) for d in mine if (x := r_multiple(d, r)) is not None]
    if not pairs:
        return None
    room = Fraction(TOLERANCE_R)
    gross = {d.id: Fraction(d.gross_usd) / risk for d, _ in pairs if (risk := risk_of(d, r))}
    wins = [(d, x) for d, x in pairs if d.outcome == "win"]
    losses = [(d, x) for d, x in pairs if d.outcome == "loss"]
    at_target = (None if reward_r is None else
                 sum(gross[d.id] >= Fraction(reward_r) - room for d, _ in wins))
    over = None if basis == "record" else sum(gross[d.id] < -1 - room for d, _ in losses)

    n_stops = n_stops_over = None
    if with_orders and basis != "record":
        by_id = {t.id: t for t in trades}

        def over_plan(t: Trade) -> bool:
            planned = (risk_usd if risk_usd is not None
                       else stops[t.root] * CONTRACT_SPECS[t.root].point_value * t.max_qty)
            assert t.planned_risk_usd is not None
            return t.planned_risk_usd > planned * (1 + TOLERANCE_R)

        copies = [[t for i in d.trade_ids if (t := by_id[i]).planned_risk_usd is not None] for d, _ in pairs]
        n_stops = sum(bool(c) for c in copies)
        n_stops_over = sum(any(over_plan(t) for t in c) for c in copies)

    stop = stops.get(primary)
    return RiskOut(
        basis=basis, risk_usd=risk_usd, stop_pts=stop, reward_r=reward_r,
        target_usd=risk_usd * reward_r if risk_usd is not None and reward_r is not None else None,
        target_pts=stop * reward_r if stop is not None and reward_r is not None else None,
        target_breakeven_wr=None if reward_r is None else 1 / (1 + reward_r),
        n=len(pairs), net_r=_dec(sum((x for _, x in pairs), Fraction(0))),
        expectancy_r=_mean([x for _, x in pairs]), avg_win_r=_mean([x for _, x in wins]),
        avg_loss_r=_mean([x for _, x in losses]), worst_r=_dec(min(x for _, x in pairs)),
        n_wins=len(wins), n_at_target=at_target,
        at_target_share=None if at_target is None else _share(at_target, len(wins)),
        n_losses=len(losses), n_over_risk=over,
        over_risk_share=None if over is None else _share(over, len(losses)),
        n_stops=n_stops, n_stops_over_risk=n_stops_over,
        sizes=[] if basis == "record" else _sizes(mine, {t.id: t.max_qty for t in trades}, risk_usd, stops, reward_r),
    )
