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
  ("third trade") are allowed. Fractions and multipliers count as numbers ("a third
  of", "doubled", "tenfold", "percent"); "double-check" does not.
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
  next_100 target whose inputs come from one. Too-early segments are exempt only
  under not_sure_yet (its material at every level); a too-early or "none" sim in a
  rule keeps its own code. analyze() already drops all of these at level new; this
  catches a result that holds them anyway.
- banned_rule_kind: prose naming a stop-size, target or setup rule (§4).
- hold_time_rule: prose that proposes or implies a rule on time held ("don't take
  trades under a minute", "hold for at least", "skip short trades"; hold_time_rule
  in the YAML). Founder ruling: time held follows the stop loss and the profit
  target, never a clock. Describing hold times passes ("your short hold times").
- hold_time_skip: a sentence that prices skipping trades by how long they lasted
  ("skipping them would have saved you ...", hold_time_skip in the YAML) while it,
  or the sentence before it when it cites nothing itself, cites a hold-time finding
  or segment (cut "hold": find.N / unsure.N / seg.hold.*). A short hold is a symptom
  of exits that didn't follow the stop or target: cite its cost, point to the exit plan.
- market_language: prose that reads as a market call or trade signal.
- finding_not_in_engine: a finding, based_on finding or not_sure_yet item whose
  id is not one of the engine's findings / not-sure-yet segments.
- target_not_in_candidates: a next_100 target that is not an engine candidate.
- cost_not_a_loss: a finding's cost is not a usd field holding a loss (> 0, as
  find.N.impact is when the segment hurt): the report shows cost unsigned.
- cost_not_own_impact: a finding's cost is not exactly its own `find.N.impact`
  (another finding's impact, a sim's delta, core.costs...: a right number on the
  wrong claim).
- confidence_not_own: a finding's confidence_from is not exactly its own
  `find.N.confidence`.
- rule_spec_differs: a playbook rule maps to an engine sim or starter rule but its
  spec is not that rule's, field by field (as JSON: "2.0" is not "2"), so the
  trader would see numbers the engine never simulated.
- abs_not_allowed: `{id|abs}` on a numeric field where the unsigned amount could
  hide a sign. |abs is allowed only on a loss-like usd field whose value is > 0
  (resolve.loss_like: a finding's or segment's impact, costs, drawdowns), which
  always means money lost: "cost you {find.1.impact|abs}". A net, delta, average,
  rate, 1R or a negative impact renders signed ("your net was {core.net}"). This is
  the sign guarantee; the word checks below are extra guards.
- signed_loss: a signed ref to a loss-like field with a non-zero value. Its sign is
  inverted against money (an impact or cost of +$674 is money lost), so signed it
  reads the wrong way: write `{id|abs}` when it is > 0, and cite a net instead when
  it is < 0 (the segment helped).
- verb_contradicts_sign: a usd ref (signed or |abs) whose direction words, before or
  after it, say the other way from its value. The ref has a direction when a
  direction word comes before it in its clause, with only fillers and the
  punctuation , : ; — – - ( ) between, or a direction noun right after it
  (direction_words, direction_fillers, direction_after in the YAML). A field's
  direction is its value, except for loss-like fields, where a positive value is
  money lost. After a counterfactual ("would have saved you", "would likely have
  lost") the value's own sign counts, loss-like or not: a positive impact, cost or
  sim delta would have been gained. Negated prose ("you didn't lose") is not
  modelled here (Task 27).
- abs_not_numeric: `{id|abs}` on a text or date field.
- too_few_findings: an experienced report with no finding while the engine has at
  least one finding that cost money (impact > 0).
- too_many_findings: more findings than the level allows (NEW_MAX_FINDINGS at level
  new; the schema caps every level at 5).
- duplicate_item: the same finding, rule (by rule id), target or not-sure-yet item
  listed twice.
- starter_rule_missing: the engine has starter rules (level new) and the playbook
  leaves one out (each must be there, citing its own starter ref).
- starter_target_missing: the engine has starter rules and next_100 does not start
  with target.starter_trades.
- edge_without_evidence: prose talks of an edge or a leak (edge_language in the
  YAML: "edge", "leak", "execution leak", "lack of skill", "stop the leak") while
  the record backs none: no finding has impact > 0 and no finding or sim is
  labelled "strong" or "worth_testing" (too-early segments never count). The
  founder's clean-data ruling: then the job is clean data, not edge talk.
- starter_not_in_engine: prose names "starter rules" or a "starter plan" while the
  engine lists no starter rules (they exist only at level new).

Cycle review (plan Task 26): a cycle result (coach_engine.cycle.CycleResult, with a
`cycle` section) needs a cycle_review, and any other result must not have one. Its
summary, notes and whys are prose (every rule above applies), and:
- cycle_review_missing / cycle_review_unexpected: as said.
- comparison_not_in_engine: a change names no engine comparison (cycle.cmp.<key>).
- comparison_missing: an engine comparison has no change (each is covered once;
  a repeat is a duplicate_item).
- rule_verdict_not_in_plan: a keep/drop names no rule of the plan (track.rule.<i>).
- rule_verdict_missing: a plan rule is neither kept nor dropped.
- noise_overclaim: the note on a comparison whose verdict is not "beyond_noise"
  calls the change real ("real", "significant", "proven", "beyond noise", ...);
  likewise a sentence of the summary that cites only such comparisons
  (cycle.cmp.<key>.* refs). The trader also sees the engine's own verdict next to
  each note.
- direction_contradicts: a change's note calls it better ("improved", "better")
  when the engine's direction is "worse", or worse ("worse", "worsened",
  "deteriorated") when it is "better" (a word within three words after
  "not"/"no"/"never"/"nor"/"n't" is left alone).

Process rules (EngineResult.process, "process.exit_at_plan"): a playbook rule whose
spec is one of the engine's process rules and whose based_on cites its own process
ref (ids.process_ref) needs no sim, like a starter rule: it is measured by adherence,
not simulated. It is never evidence (edge_without_evidence ignores it), and:
- process_rule_priced: a sentence about exits at the plan prices them: it cites a
  sim's delta, or says what exiting at the stop or the target would have saved, added
  or made ("would have saved you", "would add", "cost you {exits.manual.net}";
  hold_time_skip.gain and process_rule.priced in the YAML). Nobody knows what a
  manual exit would have made at the stop or the target. Checked in every prose
  field (headline, findings, playbook whys, targets, not-sure-yet notes, the cycle
  review): a sentence is about exits when it cites an `exits.` or `process.` ref,
  or takes them from the sentence before (when it cites nothing itself), or names
  the rule (process_rule.names: "stop or target", "exit ... plan"); every sentence
  of the process rule's own why counts. Observed nets ("hand exits netted
  {exits.manual.net}") pass. A sentence naming the stop or target next to a sim's
  delta for another rule flags too: keep those apart.
A process ref the engine does not list is an unknown_ref.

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

from coach_engine.coach.resolve import (
    UnknownRefError,
    abs_allowed,
    lookup,
    loss_like,
    require_prefix,
)
from coach_engine.coach.schema import REF_TOKEN, DraftReport, extract_ref_tokens
from coach_engine.coach.starter import STARTER_METRIC, hidden_labels, shown_labels
from coach_engine.ids import process_ref, sim_ref, starter_ref
from coach_engine.result import EngineResult, Field

Code = Literal[
    "unknown_ref", "bare_digit", "rule_on_too_early", "rule_on_no_effect", "banned_rule_kind",
    "market_language", "finding_not_in_engine", "target_not_in_candidates", "cost_not_a_loss",
    "rule_not_simulated", "rule_sim_not_cited", "rule_sim_mismatch", "finding_not_strong",
    "evidence_not_strong", "cost_not_own_impact", "confidence_not_own", "rule_spec_differs",
    "abs_not_allowed", "signed_loss", "verb_contradicts_sign", "abs_not_numeric",
    "too_few_findings",
    "too_many_findings", "duplicate_item", "starter_rule_missing", "starter_target_missing",
    "cycle_review_missing", "cycle_review_unexpected", "comparison_not_in_engine", "comparison_missing",
    "rule_verdict_not_in_plan", "rule_verdict_missing", "noise_overclaim", "direction_contradicts",
    "edge_without_evidence", "starter_not_in_engine", "hold_time_rule", "hold_time_skip",
    "process_rule_priced",
]

# words that call a change real; refused on a comparison the engine did not find beyond noise
# ("clear"/"confirmed" are left out: "a clear rise", "confirmed by the sim" are ordinary prose)
_OVERCLAIM = re.compile(r"(?<!\w)(?:real(?:ly)?|significant(?:ly)?|proven|proves?"
                        r"|definite(?:ly)?|beyond\s+(?:the\s+)?noise|not\s+(?:just\s+)?noise|genuine(?:ly)?)(?!\w)",
                        re.IGNORECASE)

_SAYS_BETTER = re.compile(r"\b(?:better|improv(?:e|es|ed|ing|ement))\b", re.IGNORECASE)
_SAYS_WORSE = re.compile(r"\b(?:worse|worsen(?:s|ed|ing)?|deteriorat(?:e|es|ed|ing|ion))\b", re.IGNORECASE)
_NEGATION = re.compile(r"\b(?:not|no|never|nor)\b|n't\b", re.IGNORECASE)


def _says(words: re.Pattern[str], text: str) -> re.Match[str] | None:
    """The first match of `words` in `text` not negated within the three words before it."""
    for m in words.finditer(text):
        before = " ".join(re.split(r"[\s,;:]+", text[:m.start()].strip())[-3:])
        if not _NEGATION.search(before):
            return m
    return None


_SENTENCE = re.compile(r"(?:\{[^{}]*\}|[^.!?{])+[.!?]*")  # a braced ref's dots don't end a sentence
_CMP_REF = re.compile(r"^(cycle\.cmp\.[A-Za-z0-9_-]+)\.")

STARTER_TARGET = f"target.{STARTER_METRIC}"
NEW_MAX_FINDINGS = 3  # a new trader's report shows at most this many findings (plan Task 14, §9.6)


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
    direction: re.Pattern[str]  # one direction word, filler or punctuation mark at the end of a text
    direction_after: re.Pattern[str]  # a direction noun at the start of the text after a ref
    counterfactual: re.Pattern[str]  # "would have" at the end of the text before a direction word
    edge: re.Pattern[str]  # edge or leak talk, allowed only when the record backs it
    starter: re.Pattern[str]  # "starter rules", allowed only when the engine lists some
    hold_time: re.Pattern[str]  # a rule on time held (founder ruling: never)
    skip: re.Pattern[str]  # skipping trades ("skipping them", "without those")
    skip_gain: re.Pattern[str]  # ... priced as a gain ("would have saved you")
    process_names: re.Pattern[str]  # names exits at the plan / the exit_at_plan rule
    process_priced: re.Pattern[str]  # money words on exits beyond skip_gain ("cost you {X}")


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
        direction=_direction(raw["direction_words"], raw["direction_fillers"]),
        direction_after=_direction_after(raw["direction_after"]),
        counterfactual=re.compile(rf"(?<!\w)(?:{'|'.join(raw['counterfactual'])})\s+$", re.IGNORECASE),
        edge=_bounded(raw["edge_language"]),
        starter=_bounded(raw["starter_language"]),
        hold_time=_bounded(raw["hold_time_rule"]),
        skip=_bounded(raw["hold_time_skip"]["skip"]),
        skip_gain=_bounded(raw["hold_time_skip"]["gain"]),
        process_names=_bounded(raw["process_rule"]["names"]),
        process_priced=re.compile("|".join(f"(?:{x})" for x in raw["process_rule"]["priced"]),
                                  re.IGNORECASE),
    )


def _alt(xs: list[str]) -> str:
    """One alternation, longest first, with each space matching any whitespace."""
    return "|".join(x.replace(" ", r"\s+") for x in sorted(xs, key=lambda x: (-len(x), x)))


# punctuation that stays inside a clause between a direction word and its ref
_CLAUSE_PUNCT = r"[,:;\u2014\u2013\-()]"


def _direction(words: dict[str, list[str]], fillers: list[str]) -> re.Pattern[str]:
    """The last token of a text: a loss or gain word, a filler or a clause punctuation
    mark. search() returns the leftmost start that reaches the end, so the longest
    phrase ending there wins ("added up to" over "to", "cut your losses" over "losses")."""
    return re.compile(rf"(?<!\w)(?:(?P<loss>{_alt(words['loss'])})|(?P<gain>{_alt(words['gain'])})"
                      rf"|(?P<filler>{_alt(fillers)}))(?!\w)\s*$|(?P<punct>{_CLAUSE_PUNCT})\s*$",
                      re.IGNORECASE)


def _direction_after(nouns: dict[str, list[str]]) -> re.Pattern[str]:
    return re.compile(rf"^\s*(?:(?:net|total|overall)\s+)?(?:(?P<loss>{_alt(nouns['loss'])})"
                      rf"|(?P<gain>{_alt(nouns['gain'])}))(?!\w)", re.IGNORECASE)


@dataclass(frozen=True)
class _Direction:
    """A direction the words give a ref: loss or gain, the words, and whether the
    word is counterfactual ("would have saved you", "would have lost")."""
    loss: bool
    words: str
    counterfactual: bool = False
    after: bool = False  # a noun after the ref rather than a word before it


def _direction_before(lang: _Language, before: str) -> _Direction | None:
    """The direction word in the same clause before a ref, skipping fillers and clause
    punctuation; None if a sentence end or any other word comes first."""
    while True:
        m = lang.direction.search(before)
        if m is None:
            return None
        if m.group("loss") is None and m.group("gain") is None:  # a filler or punctuation
            before = before[:m.start()]
            continue
        word = " ".join((m.group("loss") or m.group("gain")).split())
        return _Direction(loss=m.group("loss") is not None, words=word,
                          counterfactual=lang.counterfactual.search(before[:m.start()]) is not None)


def _direction_after_ref(lang: _Language, after: str) -> _Direction | None:
    m = lang.direction_after.match(after)
    if m is None:
        return None
    return _Direction(loss=m.group("loss") is not None,
                      words=" ".join((m.group("loss") or m.group("gain")).split()), after=True)


def _money_direction(ref: str, fld: Field, counterfactual: bool = False) -> int:
    """+1 if the usd field's value is money gained, -1 if lost, 0 if zero.

    counterfactual: the value is what a change would have gained, so its own sign
    counts, loss-like or not (a positive impact or cost avoided is a gain)."""
    value = Decimal(fld.value)  # type: ignore[arg-type]
    sign = (value > 0) - (value < 0)
    return -sign if loss_like(ref, fld) and not counterfactual else sign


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

    def prose(path: str, text: str, process: bool = False) -> None:
        for m in REF_TOKEN.finditer(text):
            ref, unsigned = m.group(1), m.group(2) is not None
            if not known(ref):
                add("unknown_ref", path, f"{{{ref}}} is not a field in the engine result")
                continue
            strength(path, ref)
            fld = lookup(fields, ref)
            shown = f"{{{ref}|abs}}" if unsigned else f"{{{ref}}}"
            if fld.kind in ("text", "date"):
                if unsigned:
                    add("abs_not_numeric", path, f"{shown} is a {fld.kind} field; |abs is for numbers only")
                continue
            if unsigned and not abs_allowed(ref, fld):
                add("abs_not_allowed", path, f"{shown}: |abs is only for money lost (a finding's impact, "
                                             f"costs, a drawdown) when it is a loss; cite {{{ref}}} signed "
                                             "and let its sign say which way the money went")
                continue
            if not unsigned and loss_like(ref, fld) and Decimal(fld.value) != 0:  # type: ignore[arg-type]
                fix = (f"write {{{ref}|abs}} after loss words (\"cost you {{{ref}|abs}}\")"
                       if Decimal(fld.value) > 0 else  # type: ignore[arg-type]
                       "it is not a loss here; cite a net instead")
                add("signed_loss", path, f"{shown} is positive when money was lost, so its sign reads "
                                         f"the wrong way; {fix}")
                continue
            if fld.kind == "usd":
                money_words(path, text[:m.start()], text[m.end():], ref, shown, fld)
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
        for m in lang.hold_time.finditer(plain):
            add("hold_time_rule", path, f"{m.group(0)!r} reads as a rule on time held; how long a trade "
                "lasts follows its stop and its target, never a clock: describe the hold times and "
                "point to exits at the stop or the target instead")
        hold_skip(path, text)
        process_priced(path, text, process)
        if not evidence:
            for m in lang.edge.finditer(plain):
                add("edge_without_evidence", path, f"{m.group(0)!r}: no finding cost money and no finding "
                    "or sim is strong or worth testing, so the record shows no edge or leak yet; say "
                    "nothing stands out from chance yet and the job is to collect clean data")
        if not starters:
            for m in lang.starter.finditer(plain):
                add("starter_not_in_engine", path, f"{m.group(0)!r}: this report has no starter rules; "
                    "tell the trader to trade their usual plan the same way each session instead")

    def hold_skip(path: str, text: str) -> None:
        """hold_time_skip: a sentence pricing the skip of a hold-time finding or segment.
        A sentence that cites nothing takes the refs of the sentence before it."""
        prev: list[str] = []
        for sentence in _SENTENCE.findall(text):
            refs = extract_ref_tokens(sentence) or prev
            prev = refs
            plain = REF_TOKEN.sub(" ", sentence)
            hold = next((r for r in refs if hold_owner(r)), None)
            if hold is None or not lang.skip.search(plain) or not lang.skip_gain.search(plain):
                continue
            add("hold_time_skip", path, f"{{{hold}}} is a hold-time group: skipping trades by how long "
                "they lasted is a time rule in disguise; cite its cost, then point to exits at the "
                "stop or the target")

    def process_priced(path: str, text: str, whole: bool) -> None:
        """process_rule_priced: a sentence about exits at the plan (it cites an `exits.` or
        `process.` ref, names the rule, or is in the process rule's own why: `whole`)
        that prices them: a sim's delta, or money words. A sentence that cites nothing
        takes the refs of the sentence before it, as hold_skip does."""
        prev: list[str] = []
        for sentence in _SENTENCE.findall(text):
            refs = extract_ref_tokens(sentence) or prev
            prev = refs
            plain = REF_TOKEN.sub(" ", sentence)
            about = (whole or lang.process_names.search(plain) is not None
                     or any(r.startswith(("exits.", "process.")) for r in refs))
            if not about:
                continue
            for x in extract_ref_tokens(sentence):
                if x.startswith("sim.") and x.endswith(".delta"):
                    add("process_rule_priced", path, f"{{{x}}}: exits at the stop or the target are a "
                        "process rule, measured by how often it is kept; it was never simulated, so "
                        "don't price it with a sim")
            gain = (lang.skip_gain.search(plain)
                    or lang.process_priced.search(REF_TOKEN.sub(_exit_blank, sentence)))
            if gain:
                add("process_rule_priced", path, f"{gain.group(0)!r}: nobody knows what an exit made "
                    "by hand would have made at the stop or the target, so say what the exit plan "
                    "asks and how often it was kept, with observed nets only, not what it would "
                    "have saved, added or made")

    def _exit_blank(m: re.Match[str]) -> str:
        """An `exits.`/`process.` ref becomes `{X}`, the token the ref-anchored money
        patterns ("cost you {X}") key on; any other ref (a finding's own impact) `{}`."""
        return "{X}" if m.group(1).startswith(("exits.", "process.")) else "{}"

    def money_words(path: str, before: str, after: str, ref: str, shown: str, fld: Field) -> None:
        """A usd ref and the direction its words give it, before and after: every one
        of them must match the value's real direction (an extra guard; the sign
        itself is safe by abs_not_allowed and signed_loss)."""
        found = [d for d in (_direction_before(lang, before), _direction_after_ref(lang, after)) if d]
        for d in found:
            where = f"is followed by {d.words!r}" if d.after else f"follows {d.words!r}"
            direction = _money_direction(ref, fld, d.counterfactual)
            if (d.loss and direction > 0) or (not d.loss and direction < 0):
                add("verb_contradicts_sign", path, f"{shown} {where}, but that money went the other "
                                                   "way; use words that match its sign")

    findings = {f.ref: f.confidence.label for f in result.findings}
    # labels a finding may have at some level but not at this one (worth_testing at level
    # new); too_early and none have codes of their own
    hidden = hidden_labels(result.meta.level)
    shown = shown_labels(result.meta.level)
    strict = bool(hidden)  # level new: strong evidence only
    starters = {s.ref: s.rule for s in result.starter}
    processes = {x.ref: x.rule for x in result.process}
    sims = {s.ref: s.confidence.label for s in result.sims}
    sim_rules = {s.ref: s.rule for s in result.sims}
    # the evidence each ref prefix belongs to: (kind, label)
    owners: dict[str, tuple[str, str]] = {
        **{s.ref: ("seg", s.confidence.label) for s in result.segments},
        **{r: ("sim", lab) for r, lab in sims.items()},
        **{r: ("find", lab) for r, lab in findings.items()},
    }

    # hold-time groups (cut "hold"): findings, not-sure-yet items and segments
    hold_refs = {x.ref for x in [*result.findings, *result.not_sure_yet] if x.cut == "hold"}
    hold_refs |= {x.ref for x in result.segments if x.cut == "hold"}

    def hold_owner(ref: str) -> bool:
        parts = ref.split(".")
        return any(".".join(parts[:k]) in hold_refs for k in range(len(parts), 1, -1))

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
        elif label not in shown and not (kind == "seg" and label == "too_early"
                                         and path.startswith("not_sure_yet[")):
            add("evidence_not_strong", path, f"{{{ref}}} is from {pre}, which is not strong; a new "
                                             "trader's report cites strong evidence only")
    unsure = {u.ref for u in result.not_sure_yet}
    targets = {t.ref for t in result.targets}

    # the record backs edge or leak talk (voice review I3, M1, M4): a finding that cost money,
    # or a finding or sim the engine calls strong or worth testing, that this level's report
    # can cite; too-early findings and segments never count
    backed = {"strong", "worth_testing"} & shown
    evidence = (any(f.confidence.label != "too_early" and known(f"{f.ref}.impact")
                    and Decimal(fields[f"{f.ref}.impact"].value) > 0  # type: ignore[arg-type]
                    for f in result.findings)
                or any(f.confidence.label in backed for f in result.findings)
                or any(s.confidence.label in backed for s in result.sims))

    prose("headline", draft.headline)
    for i, ref in enumerate(draft.where_you_stand):
        if not known(ref):
            add("unknown_ref", f"where_you_stand[{i}]", f"{ref} is not a field in the engine result")
        else:
            strength(f"where_you_stand[{i}]", ref)

    hurtful = [f.ref for f in result.findings
               if known(f"{f.ref}.impact") and Decimal(fields[f"{f.ref}.impact"].value) > 0]  # type: ignore[arg-type]
    if not strict and not draft.findings and hurtful:
        add("too_few_findings", "findings", "an experienced trader's report needs at least one "
                                            "finding, and the engine has findings that cost money")
    if strict and len(draft.findings) > NEW_MAX_FINDINGS:
        add("too_many_findings", "findings", f"{len(draft.findings)} findings; a new trader's report "
                                             f"shows at most {NEW_MAX_FINDINGS}")
    seen_findings: set[str] = set()
    for i, f in enumerate(draft.findings):
        p = f"findings[{i}]"
        if f.finding_id in seen_findings:
            add("duplicate_item", f"{p}.finding_id", f"{f.finding_id} is listed more than once")
        seen_findings.add(f.finding_id)
        in_engine = f.finding_id in findings
        if not in_engine:
            add("finding_not_in_engine", f"{p}.finding_id", f"{f.finding_id} is not one of the engine's findings")
        elif findings[f.finding_id] in hidden:
            add("finding_not_strong", f"{p}.finding_id", f"{f.finding_id} is not strong; a new trader's "
                                                          "report shows strong findings only")
        prose(f"{p}.title", f.title)
        prose(f"{p}.evidence", f.evidence)
        own_cost, own_conf = f"{f.finding_id}.impact", f"{f.finding_id}.confidence"
        if not known(f.cost):
            add("unknown_ref", f"{p}.cost", f"{f.cost} is not a field in the engine result")
        elif in_engine and f.cost != own_cost:
            add("cost_not_own_impact", f"{p}.cost", f"{f.cost} is not this finding's impact; "
                                                    f"cost must be exactly {own_cost}")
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
            if in_engine and f.confidence_from != own_conf:
                add("confidence_not_own", f"{p}.confidence_from", f"{f.confidence_from} is not this "
                    f"finding's confidence; confidence_from must be exactly {own_conf}")
            strength(f"{p}.confidence_from", f.confidence_from)

    seen_rules: set[str] = set()
    for i, r in enumerate(draft.playbook):
        p = f"playbook[{i}]"
        own = sim_ref(r.rule)
        own_starter = starter_ref(r.rule)
        own_process = process_ref(r.rule)
        if r.rule.id in seen_rules:
            add("duplicate_item", f"{p}.rule", f"the rule {r.rule.id} is listed more than once")
        seen_rules.add(r.rule.id)
        is_starter = own_starter in starters and own_starter in r.based_on
        is_process = own_process in processes and own_process in r.based_on
        engine_rule = (starters[own_starter] if is_starter else processes[own_process] if is_process
                       else sim_rules.get(own))
        engine_ref = own_starter if is_starter else own_process if is_process else own
        if engine_rule is not None and r.rule.model_dump(mode="json") != engine_rule.model_dump(mode="json"):
            add("rule_spec_differs", f"{p}.rule", f"the rule's spec is not the engine's "
                f"{engine_ref} spec; copy that rule exactly, every field as written")
        if is_starter:
            pass  # a fixed starter default: no sim behind it, and none needed
        elif is_process:
            pass  # measured by adherence, never simulated; its why is priced-checked in full below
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
        prose(f"{p}.why", r.why, process=is_process or own_process in processes)
        for j, ref in enumerate(r.based_on):
            bp = f"{p}.based_on[{j}]"
            if ref.startswith("process."):
                if ref not in processes:
                    add("unknown_ref", bp, f"{ref} is not one of the engine's process rules")
                elif ref != own_process:
                    add("rule_sim_mismatch", bp, f"{ref} is a different process rule; the rule "
                                                 f"{r.rule.id} can only cite {own_process}")
                continue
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
        if not is_starter and not is_process and own in sims and own not in r.based_on:
            add("rule_sim_not_cited", f"{p}.based_on", f"based_on must cite {own}, the sim of this exact rule")

    if starters:
        cited = {starter_ref(r.rule) for r in draft.playbook if starter_ref(r.rule) in r.based_on}
        for ref in starters:
            if ref not in cited:
                add("starter_rule_missing", "playbook", f"the playbook must include the starter rule "
                                                        f"{ref}, citing {ref} in based_on")
        if not draft.next_100 or draft.next_100[0].target_id != STARTER_TARGET:
            add("starter_target_missing", "next_100", f"a new trader's next_100 starts with "
                                                      f"{STARTER_TARGET}, the first 50 trades goal")

    seen_targets: set[str] = set()
    for i, t in enumerate(draft.next_100):
        p = f"next_100[{i}]"
        if t.target_id in seen_targets:
            add("duplicate_item", f"{p}.target_id", f"{t.target_id} is listed more than once")
        seen_targets.add(t.target_id)
        if t.target_id not in targets:
            add("target_not_in_candidates", f"{p}.target_id",
                f"{t.target_id} is not one of the engine's target candidates")
        else:
            tgt = next(x for x in result.targets if x.ref == t.target_id)
            for fid in tgt.inputs.values():
                strength(f"{p}.target_id", fid)
        prose(f"{p}.why", t.why)

    seen_unsure: set[str] = set()
    for i, u in enumerate(draft.not_sure_yet):
        p = f"not_sure_yet[{i}]"
        if u.segment_id in seen_unsure:
            add("duplicate_item", f"{p}.segment_id", f"{u.segment_id} is listed more than once")
        seen_unsure.add(u.segment_id)
        if u.segment_id not in unsure:
            add("finding_not_in_engine", f"{p}.segment_id",
                f"{u.segment_id} is not one of the engine's not-sure-yet segments")
        prose(f"{p}.note", u.note)

    cycle = getattr(result, "cycle", None)  # coach_engine.cycle.CycleResult
    review = getattr(draft, "cycle_review", None)
    if cycle is not None and review is None:
        add("cycle_review_missing", "cycle_review", "this is a cycle review: the report needs its "
                                                    "cycle_review section")
    elif cycle is None and review is not None:
        add("cycle_review_unexpected", "cycle_review", "this is not a cycle review: leave out cycle_review")
    elif cycle is not None and review is not None:
        prose("cycle_review.summary", review.summary)
        comparisons = {c.ref: c for c in cycle.comparisons}
        for sentence in _SENTENCE.findall(review.summary):
            cited = {m.group(1) for r in extract_ref_tokens(sentence) if (m := _CMP_REF.match(r))}
            weak = [comparisons[r] for r in cited if r in comparisons]
            if weak and all(c.verdict != "beyond_noise" for c in weak):
                for m in _OVERCLAIM.finditer(REF_TOKEN.sub(" ", sentence)):
                    add("noise_overclaim", "cycle_review.summary", f"{m.group(0)!r}: the engine found none of "
                        "the changes this sentence cites beyond noise, so don't call them real")
        seen_cmp: set[str] = set()
        for i, ch in enumerate(review.changes):
            p = f"cycle_review.changes[{i}]"
            if ch.comparison_id in seen_cmp:
                add("duplicate_item", f"{p}.comparison_id", f"{ch.comparison_id} is listed more than once")
            seen_cmp.add(ch.comparison_id)
            c = comparisons.get(ch.comparison_id)
            if c is None:
                add("comparison_not_in_engine", f"{p}.comparison_id",
                    f"{ch.comparison_id} is not one of the engine's cycle comparisons")
            prose(f"{p}.note", ch.note)
            if c is not None and c.verdict != "beyond_noise":
                for m in _OVERCLAIM.finditer(REF_TOKEN.sub(" ", ch.note)):
                    add("noise_overclaim", f"{p}.note", f"{m.group(0)!r}: the engine found this change "
                        f"{c.verdict.replace('_', ' ')}, so don't call it real")
            if c is not None:
                plain = REF_TOKEN.sub(" ", ch.note)
                said = (_says(_SAYS_BETTER, plain) if c.direction == "worse"
                        else _says(_SAYS_WORSE, plain) if c.direction == "better" else None)
                if said:
                    add("direction_contradicts", f"{p}.note", f"{said.group(0)!r}: the engine says this "
                        f"change went {c.direction}")
        for ref in comparisons:
            if ref not in seen_cmp:
                add("comparison_missing", "cycle_review.changes", f"cover the engine comparison {ref}")
        plan_rules = {r.ref for r in cycle.rules}
        seen_rule: set[str] = set()
        for i, rv in enumerate(review.rules):
            p = f"cycle_review.rules[{i}]"
            if rv.rule_ref in seen_rule:
                add("duplicate_item", f"{p}.rule_ref", f"{rv.rule_ref} is listed more than once")
            seen_rule.add(rv.rule_ref)
            if rv.rule_ref not in plan_rules:
                add("rule_verdict_not_in_plan", f"{p}.rule_ref", f"{rv.rule_ref} is not a rule of this cycle's plan")
            prose(f"{p}.why", rv.why)
        for ref in sorted(plan_rules):
            if ref not in seen_rule:
                add("rule_verdict_missing", "cycle_review.rules", f"keep or drop the plan rule {ref}")

    return out
