"""Resolver: turns a checked DraftReport's `{field.id}` refs into display strings (§9.3).

format_value() renders one registry Field by its kind; resolve() substitutes every
ref in every prose (RefText) field of a DraftReport and returns a ResolvedReport of
the same shape, ids and rule specs kept as they are, plus the report footer.

Display rules (rounding is ROUND_HALF_UP on Decimal; negatives use U+2212 "−"):
- usd: always signed, "$", thousands commas; whole dollars at $100 or more
  ("−$1,510", "+$290"), cents below ("−$45.20", "+$7.05"); zero is "$0".
- amount: dollars that are neither gained nor lost (a planned risk or target): no sign,
  cents only when there are any ("$200", "$187.50").
- pct: the value is a fraction, shown x100 to one decimal ("29.9%").
- pts: two decimals and " pt" ("3.50 pt"). ratio: two decimals and ":1" ("2.31:1").
- num: two decimals, no unit ("3.20"). r: two decimals and "R" ("−1.00R").
- count: integer with thousands commas.
- time: the value is seconds (metrics.median_hold_s); "42s", "12m 34s", "1h 2m".
- date: ISO; text: unchanged.
A value that rounds to zero is shown without a sign.

A ref with the "|abs" modifier ("{find.1.impact|abs}") shows the unsigned magnitude
("$674"). resolve() allows it only where the unsigned amount can't hide a sign:
on a loss-like usd field (loss_like()) whose value is > 0, which always means money
lost. |abs anywhere else (a net, a delta, an average, a rate, 1R, a negative impact)
is a ValueError, so a gain can never be shown as a bare amount after loss words, or
a loss after gain words. Everything else renders signed. format_value() itself
takes unsigned for any numeric kind; |abs on a date or text field is a ValueError.

where_you_stand and each finding's cost are field ids whose numbers the trader sees:
resolve() turns each into a ResolvedStat (id + display). A cost is shown as an
unsigned dollar magnitude ("$1,849"), since its label already says cost. A
where_you_stand stat on a loss-like usd field (max drawdown, costs, an impact) holding
zero or a loss is an unsigned magnitude too ("Max drawdown $1,862", never "+$1,862");
see stat_display(). Signed P&L stats keep their sign: net, gross, average win and
average loss ("−$32.83"), expectancy.

Display fields, so the web shows strings only and never reads the EngineResult:
- each next_100 target gets baseline_display and target_display, its
  "<target_id>.baseline" and ".target" fields formatted by format_value() (the same
  rules as any ref: a usd expectancy is signed, "$0" unsigned); baseline_display is
  None when the target has no baseline (the starter goal).
- each finding gets confidence (the "<confidence_from>.label" code) and
  confidence_label, its human name (CONFIDENCE_LABELS).
- each playbook rule gets rule_text, a plain sentence from rule_text(); a rule's own
  parameter is printed as the spec holds it ("2R", "09:30").
These come from engine code only; the model writes none of them. They default to
None so a report stored before they existed still loads; resolve() always sets them
(except a target's missing baseline).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict
from pydantic import Field as PydField

from coach_engine.coach.schema import REF_TOKEN, CycleDraftReport, DraftReport
from coach_engine.result import EngineResult, Field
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

FOOTER = "Not investment advice."
MINUS = "\u2212"

_CENT = Decimal("0.01")
_TENTH = Decimal("0.1")
_ONE = Decimal(1)


class UnknownRefError(KeyError):
    """A `{field.id}` ref names no field in the EngineResult registry."""

    def __init__(self, ref: str) -> None:
        super().__init__(ref)
        self.ref = ref

    def __str__(self) -> str:
        return f"unknown field ref {{{self.ref}}}: not in the EngineResult registry"


# usd fields that hold money lost when positive, by last id component: a finding's or
# segment's impact (positive when the trades hurt), costs and commissions, and the
# drawdowns (positive magnitudes). Not 1R (meta.r_usd, meta.r.<root>.usd): a risk
# unit, not money lost.
LOSS_LIKE = frozenset({"impact", "costs", "max_drawdown", "max_dd_eod", "max_dd_realized",
                       "est_intraday_trailing"})
# an impact's chance baseline ("find.1.confidence.baseline.p50") is an impact as well
_IMPACT_OWNERS = ("find.", "seg.", "unsure.")


def loss_like(ref: str, field: Field) -> bool:
    """True for a usd field whose positive value is money lost (see LOSS_LIKE)."""
    if field.kind != "usd":
        return False
    return ref.rsplit(".", 1)[-1] in LOSS_LIKE or (
        ref.startswith(_IMPACT_OWNERS) and ".confidence.baseline." in ref)


def abs_allowed(ref: str, field: Field) -> bool:
    """True when `{ref|abs}` is allowed: a loss-like usd field holding a loss (> 0)."""
    return loss_like(ref, field) and _dec(field.value) > 0  # type: ignore[arg-type]


def stat_display(ref: str, field: Field) -> str:
    """The display string of a field shown as a stat (where_you_stand, a cycle stat).

    A loss-like usd field (loss_like(): a drawdown, costs, an impact) holding zero or
    a loss (>= 0) is an unsigned magnitude ("$1,862"), as a finding's cost is: its
    label already says what it is, and "+$1,862" would read as a gain. A negative
    loss-like value (costs below zero from rebates, an impact that helped) keeps its
    sign so a gain never shows as a bare amount. Every other field is format_value().
    """
    if loss_like(ref, field) and _dec(field.value) >= 0:  # type: ignore[arg-type]
        return _usd_mag(_dec(field.value))  # type: ignore[arg-type]
    return format_value(field)


def lookup(fields: Mapping[str, Field], ref: str) -> Field:
    """The registry field named by ref; UnknownRefError if there is none (a
    ref-shaped token that is no field id, such as "5.0", is never a key)."""
    if ref not in fields:
        raise UnknownRefError(ref)
    return fields[ref]


def require_prefix(fields: Mapping[str, Field], ref: str) -> str:
    """ref as a group prefix ("find.1.confidence"): some registry key must start
    with ref plus "."; UnknownRefError otherwise."""
    start = f"{ref}."
    if not any(k.startswith(start) for k in fields):
        raise UnknownRefError(ref)
    return ref


def _dec(v: Decimal | int | str) -> Decimal:
    return v if isinstance(v, Decimal) else Decimal(str(v))


def _round(v: Decimal, q: Decimal) -> Decimal:
    return v.quantize(q, rounding=ROUND_HALF_UP)


def _signed(r: Decimal, body: str) -> str:
    """Prefix a minus when the rounded value r is negative (never for a rounded zero)."""
    return f"{MINUS}{body}" if r < 0 else body


def _usd_mag(v: Decimal) -> str:
    """|v| as "$1,510" ($100 or more), "$45.20" (below) or "$0" (rounds to zero).

    Cents decide the range; whole dollars are then rounded from v itself, once
    (100.495 is "$100", not "$101" by way of 100.50).
    """
    cents = abs(_round(v, _CENT))
    if cents == 0:
        return "$0"
    return f"${_round(abs(v), _ONE):,.0f}" if cents >= 100 else f"${cents:,.2f}"


def _amount(v: Decimal) -> str:
    """A planned amount as the trader would type it: "$200", "$187.50"."""
    cents = _round(abs(v), _CENT)
    return f"${cents:,.0f}" if cents == cents.to_integral_value() else f"${cents:,.2f}"


def _usd(v: Decimal) -> str:
    r = _round(v, _CENT)
    if r == 0:
        return "$0"
    return f"{MINUS if r < 0 else '+'}{_usd_mag(v)}"


def _time(v: Decimal) -> str:
    s = int(_round(v, _ONE))
    sign = MINUS if s < 0 else ""
    s = abs(s)
    if s < 60:
        return f"{sign}{s}s"
    if s < 3600:
        return f"{sign}{s // 60}m {s % 60}s"
    return f"{sign}{s // 3600}h {s % 3600 // 60}m"


def format_value(field: Field, unsigned: bool = False) -> str:
    """The display string for one registry field, by its kind.

    unsigned (a "{id|abs}" ref): the magnitude of a numeric field, with no sign;
    ValueError for a date or text field.
    """
    v, kind = field.value, field.kind
    if unsigned and kind in ("date", "text"):
        raise ValueError(f"|abs needs a numeric field, not a {kind!r} one")
    if kind == "date":
        return v.isoformat() if isinstance(v, date) else str(v)
    if kind == "text":
        return str(v)
    d = abs(_dec(v)) if unsigned else _dec(v)
    if kind == "usd":
        return _usd_mag(d) if unsigned else _usd(d)
    if kind == "amount":
        return _amount(d)
    if kind == "pct":
        r = _round(d * 100, _TENTH)
        return _signed(r, f"{abs(r)}%")
    if kind == "pts":
        r = _round(d, _CENT)
        return _signed(r, f"{abs(r)} pt")
    if kind == "ratio":
        r = _round(d, _CENT)
        return _signed(r, f"{abs(r)}:1")
    if kind == "num":
        r = _round(d, _CENT)
        return _signed(r, f"{abs(r)}")
    if kind == "r":
        r = _round(d, _CENT)
        return _signed(r, f"{abs(r)}R")
    if kind == "count":
        r = _round(d, _ONE)
        return _signed(r, f"{abs(r):,.0f}")
    if kind == "time":
        return _time(d)
    raise ValueError(f"unknown field kind {kind!r}")


# --- display fields -----------------------------------------------------------

# A confidence label code (stats.Label) -> the name the trader sees on the chip.
CONFIDENCE_LABELS: dict[str, str] = {
    "strong": "Strong",
    "worth_testing": "Worth testing",
    "too_early": "Too early to tell",
    "none": "Not clear",
}


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def rule_text(rule: Rule) -> str:
    """The rule as a plain sentence ("At most 2 trades a day"). Parameters are shown
    as the spec holds them: a count as is, an R multiple without trailing zeros
    ("1.5R"), a skip window's clock times as HH:MM in ET (simulate filters on ET)."""
    match rule:
        case CapPerDay(n=n):
            return f"At most {_plural(n, 'trade', 'trades')} a day"
        case DailyStop(r_multiple=r):
            return f"Stop for the day once you are down {format(r.normalize(), 'f')}R"
        case SkipWindow(start=start, end=end):
            return f"No new trades from {start:%H:%M} to {end:%H:%M} ET"
        case NoSizeUpAfterLoss():
            return "Don't size up after a loss"
        case Cooldown(minutes=m):
            return f"After a losing trade, wait {_plural(m, 'minute', 'minutes')} before the next entry"
        case MaxSize(n=n):
            return f"Trade at most {_plural(n, 'contract', 'contracts')}"
        case ExitAtPlan():
            return "Exit only at your stop or your target"
    raise ValueError(f"no sentence for rule kind {rule.kind!r}")


# --- resolved report --------------------------------------------------------

class _Resolved(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ResolvedStat(_Resolved):
    """A field id the trader sees as a number, with its display string."""
    field_id: str
    display: str


class ResolvedFinding(_Resolved):
    finding_id: str
    title: str
    evidence: str
    cost: ResolvedStat  # display is an unsigned dollar magnitude
    confidence_from: str
    confidence: str | None = None  # the label code ("strong"), for styling the chip
    confidence_label: str | None = None  # its name ("Strong"); None only in a pre-display-fields report


class ResolvedRule(_Resolved):
    rule: RuleSpec
    why: str
    based_on: list[str]
    rule_text: str | None = None  # rule_text(rule); None only in a pre-display-fields report


class ResolvedTarget(_Resolved):
    target_id: str
    why: str
    baseline_display: str | None = None  # None: no baseline (the starter goal), or an old report
    target_display: str | None = None  # None only in a pre-display-fields report


class ResolvedUnsure(_Resolved):
    segment_id: str
    note: str


class ResolvedRiskSize(_Resolved):
    """What the plan means at one traded size."""
    root: str
    contracts: str
    stop: str
    risk: str
    target: str | None = None
    n: str


class ResolvedRisk(_Resolved):
    """The trader's own risk plan against their record (coach_engine.risk). Engine
    strings only: the model writes none of it."""
    basis: str  # usd | points | record
    tolerance: str  # the slippage room in R behind the "of" counts
    plan: list[ResolvedStat]
    results: list[ResolvedStat]
    sizes: list[ResolvedRiskSize]


class ResolvedReport(_Resolved):
    """DraftReport with every prose field's refs replaced by display strings."""
    headline: str
    where_you_stand: list[ResolvedStat]
    findings: list[ResolvedFinding]
    playbook: list[ResolvedRule]
    next_100: list[ResolvedTarget]
    not_sure_yet: list[ResolvedUnsure]
    footer: str = FOOTER
    # None (left out of the dump): the trader set no risk or target, or an older report
    risk: ResolvedRisk | None = PydField(default=None, exclude_if=lambda v: v is None)


class ResolvedChange(_Resolved):
    """A cycle comparison: the coach's note, plus the engine's verdict, direction and
    before/after display strings (the verdict shown is the engine's, never the model's)."""
    comparison_id: str
    note: str
    verdict: str
    direction: str
    before: ResolvedStat | None
    after: ResolvedStat | None


class ResolvedRuleVerdict(_Resolved):
    rule_ref: str
    rule: RuleSpec  # the plan's rule, from the engine
    rule_text: str | None = None  # rule_text(rule)
    decision: str  # keep | drop
    why: str
    days_kept: ResolvedStat
    days_total: ResolvedStat


class ResolvedCycleReview(_Resolved):
    cycle_no: ResolvedStat
    summary: str
    changes: list[ResolvedChange]
    rules: list[ResolvedRuleVerdict]


class ResolvedCycleReport(ResolvedReport):
    """A cycle review: the full report (its playbook and next_100 are the next plan) plus cycle_review."""
    cycle_review: ResolvedCycleReview


def load_resolved(text: str | bytes) -> ResolvedReport:
    """A stored report JSON as ResolvedCycleReport when it holds a cycle_review, else ResolvedReport."""
    data: Any = json.loads(text)
    if isinstance(data, dict) and "cycle_review" in data:
        return ResolvedCycleReport.model_validate(data)
    return ResolvedReport.model_validate(data)


_RISK_PLAN = ("risk_usd", "stop_pts", "reward_r", "target_usd", "target_pts", "target_breakeven_wr")
_RISK_RESULTS = ("avg_win_r", "avg_loss_r", "expectancy_r", "net_r", "worst_r")
_RISK_COUNTS = (("n_at_target", "n_wins", "at_target_share"), ("n_over_risk", "n_losses", "over_risk_share"),
                ("n_stops_over_risk", "n_stops", None))


def risk_section(result: EngineResult) -> ResolvedRisk | None:
    """result.risk as display strings; a count reads "12 of 57 (21.1%)"."""
    if result.risk is None:
        return None
    fields = result.registry.fields

    def show(name: str) -> str:
        return format_value(lookup(fields, f"risk.{name}"))

    def stats(names: tuple[str, ...]) -> list[ResolvedStat]:
        return [ResolvedStat(field_id=f"risk.{x}", display=show(x)) for x in names if f"risk.{x}" in fields]

    results = stats(_RISK_RESULTS)
    for count, total, share in _RISK_COUNTS:
        if f"risk.{count}" not in fields or lookup(fields, f"risk.{total}").value == 0:
            continue
        pct = f" ({show(share)})" if share else ""
        results.append(ResolvedStat(field_id=f"risk.{count}", display=f"{show(count)} of {show(total)}{pct}"))

    def size(ref: str) -> ResolvedRiskSize:
        def cell(name: str) -> str:
            return format_value(lookup(fields, f"{ref}.{name}"))
        fits = lookup(fields, f"{ref}.stop_pts").value != 0  # 0: the dollar risk is under a tick here
        return ResolvedRiskSize(root=cell("root"), contracts=cell("contracts"), n=cell("n"),
                                stop=cell("stop_pts") if fits else "Under a tick", risk=cell("risk_usd"),
                                target=cell("target_pts") if fits and f"{ref}.target_pts" in fields else None)

    return ResolvedRisk(basis=result.risk.basis, tolerance=show("tolerance_r"), plan=stats(_RISK_PLAN),
                        results=results, sizes=[size(s.ref) for s in result.risk.sizes])


def resolve(draft: DraftReport, result: EngineResult) -> ResolvedReport:
    """Substitute every `{field.id}` in draft's prose with its formatted value
    (`{field.id|abs}` with its unsigned magnitude; ValueError unless abs_allowed()).

    where_you_stand and each finding's cost become ResolvedStats (cost must be a usd
    field and shows as an unsigned magnitude). confidence_from is a group prefix
    (e.g. "find.1.confidence") and is kept as an id once some registry key starts
    with it plus ".". Raises UnknownRefError for any ref, stat, cost or prefix not in
    result.registry, and for a finding's "<confidence_from>.label" or a target's
    "<target_id>.target" (its ".baseline" may be missing). based_on and item ids are
    kept as they are. See the module docstring for the display fields.
    """
    fields = result.registry.fields

    def stat(ref: str) -> ResolvedStat:
        return ResolvedStat(field_id=ref, display=stat_display(ref, lookup(fields, ref)))

    def cost(ref: str) -> ResolvedStat:
        fld = lookup(fields, ref)
        if fld.kind != "usd":
            raise ValueError(f"finding cost {ref!r} must be a usd field, not {fld.kind!r}")
        return ResolvedStat(field_id=ref, display=_usd_mag(_dec(fld.value)))

    def sub(text: str) -> str:
        def one(m: re.Match[str]) -> str:
            ref, unsigned = m.group(1), m.group(2) is not None
            fld = lookup(fields, ref)
            if unsigned and fld.kind not in ("date", "text") and not abs_allowed(ref, fld):
                raise ValueError(f"{{{ref}|abs}}: |abs is only for a loss-like usd field holding a loss")
            return format_value(fld, unsigned=unsigned)
        return REF_TOKEN.sub(one, text)

    def finding(x) -> ResolvedFinding:
        title, evidence, worth = sub(x.title), sub(x.evidence), cost(x.cost)  # in field order
        prefix = require_prefix(fields, x.confidence_from)
        code = str(lookup(fields, f"{prefix}.label").value)
        if code not in CONFIDENCE_LABELS:
            raise ValueError(f"{prefix}.label: unknown confidence label {code!r}")
        return ResolvedFinding(finding_id=x.finding_id, title=title, evidence=evidence,
                               cost=worth, confidence_from=prefix,
                               confidence=code, confidence_label=CONFIDENCE_LABELS[code])

    def target(x) -> ResolvedTarget:
        baseline = fields.get(f"{x.target_id}.baseline")
        return ResolvedTarget(target_id=x.target_id, why=sub(x.why),
                              baseline_display=format_value(baseline) if baseline is not None else None,
                              target_display=format_value(lookup(fields, f"{x.target_id}.target")))

    report = ResolvedReport(
        headline=sub(draft.headline),
        where_you_stand=[stat(x) for x in draft.where_you_stand],
        findings=[finding(x) for x in draft.findings],
        playbook=[ResolvedRule(rule=x.rule, why=sub(x.why), based_on=list(x.based_on), rule_text=rule_text(x.rule))
                  for x in draft.playbook],
        next_100=[target(x) for x in draft.next_100],
        not_sure_yet=[ResolvedUnsure(segment_id=x.segment_id, note=sub(x.note)) for x in draft.not_sure_yet],
        risk=risk_section(result),
    )
    if not isinstance(draft, CycleDraftReport):
        return report
    cycle = getattr(result, "cycle", None)  # a coach_engine.cycle.CycleResult
    if cycle is None:
        raise ValueError("a cycle review needs a cycle result")
    comparisons = {c.ref: c for c in cycle.comparisons}
    plan_rules = {r.ref: r.rule for r in cycle.rules}

    def maybe(ref: str) -> ResolvedStat | None:
        return stat(ref) if ref in fields else None

    changes = []
    for x in draft.cycle_review.changes:
        c = comparisons.get(x.comparison_id)
        if c is None:
            raise UnknownRefError(x.comparison_id)
        changes.append(ResolvedChange(comparison_id=x.comparison_id, note=sub(x.note), verdict=c.verdict,
                                      direction=c.direction, before=maybe(f"{c.ref}.before"),
                                      after=maybe(f"{c.ref}.after")))
    rules = []
    for x in draft.cycle_review.rules:
        if x.rule_ref not in plan_rules:
            raise UnknownRefError(x.rule_ref)
        rules.append(ResolvedRuleVerdict(rule_ref=x.rule_ref, rule=plan_rules[x.rule_ref],
                                         rule_text=rule_text(plan_rules[x.rule_ref]), decision=x.decision,
                                         why=sub(x.why), days_kept=stat(f"{x.rule_ref}.days_kept"),
                                         days_total=stat(f"{x.rule_ref}.days_total")))
    review = ResolvedCycleReview(cycle_no=stat("cycle.no"), summary=sub(draft.cycle_review.summary),
                                 changes=changes, rules=rules)
    return ResolvedCycleReport(**dict(report), cycle_review=review)
