"""New-trader starter plan (§9.6), and the one place the level decides the report.

A trader at level "new" (result.NEW_TRADER_N: under about 30 decisions) gets:
- fixed starter rules: MaxSize(1), CapPerDay(2), DailyStop(2). They are not drawn
  from the record, so they are not simulated findings; the engine lists them under
  EngineResult.starter (refs "starter.max_size.1", ...) and the checker accepts a
  playbook rule that cites its own starter ref.
- a "first 50 trades" goal: target.starter_trades, STARTER_TRADES trades under the
  starter rules, built as a TargetCandidate like every other target.
- only "strong" findings (finding_labels): analyze() keeps only those, and the
  checker flags a draft that cites anything else at level new.

The starter plan needs the trader's own stop: the engine never sets one. DailyStop(2)
is 2R, and 1R on each root is that root's stated stop x point value (result._root_r,
spec 6). DailyStop carries no root: it measures the day in R per root, the engine's
convention. analyze() gates the plan on the primary root's stated stop
(meta.stated_stop_pts), the root meta.r_usd describes; with none, there is no starter
plan and a warning asks for the stop.

These defaults are a placeholder until the lawyer review (Task 27).
"""

from __future__ import annotations

from decimal import Decimal

from coach_engine.ids import starter_ref
from coach_engine.simulate import CapPerDay, DailyStop, MaxSize, Rule
from coach_engine.targets import TargetCandidate

STARTER_TRADES = 50  # the "first 50 trades" goal (§9.6)
STARTER_METRIC = "starter_trades"

_ALL_FINDING_LABELS = frozenset({"strong", "worth_testing"})
_NEW_FINDING_LABELS = frozenset({"strong"})


def finding_labels(level: str) -> frozenset[str]:
    """Confidence labels a finding may carry in a report at this level: "strong"
    only for a new trader (§9.6), "strong" and "worth_testing" otherwise."""
    return _NEW_FINDING_LABELS if level == "new" else _ALL_FINDING_LABELS


def starter_rules(stated_stop_pts: Decimal | None) -> list[Rule]:
    """The starter rules for a new trader: at most 1 contract, at most 2 trades a day,
    and no new entries once the day is down 2R, 1R being the trader's stated stop.

    stated_stop_pts is the trader's own stop in points; it must be given and > 0
    (ValueError otherwise). It sets 1R through meta.r, not a field of the rules.
    """
    if stated_stop_pts is None:
        raise ValueError("the starter plan needs the trader's stated stop; the engine never sets one")
    if not isinstance(stated_stop_pts, Decimal) or not stated_stop_pts.is_finite() or stated_stop_pts <= 0:
        raise ValueError(f"stated stop must be a positive number of points, not {stated_stop_pts!r}")
    return [MaxSize(n=1), CapPerDay(n=2), DailyStop(r_multiple=Decimal(2))]


def starter_target(rules: list[Rule]) -> TargetCandidate:
    """The "first 50 trades" goal: the next STARTER_TRADES trades under the starter rules.

    A fixed goal, not computed from the record: there is no baseline yet (adherence is
    tracked from the next upload on). inputs name each starter rule's parameter field.
    """
    inputs: dict[str, str] = {}
    for r in rules:
        param = "r_multiple" if isinstance(r, DailyStop) else "n"
        inputs[r.kind] = f"{starter_ref(r)}.rule.{param}"
    return TargetCandidate(
        metric_id=STARTER_METRIC, baseline=None, target=Decimal(STARTER_TRADES),
        arithmetic=f"fixed new-trader goal: the next {STARTER_TRADES} trades under the starter rules",
        inputs=inputs,
    )
