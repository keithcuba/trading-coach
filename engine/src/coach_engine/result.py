"""EngineResult: the one structured result the coach may take numbers from (spec 9.2, 9.3).

analyze() runs the whole pipeline over fills: trades, decisions, core metrics,
segment cuts with confidence, rule simulations, target candidates and
per-account drawdown. Every value the report may cite is also registered in a
flat FieldRegistry under a stable, dot-joined id (e.g. "core.win_rate",
"seg.time.0930-0940.net", "sim.cap_per_day.2.delta"). Id components use only
[A-Za-z0-9_-]; segment keys and rule parameters go through ids.safe_token
("3+" -> "3plus", "<1m" -> "lt1m", "1.5" -> "1_5"). The registry is built by
walking the result's own sections, so it is complete by construction:

- an item's `ref` is its id prefix ("seg.nth.3plus", "find.1", "sim.cap_per_day.2",
  "target.win_rate", "acct.ACC1", "open.1"); `meta` and `core` use their names;
- `metrics` folds into the prefix ("seg.nth.3plus.win_rate"), `metrics_after`
  becomes "after" ("sim.cap_per_day.2.after.net");
- nested objects add their key ("sim.cap_per_day.2.rule.n");
- None is never registered; decision ids, reasons and target inputs are not values.

With an order history only (both left out of every dump otherwise, so output without
one is unchanged): `exits` (exits.py; "exits.n_plan", "exits.plan_share",
"exits.manual.net", "exits.short_hold.manual_share": counts, shares and observed
nets of decisions closed at the stop or target vs by hand; never a counterfactual)
and `process` (the exit_at_plan process rule, ref "process.exit_at_plan", offered
when manual exits are present; "process.exit_at_plan.rule.kind").

Accounts are aliased ACC1, ACC2, ... (sorted by name; accounts named only in
warnings come after those in the fills, then any others in `accounts`) in the
registry and in llm_view(), which is the only thing meant for the Anthropic API.
Neither ever holds a real name: analyze() replaces every known real name inside
warning messages with its alias, and llm_view() refuses (PrivacyError) to return
anything that holds a real account name, fill id or decision id.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from statistics import median
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field as PydField, model_validator

from coach_engine.coach.starter import (
    STARTER_METRIC,
    hidden_labels,
    shown_labels,
    starter_rules,
    starter_target,
)
from coach_engine.contracts import CONTRACT_SPECS
from coach_engine.decisions import group_decisions
from coach_engine.drawdown import account_drawdown
from coach_engine.exits import classify_exits, exit_stats
from coach_engine.ids import FIELD_ID, process_ref, safe_token, sim_ref, starter_ref
from coach_engine.metrics import CoreMetrics, core_metrics
from coach_engine.models import AccountInfo, Decision, Fill, Order
from coach_engine.reconstruct import build_trades
from coach_engine.risk import RiskOut, check_positive, risk_report
from coach_engine.segments import OTHER, RBasis, Segment, build_segments, loss_followups
from coach_engine.simulate import ExitAtPlan, RuleSpec, SimResult, simulate_rules
from coach_engine.stats import Baseline, Label, confidence
from coach_engine.targets import target_candidates
from coach_engine.true_r import RootStops, has_usable_stop, match_stops, order_stop_r

NEW_TRADER_N = 30  # spec 9.6: "new" under about 30 decisions
WEIGHTS = {"strong": Decimal(1), "worth_testing": Decimal("0.5")}

# num: a plain number (trades_per_day, profit_factor); r: a multiple of 1R; ratio: reward to risk "x:1";
# amount: dollars that are neither a gain nor a loss (a planned risk or target), never negative, shown unsigned
Kind = Literal["pct", "usd", "amount", "pts", "count", "ratio", "num", "r", "time", "date", "text"]
NUMERIC_KINDS = frozenset({"pct", "usd", "amount", "pts", "count", "ratio", "num", "r", "time"})
Level = Literal["new", "experienced"]


# --- field registry ---------------------------------------------------------

class Field(BaseModel):
    """One citable value. Numbers are Decimal (int for whole counts); JSON keeps Decimals as strings."""

    value: Decimal | int | str | date
    kind: Kind

    @model_validator(mode="before")
    @classmethod
    def _from_json(cls, data: Any) -> Any:
        # JSON gives Decimals and dates back as strings: restore them from the kind.
        if isinstance(data, dict) and isinstance(data.get("value"), str):
            kind = data.get("kind")
            if kind in NUMERIC_KINDS:
                data = {**data, "value": Decimal(data["value"])}
            elif kind == "date":
                data = {**data, "value": date.fromisoformat(data["value"])}
        return data


class FieldRegistry(BaseModel):
    fields: dict[str, Field] = PydField(default_factory=dict)

    def add(self, fid: str, value: Decimal | int | str | date | None, kind: Kind) -> None:
        """Register a value; None is skipped. Ids are unique, dot-joined components of [A-Za-z0-9_-]."""
        if not FIELD_ID.fullmatch(fid):
            raise ValueError(f"bad field id {fid!r}")
        if fid in self.fields:
            raise ValueError(f"duplicate field id {fid!r}")
        if value is None:
            return
        self.fields[fid] = Field(value=value, kind=kind)


# Kind by leaf key name. Every registered leaf must be listed: a new field forces a choice here.
_KINDS: dict[str, Kind] = {
    **dict.fromkeys(("win_rate", "breakeven_wr", "cost_share_of_gross"), "pct"),
    **dict.fromkeys((
        "avg_win", "avg_loss", "median_win", "median_loss", "expectancy", "expectancy_per_contract",
        "net", "gross", "costs", "max_drawdown", "impact", "delta", "net_before", "net_after",
        "seg_mean_net", "rest_mean_net",
        "delta_second_half", "affected_removal_delta", "p05", "p10", "p50", "p90", "p95", "r_usd", "usd",
        "max_dd_eod", "max_dd_realized", "est_intraday_trailing", "drawdown_limit_usd",
    ), "usd"),
    **dict.fromkeys(("avg_win_pts", "avg_loss_pts", "median_win_pts", "median_loss_pts",
                     "stated_stop_pts", "stop_pts", "target_pts"), "pts"),
    **dict.fromkeys(("risk_usd", "target_usd"), "amount"),
    # whole counts only; an average of counts (trades_per_day) can be fractional, so it is a num
    **dict.fromkeys((
        "n", "n_wins", "n_losses", "n_scratches", "longest_losing_streak",
        "trades_needed", "n_affected", "n_trades", "n_days", "n_open_positions", "n_cuts_tested",
        "minutes", "qty", "n_losses_followed_same_day", "n_size_up_after_loss", "n_matched",
        "n_classified", "n_unclassified", "n_plan", "n_manual", "n_mixed",
        "n_at_target", "n_over_risk", "n_stops", "n_stops_over_risk", "contracts",
    ), "count"),
    **dict.fromkeys(("plan_share", "manual_share", "at_target_share", "over_risk_share",
                     "target_breakeven_wr"), "pct"),
    "rr_achieved": "ratio",
    **dict.fromkeys(("profit_factor", "trades_per_day"), "num"),
    **dict.fromkeys(("r_multiple", "reward_r", "tolerance_r", "net_r", "expectancy_r", "avg_win_r",
                     "avg_loss_r", "worst_r"), "r"),
    "median_hold_s": "time",
    **dict.fromkeys(("date_from", "date_to"), "date"),
    **dict.fromkeys((
        "label", "kind", "id", "r_source", "level", "primary_root", "roots", "cut", "key",
        "direction", "vs_rest", "seg", "chosen_on_first_half", "holds", "approximate", "breached",
        "is_estimate", "arithmetic", "metric_id", "start", "end", "root", "expiry", "since",
        "drawdown_type", "source", "basis",
    ), "text"),
}
_NOT_VALUES = frozenset({"ref", "decision_ids", "reasons", "inputs", "account", "alias"})


def _scalar(v: Any) -> Decimal | int | str | date:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, time):
        return v.strftime("%H:%M")
    if isinstance(v, list):
        if not all(isinstance(x, str) for x in v):
            raise TypeError(f"cannot register a list of {v!r}")
        return ", ".join(v)
    return v


def _register(reg: FieldRegistry, prefix: str, data: dict[str, Any],
              kinds: dict[str, Kind] | None = None) -> None:
    for k, v in data.items():
        if k in _NOT_VALUES or v is None:
            continue
        if k == "metrics":
            _register(reg, prefix, v, kinds)
        elif k == "metrics_after":
            _register(reg, f"{prefix}.after", v, kinds)
        elif isinstance(v, dict):
            _register(reg, f"{prefix}.{k}", v, kinds)
        else:
            kind = (kinds or {}).get(k) or _KINDS.get(k)
            if kind is None:
                raise KeyError(f"no field kind for {prefix}.{k}")
            reg.add(f"{prefix}.{k}", _scalar(v), kind)


# --- result sections --------------------------------------------------------

RSource = Literal["risk_per_trade", "stated", "order_stop", "median_loss", "none"]


class RootR(BaseModel):
    """1R for one root, in dollars per contract (spec 6), except for "risk_per_trade":
    the dollar risk per trade the trader set (risk.py), 1R for a whole position at any
    size on every root. "order_stop": at least 80%
    of the root's trades matched a protective stop in the order history (true_r): each
    matched decision is measured against its own planned risk, and usd is their median
    (used for the rest); "stated": the trader's stop in points x the root's point
    value. The trader's own numbers, dollars then points, come before the others.
    "median_loss": |median net per contract| over the root's losing decisions;
    "none": none of these, so the root has no R and its decisions count 0 toward
    R-based day measures (a warning says so). n_matched / n_trades: trades with a
    matched stop, of the root's trades, set only when an order history was given;
    left out of every dump otherwise, so output without one is as before true R."""
    usd: Decimal | None
    source: RSource
    n_matched: int | None = PydField(default=None, exclude_if=lambda v: v is None)
    n_trades: int | None = PydField(default=None, exclude_if=lambda v: v is None)


class Meta(BaseModel):
    n: int  # decisions
    n_trades: int  # closed trades behind those decisions
    n_days: int
    n_open_positions: int
    date_from: date
    date_to: date
    roots: list[str]
    primary_root: str
    r_usd: Decimal  # the primary root's 1R (dollars per contract; per trade for risk_per_trade)
    r_source: Literal["risk_per_trade", "stated", "order_stop", "median_loss"]
    stated_stop_pts: Decimal | None  # the primary root's
    r: dict[str, RootR]  # 1R per traded root: meta.r.<root>.usd / .source
    level: Level
    n_cuts_tested: int


class CoreOut(CoreMetrics):
    """Core metrics over every decision, plus trader-level counts that only make
    sense over the whole history (a subset would cut follow-ups off)."""
    n_losses_followed_same_day: int  # losses with a same-day decision entered at/after their exit
    n_size_up_after_loss: int  # of those, losses whose next decision was bigger


class SegConfidence(BaseModel):
    label: Label
    trades_needed: int | None
    baseline: Baseline
    reasons: list[str]


class SegmentOut(BaseModel):
    ref: str
    cut: str
    key: str
    label: str
    impact: Decimal  # removal delta: net without these decisions minus net. Positive: they hurt.
    confidence: SegConfidence
    metrics: CoreMetrics
    decision_ids: list[str]


class FindingOut(BaseModel):
    """A segment worth reporting (findings) or one that needs more trades (not_sure_yet)."""
    ref: str
    seg: str  # the segment's ref, for citing more of its fields
    cut: str
    key: str
    label: str
    # Per decision, vs every decision outside the segment: "worse" when the segment's
    # mean net is below the rest's. Says nothing about whether the segment made or
    # lost money: cite metrics.net / seg_mean_net for that.
    vs_rest: Literal["worse", "better"]
    seg_mean_net: Decimal  # the segment's mean net per decision
    rest_mean_net: Decimal  # mean net per decision of the decisions outside it
    impact: Decimal
    confidence: SegConfidence
    metrics: CoreMetrics


class OOSOut(BaseModel):
    chosen_on_first_half: str  # rule id
    delta_second_half: Decimal
    holds: bool


class SimConfidence(BaseModel):
    label: Label
    trades_needed: int | None
    # Removal delta of the affected decisions: labels the pattern only. For scaling
    # rules it is not the rule's effect; cite SimOut.delta for that.
    affected_removal_delta: Decimal
    baseline: Baseline
    reasons: list[str]


class SimOut(BaseModel):
    ref: str
    rule: RuleSpec
    net_before: Decimal
    net_after: Decimal
    delta: Decimal  # simulated net change: the number to display and cite
    n_affected: int
    approximate: bool
    oos: OOSOut | None
    confidence: SimConfidence
    metrics_after: CoreMetrics


class TargetOut(BaseModel):
    ref: str
    metric_id: str
    baseline: Decimal | None
    target: Decimal
    arithmetic: str
    inputs: dict[str, str]  # input name -> field id


class StarterRuleOut(BaseModel):
    """A fixed starter rule for a new trader (coach.starter): not drawn from the
    record, so it has no sim. ref is ids.starter_ref(rule)."""
    ref: str
    rule: RuleSpec


class ProcessRuleOut(BaseModel):
    """A process rule (simulate.PROCESS_KINDS) the engine offers from the record's
    behavior, not its money: measured by adherence (tracking), never simulated, and
    never evidence of an edge. ref is ids.process_ref(rule) ("process.exit_at_plan").
    exit_at_plan is offered when an order history shows manual exits."""
    ref: str
    rule: RuleSpec


class ExitGroupOut(BaseModel):
    n: int  # decisions
    net: Decimal | None  # their observed net; None with no decision
    win_rate: Decimal | None  # wins among non-scratch decisions


class ShortHoldExitsOut(BaseModel):
    n: int  # classified decisions held under a minute (the "<1m" hold segment)
    n_manual: int  # of those, decisions with a manual exit (manual or mixed)
    manual_share: Decimal | None


class ExitsOut(BaseModel):
    """How decisions were closed, from the order history (exits.py): only with one.
    A decision's exit is "plan" when every exit contract of every copy was filled by
    its stop or a resting profit-side limit (its target), "manual" when none was,
    "mixed" otherwise; unclassified when any exit fill links to no order. plan /
    manual hold the observed net and win rate of the plan decisions and of those with
    any manual exit (manual + mixed); no counterfactual: without the price path the
    engine can't say what a manual exit would have made at the stop or the target."""
    ref: str = "exits"
    n_classified: int
    n_unclassified: int
    n_plan: int
    n_manual: int  # every exit manual
    n_mixed: int
    plan_share: Decimal | None  # n_plan / n_classified
    manual_share: Decimal | None  # (n_manual + n_mixed) / n_classified
    plan: ExitGroupOut
    manual: ExitGroupOut  # manual and mixed
    short_hold: ShortHoldExitsOut


class AccountOut(BaseModel):
    ref: str
    alias: str
    account: str  # real name: never in llm_view()
    kind: str
    n_trades: int
    net: Decimal  # the account's own realized net, all its trades
    max_dd_eod: Decimal
    max_dd_realized: Decimal
    est_intraday_trailing: Decimal | None  # estimate, may understate (spec 9.1)
    is_estimate: bool
    breached: bool
    drawdown_limit_usd: Decimal | None
    drawdown_type: str | None


class OpenPositionOut(BaseModel):
    ref: str
    alias: str
    account: str
    root: str
    expiry: str
    direction: Literal["long", "short"]
    qty: int  # contracts, unsigned
    since: datetime


class WarningItem(BaseModel):
    message: str
    account: str | None = None  # real name: kept for the app, never in llm_view() or the registry
    file: str | None = None  # source file name; never in llm_view()
    alias: str | None = None  # set by analyze() for every warning that names an account

    def text(self) -> str:
        """The line the coach sees: "ACCn: message". Never uses the real account name."""
        return f"{self.alias}: {self.message}" if self.alias else self.message


class PrivacyError(RuntimeError):
    """llm_view() found a real account name, fill id or decision id in its output."""


_MIN_SECRET = 4  # shorter names/ids are not distinctive ("A", "12"): not checked
_MIN_DIGIT_SECRET = 6  # an all-digit id must match a whole digit run, and be this long
_DIGITS = re.compile(r"[0-9]+")


def _strings(node: Any, out: list[str]) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            out.append(str(k))
            _strings(v, out)
    elif isinstance(node, list):
        for v in node:
            _strings(v, out)
    elif isinstance(node, str):
        out.append(node)


def _is_number(text: str) -> bool:
    try:
        return Decimal(text).is_finite()
    except InvalidOperation:
        return False


def _check_private(view: dict[str, Any], secrets: list[tuple[str, set[str]]]) -> None:
    """Raise PrivacyError if any secret appears in the view's keys or string values.

    Numbers are left out: they are computed, and a numeric fill id can coincide with
    digits inside a long decimal ("0.4123456789..."), which would block a clean run.
    An all-digit secret must equal a whole run of digits in the text (not part of a
    longer number) and have at least _MIN_DIGIT_SECRET digits; any other secret is a
    plain substring test, from _MIN_SECRET characters. The error names only the kind.
    """
    found: list[str] = []
    _strings(view, found)
    text = "\n".join(sorted({s for s in found if not _is_number(s)}))
    runs = set(_DIGITS.findall(text))
    for kind, values in secrets:
        for v in values:
            if _DIGITS.fullmatch(v):
                hit = len(v) >= _MIN_DIGIT_SECRET and v in runs
            else:
                hit = len(v) >= _MIN_SECRET and v in text
            if hit:
                raise PrivacyError(f"llm_view() would expose a real {kind}; nothing was returned")


class EngineResult(BaseModel):
    meta: Meta
    core: CoreOut
    segments: list[SegmentOut]
    findings: list[FindingOut]
    sims: list[SimOut]
    targets: list[TargetOut]
    not_sure_yet: list[FindingOut]
    accounts: list[AccountOut]
    open_positions: list[OpenPositionOut]
    warnings: list[WarningItem]
    registry: FieldRegistry
    starter: list[StarterRuleOut] = PydField(default_factory=list)  # level new only
    # only with an order history; left out of every dump otherwise (output without one
    # is byte-identical to before exit classification)
    exits: ExitsOut | None = PydField(default=None, exclude_if=lambda v: v is None)
    process: list[ProcessRuleOut] = PydField(default_factory=list, exclude_if=lambda v: not v)
    # only when the trader set a risk or a target; left out of every dump otherwise
    risk: RiskOut | None = PydField(default=None, exclude_if=lambda v: v is None)
    fill_ids: list[str] = PydField(default_factory=list)  # for the app and llm_view()'s check only

    def to_json(self) -> str:
        """The full result (real account names and decision ids kept) as deterministic JSON."""
        return self.model_dump_json(indent=2)

    def private_names(self) -> set[str]:
        """Every real account name the result holds (accounts, open positions,
        warnings): what llm_view() and the coach writer must never send."""
        names = {a.account for a in self.accounts} | {p.account for p in self.open_positions}
        return names | {w.account for w in self.warnings if w.account}

    def llm_view(self) -> dict[str, Any]:
        """JSON-safe summary for the coach: registry and sections, accounts aliased, no
        decision/trade ids, reasons, file names or raw fills.

        It checks itself before returning: if any real account name, fill id or decision
        id appears in it (see _check_private), it raises PrivacyError instead.
        """
        conf_drop = {"confidence": {"reasons"}}
        view = {
            "meta": self.meta.model_dump(mode="json"),
            "core": self.core.model_dump(mode="json"),
            "segments": [s.model_dump(mode="json", exclude={"decision_ids": True, **conf_drop})
                         for s in self.segments],
            "findings": [f.model_dump(mode="json", exclude=conf_drop) for f in self.findings],
            "sims": [s.model_dump(mode="json", exclude=conf_drop) for s in self.sims],
            "targets": [t.model_dump(mode="json") for t in self.targets],
            "starter": [s.model_dump(mode="json") for s in self.starter],
            **({"exits": self.exits.model_dump(mode="json")} if self.exits is not None else {}),
            **({"process": [p.model_dump(mode="json") for p in self.process]} if self.process else {}),
            **({"risk": self.risk.model_dump(mode="json")} if self.risk is not None else {}),
            "not_sure_yet": [u.model_dump(mode="json", exclude=conf_drop) for u in self.not_sure_yet],
            "accounts": [a.model_dump(mode="json", exclude={"account"}) for a in self.accounts],
            "open_positions": [p.model_dump(mode="json", exclude={"account"})
                               for p in self.open_positions],
            "warnings": [w.text() for w in self.warnings],
            "fields": {fid: f.model_dump(mode="json") for fid, f in self.registry.fields.items()},
        }
        names = self.private_names()
        decision_ids = {i for s in self.segments for i in s.decision_ids}
        # decision ids first: each one holds an account name, and the error names the kind
        _check_private(view, [
            ("decision id", decision_ids), ("fill id", set(self.fill_ids)), ("account name", names)])
        return view


# --- analysis ---------------------------------------------------------------

def _per_side(fills: list[Fill], accounts: dict[str, AccountInfo],
              arg: dict[str, Decimal] | None) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for name in sorted({f.account for f in fills}):
        value = (arg or {}).get(name)
        if value is None and name in accounts:
            value = accounts[name].commission_per_side
        if value is not None:
            out[name] = value
    missing = sorted({f.account for f in fills if f.commission is None and f.account not in out})
    if missing:
        raise ValueError(
            f"no commission for account(s) {', '.join(missing)}: some fills have no commission "
            "and no commission per side was given (set --commission or the account's commission_per_side)"
        )
    return out


def _root_r(ds: list[Decision], root: str, stated: dict[str, Decimal] | None) -> RootR:
    """1R for one root: its stated stop x point value, else |median net per contract|
    over that root's losing decisions only (point values differ by root), else none."""
    if stated and root in stated:
        pts = stated[root]
        if pts <= 0:
            raise ValueError(f"stated stop for {root} must be positive")
        return RootR(usd=pts * CONTRACT_SPECS[root].point_value, source="stated")
    per_contract = [d.net_usd / d.size for d in ds if d.root == root and d.outcome == "loss"]
    if not per_contract:
        return RootR(usd=None, source="none")
    return RootR(usd=abs(Decimal(median(per_contract))), source="median_loss")


def _r_by_root(ds: list[Decision], roots: list[str], primary: str,
               stated: dict[str, Decimal] | None,
               stops: dict[str, RootStops] | None = None,
               risk_usd: Decimal | None = None) -> dict[str, RootR]:
    """1R per traded root: the trader's own (their dollar risk per trade, else their
    stated stop), else its order stops where they qualify (true_r), else the median
    loss. The primary root must have one; analyze raises otherwise."""
    out: dict[str, RootR] = {}
    for root in roots:
        rs = (stops or {}).get(root)
        own = risk_usd is not None or root in (stated or {})
        if rs is not None and rs.qualifies and not own:
            out[root] = RootR(usd=rs.root_r, source="order_stop", n_matched=rs.n_matched,
                              n_trades=rs.n_trades)
            continue
        out[root] = (RootR(usd=risk_usd, source="risk_per_trade") if risk_usd is not None
                     else _root_r(ds, root, stated))
        if rs is not None:
            out[root] = out[root].model_copy(update={"n_matched": rs.n_matched,
                                                     "n_trades": rs.n_trades})
    if out[primary].usd is None:
        raise ValueError(f"need a stated stop or at least one loss to set 1R "
                         f"(on {primary}, the root with the most decisions)")
    return out


def _alias_names(text: str, alias: dict[str, str]) -> str:
    """Every known real account name inside text replaced by its alias, in one pass,
    longest name first (so "ACCT-12" is not read as "ACCT-1" followed by "2")."""
    if not alias:
        return text
    pattern = re.compile("|".join(re.escape(a) for a in sorted(alias, key=lambda a: (-len(a), a))))
    return pattern.sub(lambda m: alias[m.group(0)], text)


def _level(n: int, hint: str | None) -> Level:
    if hint not in (None, "new", "experienced"):
        raise ValueError(f"level_hint must be 'new' or 'experienced', not {hint!r}")
    if n < NEW_TRADER_N:
        return "new"
    return "new" if hint == "new" else "experienced"


def _seg_out(seg: Segment, ds: list[Decision], n_cuts: int) -> SegmentOut:
    c = confidence(seg, ds, n_cuts)
    return SegmentOut(
        ref=f"seg.{seg.cut}.{safe_token(seg.key)}", cut=seg.cut, key=seg.key, label=seg.label,
        impact=c.delta,
        confidence=SegConfidence(label=c.label, trades_needed=c.trades_needed,
                                 baseline=c.baseline, reasons=c.reasons),
        metrics=seg.metrics, decision_ids=seg.decision_ids,
    )


# Kept as segments, never findings: day_state.first is the same set as nth.1, and
# not_reentry / added_to_loser.no are the default side of a binary cut.
NOT_FINDINGS = frozenset({("day_state", "first"), ("reentry", "not_reentry"),
                          ("added_to_loser", "no")})


class _SegLike(Protocol):
    cut: str
    key: str

    @property
    def metrics(self) -> CoreMetrics: ...


def finding_eligibility(segs: Sequence[_SegLike], n_total: int, net_total: Decimal) -> list[bool]:
    """Which segments may appear in findings / not_sure_yet, aligned with segs.

    Not eligible: an `other` key (a catch-all is not actionable), the NOT_FINDINGS
    keys, and a segment that can't be compared with a rest (it holds every
    decision, or its mean net exactly equals the rest's). Then in a cut with
    exactly two segments, both still eligible, only the side with the larger
    |removal delta| stays (ties keep the first): the other is its mirror image.
    meta.n_cuts_tested counts the eligible segments only.
    """
    ok: list[bool] = []
    for s in segs:
        k, net = s.metrics.n, Fraction(s.metrics.net)
        rest_net = Fraction(net_total) - net
        comparable = 0 < k < n_total and net * (n_total - k) != rest_net * k  # means differ
        ok.append(s.key != OTHER and (s.cut, s.key) not in NOT_FINDINGS and comparable)
    by_cut: dict[str, list[int]] = defaultdict(list)
    for i, s in enumerate(segs):
        by_cut[s.cut].append(i)
    for idx in by_cut.values():
        if len(idx) == 2 and ok[idx[0]] and ok[idx[1]]:
            a, b = idx
            ok[b if abs(segs[a].metrics.net) >= abs(segs[b].metrics.net) else a] = False
    return ok


def _finding(s: SegmentOut, ref: str, n_total: int, net_total: Decimal) -> FindingOut:
    """s as a finding. s must be eligible (finding_eligibility): it has a rest and
    its mean differs from the rest's, so vs_rest is always worse or better."""
    n_rest = n_total - s.metrics.n
    seg_mean = s.metrics.net / s.metrics.n
    rest_mean = (net_total - s.metrics.net) / n_rest
    # compare exactly: the Decimal quotients are rounded
    worse = Fraction(s.metrics.net) * n_rest < (Fraction(net_total) - Fraction(s.metrics.net)) * s.metrics.n
    return FindingOut(
        ref=ref, seg=s.ref, cut=s.cut, key=s.key, label=s.label,
        vs_rest="worse" if worse else "better", seg_mean_net=seg_mean, rest_mean_net=rest_mean,
        impact=s.impact, confidence=s.confidence, metrics=s.metrics,
    )


def _ranked(segs: list[SegmentOut], prefix: str, n_total: int, net_total: Decimal) -> list[FindingOut]:
    """Sorted by |impact| x confidence weight, descending; ties keep cut/key order."""
    order = sorted(enumerate(segs),
                   key=lambda p: (-abs(p[1].impact) * WEIGHTS.get(p[1].confidence.label, Decimal(1)), p[0]))
    return [_finding(s, f"{prefix}.{i}", n_total, net_total)
            for i, (_, s) in enumerate(order, start=1)]


def _sim_out(sim: SimResult) -> SimOut:
    c = sim.confidence
    oos = None if sim.oos is None else OOSOut(
        chosen_on_first_half=sim.oos.chosen_on_first_half.id,
        delta_second_half=sim.oos.delta_second_half, holds=sim.oos.holds)
    return SimOut(
        ref=sim_ref(sim.rule), rule=sim.rule, net_before=sim.net_before, net_after=sim.net_after,
        delta=sim.delta, n_affected=sim.n_affected, approximate=sim.approximate, oos=oos,
        confidence=SimConfidence(label=c.label, trades_needed=c.trades_needed,
                                 affected_removal_delta=c.delta, baseline=c.baseline,
                                 reasons=c.reasons),
        metrics_after=sim.metrics_after,
    )


_TARGET_KINDS: dict[str, Kind] = {"win_rate": "pct", "trades_per_day": "num", "expectancy": "usd",
                                   STARTER_METRIC: "count"}


def _build_registry(r: EngineResult) -> FieldRegistry:
    reg = FieldRegistry()
    _register(reg, "meta", r.meta.model_dump())
    _register(reg, "core", r.core.model_dump())
    if r.exits is not None:
        _register(reg, r.exits.ref, r.exits.model_dump())
    if r.risk is not None:
        _register(reg, r.risk.ref, r.risk.model_dump(exclude={"sizes"}))
    items: list[Any] = [*(r.risk.sizes if r.risk is not None else []), *r.segments, *r.findings, *r.sims, *r.not_sure_yet, *r.starter, *r.process,
                        *r.accounts, *r.open_positions]
    for item in items:
        _register(reg, item.ref, item.model_dump())
    for t in r.targets:
        kind = _TARGET_KINDS.get(t.metric_id)
        if kind is None:
            raise KeyError(f"no field kind for target {t.metric_id!r}")
        _register(reg, t.ref, t.model_dump(), {"baseline": kind, "target": kind})
    for i, w in enumerate(r.warnings, start=1):
        reg.add(f"warn.{i}", w.text(), "text")
    return reg


def analyze(
    fills: list[Fill],
    accounts: dict[str, AccountInfo],
    stated_stop_pts: dict[str, Decimal] | None = None,
    level_hint: str | None = None,
    commission_per_side: dict[str, Decimal] | None = None,
    input_warnings: list[WarningItem] | None = None,
    orders: list[Order] | None = None,
    risk_per_trade_usd: Decimal | None = None,
    reward_r: Decimal | None = None,
) -> EngineResult:
    """Run the engine over fills and return the EngineResult.

    Accounts missing from `accounts` count as live. Commission per side comes from
    `commission_per_side`, else the AccountInfo; a fill without its own commission
    and neither setting is an error. 1R is set per root: the stated stop for that
    root, else |median loss per contract| on that root. The root with the most
    decisions (meta.r_usd) must have one, or analyze raises; another root with
    neither has no R (a warning says so). Every account in the fills, named by an
    input warning or listed in `accounts` gets an alias (ACC1, ... for the fills'
    accounts, then the warnings' others, then the rest), and every real name inside
    a warning message is replaced by its alias.

    `orders` (an order history, parsers.orders) upgrades R to true R (true_r): each
    trade's protective stop is matched, and a root where at least 80% of its trades
    matched uses r_source "order_stop", ahead of the median loss. None (no order
    history) leaves R as above.

    The trader's own risk comes first (risk.py): `risk_per_trade_usd` is 1R for a whole
    position at any size, on every root, ahead of a stated stop, which is itself ahead
    of the order history. `reward_r` is their target in R. Any of the three adds the
    `risk` section: the plan against the record.
    """
    check_positive(risk_per_trade_usd, "risk per trade")
    check_positive(reward_r, "reward in R")
    names = sorted({f.account for f in fills})
    infos = {a: accounts.get(a) or AccountInfo(account=a, kind="live") for a in names}
    warned = sorted({w.account for w in input_warnings or [] if w.account} - set(names))
    others = sorted(set(accounts) - set(names) - set(warned))  # known only from `accounts`
    alias = {a: f"ACC{i}" for i, a in enumerate([*names, *warned, *others], start=1)}

    trades, open_pos = build_trades(fills, _per_side(fills, infos, commission_per_side))
    if orders is not None:
        trades = classify_exits(match_stops(trades, orders), fills, orders)
    ds = group_decisions(trades, infos)
    if not ds:
        raise ValueError("no closed trades to analyze (positions still open, or only sim accounts)")
    for d in ds:
        if d.outcome is None:
            raise ValueError(f"decision without an outcome: {d.id}")

    roots = Counter(d.root for d in ds)
    primary = min(roots, key=lambda r: (-roots[r], r))
    stops = order_stop_r(ds, trades) if orders is not None else {}
    r_info = _r_by_root(ds, sorted(roots), primary, stated_stop_pts, stops, risk_per_trade_usd)
    r_map = RBasis(
        {root: x.usd for root, x in r_info.items() if x.usd is not None},
        {did: r for root, rs in stops.items() if r_info[root].source == "order_stop"
         for did, r in rs.by_decision.items()},
        per_trade=risk_per_trade_usd,
    )
    risk = risk_report(
        ds, r_map, primary, risk_usd=risk_per_trade_usd, reward_r=reward_r,
        stated_stop_pts={root: pts for root, pts in (stated_stop_pts or {}).items() if root in roots},
        trades=trades if orders is not None else None)

    followed, sized_up = loss_followups(ds)
    core = CoreOut(**dict(core_metrics(ds)), n_losses_followed_same_day=followed,
                   n_size_up_after_loss=sized_up)
    raw_segments = build_segments(ds, r_map)
    eligible = finding_eligibility(raw_segments, len(ds), core.net)
    n_cuts = sum(eligible)
    # n_cuts is at least 1 whenever any cut has two comparable keys; a tiny history
    # can have none, and confidence() still needs a positive count
    all_segments = [_seg_out(s, ds, max(n_cuts, 1)) for s in raw_segments]
    level = _level(len(ds), level_hint)
    # Level new shows strong evidence only (spec 9.6): sims and segments with a label
    # this level hides are dropped, so neither the registry nor llm_view() holds them
    # and targets are not built from them. Too-early segments stay: not_sure_yet cites
    # them. Other levels hide nothing and keep everything.
    shown = shown_labels(level)
    strict = bool(hidden_labels(level))
    sims_raw = [s for s in simulate_rules(ds, r_map, raw_segments)
                if not strict or s.confidence.label in shown]
    sims = [_sim_out(s) for s in sims_raw]
    segments = [s for s in all_segments
                if not strict or s.confidence.label in shown or s.confidence.label == "too_early"]
    stated_primary = (stated_stop_pts or {}).get(primary) if r_info[primary].source == "stated" else None
    # the trader's own risk on the primary root: dollars per trade, else the stated stop,
    # else the median matched order stop
    own_risk = risk_per_trade_usd if risk_per_trade_usd is not None else stated_primary
    if r_info[primary].source == "order_stop":
        own_risk = r_map[primary] / CONTRACT_SPECS[primary].point_value
    # the starter plan (level new); its daily stop needs the trader's own risk on the primary root
    starter = starter_rules(own_risk) if level == "new" else []
    # level new: the first-50 goal only; targets built from so few trades are noise (spec 9.6)
    candidates = [starter_target(starter)] if level == "new" else target_candidates(core, sims_raw)
    targets = [
        TargetOut(ref=f"target.{safe_token(t.metric_id)}", metric_id=t.metric_id, baseline=t.baseline,
                  target=t.target, arithmetic=t.arithmetic, inputs=t.inputs)
        for t in candidates
    ]
    exit_counts = exit_stats(ds) if orders is not None else None
    # no exit linked to any order: nothing to report but the warning below
    exits = (ExitsOut(**exit_counts) if exit_counts is not None  # type: ignore[arg-type]
             and exit_counts["n_classified"] else None)
    # exit_at_plan: offered when the order history shows manual exits (a process rule)
    process = ([ProcessRuleOut(ref=process_ref(ExitAtPlan()), rule=ExitAtPlan())]
               if exits is not None and exits.n_manual + exits.n_mixed > 0 else [])
    pool = [s for s, ok in zip(all_segments, eligible, strict=True) if ok]
    findings = _ranked([s for s in pool if s.confidence.label in shown], "find", len(ds), core.net)
    unsure = _ranked([s for s in pool if s.confidence.label == "too_early"], "unsure", len(ds), core.net)

    acct_out = []
    for a in names:
        info = infos[a].model_copy(update={"account": a})
        dd = account_drawdown(trades, info, Decimal(0))
        mine = [t for t in trades if t.account == a]
        acct_out.append(AccountOut(
            ref=f"acct.{alias[a]}", alias=alias[a], account=a, kind=info.kind, n_trades=len(mine),
            net=sum((t.net_usd for t in mine), Decimal(0)), max_dd_eod=dd.max_dd_eod,
            max_dd_realized=dd.max_dd_realized, est_intraday_trailing=dd.est_intraday_trailing,
            is_estimate=dd.is_estimate, breached=dd.breached,
            drawdown_limit_usd=info.drawdown_limit_usd, drawdown_type=info.drawdown_type,
        ))

    open_sorted = sorted(open_pos, key=lambda p: (p.since_ts, p.account, p.root, p.expiry))
    open_out = [
        OpenPositionOut(ref=f"open.{i}", alias=alias[p.account], account=p.account, root=p.root,
                        expiry=p.expiry, direction="long" if p.qty > 0 else "short",
                        qty=abs(p.qty), since=p.since_ts)
        for i, p in enumerate(open_sorted, start=1)
    ]

    warnings = list(input_warnings or [])
    fallback = [root for root, x in r_info.items() if x.source == "median_loss"]
    if stated_stop_pts and fallback:  # never with a dollar risk: it covers every root
        given = ", ".join(sorted(stated_stop_pts))
        warnings.append(WarningItem(message=(
            f"a stated stop was given for {given} but not for {', '.join(fallback)}, so 1R "
            "there uses the median loss per contract on that root instead.")))
    warnings += [
        WarningItem(message=(
            f"no stated stop and no losing trade on {root}, so 1R on {root} is undefined: its "
            "trades count 0 toward R-based day measures (day down 1R, daily stops)."))
        for root, x in r_info.items() if x.source == "none"
    ]
    own_everywhere = all(x.source in ("risk_per_trade", "stated") for x in r_info.values())
    if own_everywhere:
        pass  # R is the trader's own on every root: the order stops don't decide it
    elif orders is not None and not has_usable_stop(orders):
        warnings.append(WarningItem(message=(
            "order history: it held no usable stop orders, so R keeps its existing source on "
            "every root.")))
    elif orders is not None:
        warnings += [
            WarningItem(message=(
                f"order history: a protective stop matched {x.n_matched} of {x.n_trades} trades "
                f"on {root}, under 80%, so R on {root} keeps the {x.source.replace('_', ' ')} "
                "source."))
            for root, x in r_info.items() if x.n_trades is not None and x.source in ("median_loss", "none")
        ]
    if exit_counts is not None and exits is None:
        warnings.append(WarningItem(message=(
            "exit classification: no trade's exit fill could be linked to one of the uploaded "
            "orders, so exits are not classified.")))
    elif exits is not None and exits.n_unclassified:
        warnings.append(WarningItem(message=(
            f"exit classification: the exit of {exits.n_unclassified} of {len(ds)} trades could not "
            "be linked to an order, so they are left out of the exit counts.")))
    if level == "new" and own_risk is None:
        warnings.append(WarningItem(message=(
            f"no stated stop on {primary}, so the starter plan has no daily stop: it is set in R "
            "from the trader's own stop, and the engine never sets one. State a stop to add it.")))
    warnings += [
        WarningItem(account=a, message="sim account: left out of trader-level stats; "
                                       "its own figures are still listed per account.")
        for a in names if infos[a].kind == "sim"
    ]
    warnings += [
        WarningItem(account=p.account, message=(
            f"position still open at the end of the data: {p.direction} {p.qty} {p.root} {p.expiry} "
            f"since {p.since:%Y-%m-%d %H:%M} ET. It is left out of the stats until an upload "
            "brings the closing fill."))
        for p in open_out
    ]
    warnings = [w.model_copy(update={"alias": alias[w.account] if w.account else None,
                                     "message": _alias_names(w.message, alias)})
                for w in warnings]

    meta = Meta(
        n=len(ds), n_trades=sum(len(d.trade_ids) for d in ds),
        n_days=len({d.trading_day for d in ds}), n_open_positions=len(open_out),
        date_from=min(d.trading_day for d in ds), date_to=max(d.trading_day for d in ds),
        roots=sorted(roots), primary_root=primary, r_usd=r_map[primary],
        r_source=r_info[primary].source,
        stated_stop_pts=stated_primary, r=r_info, level=level, n_cuts_tested=n_cuts,
    )
    result = EngineResult(
        meta=meta, core=core, segments=segments, findings=findings, sims=sims, targets=targets,
        not_sure_yet=unsure, accounts=acct_out, open_positions=open_out, warnings=warnings,
        starter=[StarterRuleOut(ref=starter_ref(rule), rule=rule) for rule in starter],
        exits=exits, process=process, risk=risk,
        registry=FieldRegistry(), fill_ids=sorted({f.fill_id for f in fills if f.fill_id}),
    )
    result.registry = _build_registry(result)
    return result
