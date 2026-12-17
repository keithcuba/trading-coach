"""Checker (§9.4): rejects a DraftReport that breaks the coach's rules.

check() returns every violation, not only the first, in document order (headline,
where_you_stand, findings, playbook, next_100, not_sure_yet; within an item, field
by field; within a text, by code and then by position), so the writer can retry
with the whole list. An empty list means the draft may be resolved.

Codes:
- unknown_ref: a `{ref}` in prose, a where_you_stand id, a finding's cost, a
  confidence_from prefix or a playbook sim that is not in the EngineResult.
  A ref-shaped token that can't be a field id, such as `{5.0}`, is one too.
- bare_digit: a digit, any other numeral character (½ Ⅲ ₂ ²), or a number word
  ("one", "three", "half"), outside `{}`, other than inside a fixed label from
  banned_language.yaml ("next 100 trades", "1R", "one of", and the one_labels
  that exempt "this one" or "no one" only when no count can follow; "one day"
  always flags). Ordinals
  ("third trade") are allowed.
- rule_on_too_early: a playbook rule's based_on names a too-early finding or sim,
  or the rule's own sim is too early (reported at playbook[i].rule when based_on
  does not cite it).
- rule_on_no_effect: the same for a sim labelled "none" (it did not help, or not
  enough to propose), which the engine never puts forward as a rule.
- rule_not_simulated: a playbook rule's spec (kind and its n, r_multiple, window
  or minutes) is not a rule the engine simulated, so its numbers are invented.
- rule_sim_not_cited: based_on does not cite the rule's own sim
  (ids.sim_ref(rule)), the only evidence for that exact spec.
- rule_sim_mismatch: based_on cites a sim, or a starter rule, of a different rule
  than the spec.
- finding_not_strong: at level new, a finding, based_on finding or cited find.*
  field whose label coach.starter.shown_labels hides there ("strong" only, §9.6).
- evidence_not_strong: at level new, a sim or segment the draft relies on whose
  label is not "strong": a playbook rule on such a sim, a based_on sim, any ref
  (prose, where_you_stand, cost, confidence_from) into such a sim or segment, or a
  next_100 target whose inputs come from one. Too-early segments are exempt (they
  are not_sure_yet material at every level); a too-early or "none" sim in a rule
  keeps its own code. analyze() already drops all of these at level new; this
  catches a result that holds them anyway.
- banned_rule_kind: prose naming a stop-size, target or setup rule (§4).
- market_language: prose that reads as a market call or trade signal.
- finding_not_in_engine: a finding, based_on finding or not_sure_yet item whose
  id is not one of the engine's findings / not-sure-yet segments.
- target_not_in_candidates: a next_100 target that is not an engine candidate.
- cost_not_a_loss: a finding's cost is not a usd field holding a loss (> 0, as
  find.N.impact is when the segment hurt): the report shows cost unsigned.

Starter rules (level new, §9.6): a playbook rule whose spec is one of the engine's
starter rules (EngineResult.starter) and whose based_on cites its own starter ref
(ids.starter_ref, "starter.cap_per_day.2") needs no sim: it is a fixed default,
not drawn from the record, so the sim checks are skipped for it. A starter
ref the engine does not list is an unknown_ref.

A violation's detail quotes only the draft's own text and field ids, never a
registry value or account data.
"""

from __future__ import annotations

import re
import sys
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from importlib.resources import files
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict

from coach_engine.coach.resolve import UnknownRefError, lookup, require_prefix
from coach_engine.coach.schema import REF_TOKEN, DraftReport
from coach_engine.coach.starter import hidden_labels, shown_labels
from coach_engine.ids import sim_ref, starter_ref
from coach_engine.result import EngineResult

Code = Literal[
    "unknown_ref", "bare_digit", "rule_on_too_early", "rule_on_no_effect", "banned_rule_kind",
    "market_language", "finding_not_in_engine", "target_not_in_candidates", "cost_not_a_loss",
    "rule_not_simulated", "rule_sim_not_cited", "rule_sim_mismatch", "finding_not_strong",
    "evidence_not_strong",
]


class Violation(BaseModel):
    """One broken rule: code, where (e.g. "findings[0].why"), and what, for the retry prompt."""
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: Code
    path: str
    detail: str


# --- word lists -------------------------------------------------------------

@dataclass(frozen=True)
class _Language:
    fixed_labels: re.Pattern[str]
    numbers: re.Pattern[str]  # digit runs and number words
    market: re.Pattern[str]
    banned_rules: re.Pattern[str]


def _bounded(alternatives: list[str]) -> re.Pattern[str]:
    body = "|".join(f"(?:{a})" for a in alternatives)
    return re.compile(rf"(?<!\w)(?:{body})(?!\w)", re.IGNORECASE)


def _numeral_class() -> str:
    """A regex class of every character with a numeric value that \\d misses
    (not a decimal digit): fractions, super/subscripts, Roman, circled, CJK..."""
    chars = [chr(c) for c in range(sys.maxunicode + 1)
             if not chr(c).isdecimal() and unicodedata.numeric(chr(c), None) is not None]
    return "[" + "".join(re.escape(ch) for ch in chars) + "]"


@cache
def _language() -> _Language:
    raw = yaml.safe_load(files("coach_engine.coach").joinpath("banned_language.yaml").read_text("utf-8"))
    # longest label first, so "next 100 trades" wins over "next 100"
    labels = sorted(raw["fixed_labels"], key=lambda s: (-len(s), s))
    # "one" labels that look ahead at the next word: see one_labels in the YAML
    one_end = r"\s*(?:$|[^\w\s-])"
    one_labels = [x.replace("{end}", one_end).replace("{followers}", "|".join(raw["one_followers"]))
                  for x in raw["one_labels"]]
    instruments = "|".join(raw["instruments"])
    digits = r"\d+(?:[.,:]\d+)*(?:%|[A-Za-z]+)?"
    return _Language(
        fixed_labels=re.compile(
            rf"(?<![\w.])(?:{'|'.join([*(re.escape(x) for x in labels), *one_labels])})(?![\w])",
            re.IGNORECASE),
        numbers=re.compile(rf"(?<![\w.]){digits}|\d+|{_numeral_class()}"
                           rf"|(?<!\w)(?:{'|'.join(raw['number_words'])})(?!\w)", re.IGNORECASE),
        market=_bounded([m.replace("{instruments}", instruments) for m in raw["market_language"]]),
        banned_rules=_bounded(raw["banned_rule_kind"]),
    )


# --- the check --------------------------------------------------------------

def check(draft: DraftReport, result: EngineResult) -> list[Violation]:
    """Every violation in draft against result, in document order (see module doc)."""
    fields = result.registry.fields
    lang = _language()
    out: list[Violation] = []

    def add(code: Code, path: str, detail: str) -> None:
        v = Violation(code=code, path=path, detail=detail)
        if v not in out:
            out.append(v)

    def known(ref: str) -> bool:
        try:
            lookup(fields, ref)
        except UnknownRefError:
            return False
        return True

    def prose(path: str, text: str) -> None:
        for ref in (m.group(1) for m in REF_TOKEN.finditer(text)):
            if not known(ref):
                add("unknown_ref", path, f"{{{ref}}} is not a field in the engine result")
            else:
                strength(path, ref)
        plain = REF_TOKEN.sub(" ", text)
        unlabelled = lang.fixed_labels.sub(" ", plain)
        for m in lang.numbers.finditer(unlabelled):
            add("bare_digit", path, f"{m.group(0)!r} is a number written outside a {{field.id}} ref; "
                                    "cite the engine field instead")
        for m in lang.market.finditer(plain):
            add("market_language", path, f"{m.group(0)!r} reads as a market call or trade signal; "
                                         "talk only about the trader's own behavior")
        for m in lang.banned_rules.finditer(plain):
            add("banned_rule_kind", path, f"{m.group(0)!r} names a stop-size, target or setup rule, "
                                          "which the coach never gives")

    findings = {f.ref: f.confidence.label for f in result.findings}
    # labels a finding may have at some level but not at this one (worth_testing at level
    # new); too_early and none have codes of their own
    hidden = hidden_labels(result.meta.level)
    shown = shown_labels(result.meta.level)
    strict = bool(hidden)  # level new: strong evidence only
    starters = {s.ref for s in result.starter}
    sims = {s.ref: s.confidence.label for s in result.sims}
    # the evidence each ref prefix belongs to: (kind, label)
    owners: dict[str, tuple[str, str]] = {
        **{s.ref: ("seg", s.confidence.label) for s in result.segments},
        **{r: ("sim", lab) for r, lab in sims.items()},
        **{r: ("find", lab) for r, lab in findings.items()},
    }

    def owner(ref: str) -> tuple[str, str, str] | None:
        """The finding, sim or segment ref belongs to (longest matching prefix)."""
        parts = ref.split(".")
        for k in range(len(parts), 1, -1):
            pre = ".".join(parts[:k])
            if pre in owners:
                return (pre, *owners[pre])
        return None

    def strength(path: str, ref: str) -> None:
        """At level new, flag a ref into a finding, sim or segment that is not strong."""
        if not strict:
            return
        o = owner(ref)
        if o is None:
            return
        pre, kind, label = o
        if kind == "find":
            if label in hidden:
                add("finding_not_strong", path, f"{{{ref}}} is from {pre}, which is not strong; a new "
                                                "trader's report shows strong findings only")
        elif label not in shown and not (kind == "seg" and label == "too_early"):
            add("evidence_not_strong", path, f"{{{ref}}} is from {pre}, which is not strong; a new "
                                             "trader's report cites strong evidence only")
    unsure = {u.ref for u in result.not_sure_yet}
    targets = {t.ref for t in result.targets}

    prose("headline", draft.headline)
    for i, ref in enumerate(draft.where_you_stand):
        if not known(ref):
            add("unknown_ref", f"where_you_stand[{i}]", f"{ref} is not a field in the engine result")
        else:
            strength(f"where_you_stand[{i}]", ref)

    for i, f in enumerate(draft.findings):
        p = f"findings[{i}]"
        if f.finding_id not in findings:
            add("finding_not_in_engine", f"{p}.finding_id", f"{f.finding_id} is not one of the engine's findings")
        elif findings[f.finding_id] in hidden:
            add("finding_not_strong", f"{p}.finding_id", f"{f.finding_id} is not strong; a new trader's "
                                                          "report shows strong findings only")
        prose(f"{p}.title", f.title)
        prose(f"{p}.evidence", f.evidence)
        if not known(f.cost):
            add("unknown_ref", f"{p}.cost", f"{f.cost} is not a field in the engine result")
        else:
            strength(f"{p}.cost", f.cost)
            fld = lookup(fields, f.cost)
            if fld.kind != "usd":
                add("cost_not_a_loss", f"{p}.cost", f"{f.cost} is a {fld.kind} field; cost must be a usd "
                                                     "field holding a loss, such as find.N.impact")
            elif Decimal(fld.value) <= 0:  # type: ignore[arg-type]
                add("cost_not_a_loss", f"{p}.cost", f"{f.cost} is not a loss (zero or a gain); cost must "
                                                     "be a loss, such as the impact of a finding that hurt")
        try:
            require_prefix(fields, f.confidence_from)
        except UnknownRefError:
            add("unknown_ref", f"{p}.confidence_from", f"{f.confidence_from} is not a group of fields "
                                                        "in the engine result")
        else:
            strength(f"{p}.confidence_from", f.confidence_from)

    for i, r in enumerate(draft.playbook):
        p = f"playbook[{i}]"
        own = sim_ref(r.rule)
        own_starter = starter_ref(r.rule)
        is_starter = own_starter in starters and own_starter in r.based_on
        if is_starter:
            pass  # a fixed starter default: no sim behind it, and none needed
        elif own not in sims:
            add("rule_not_simulated", f"{p}.rule", f"the rule {r.rule.id} is not one the engine simulated "
                                                    f"(no {own}); use a simulated rule's exact spec")
        elif own not in r.based_on:
            if sims[own] == "too_early":
                add("rule_on_too_early", f"{p}.rule", f"{own}, the rule's own sim, is too early to say; "
                                                       "it can't be a rule")
            elif sims[own] == "none":
                add("rule_on_no_effect", f"{p}.rule", f"{own}, the rule's own sim, has no effect worth "
                                                       "proposing; it can't be a rule")
            elif strict and sims[own] not in shown:
                add("evidence_not_strong", f"{p}.rule", f"{own}, the rule's own sim, is not strong; a "
                                                         "new trader's playbook uses strong sims only")
        prose(f"{p}.why", r.why)
        for j, ref in enumerate(r.based_on):
            bp = f"{p}.based_on[{j}]"
            if ref.startswith("starter."):
                if ref not in starters:
                    add("unknown_ref", bp, f"{ref} is not one of the engine's starter rules")
                elif ref != own_starter:
                    add("rule_sim_mismatch", bp, f"{ref} is a different starter rule; the rule "
                                                 f"{r.rule.id} can only cite {own_starter}")
                continue
            if ref.startswith("find."):
                label = findings.get(ref)
                if label is None:
                    add("finding_not_in_engine", bp, f"{ref} is not one of the engine's findings")
                    continue
                if label in hidden:
                    add("finding_not_strong", bp, f"{ref} is not strong; a new trader's report "
                                                  "builds on strong findings only")
            else:
                label = sims.get(ref)
                if label is None:
                    add("unknown_ref", bp, f"{ref} is not a rule the engine simulated")
                    continue
            if label == "too_early":
                add("rule_on_too_early", bp, f"{ref} is too early to say; it can't support a rule")
            elif label == "none":
                add("rule_on_no_effect", bp, f"{ref} has no effect worth proposing; it can't support a rule")
            elif strict and ref.startswith("sim.") and label not in shown:
                add("evidence_not_strong", bp, f"{ref} is not strong; a new trader's playbook "
                                               "uses strong sims only")
            if ref.startswith("sim.") and ref != own:
                add("rule_sim_mismatch", bp, f"{ref} is a different rule's sim; the rule {r.rule.id} "
                                             f"can only cite {own}")
        if not is_starter and own in sims and own not in r.based_on:
            add("rule_sim_not_cited", f"{p}.based_on", f"based_on must cite {own}, the sim of this exact rule")

    for i, t in enumerate(draft.next_100):
        p = f"next_100[{i}]"
        if t.target_id not in targets:
            add("target_not_in_candidates", f"{p}.target_id",
                f"{t.target_id} is not one of the engine's target candidates")
        else:
            tgt = next(x for x in result.targets if x.ref == t.target_id)
            for fid in tgt.inputs.values():
                strength(f"{p}.target_id", fid)
        prose(f"{p}.why", t.why)

    for i, u in enumerate(draft.not_sure_yet):
        p = f"not_sure_yet[{i}]"
        if u.segment_id not in unsure:
            add("finding_not_in_engine", f"{p}.segment_id",
                f"{u.segment_id} is not one of the engine's not-sure-yet segments")
        prose(f"{p}.note", u.note)

    return out
