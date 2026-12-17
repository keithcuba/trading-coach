"""The draft report the coach model writes, before checking and resolving (§9.3, §9.4).

The model writes no numbers. Wherever a number goes it writes a reference
`{<field id>}` to a value in the EngineResult registry; the resolver (Task 15)
turns references into display strings and the checker (Task 16) verifies them.

What this schema enforces, and what it leaves to the checker:
- Enforced here: shapes, item-id formats, malformed braces (a `{` or `}` that
  isn't part of a ref-shaped `{a.b}`), string lengths, stray keys, and absolute
  list caps: findings 0-5, playbook 0-5, next_100 0-6, not_sure_yet 0-5,
  where_you_stand 1-12.
- Left to the checker: digits outside references (reported as a structured
  `bare_digit` violation so the retry loop gets a clear message), whether each
  reference resolves (a ref-shaped token that is not a field id, such as `{5.0}`,
  passes here and is the checker's unknown_ref), and the level- and availability-dependent minimums
  (3-5 findings for experienced traders, 1-3 for new, capped by how many
  findings the engine actually has), plus the content rules of §9.4.
"""

from __future__ import annotations

import re
from typing import Annotated, get_args

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from coach_engine.ids import FIELD_ID
from coach_engine.simulate import Rule, RuleSpec

# A valid ref: a field id in braces. REF_TOKEN is wider: any braced dotted token
# ("{5.0}" too), so a ref that can't be a field id still reaches the checker as an
# unknown_ref and the resolver as an UnknownRefError, never as a bare number.
REF_PATTERN = re.compile(r"\{(" + FIELD_ID.pattern + r")\}")
REF_TOKEN = re.compile(r"\{([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+)\}")
MAX_REF_TEXT = 600

_FIND_ID = r"find\.[1-9][0-9]*"
# A sim's id prefix, as ids.sim_ref() builds it: "sim.<kind>.<param>", or "sim.<kind>"
# for a kind without a parameter. Kinds come from the Rule union.
_KINDS = {m.model_fields["kind"].default: set(m.model_fields) - {"kind"} for m in get_args(Rule)}
_PLAIN_KINDS = sorted(k for k, params in _KINDS.items() if not params)
_PARAM_KINDS = sorted(k for k, params in _KINDS.items() if params)
_SIM_ID = (rf"sim\.(?:(?:{'|'.join(_PARAM_KINDS)})\.[A-Za-z0-9_-]+"
           rf"|(?:{'|'.join(_PLAIN_KINDS)}))")


def extract_refs(text: str) -> list[str]:
    """Valid field ids referenced in text, in order of appearance, duplicates kept."""
    return REF_PATTERN.findall(text)


def extract_ref_tokens(text: str) -> list[str]:
    """Every braced ref token in text, valid field id or not ("5.0"), in order."""
    return REF_TOKEN.findall(text)


def _check_braces(text: str) -> str:
    rest = REF_TOKEN.sub("", text)
    if "{" in rest or "}" in rest:
        raise ValueError("braces may only wrap a field id, as in {seg.size.1.win_rate}")
    return text


FieldId = Annotated[str, StringConstraints(pattern=f"^{FIELD_ID.pattern}$")]
RefText = Annotated[str, StringConstraints(max_length=MAX_REF_TEXT), AfterValidator(_check_braces)]
Headline = Annotated[str, StringConstraints(min_length=1, max_length=MAX_REF_TEXT),
                     AfterValidator(_check_braces)]
FindingId = Annotated[str, StringConstraints(pattern=f"^{_FIND_ID}$")]
UnsureId = Annotated[str, StringConstraints(pattern=r"^unsure\.[1-9][0-9]*$")]
TargetId = Annotated[str, StringConstraints(pattern=r"^target\.[A-Za-z0-9_-]+$")]
# a finding ("find.2") or a sim ("sim.cap_per_day.2"), never one of their fields
BasedOnRef = Annotated[str, StringConstraints(pattern=rf"^(?:{_FIND_ID}|{_SIM_ID})$")]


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


def draft_report_json_schema() -> dict:
    """JSON Schema of DraftReport, for use as the coach tool's input_schema."""
    return DraftReport.model_json_schema()
