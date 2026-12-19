"""Rule simulation (what-if) with an out-of-sample check (spec 9.2, "Rule simulation").

Each candidate rule replays the decision history and reports net before and
after. Every rule only looks at decisions on the same trading day, using the
same "before this entry" test as the segment cuts (exit_ts <= entry_ts).
Removal rules are exact; scaling rules rescale net per contract and are marked
approximate. The daily stop measures the day in R per root and per contract
(segments.r_multiple), the same measure as the day_down_1r segment. Each rule
family's parameter is also picked on the earlier half of the history and scored
on the later half. A rule is "strong" or "worth testing" only if it is that pick
and still helps on the later half (oos.holds), and only if it improves net over
the whole history.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    PositiveInt,
    computed_field,
    model_validator,
)

from coach_engine.metrics import CoreMetrics, core_metrics
from coach_engine.models import Decision
from coach_engine.segments import OTHER, RByRoot, Segment, _previous, check_r, r_multiple
from coach_engine.stats import Confidence, confidence, split_halves
from coach_engine.timeutil import ET

ZERO = Decimal(0)


# --- rule specs -------------------------------------------------------------

class _Rule(BaseModel):
    """A rule spec. Unknown keys are rejected. The computed `id` that model_dump()
    writes is accepted back on input, but only when it equals the rule's own id."""
    model_config = ConfigDict(frozen=True, extra="forbid")

    @model_validator(mode="wrap")
    @classmethod
    def _own_id(cls, data: Any, handler: ModelWrapValidatorHandler[_Rule]) -> _Rule:
        given = None
        if isinstance(data, dict) and "id" in data:
            data = dict(data)
            given = data.pop("id")
        rule = handler(data)
        if given is not None and given != rule.id:  # type: ignore[attr-defined]
            raise ValueError(f"id {given!r} does not match the rule's own id")
        return rule


def _num(x: Decimal) -> str:
    return format(x.normalize(), "f")


def _hhmm(t: time) -> str:
    return f"{t.hour:02d}{t.minute:02d}"


class CapPerDay(_Rule):
    kind: Literal["cap_per_day"] = "cap_per_day"
    n: PositiveInt

    @computed_field
    @property
    def id(self) -> str:
        return f"cap_per_day.{self.n}"


class DailyStop(_Rule):
    """No new entries once the day's realized result reaches -r_multiple R, each
    decision counted as net / (size x its root's 1R): one full stop-out is -1R
    at any size and on any root."""
    kind: Literal["daily_stop"] = "daily_stop"
    r_multiple: Annotated[Decimal, Field(gt=0)]

    @computed_field
    @property
    def id(self) -> str:
        return f"daily_stop.{_num(self.r_multiple)}"


class SkipWindow(_Rule):
    kind: Literal["skip_window"] = "skip_window"
    start: time
    end: time

    @model_validator(mode="after")
    def _ordered(self) -> SkipWindow:
        # the id keeps hours and minutes only (_hhmm): a window with seconds, or a
        # time zone, would share its sim id with a different window
        for t in (self.start, self.end):
            if t.second or t.microsecond or t.tzinfo is not None:
                raise ValueError("skip window times must be whole minutes with no time zone (HH:MM)")
        if self.start >= self.end:
            raise ValueError("skip window start must be before end")
        return self

    @computed_field
    @property
    def id(self) -> str:
        return f"skip_window.{_hhmm(self.start)}-{_hhmm(self.end)}"


class NoSizeUpAfterLoss(_Rule):
    kind: Literal["no_size_up_after_loss"] = "no_size_up_after_loss"

    @computed_field
    @property
    def id(self) -> str:
        return "no_size_up_after_loss"


class Cooldown(_Rule):
    kind: Literal["cooldown"] = "cooldown"
    minutes: PositiveInt

    @computed_field
    @property
    def id(self) -> str:
        return f"cooldown.{self.minutes}"


class MaxSize(_Rule):
    kind: Literal["max_size"] = "max_size"
    n: PositiveInt

    @computed_field
    @property
    def id(self) -> str:
        return f"max_size.{self.n}"


class ExitAtPlan(_Rule):
    """Exit only at your stop or your target (exits.py). A process rule: it is
    measured by adherence (tracking.py), never simulated here, because without the
    price path nobody knows what a manual exit would have made at the stop or the
    target. analyze() offers it (EngineResult.process) when an order history shows
    manual exits; it is not evidence of an edge and claims no money."""
    kind: Literal["exit_at_plan"] = "exit_at_plan"

    @computed_field
    @property
    def id(self) -> str:
        return "exit_at_plan"


Rule = CapPerDay | DailyStop | SkipWindow | NoSizeUpAfterLoss | Cooldown | MaxSize | ExitAtPlan
RuleSpec = Annotated[Rule, Field(discriminator="kind")]

SCALING_KINDS = frozenset({"no_size_up_after_loss", "max_size"})
PROCESS_KINDS = frozenset({"exit_at_plan"})  # measured by adherence, never simulated


class OOSResult(BaseModel):
    chosen_on_first_half: RuleSpec
    delta_second_half: Decimal
    holds: bool


class SimResult(BaseModel):
    """One rule replayed over the history.

    `delta` (net_after - net_before) is the number to display and cite for the
    rule. For scaling rules `confidence.delta` is something else: the removal
    delta of the affected decisions, which only labels the pattern.
    """
    rule: RuleSpec
    net_before: Decimal
    net_after: Decimal
    delta: Decimal  # simulated net change: the number to display
    metrics_after: CoreMetrics
    approximate: bool
    n_affected: int
    oos: OOSResult | None
    confidence: Confidence


# --- applying a rule --------------------------------------------------------

# A day function gets one trading day's decisions in (entry_ts, id) order and
# returns, aligned with them, the decision to keep (possibly rescaled) or None.
DayFn = Callable[[list[Decision]], list[Decision | None]]


def _scaled(d: Decision, size: Decimal) -> Decision:
    """d traded at `size` instead: dollar fields scale per contract, points don't."""
    return d.model_copy(deep=True, update={
        "size": size,
        "net_usd": d.net_usd * size / d.size,
        "gross_usd": d.gross_usd * size / d.size,
        "costs_usd": d.costs_usd * size / d.size,
    })


def _keep_if(pred: Callable[[Decision], bool]) -> DayFn:
    return lambda day: [d if pred(d) else None for d in day]


def _daily_stop(k: Decimal, r_by_root: RByRoot) -> DayFn:
    """No new entries once the kept decisions' cumulative result in R has touched -k.

    Each decision counts net / (size x its root's 1R) (segments.r_multiple; roots
    without an R count 0), summed exactly. The running total is checked at every
    exit (simultaneous exits net together), so the stop stays on even if an
    overlapping trade later lifts the day back.
    """
    limit = -Fraction(k)

    def crossed(kept: list[Decision], at: datetime) -> bool:
        by_exit: dict[datetime, Fraction] = defaultdict(Fraction)
        for o in kept:
            x = r_multiple(o, r_by_root)
            if o.exit_ts <= at and x is not None:
                by_exit[o.exit_ts] += x
        cum = Fraction(0)
        for ts in sorted(by_exit):
            cum += by_exit[ts]
            if cum <= limit:
                return True
        return False

    def run(day: list[Decision]) -> list[Decision | None]:
        kept: list[Decision] = []
        out: list[Decision | None] = []
        stopped = False
        for d in day:
            stopped = stopped or crossed(kept, d.entry_ts)
            if stopped:
                out.append(None)
            else:
                kept.append(d)
                out.append(d)
        return out

    return run


def _cooldown(minutes: int) -> DayFn:
    """Drop entries within `minutes` (inclusive) after a kept same-day losing exit."""
    window = timedelta(minutes=minutes)

    def run(day: list[Decision]) -> list[Decision | None]:
        kept: list[Decision] = []
        out: list[Decision | None] = []
        for d in day:
            blocked = any(
                o.outcome == "loss" and timedelta(0) <= d.entry_ts - o.exit_ts <= window
                for o in kept
            )
            out.append(None if blocked else d)
            if not blocked:
                kept.append(d)
        return out

    return run


def _no_size_up(day: list[Decision]) -> list[Decision | None]:
    """After a same-day loss, cap size at the losing decision's (already adjusted) size."""
    out: list[Decision] = []
    for d in day:
        prev = _previous(d, out)
        if prev is not None and prev.outcome == "loss" and d.size > prev.size:
            d = _scaled(d, prev.size)
        out.append(d)
    return out


def _max_size(n: int) -> DayFn:
    cap = Decimal(n)
    return lambda day: [_scaled(d, cap) if d.size > cap else d for d in day]


def _day_fn(rule: Rule, r_by_root: RByRoot) -> DayFn:
    match rule:
        case CapPerDay(n=n):
            return _keep_if(lambda d: d.n_in_day <= n)
        case DailyStop(r_multiple=k):
            return _daily_stop(k, r_by_root)
        case SkipWindow(start=start, end=end):
            return _keep_if(lambda d: not start <= d.entry_ts.astimezone(ET).time() < end)
        case NoSizeUpAfterLoss():
            return _no_size_up
        case Cooldown(minutes=m):
            return _cooldown(m)
        case MaxSize(n=n):
            return _max_size(n)
        case ExitAtPlan():
            raise ValueError("exit_at_plan is a process rule: it is tracked by adherence, never simulated")
    raise TypeError(f"unknown rule {rule!r}")


def _replay(ds: Sequence[Decision], rule: Rule, r_by_root: RByRoot) -> list[Decision | None]:
    """Aligned with ds: each decision's new copy under the rule, or None if dropped."""
    check_r(r_by_root)
    fn = _day_fn(rule, r_by_root)
    days: dict = defaultdict(list)
    for i, d in enumerate(ds):
        days[d.trading_day].append(i)
    out: list[Decision | None] = [None] * len(ds)
    for idx in days.values():
        idx.sort(key=lambda i: (ds[i].entry_ts, ds[i].id))
        for i, new in zip(idx, fn([ds[i] for i in idx]), strict=True):
            out[i] = None if new is None else new if new is not ds[i] else ds[i].model_copy(deep=True)
    return out


def apply_rule(ds: Sequence[Decision], rule: Rule, r_by_root: RByRoot) -> list[Decision]:
    """Kept and adjusted decisions under the rule, as new objects in input order."""
    return [d for d in _replay(ds, rule, r_by_root) if d is not None]


def _net(ds: Sequence[Decision]) -> Decimal:
    return sum((d.net_usd for d in ds), ZERO)


def _delta(ds: Sequence[Decision], rule: Rule, r_by_root: RByRoot) -> Decimal:
    return _net(apply_rule(ds, rule, r_by_root)) - _net(ds)


# --- candidate grid ---------------------------------------------------------

def _window(seg: Segment) -> SkipWindow:
    a, b = seg.key.split("-")
    return SkipWindow(start=time(int(a[:2]), int(a[2:])), end=time(int(b[:2]), int(b[2:])))


def _time_windows(segments: Sequence[Segment]) -> list[SkipWindow]:
    return [_window(s) for s in segments if s.cut == "time" and s.key != OTHER]


def candidate_grid(segments: Sequence[Segment]) -> list[Rule]:
    """The rules tried, in a fixed order. Skip windows: time segments that lost money."""
    losing = [_window(s) for s in segments
              if s.cut == "time" and s.key != OTHER and s.metrics.net < 0]
    return [
        *(CapPerDay(n=n) for n in (1, 2, 3)),
        *(DailyStop(r_multiple=Decimal(k)) for k in (1, 2)),
        *losing,
        NoSizeUpAfterLoss(),
        *(Cooldown(minutes=m) for m in (5, 10, 15)),
        MaxSize(n=1),
    ]


# --- out of sample ----------------------------------------------------------

def _first_half_picks(first: list[Decision], grid: list[Rule], segments: Sequence[Segment],
                      r_by_root: RByRoot) -> dict[str, Rule]:
    """Per family (rule kind), the candidate with the highest first-half delta.

    Ties go to the earlier candidate. Skip-window candidates are every time
    window, not just the grid's: the grid keeps windows that lost money over the
    whole history, and choosing among those would peek at the later half.
    """
    families: dict[str, list[Rule]] = defaultdict(list)
    for rule in grid:
        if rule.kind != "skip_window":
            families[rule.kind].append(rule)
    if any(r.kind == "skip_window" for r in grid):
        families["skip_window"] = _time_windows(segments)
    picks: dict[str, Rule] = {}
    for kind, rules in families.items():
        deltas = [_delta(first, rule, r_by_root) for rule in rules]
        picks[kind] = rules[deltas.index(max(deltas))]  # index() finds the first maximum
    return picks


def _oos_results(ds: Sequence[Decision], grid: list[Rule], segments: Sequence[Segment],
                 r_by_root: RByRoot) -> list[OOSResult | None]:
    first, second = split_halves(ds)
    if not first or not second:
        return [None] * len(grid)
    picks = _first_half_picks(first, grid, segments, r_by_root)
    out = []
    for rule in grid:
        pick = picks[rule.kind]
        d2 = _delta(second, rule, r_by_root)
        out.append(OOSResult(chosen_on_first_half=pick, delta_second_half=d2,
                             holds=rule == pick and d2 > 0))
    return out


# --- simulation -------------------------------------------------------------

def _rule_confidence(rule: Rule, affected: list[Decision], ds: Sequence[Decision],
                     n_cuts: int, delta: Decimal, oos: OOSResult | None) -> Confidence:
    """stats.confidence on the affected decisions. Strong and worth_testing both need
    an out-of-sample hold: without one either label drops to none (a rule that only
    helps where it was chosen is not worth testing). Then any rule whose simulated
    delta is <= 0 is labelled none: a losing rule is never proposed."""
    seg = Segment(cut="sim", key=rule.id, label=rule.id,
                  decision_ids=[d.id for d in affected], metrics=core_metrics(affected))
    conf = confidence(seg, ds, n_cuts)
    if oos is None:
        oos_txt = "fail (a half of the history is empty)"
    else:
        oos_txt = (f"{'pass' if oos.holds else 'fail'} (first-half pick {oos.chosen_on_first_half.id}, "
                   f"later-half delta {oos.delta_second_half:.2f})")
    helps = delta > 0
    reasons = [*conf.reasons, f"out of sample: {oos_txt}",
               f"rule improves net: {'pass' if helps else 'fail'} (delta {delta:.2f})"]
    if rule.kind in SCALING_KINDS:
        reasons.append(f"confidence delta {conf.delta:.2f} is the affected-set removal delta; "
                       f"simulated delta is SimResult.delta ({delta:.2f})")
    label, trades_needed = conf.label, conf.trades_needed
    if not helps and label != "none":
        reasons.append(f"label none: the rule does not improve net (delta {delta:.2f} <= 0), "
                       f"so it is never proposed (was {label})")
        label, trades_needed = "none", None
    elif label in ("strong", "worth_testing") and not (oos is not None and oos.holds):
        reasons.append(f"label none: {label} needs an out-of-sample hold, and it failed")
        label = "none"
    return conf.model_copy(update={"label": label, "trades_needed": trades_needed,
                                   "reasons": reasons})


def simulate_rules(ds: Sequence[Decision], r_by_root: RByRoot,
                   segments: Sequence[Segment]) -> list[SimResult]:
    """Replay the history under every grid rule, in grid order. r_by_root: 1R in
    dollars per contract for each root (see segments.r_multiple)."""
    check_r(r_by_root)
    grid = candidate_grid(segments)
    oos_all = _oos_results(ds, grid, segments, r_by_root)
    net_before = _net(ds)
    results = []
    for rule, oos in zip(grid, oos_all, strict=True):
        replayed = _replay(ds, rule, r_by_root)
        kept = [d for d in replayed if d is not None]
        affected = [d for d, new in zip(ds, replayed, strict=True) if new is None or new.size != d.size]
        net_after = _net(kept)
        delta = net_after - net_before
        results.append(SimResult(
            rule=rule, net_before=net_before, net_after=net_after, delta=delta,
            metrics_after=core_metrics(kept),
            approximate=rule.kind in SCALING_KINDS, n_affected=len(affected), oos=oos,
            confidence=_rule_confidence(rule, affected, ds, len(grid), delta, oos),
        ))
    return results
