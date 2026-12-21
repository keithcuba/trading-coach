"""The cycle review's inputs (spec 5 item 6, 9.5; plan Task 26) and the per-upload
progress view.

When a plan's cycle reaches CYCLE_LEN decisions, cycle_review_result() builds the
EngineResult the coach writes the cycle review from: analyze() over the whole
history, plus the cycle's tracking (tracking.register_tracking: track.*) and the
before-vs-after comparisons (cycle.cmp.*) in the registry, and a `cycle` section
in llm_view(). It is a CycleResult, an EngineResult subclass, so an initial
result's JSON and llm_view() are unchanged.

Before vs after (compare):
- after = the cycle: the first CYCLE_LEN decisions entered at or after adopted_at
  (as tracking.track); before = the CYCLE_LEN decisions entered just before
  adopted_at (the record the plan was drawn from, the same length as a cycle).
- Comparisons, in this order: expectancy (net per decision), win rate (wins among
  non-scratch decisions), trades per day (decisions per trading day with a
  decision; lower is better), then each plan rule's adherence (the share of
  decisions that kept it, judged as tracking judges it; unmeasured decisions are
  left out), keyed rule_<i> like track.rule.<i>.
- Each compares the mean of the after sample with the before sample by the
  bootstrap CI of (after mean - before mean). Decisions cluster by trading day
  (adherence is judged per day: every trade past a cap, or after a daily stop,
  breaks it together; a day's mood moves its trades together), so the bootstrap
  resamples whole trading days (stats.block_bootstrap_diff_ci, each side at its
  own number of days); trades per day has one value per day already. The alpha rule is Task 9's, split across the
  comparisons made (Bonferroni over n_tested): "beyond_noise" when the CI at
  FAMILY_ALPHA / n_tested excludes 0, "suggestive" when only the CI at
  WORTH_ALPHA / n_tested does, else "within_noise". "too_early" when either sample
  has fewer than MIN_N values (stats.MIN_N, the same floor as a segment) or spans
  fewer than MIN_DAYS trading days (too few days to resample).
- Trades per day leaves out a window's partial edge days when the whole record is
  given (compare(full=...)): the before window starts mid-day and the cycle can stop
  at its 100th decision mid-day, and such a day would bias the count low.
  Share metrics are resampled in percentage points, so their CI keeps four
  decimals rather than stats' cents.
- direction: "better" / "worse" / "same" by the sign of the change, lower being
  better for trades per day.

progress_view() turns a Tracking into display strings (resolve.format_value) for
the dashboard, so the web shows engine-formatted numbers only.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel

from coach_engine.coach.resolve import format_value, rule_text
from coach_engine.decisions import group_decisions
from coach_engine.exits import classify_exits
from coach_engine.models import AccountInfo, Decision, Fill, Order
from coach_engine.reconstruct import build_trades
from coach_engine.result import (
    EngineResult,
    Field,
    Kind,
    WarningItem,
    _check_private,
    _per_side,
    analyze,
)
from coach_engine.segments import RBasis, RByRoot
from coach_engine.simulate import RuleSpec
from coach_engine.stats import FAMILY_ALPHA, MIN_N, WORTH_ALPHA, block_bootstrap_diff_ci
from coach_engine.tracking import (
    CYCLE_LEN,
    Plan,
    Status,
    Tracking,
    _flags,
    register_tracking,
    track,
)
from coach_engine.true_r import match_stops

Verdict = Literal["beyond_noise", "suggestive", "within_noise", "too_early"]
Direction = Literal["better", "worse", "same"]
Metric = Literal["expectancy", "win_rate", "trades_per_day", "rule_kept"]

_KIND: dict[str, Kind] = {"expectancy": "usd", "win_rate": "pct", "trades_per_day": "num", "rule_kept": "pct"}
_SCALE = {"expectancy": Decimal(1), "win_rate": Decimal(100), "trades_per_day": Decimal(1),
          "rule_kept": Decimal(100)}
_LOWER_IS_BETTER = frozenset({"trades_per_day"})
MIN_DAYS = 10  # fewest trading days on a side for the day-block bootstrap


# --- decisions --------------------------------------------------------------

def decisions(fills: list[Fill], accounts: dict[str, AccountInfo],
              commission_per_side: dict[str, Decimal] | None = None,
              orders: list[Order] | None = None) -> list[Decision]:
    """The decisions analyze() computes its stats from, built the same way (accounts
    missing from `accounts` count as live, the same commissions and stop matching)."""
    names = sorted({f.account for f in fills})
    infos = {a: accounts.get(a) or AccountInfo(account=a, kind="live") for a in names}
    trades, _ = build_trades(fills, _per_side(fills, infos, commission_per_side))
    if orders is not None:
        trades = classify_exits(match_stops(trades, orders), fills, orders)
    return group_decisions(trades, infos)


def _order(ds: Sequence[Decision]) -> list[Decision]:
    return sorted(ds, key=lambda d: (d.entry_ts, d.id))


def split_at_adoption(ds: Sequence[Decision], plan: Plan) -> tuple[list[Decision], list[Decision]]:
    """(before, cycle): the CYCLE_LEN decisions entered just before adopted_at, and the
    cycle (the first CYCLE_LEN entered at or after it), each in (entry_ts, id) order."""
    ordered = _order(ds)
    before = [d for d in ordered if d.entry_ts < plan.adopted_at][-CYCLE_LEN:]
    cycle = [d for d in ordered if d.entry_ts >= plan.adopted_at][:CYCLE_LEN]
    return before, cycle


# --- comparisons ------------------------------------------------------------

class Comparison(BaseModel):
    key: str  # "expectancy", "win_rate", "trades_per_day", "rule_<i>"
    metric: Metric
    before: Decimal | None
    after: Decimal | None
    delta: Decimal | None
    ci_low: Decimal | None
    ci_high: Decimal | None
    n_before: int  # sample sizes: decisions, or trading days for trades_per_day
    n_after: int
    days_before: int  # trading days the sample spans (the bootstrap's blocks)
    days_after: int
    n_tested: int
    verdict: Verdict
    direction: Direction


def _days(ds: Sequence[Decision]) -> dict[Any, list[Decision]]:
    days: dict[Any, list[Decision]] = defaultdict(list)
    for d in _order(ds):
        days[d.trading_day].append(d)
    return days


Blocks = list[list[Decimal]]  # one list of values per trading day


def _kept(rule: Any, ds: Sequence[Decision], r_by_root: RByRoot | None) -> Blocks:
    return [[Decimal(f == "kept") for f in _flags(rule, day, r_by_root) if f != "unmeasured"]
            for day in _days(ds).values()]


def _samples(metric: str, ds: Sequence[Decision], full_counts: dict[Any, int] | None = None) -> Blocks:
    days = _days(ds)
    if metric == "expectancy":
        return [[d.net_usd for d in day] for day in days.values()]
    if metric == "win_rate":
        return [[Decimal(d.outcome == "win") for d in day if d.outcome != "scratch"] for day in days.values()]
    if metric == "trades_per_day":
        # a day the window holds only part of (its edges) says nothing about a day's count
        return [[Decimal(len(day))] for k, day in days.items()
                if full_counts is None or full_counts.get(k, 0) <= len(day)]
    raise ValueError(metric)


def _mean(xs: Sequence[Decimal]) -> Decimal | None:
    return sum(xs, Decimal(0)) / len(xs) if xs else None


def _compare_one(key: str, metric: Metric, before_days: Blocks, after_days: Blocks,
                 n_tested: int) -> Comparison:
    before_days, after_days = [g for g in before_days if g], [g for g in after_days if g]
    before = [x for g in before_days for x in g]
    after = [x for g in after_days for x in g]
    b, a = _mean(before), _mean(after)
    delta = None if a is None or b is None else a - b
    lo = hi = None
    verdict: Verdict = "too_early"
    enough = lambda xs, days: len(xs) >= MIN_N and len(days) >= MIN_DAYS
    if enough(before, before_days) and enough(after, after_days):
        s = _SCALE[metric]
        scaled = lambda days: [[x * s for x in g] for g in days]
        sa, sb = scaled(after_days), scaled(before_days)
        lo, hi = (x / s for x in block_bootstrap_diff_ci(sa, sb, FAMILY_ALPHA / n_tested))
        w_lo, w_hi = block_bootstrap_diff_ci(sa, sb, WORTH_ALPHA / n_tested)
        verdict = ("beyond_noise" if lo > 0 or hi < 0
                   else "suggestive" if w_lo > 0 or w_hi < 0 else "within_noise")
    sign = 0 if delta is None else (delta > 0) - (delta < 0)
    if metric in _LOWER_IS_BETTER:
        sign = -sign
    direction: Direction = "better" if sign > 0 else "worse" if sign < 0 else "same"
    return Comparison(key=key, metric=metric, before=b, after=a, delta=delta, ci_low=lo, ci_high=hi,
                      n_before=len(before), n_after=len(after),
                      days_before=len(before_days), days_after=len(after_days), n_tested=n_tested,
                      verdict=verdict, direction=direction)


def compare(before: Sequence[Decision], cycle: Sequence[Decision], plan: Plan,
            r_by_root: RByRoot | None = None,
            full: Sequence[Decision] | None = None) -> list[Comparison]:
    """Before vs after for each metric and each plan rule's adherence (module doc).
    `full`, the whole record, lets trades per day leave out partial edge days."""
    counts = {k: len(v) for k, v in _days(full).items()} if full is not None else None
    specs: list[tuple[str, Metric, Blocks, Blocks]] = [
        (m, m, _samples(m, before, counts), _samples(m, cycle, counts))  # type: ignore[misc]
        for m in ("expectancy", "win_rate", "trades_per_day")]
    for i, rule in enumerate(plan.rules, start=1):
        specs.append((f"rule_{i}", "rule_kept", _kept(rule, before, r_by_root), _kept(rule, cycle, r_by_root)))
    return [_compare_one(key, metric, b, a, len(specs)) for key, metric, b, a in specs]


# --- the cycle's EngineResult -------------------------------------------------

class ComparisonOut(Comparison):
    ref: str  # "cycle.cmp.<key>"


class PlanRuleOut(BaseModel):
    ref: str  # "track.rule.<i>", i from 1 in plan order
    rule: RuleSpec


class CycleOut(BaseModel):
    cycle_no: int
    adopted_at: datetime
    comparisons: list[ComparisonOut]
    rules: list[PlanRuleOut]
    tracking: Tracking


class CycleResult(EngineResult):
    """An EngineResult for a cycle review: analyze()'s result plus `cycle`, with the
    cycle's track.* and cycle.cmp.* fields in the registry."""
    cycle: CycleOut

    def llm_view(self) -> dict[str, Any]:
        view = super().llm_view()
        view["cycle"] = self.cycle.model_dump(mode="json", exclude={"tracking"})
        _check_private(view, [("account name", self.private_names())])
        return view


def register_comparisons(result: EngineResult, cycle_no: int, comparisons: Sequence[Comparison]) -> None:
    reg = result.registry
    reg.add("cycle.no", cycle_no, "count")
    for c in comparisons:
        kind = _KIND[c.metric]
        p = f"cycle.cmp.{c.key}"
        for name in ("before", "after", "delta", "ci_low", "ci_high"):
            reg.add(f"{p}.{name}", getattr(c, name), kind)
        for name in ("n_before", "n_after", "days_before", "days_after", "n_tested"):
            reg.add(f"{p}.{name}", getattr(c, name), "count")
        for name in ("metric", "verdict", "direction"):
            reg.add(f"{p}.{name}", getattr(c, name), "text")


def _r_by_root(result: EngineResult) -> RByRoot:
    """1R per root from meta.r; a dollar risk per trade is 1R for a whole position."""
    per_trade = result.risk.risk_usd if result.risk is not None else None
    return RBasis({root: x.usd for root, x in result.meta.r.items() if x.usd is not None},
                  per_trade=per_trade)


def cycle_review_result(fills: list[Fill], accounts: dict[str, AccountInfo], plan: Plan, cycle_no: int, *,
                        stated_stop_pts: dict[str, Decimal] | None = None, level_hint: str | None = None,
                        commission_per_side: dict[str, Decimal] | None = None,
                        input_warnings: list[WarningItem] | None = None,
                        orders: list[Order] | None = None,
                        risk_per_trade_usd: Decimal | None = None,
                        reward_r: Decimal | None = None) -> CycleResult:
    """analyze() plus the cycle's tracking and comparisons (module doc). ValueError
    unless the cycle has reached CYCLE_LEN decisions."""
    base = analyze(fills, accounts, stated_stop_pts=stated_stop_pts, level_hint=level_hint,
                   commission_per_side=commission_per_side, input_warnings=input_warnings, orders=orders,
                   risk_per_trade_usd=risk_per_trade_usd, reward_r=reward_r)
    ds = decisions(fills, accounts, commission_per_side, orders)
    r = _r_by_root(base)
    tracking = track(ds, plan, r)
    if tracking.n_so_far < CYCLE_LEN:
        raise ValueError(f"the cycle has {tracking.n_so_far} decisions; a review needs {CYCLE_LEN}")
    before, cycle = split_at_adoption(ds, plan)
    comparisons = compare(before, cycle, plan, r, full=ds)
    out = CycleResult(
        **{k: getattr(base, k) for k in EngineResult.model_fields},
        cycle=CycleOut(
            cycle_no=cycle_no, adopted_at=plan.adopted_at,
            comparisons=[ComparisonOut(ref=f"cycle.cmp.{c.key}", **c.model_dump()) for c in comparisons],
            rules=[PlanRuleOut(ref=f"track.rule.{i}", rule=rule) for i, rule in enumerate(plan.rules, start=1)],
            tracking=tracking,
        ),
    )
    register_tracking(out, tracking)
    register_comparisons(out, cycle_no, comparisons)
    return out


def progress(fills: list[Fill], accounts: dict[str, AccountInfo], plan: Plan, result: EngineResult,
             commission_per_side: dict[str, Decimal] | None = None,
             orders: list[Order] | None = None) -> Tracking:
    """The plan's tracking over the current cycle, with 1R per root from `result` (the
    analyze() result of the same fills, and the same orders). Without `orders`, an
    exit_at_plan rule can't be judged: every decision is unmeasured for it."""
    return track(decisions(fills, accounts, commission_per_side, orders), plan, _r_by_root(result))


# --- the dashboard's view ------------------------------------------------------

class RuleProgressView(BaseModel):
    rule: RuleSpec
    rule_text: str
    scope: str
    days_kept: str
    days_total: str
    decisions_kept: str
    decisions_total: str
    days_unmeasured: str
    net_kept: str
    net_broken: str


class TargetProgressView(BaseModel):
    metric_id: str
    value: str  # "n/a" when undefined
    target: str
    n_so_far: str
    of: str
    status: Status


class ProgressView(BaseModel):
    """Tracking as display strings: every number is engine-formatted."""
    n_so_far: str
    of: str
    cycle_complete: bool
    rules: list[RuleProgressView]
    targets: list[TargetProgressView]


_TARGET_KINDS: dict[str, Kind] = {"win_rate": "pct", "trades_per_day": "num", "expectancy": "usd",
                                  "starter_trades": "count"}


def _show(value: Decimal | int | None, kind: Kind) -> str:
    return "n/a" if value is None else format_value(Field(value=value, kind=kind))


def progress_view(t: Tracking) -> ProgressView:
    return ProgressView(
        n_so_far=_show(t.n_so_far, "count"), of=_show(t.of, "count"), cycle_complete=t.n_so_far >= t.of,
        rules=[RuleProgressView(
            rule=a.rule, rule_text=rule_text(a.rule), scope=a.scope,
            days_kept=_show(a.days_kept, "count"), days_total=_show(a.days_total, "count"),
            decisions_kept=_show(a.decisions_kept, "count"),
            decisions_total=_show(a.decisions_total, "count"),
            days_unmeasured=_show(a.days_unmeasured, "count"),
            net_kept=_show(a.net_kept, "usd"), net_broken=_show(a.net_broken, "usd"),
        ) for a in t.per_rule],
        targets=[TargetProgressView(
            metric_id=p.metric_id, value=_show(p.value, _TARGET_KINDS[p.metric_id]),
            target=_show(p.target, _TARGET_KINDS[p.metric_id]),
            n_so_far=_show(p.n_so_far, "count"), of=_show(p.of, "count"), status=p.status,
        ) for p in t.per_target],
    )
