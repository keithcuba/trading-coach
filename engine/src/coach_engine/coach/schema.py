"""The draft report the coach model writes, before checking and resolving (§9.3, §9.4).

The model writes no numbers. Wherever a number goes it writes a reference
`{<field id>}` to a value in the EngineResult registry; the resolver (Task 15)
turns references into display strings and the checker (Task 16) verifies them.

What this schema enforces, and what it leaves to the checker:
- Enforced here: shapes, item-id formats, malformed braces (a `{` or `}` that
  isn't part of a ref-shaped `{a.b}` or `{a.b|abs}`), string lengths, stray keys, and absolute
  list caps: findings 0-5, playbook 0-5, next_100 0-6, not_sure_yet 0-5,
  where_you_stand 1-12.
- Left to the checker: digits outside references (reported as a structured
  `bare_digit` violation so the retry loop gets a clear message), whether each
  reference resolves (a ref-shaped token that is not a field id, such as `{5.0}`,
  passes here and is the checker's unknown_ref), and the level- and availability-dependent counts
  (at least 1 finding for an experienced trader when the engine has one that cost
  money, at most 3 at level new, no duplicates, the starter plan at level new),
  plus the content rules of §9.4.
- The schema is static: the RuleSpec union offers every rule kind, the process rule
  `exit_at_plan` included, to every report, orders or not, so the model-facing JSON
  schema is one fixed (cacheable) document. Whether a kind may appear is the
  checker's call: exit_at_plan without the engine offering it (EngineResult.process)
  and citing `process.exit_at_plan` is an unknown_ref / rule_not_simulated. The
  EngineResult itself is byte-identical without orders.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal, get_args

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from coach_engine.ids import FIELD_ID
from coach_engine.simulate import Rule, RuleSpec

# A valid ref: a field id in braces, optionally with the one modifier "|abs"
# ("{find.1.impact|abs}"): the resolver then shows the unsigned magnitude ("cost you
# $674"); it allows |abs only on money lost (resolve.abs_allowed). Group 1 is the id.
# REF_TOKEN is wider: any braced dotted token ("{5.0}" too), so a ref that can't be a
# field id still reaches the checker as an unknown_ref and the resolver as an
# UnknownRefError, never as a bare number. Its group 2 is the modifier, if any.
REF_PATTERN = re.compile(r"\{(" + FIELD_ID.pattern + r")(?:\|abs)?\}")
REF_TOKEN = re.compile(r"\{([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+)(\|abs)?\}")
MAX_REF_TEXT = 600

_FIND_ID = r"find\.[1-9][0-9]*"
# A sim's id prefix, as ids.sim_ref() builds it: "sim.<kind>.<param>", or "sim.<kind>"
# for a kind without a parameter. Kinds come from the Rule union.
_KINDS = {m.model_fields["kind"].default: set(m.model_fields) - {"kind"} for m in get_args(Rule)}
_PLAIN_KINDS = sorted(k for k, params in _KINDS.items() if not params)
_PARAM_KINDS = sorted(k for k, params in _KINDS.items() if params)
_RULE_TAIL = (rf"(?:(?:{'|'.join(_PARAM_KINDS)})\.[A-Za-z0-9_-]+"
              rf"|(?:{'|'.join(_PLAIN_KINDS)}))")
_SIM_ID = rf"sim\.{_RULE_TAIL}"
# A new trader's fixed starter rule, as ids.starter_ref() builds it ("starter.max_size.1").
_STARTER_ID = rf"starter\.{_RULE_TAIL}"
# A process rule the engine offers (EngineResult.process), as ids.process_ref() builds it
# ("process.exit_at_plan").
_PROCESS_ID = rf"process\.{_RULE_TAIL}"


def extract_refs(text: str) -> list[str]:
    """Valid field ids referenced in text, in order of appearance, duplicates kept."""
    return REF_PATTERN.findall(text)


def extract_ref_tokens(text: str) -> list[str]:
    """Every braced ref token in text, valid field id or not ("5.0"), in order,
    without its modifier."""
    return [m.group(1) for m in REF_TOKEN.finditer(text)]


def _check_braces(text: str) -> str:
    rest = REF_TOKEN.sub("", text)
    if "{" in rest or "}" in rest:
        raise ValueError("braces may only wrap a field id, as in {seg.size.1.win_rate}, "
                         "optionally followed by |abs, as in {find.1.impact|abs}")
    return text


FieldId = Annotated[str, StringConstraints(pattern=f"^{FIELD_ID.pattern}$")]
RefText = Annotated[str, StringConstraints(max_length=MAX_REF_TEXT), AfterValidator(_check_braces)]
Headline = Annotated[str, StringConstraints(min_length=1, max_length=MAX_REF_TEXT),
                     AfterValidator(_check_braces)]
FindingId = Annotated[str, StringConstraints(pattern=f"^{_FIND_ID}$")]
UnsureId = Annotated[str, StringConstraints(pattern=r"^unsure\.[1-9][0-9]*$")]
TargetId = Annotated[str, StringConstraints(pattern=r"^target\.[A-Za-z0-9_-]+$")]
# a finding ("find.2"), a sim ("sim.cap_per_day.2"), a starter rule
# ("starter.cap_per_day.2") or a process rule ("process.exit_at_plan"), never one of their fields
BasedOnRef = Annotated[str, StringConstraints(
    pattern=rf"^(?:{_FIND_ID}|{_SIM_ID}|{_STARTER_ID}|{_PROCESS_ID})$")]


class _Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DraftFinding(_Draft):
    finding_id: FindingId
    title: RefText
    evidence: RefText
    cost: FieldId
    confidence_from: FieldId


class DraftRule(_Draft):
    rule: RuleSpec
    why: RefText
    based_on: Annotated[list[BasedOnRef], Field(min_length=1)]


class DraftTarget(_Draft):
    target_id: TargetId
    why: RefText


class DraftUnsure(_Draft):
    segment_id: UnsureId
    note: RefText


class DraftReport(_Draft):
    headline: Headline
    where_you_stand: Annotated[list[FieldId], Field(min_length=1, max_length=12)]
    findings: Annotated[list[DraftFinding], Field(max_length=5)]
    playbook: Annotated[list[DraftRule], Field(max_length=5)]
    next_100: Annotated[list[DraftTarget], Field(max_length=6)]
    not_sure_yet: Annotated[list[DraftUnsure], Field(max_length=5)]


# --- the cycle review (plan Task 26) -----------------------------------------
# A cycle review is a full report (the next plan is its playbook and next_100) plus
# cycle_review. Only a cycle result (coach_engine.cycle.CycleResult) is written with
# CycleDraftReport; an initial report's schema is DraftReport, unchanged.

ComparisonId = Annotated[str, StringConstraints(pattern=r"^cycle\.cmp\.[A-Za-z0-9_-]+$")]
PlanRuleRef = Annotated[str, StringConstraints(pattern=r"^track\.rule\.[1-9][0-9]*$")]


class DraftChange(_Draft):
    """What changed on one engine comparison (cycle.cmp.<key>), and whether it is beyond noise."""
    comparison_id: ComparisonId
    note: RefText


class DraftRuleVerdict(_Draft):
    """Keep or drop one rule of the plan that ran this cycle (track.rule.<i>)."""
    rule_ref: PlanRuleRef
    decision: Literal["keep", "drop"]
    why: RefText


class DraftCycleReview(_Draft):
    summary: Headline  # what improved and what didn't
    changes: Annotated[list[DraftChange], Field(max_length=12)]
    rules: Annotated[list[DraftRuleVerdict], Field(max_length=10)]


class CycleDraftReport(DraftReport):
    cycle_review: DraftCycleReview


# What structured outputs (output_config.format) accepts: every object closed and
# fully required, anyOf (not oneOf), string formats from a fixed list, minItems 0 or 1.
# Other constraints (pattern, lengths, maxItems, exclusiveMinimum) are not enforced
# by the API; they move into the description so the model still sees them, and
# DraftReport.model_validate_json enforces them on the reply.
_SO_FORMATS = {"date-time", "time", "date", "duration", "email", "hostname", "uri", "ipv4", "ipv6", "uuid"}
_SO_DROP = {"discriminator", "default"}  # structural only: the API rejects them, the model needs neither


def _structured(node: dict) -> dict:
    node = dict(node)
    out: dict = {}
    if "$defs" in node:
        out["$defs"] = {k: _structured(v) for k, v in node.pop("$defs").items()}
    if "$ref" in node:
        out["$ref"] = node.pop("$ref")
    for key in ("anyOf", "oneOf", "allOf"):
        if key in node:
            out["allOf" if key == "allOf" else "anyOf"] = [_structured(v) for v in node.pop(key)]
    for key in ("type", "const", "enum", "title"):
        if key in node:
            out[key] = node.pop(key)
    if "const" in out or "enum" in out:
        out.pop("type", None)  # the literal is the type, as the SDK's own transform_schema has it
    if "properties" in node:
        props = node.pop("properties")
        out["properties"] = {k: _structured(v) for k, v in props.items()}
        out["required"] = list(props)
        out["additionalProperties"] = False
        node.pop("required", None)
        node.pop("additionalProperties", None)
    elif out.get("type") == "object":
        out["additionalProperties"] = False
        node.pop("additionalProperties", None)
    if "items" in node:
        out["items"] = _structured(node.pop("items"))
    if node.get("minItems") in (0, 1):
        out["minItems"] = node.pop("minItems")
    if node.get("format") in _SO_FORMATS:
        out["format"] = node.pop("format")
    for key in _SO_DROP:
        node.pop(key, None)
    description = node.pop("description", None)
    if node:  # what's left can't be enforced by the API: tell the model instead
        extra = "{" + ", ".join(f"{k}: {v}" for k, v in node.items()) + "}"
        description = f"{description}\n\n{extra}" if description else extra
    if description:
        out["description"] = description
    return out


def draft_report_json_schema(model: type[DraftReport] = DraftReport) -> dict:
    """JSON Schema of DraftReport (or CycleDraftReport) for structured outputs (output_config.format).

    Derived from DraftReport.model_json_schema(): oneOf becomes anyOf, the
    discriminator and defaults go, every object gets additionalProperties false and
    every property required, and constraints the API doesn't enforce become
    description text. The writer still validates each reply with DraftReport.
    """
    return _structured(model.model_json_schema())
