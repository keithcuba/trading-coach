"""New-trader starter plan (§9.6), and the one place the level decides the report.

A trader at level "new" (result.NEW_TRADER_N: under about 30 decisions) gets:
- fixed starter rules: MaxSize(1), CapPerDay(2), DailyStop(2). They are not drawn
  from the record, so they are not simulated findings; the engine lists them under
  EngineResult.starter (refs "starter.max_size.1", ...) and the checker accepts a
  playbook rule that cites its own starter ref.
- a "first 50 trades" goal: target.starter_trades, STARTER_TRADES trades under the
  starter rules, built as a TargetCandidate like every other target. It is the only
  target at level new: win rate, expectancy and trades-per-day targets built from
  under about 30 decisions are noise, so analyze() leaves them out.
- only "strong" evidence (shown_labels, the one place the level decides which
  confidence labels a report may show): analyze() keeps only strong findings, sims
  and segments at level new (too-early segments stay for not_sure_yet), and the
  checker flags a draft that cites anything else at level new.

DailyStop needs the trader's own stop: the engine never sets one. DailyStop(2) is 2R,
and 1R on each root is that root's own stop: the median order stop from the trader's
order history (r_source "order_stop", true_r), else the stated stop, x point value
(result._r_by_root, spec 6). DailyStop carries no root: it measures the day in R per
root, the engine's convention. analyze() gates it on the primary root (the root
meta.r_usd describes) having the trader's own stop: its stated stop
(meta.stated_stop_pts) or its median order stop in points. With neither, the plan is
MaxSize(1), CapPerDay(2) and the first-50 goal without the daily stop, and a warning
asks for the stop.

These defaults are a placeholder until the lawyer review (Task 27).
"""

from __future__ import annotations

from decimal import Decimal

from coach_engine.ids import starter_ref
from coach_engine.simulate import CapPerDay, DailyStop, MaxSize, Rule
from coach_engine.targets import TargetCandidate

STARTER_TRADES = 50  # the "first 50 trades" goal (§9.6)
STARTER_METRIC = "starter_trades"

_ALL_SHOWN_LABELS = frozenset({"strong", "worth_testing"})
_NEW_SHOWN_LABELS = frozenset({"strong"})


def shown_labels(level: str) -> frozenset[str]:
    """Confidence labels that evidence (a finding, a sim, a segment) may carry in a
    report at this level: "strong" only for a new trader (§9.6), "strong" and
    "worth_testing" otherwise. too_early and none are never evidence at any level."""
    return _NEW_SHOWN_LABELS if level == "new" else _ALL_SHOWN_LABELS


def hidden_labels(level: str) -> frozenset[str]:
    """Labels hidden at this level that another level shows: {"worth_testing"} at
    level new, nothing otherwise. too_early and none keep their own handling."""
    return _ALL_SHOWN_LABELS - shown_labels(level)


def starter_rules(stated_stop_pts: Decimal | None) -> list[Rule]:
    """The starter rules for a new trader: at most 1 contract, at most 2 trades a day,
    and, with the trader's own stop, no new entries once the day is down 2R, 1R being
    that stop.

    stated_stop_pts is the trader's own stop in points on the primary root: the stated
    stop, or the median order stop when 1R comes from their order history (analyze
    passes whichever sets that root's 1R). None (neither) leaves out the daily stop
    only: the engine never sets a stop. Otherwise it must be a positive Decimal
    (ValueError otherwise). It sets 1R through meta.r, not a field of the rules.
    """
    rules: list[Rule] = [MaxSize(n=1), CapPerDay(n=2)]
    if stated_stop_pts is None:
        return rules
    if not isinstance(stated_stop_pts, Decimal) or not stated_stop_pts.is_finite() or stated_stop_pts <= 0:
        raise ValueError(f"stated stop must be a positive number of points, not {stated_stop_pts!r}")
    return [*rules, DailyStop(r_multiple=Decimal(2))]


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
