"""Resolver: turns a checked DraftReport's `{field.id}` refs into display strings (§9.3).

format_value() renders one registry Field by its kind; resolve() substitutes every
ref in every prose (RefText) field of a DraftReport and returns a ResolvedReport of
the same shape, ids and rule specs kept as they are, plus the report footer.

Display rules (rounding is ROUND_HALF_UP on Decimal; negatives use U+2212 "−"):
- usd: always signed, "$", thousands commas; whole dollars at $100 or more
  ("−$1,510", "+$290"), cents below ("−$45.20", "+$7.05"); zero is "$0".
- pct: the value is a fraction, shown x100 to one decimal ("29.9%").
- pts: two decimals and " pt" ("3.50 pt"). ratio: two decimals and ":1" ("2.31:1").
- count: integer with thousands commas.
- time: the value is seconds (metrics.median_hold_s); "42s", "12m 34s", "1h 2m".
- date: ISO; text: unchanged.
A value that rounds to zero is shown without a sign.
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel, ConfigDict

from coach_engine.coach.schema import REF_PATTERN, DraftReport
from coach_engine.result import EngineResult, Field
from coach_engine.simulate import RuleSpec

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


def _dec(v: Decimal | int | str) -> Decimal:
    return v if isinstance(v, Decimal) else Decimal(str(v))


def _round(v: Decimal, q: Decimal) -> Decimal:
    return v.quantize(q, rounding=ROUND_HALF_UP)


def _signed(r: Decimal, body: str) -> str:
    """Prefix a minus when the rounded value r is negative (never for a rounded zero)."""
    return f"{MINUS}{body}" if r < 0 else body


def _usd(v: Decimal) -> str:
    r = _round(v, _CENT)
    if r == 0:
        return "$0"
    mag = abs(r)
    body = f"${_round(mag, _ONE):,.0f}" if mag >= 100 else f"${mag:,.2f}"
    return f"{MINUS if r < 0 else '+'}{body}"


def _time(v: Decimal) -> str:
    s = int(_round(v, _ONE))
    sign = MINUS if s < 0 else ""
    s = abs(s)
    if s < 60:
        return f"{sign}{s}s"
    if s < 3600:
        return f"{sign}{s // 60}m {s % 60}s"
    return f"{sign}{s // 3600}h {s % 3600 // 60}m"


def format_value(field: Field) -> str:
    """The display string for one registry field, by its kind."""
    v, kind = field.value, field.kind
    if kind == "date":
        return v.isoformat() if isinstance(v, date) else str(v)
    if kind == "text":
        return str(v)
    d = _dec(v)
    if kind == "usd":
        return _usd(d)
    if kind == "pct":
        r = _round(d * 100, _TENTH)
        return _signed(r, f"{abs(r)}%")
    if kind == "pts":
        r = _round(d, _CENT)
        return _signed(r, f"{abs(r)} pt")
    if kind == "ratio":
        r = _round(d, _CENT)
        return _signed(r, f"{abs(r)}:1")
    if kind == "count":
        r = _round(d, _ONE)
        return _signed(r, f"{abs(r):,.0f}")
    if kind == "time":
        return _time(d)
    raise ValueError(f"unknown field kind {kind!r}")


# --- resolved report --------------------------------------------------------

class _Resolved(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ResolvedFinding(_Resolved):
    finding_id: str
    title: str
    evidence: str
    cost: str
    confidence_from: str


class ResolvedRule(_Resolved):
    rule: RuleSpec
    why: str
    based_on: list[str]


class ResolvedTarget(_Resolved):
    target_id: str
    why: str


class ResolvedUnsure(_Resolved):
    segment_id: str
    note: str


class ResolvedReport(_Resolved):
    """DraftReport with every prose field's refs replaced by display strings."""
    headline: str
    where_you_stand: list[str]
    findings: list[ResolvedFinding]
    playbook: list[ResolvedRule]
    next_100: list[ResolvedTarget]
    not_sure_yet: list[ResolvedUnsure]
    footer: str = FOOTER


def resolve(draft: DraftReport, result: EngineResult) -> ResolvedReport:
    """Substitute every `{field.id}` in draft's prose with its formatted value.

    Raises UnknownRefError for a ref not in result.registry. Field-id lists and ids
    (where_you_stand, cost, confidence_from, based_on, item ids) are kept as they are.
    """
    fields = result.registry.fields

    def sub(text: str) -> str:
        def one(m) -> str:
            ref = m.group(1)
            if ref not in fields:
                raise UnknownRefError(ref)
            return format_value(fields[ref])
        return REF_PATTERN.sub(one, text)

    return ResolvedReport(
        headline=sub(draft.headline),
        where_you_stand=list(draft.where_you_stand),
        findings=[ResolvedFinding(finding_id=x.finding_id, title=sub(x.title), evidence=sub(x.evidence),
                                  cost=x.cost, confidence_from=x.confidence_from)
                  for x in draft.findings],
        playbook=[ResolvedRule(rule=x.rule, why=sub(x.why), based_on=list(x.based_on))
                  for x in draft.playbook],
        next_100=[ResolvedTarget(target_id=x.target_id, why=sub(x.why)) for x in draft.next_100],
        not_sure_yet=[ResolvedUnsure(segment_id=x.segment_id, note=sub(x.note)) for x in draft.not_sure_yet],
    )
