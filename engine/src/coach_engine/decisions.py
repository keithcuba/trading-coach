"""Collapse copied trades across accounts into trader-level decisions (spec 9.1)."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from .classify import outcome
from .models import AccountInfo, Decision, ExitKind, Trade


def _avg(values: list[Decimal]) -> Decimal:
    return sum(values, Decimal(0)) / len(values)


def decision_exit_kind(trades: list[Trade]) -> ExitKind | None:
    """A decision's exit kind from its copies: None if any copy is unclassified, the
    shared kind if they agree, else "mixed"."""
    kinds = {t.exit_kind for t in trades}
    if None in kinds or not kinds:
        return None
    return kinds.pop() if len(kinds) == 1 else "mixed"  # type: ignore[return-value]


def group_decisions(
    trades: list[Trade],
    accounts: dict[str, AccountInfo],
    window_s: int = 5,
    include_sim: bool = False,
) -> list[Decision]:
    kept = [
        t
        for t in trades
        if include_sim or (accounts[t.account].kind if t.account in accounts else "live") != "sim"
    ]
    groups: list[list[Trade]] = []
    for t in sorted(kept, key=lambda x: x.entry_ts):
        for g in groups:
            first = g[0]
            if (
                first.root == t.root
                and first.direction == t.direction
                and (t.entry_ts - first.entry_ts).total_seconds() <= window_s
                and all(m.account != t.account for m in g)
            ):
                g.append(t)
                break
        else:
            groups.append([t])

    decisions: list[Decision] = []
    for g in groups:
        gross = _avg([t.gross_usd for t in g])
        costs = _avg([t.costs_usd for t in g])
        net = _avg([t.net_usd for t in g])
        decisions.append(
            Decision(
                id=f"D|{g[0].id}",
                trade_ids=[t.id for t in g],
                accounts=sorted(t.account for t in g),
                root=g[0].root,
                direction=g[0].direction,
                entry_ts=min(t.entry_ts for t in g),
                exit_ts=max(t.exit_ts for t in g),
                trading_day=g[0].trading_day,
                size=_avg([Decimal(t.max_qty) for t in g]),
                gross_usd=gross,
                costs_usd=costs,
                net_usd=net,
                points_per_contract=_avg([t.points_per_contract for t in g]),
                outcome=outcome(gross, costs, net),
                n_in_day=0,
                added_to_loser=any(t.added_to_loser for t in g),
                exit_kind=decision_exit_kind(g),
            )
        )

    decisions.sort(key=lambda d: d.entry_ts)
    counts: dict = defaultdict(int)
    for d in decisions:
        counts[d.trading_day] += 1
        d.n_in_day = counts[d.trading_day]
    return decisions
