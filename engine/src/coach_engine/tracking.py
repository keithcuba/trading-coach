"""Adherence and progress for an adopted plan over the current cycle (spec 5, 9.5).

A Plan is the rules and targets a trader adopted, and when. The cycle is the
first CYCLE_LEN decisions entered at or after `adopted_at`, in (entry_ts, id)
order; decisions before it are ignored entirely, even earlier on the same day
(a cap counts only the day's cycle decisions, a daily stop sums only their R).

Rules are checked on the trader's actual history, not a replay: a decision
breaks a rule if it should not have been taken, given what really happened
before it that day (simulate.py drops or rescales decisions instead, so an
entry it drops never blocks a later one; here every real loss does).

- cap_per_day(n): the decision is the day's (n+1)th or later cycle decision.
- daily_stop(k): at its entry, the day's cycle decisions that had exited
  (exit_ts <= entry_ts) had at some exit touched -k R in total, each counted as
  net / (size x its root's 1R) (segments.r_multiple). If one of those exited
  decisions is on a root without 1R, the stop can't be measured for this entry:
  the decision is "unmeasured", neither kept nor broken.
- skip_window(start, end): it was entered in [start, end) ET.
- no_size_up_after_loss: the previous same-day decision that had exited
  (segments._previous) was a loss and this one is bigger.
- cooldown(m): it was entered 0..m minutes (inclusive) after a same-day losing exit.
- max_size(n): its size is above n.
- exit_at_plan: not every exit of the decision was at its stop or its target
  (exits.py: its exit_kind is "manual" or "mixed"). A decision whose exits are
  unclassified (no order history, or an exit fill linked to no order) is
  "unmeasured", neither kept nor broken. A process rule: adherence is the whole
  measure, nothing is simulated.

Day rules (cap, stop, window) are judged per trading day and decision rules
(size, cooldown) per decision:

- days_kept / days_total: trading days in the cycle with a decision, and those on
  which no decision broke the rule. The same test for both scopes: for a decision
  rule a day counts as kept when every decision that day kept the rule.
- decisions_kept / decisions_total: cycle decisions, and those that kept the rule.
- net_kept / net_broken: for a day rule, the net of every decision on kept days /
  on broken days (a day that breaks the cap is judged as a whole); for a decision
  rule, the net of the kept / broken decisions themselves.
- days_unmeasured / decisions_unmeasured / net_unmeasured: only a daily stop and
  exit_at_plan have them. A day with an unmeasured decision is unmeasured unless a decision that day
  broke the stop; it is never counted as kept, and its net goes to net_unmeasured.

Target status: "too_early" under MIN_DECISIONS cycle decisions. From then on
"on_track" when the cycle's value so far is at least the target (win_rate,
expectancy: higher is better) or at most the target (trades_per_day: lower is
better), else "behind"; a value that is undefined (e.g. a win rate with only
scratches) is "behind". It is a point comparison, not a significance test: the
cycle review decides whether a change is real (spec 5, item 6).

starter_trades (the new trader's first-50 goal, coach.starter): over the first
STARTER_TRADES cycle decisions, value = the decisions that kept every plan rule
(an unmeasured decision is not kept), of = STARTER_TRADES. "too_early" under
MIN_DECISIONS decisions, then "on_track" when kept / decisions >= STARTER_ON_TRACK,
else "behind".

register_tracking() adds the fields to an EngineResult's registry under
"track.rule.<i>.*" (i from 1, in plan order), "track.target.<metric_id>.*" and
"track.cycle.*", leaving analyze()'s own fields as they are.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, model_validator

from coach_engine.coach.starter import STARTER_TRADES
from coach_engine.exits import kept_at_plan
from coach_engine.ids import safe_token
from coach_engine.metrics import core_metrics
from coach_engine.models import Decision
from coach_engine.result import EngineResult, Kind, _register
from coach_engine.segments import RByRoot, _previous, check_r, r_multiple
from coach_engine.simulate import (
    CapPerDay,
    Cooldown,
    DailyStop,
    ExitAtPlan,
    MaxSize,
    NoSizeUpAfterLoss,
    Rule,
    RuleSpec,
    SkipWindow,
)
from coach_engine.timeutil import ET

CYCLE_LEN = 100  # decisions per cycle (spec 9.5; adjustable later)
MIN_DECISIONS = 20  # below this a target's status is too_early
STARTER_ON_TRACK = Fraction(4, 5)  # share of starter decisions that kept every rule
ZERO = Decimal(0)

MetricId = Literal["win_rate", "trades_per_day", "expectancy", "starter_trades"]
Status = Literal["on_track", "behind", "too_early"]
Scope = Literal["day", "decision"]

DAY_KINDS = frozenset({"cap_per_day", "daily_stop", "skip_window"})
_LOWER_IS_BETTER = frozenset({"trades_per_day"})
_METRIC_KINDS: dict[str, Kind] = {"win_rate": "pct", "trades_per_day": "num", "expectancy": "usd",
                                  "starter_trades": "count"}
Days = dict[date, list[Decision]]  # trading day -> its cycle decisions, in (entry_ts, id) order
Flag = Literal["kept", "broken", "unmeasured"]


# --- the plan ---------------------------------------------------------------

class PlanTarget(BaseModel):
    """An adopted target (from a TargetCandidate): the metric and the value to reach."""
    model_config = ConfigDict(frozen=True, extra="forbid")
    metric_id: MetricId
    target: Decimal


class Plan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    rules: list[RuleSpec]
    targets: list[PlanTarget]
    adopted_at: AwareDatetime

    @model_validator(mode="after")
    def _one_target_per_metric(self) -> Plan:
        ids = [t.metric_id for t in self.targets]
        if len(ids) != len(set(ids)):
            raise ValueError("a plan holds at most one target per metric")
        return self


# --- results ----------------------------------------------------------------

class RuleAdherence(BaseModel):
    rule: RuleSpec
    scope: Scope
    days_kept: int
    days_total: int
    decisions_kept: int
    decisions_total: int
    net_kept: Decimal
    net_broken: Decimal
    days_unmeasured: int = 0  # daily stop and exit_at_plan only: see the module docstring
    decisions_unmeasured: int = 0
    net_unmeasured: Decimal = ZERO


class TargetProgress(BaseModel):
    metric_id: MetricId
    target: Decimal
    value: Decimal | None  # the metric over the cycle so far
    n_so_far: int
    of: int = CYCLE_LEN  # STARTER_TRADES for starter_trades
    status: Status


class Tracking(BaseModel):
    per_rule: list[RuleAdherence]
    per_target: list[TargetProgress]
    n_so_far: int  # cycle decisions so far
    of: int = CYCLE_LEN
    cycle_start: datetime | None  # entry of the cycle's first decision


# --- checking rules ---------------------------------------------------------

def _stopped(d: Decision, day: list[Decision], limit: Fraction, r_by_root: RByRoot) -> Flag:
    by_exit: dict[datetime, Fraction] = defaultdict(Fraction)
    for o in day:
        if o is not d and o.exit_ts <= d.entry_ts:
            x = r_multiple(o, r_by_root)
            if x is None:
                return "unmeasured"  # an exit on a root without 1R: the day's R is unknown
            by_exit[o.exit_ts] += x
    cum = Fraction(0)
    for ts in sorted(by_exit):
        cum += by_exit[ts]
        if cum <= limit:
            return "broken"
    return "kept"


def _flags(rule: Rule, day: list[Decision], r_by_root: RByRoot | None) -> list[Flag]:
    """Aligned with day (one trading day's cycle decisions in (entry_ts, id) order)."""
    if isinstance(rule, DailyStop):
        assert r_by_root is not None
        return [_stopped(d, day, -Fraction(rule.r_multiple), r_by_root) for d in day]
    if isinstance(rule, ExitAtPlan):
        return [("unmeasured" if (k := kept_at_plan(d)) is None else "kept" if k else "broken")
                for d in day]
    return ["broken" if b else "kept" for b in _broken(rule, day)]


def _broken(rule: Rule, day: list[Decision]) -> list[bool]:
    match rule:
        case CapPerDay(n=n):
            return [i >= n for i in range(len(day))]
        case SkipWindow(start=start, end=end):
            return [start <= d.entry_ts.astimezone(ET).time() < end for d in day]
        case NoSizeUpAfterLoss():
            out = []
            for d in day:
                prev = _previous(d, day)
                out.append(prev is not None and prev.outcome == "loss" and d.size > prev.size)
            return out
        case Cooldown(minutes=m):
            window = timedelta(minutes=m)
            return [any(o is not d and o.outcome == "loss"
                        and timedelta(0) <= d.entry_ts - o.exit_ts <= window for o in day)
                    for d in day]
        case MaxSize(n=n):
            return [d.size > n for d in day]
    raise TypeError(f"unknown rule {rule!r}")


def _net(ds: Sequence[Decision]) -> Decimal:
    return sum((d.net_usd for d in ds), ZERO)


def _adherence(rule: Rule, days: Days, flags_by_day: dict[date, list[Flag]]) -> RuleAdherence:
    scope: Scope = "day" if rule.kind in DAY_KINDS else "decision"
    n_days: dict[Flag, int] = dict.fromkeys(("kept", "broken", "unmeasured"), 0)
    n_dec = dict(n_days)
    net: dict[Flag, Decimal] = dict.fromkeys(n_days, ZERO)
    for day_ts, day in days.items():
        flags = flags_by_day[day_ts]
        day_flag: Flag = ("broken" if "broken" in flags
                          else "unmeasured" if "unmeasured" in flags else "kept")
        n_days[day_flag] += 1
        for d, f in zip(day, flags, strict=True):
            n_dec[f] += 1
            net[day_flag if scope == "day" else f] += d.net_usd
    return RuleAdherence(rule=rule, scope=scope, days_kept=n_days["kept"], days_total=len(days),
                         decisions_kept=n_dec["kept"], decisions_total=sum(n_dec.values()),
                         net_kept=net["kept"], net_broken=net["broken"],
                         days_unmeasured=n_days["unmeasured"],
                         decisions_unmeasured=n_dec["unmeasured"],
                         net_unmeasured=net["unmeasured"])


# --- progress ---------------------------------------------------------------

def _status(metric_id: str, value: Decimal | None, target: Decimal, n: int) -> Status:
    if n < MIN_DECISIONS:
        return "too_early"
    if value is None:
        return "behind"
    met = value <= target if metric_id in _LOWER_IS_BETTER else value >= target
    return "on_track" if met else "behind"


def _starter(t: PlanTarget, cycle: list[Decision], kept_all: set[str]) -> TargetProgress:
    first = cycle[:STARTER_TRADES]
    kept = sum(d.id in kept_all for d in first)
    n = len(first)
    status: Status = ("too_early" if n < MIN_DECISIONS
                      else "on_track" if Fraction(kept, n) >= STARTER_ON_TRACK else "behind")
    return TargetProgress(metric_id=t.metric_id, target=t.target, value=Decimal(kept),
                          n_so_far=n, of=STARTER_TRADES, status=status)


def _progress(cycle: list[Decision], targets: Sequence[PlanTarget],
              kept_all: set[str]) -> list[TargetProgress]:
    m = core_metrics(cycle) if cycle else None
    out = []
    for t in targets:
        if t.metric_id == "starter_trades":
            out.append(_starter(t, cycle, kept_all))
            continue
        value = None if m is None else getattr(m, t.metric_id)
        out.append(TargetProgress(metric_id=t.metric_id, target=t.target, value=value,
                                  n_so_far=len(cycle),
                                  status=_status(t.metric_id, value, t.target, len(cycle))))
    return out


def track(ds: Sequence[Decision], plan: Plan, r_by_root: RByRoot | None = None) -> Tracking:
    """Adherence to each plan rule and progress toward each plan target over the
    current cycle (see the module docstring). r_by_root (1R in dollars per contract
    per root, e.g. from EngineResult.meta.r) is needed only for a daily stop."""
    if any(isinstance(r, DailyStop) for r in plan.rules):
        if r_by_root is None:
            raise ValueError("a daily stop needs 1R per root (r_by_root)")
        check_r(r_by_root)
    cycle = sorted((d for d in ds if d.entry_ts >= plan.adopted_at),
                   key=lambda d: (d.entry_ts, d.id))[:CYCLE_LEN]
    days: Days = defaultdict(list)
    for d in cycle:
        days[d.trading_day].append(d)  # cycle is sorted, so each day is in order
    flags = [{k: _flags(r, day, r_by_root) for k, day in days.items()} for r in plan.rules]
    kept_all = {d.id for k, day in days.items() for i, d in enumerate(day)
                if all(f[k][i] == "kept" for f in flags)}
    return Tracking(
        per_rule=[_adherence(r, days, f) for r, f in zip(plan.rules, flags, strict=True)],
        per_target=_progress(cycle, plan.targets, kept_all),
        n_so_far=len(cycle),
        cycle_start=cycle[0].entry_ts if cycle else None,
    )


# --- registry ---------------------------------------------------------------

_RULE_KINDS: dict[str, Kind] = {
    **dict.fromkeys(("days_kept", "days_total", "decisions_kept", "decisions_total",
                     "days_unmeasured", "decisions_unmeasured"), "count"),
    **dict.fromkeys(("net_kept", "net_broken", "net_unmeasured"), "usd"),
    "scope": "text",
}
_CYCLE_KINDS: dict[str, Kind] = {"n_so_far": "count", "of": "count", "cycle_start": "text"}


def register_tracking(result: EngineResult, tracking: Tracking) -> None:
    """Add tracking's values to result.registry (track.rule.<i>.*, track.target.<id>.*,
    track.cycle.*). analyze()'s fields are unchanged; registering twice raises (duplicate id)."""
    reg = result.registry
    _register(reg, "track.cycle", tracking.model_dump(include={"n_so_far", "of", "cycle_start"}),
              _CYCLE_KINDS)
    for i, a in enumerate(tracking.per_rule, start=1):
        _register(reg, f"track.rule.{i}", a.model_dump(), _RULE_KINDS)
    for p in tracking.per_target:
        kind = _METRIC_KINDS[p.metric_id]
        _register(reg, f"track.target.{safe_token(p.metric_id)}", p.model_dump(),
                  {"value": kind, "target": kind, "n_so_far": "count", "of": "count",
                   "status": "text"})
