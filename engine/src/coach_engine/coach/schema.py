"""The draft report the coach model writes, before checking and resolving (§9.3, §9.4).

The model writes no numbers. Wherever a number goes it writes a reference
`{<field id>}` to a value in the EngineResult registry; the resolver (Task 15)
turns references into display strings and the checker (Task 16) verifies them.

What this schema enforces, and what it leaves to the checker:
- Enforced here: shapes, item-id formats, malformed braces (a `{` or `}` that
  isn't part of a valid `{field.id}`), string lengths, stray keys, and absolute
  list caps: findings 0-5, playbook 0-5, next_100 0-6, not_sure_yet 0-5,
  where_you_stand 1-12.
- Left to the checker: digits outside references (reported as a structured
  `bare_digit` violation so the retry loop gets a clear message), whether each
  reference resolves, and the level- and availability-dependent minimums
  (3-5 findings for experienced traders, 1-3 for new, capped by how many
  findings the engine actually has), plus the content rules of §9.4.
"""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from coach_engine.ids import FIELD_ID
from coach_engine.simulate import RuleSpec

REF_PATTERN = re.compile(r"\{(" + FIELD_ID.pattern + r")\}")
MAX_REF_TEXT = 600

_FIND_ID = r"find\.[1-9][0-9]*"


def extract_refs(text: str) -> list[str]:
    """Field ids referenced in text, in order of appearance, duplicates kept."""
    return REF_PATTERN.findall(text)


def _check_braces(text: str) -> str:
    rest = REF_PATTERN.sub("", text)
    if "{" in rest or "}" in rest:
        raise ValueError("braces may only wrap a field id, as in {seg.size.1.win_rate}")
    return text


def _check_based_on(ref: str) -> str:
    if ref.startswith("sim.") and not FIELD_ID.fullmatch(ref):
        raise ValueError(f"{ref!r} is not a valid sim field id")
    return ref


FieldId = Annotated[str, StringConstraints(pattern=f"^{FIELD_ID.pattern}$")]
RefText = Annotated[str, StringConstraints(max_length=MAX_REF_TEXT), AfterValidator(_check_braces)]
Headline = Annotated[str, StringConstraints(min_length=1, max_length=MAX_REF_TEXT),
                     AfterValidator(_check_braces)]
FindingId = Annotated[str, StringConstraints(pattern=f"^{_FIND_ID}$")]
UnsureId = Annotated[str, StringConstraints(pattern=r"^unsure\.[1-9][0-9]*$")]
TargetId = Annotated[str, StringConstraints(pattern=r"^target\.[A-Za-z0-9_-]+$")]
BasedOnRef = Annotated[str, StringConstraints(pattern=rf"^(?:{_FIND_ID}|sim\..+)$"),
                       AfterValidator(_check_based_on)]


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
