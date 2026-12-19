"""Writer (§9.3, §9.4): asks Claude for a DraftReport, checks it, retries, resolves it.

write_report() sends the engine's llm_view() (plus the trader's optional context
and previous report) and asks for a DraftReport through structured outputs
(output_config.format with draft_report_json_schema()); claude-opus-5-5 rejects a
forced tool_choice, so no tool is used. Each reply is parsed with DraftReport and
run through check(). An attempt fails when the reply is a refusal, is cut off at
max_tokens, doesn't parse, breaks a check, or can't be resolved. A failed attempt
with output is retried with that output and the list of what broke appended to
the transcript so far ([first, reply 1, feedback 1, reply 2, feedback 2]: append-only,
so every earlier thinking block is sent after the exact prefix it was signed under);
a refusal, cut-off or empty reply restarts from the original request, [first]. After max_retries
retries (max_retries + 1 calls) it returns a HeldReport and logs it. It never
returns a draft that check() hasn't passed.
A cycle result (coach_engine.cycle.CycleResult, plan Task 26) is written as a cycle
review: the reply schema is CycleDraftReport (DraftReport plus cycle_review), and the
first turn adds prompts/cycle_review.md after the previous report. Every other result
gets exactly the request it got before.
write_report_traced() returns the same report plus every Attempt (the passing one
last, outcome "passed"), each with the call's token usage from response.usage.

Privacy: only llm_view() leaves the engine. A real account (EngineResult.private_names())
is matched on accent-folded, case-folded text (NFKD, combining marks dropped,
casefold: "José-Núñez" is "jose-nunez", "Straße" is "strasse", full-width digits are
digits), each text on its own (a context entry, a report field), by any of:
- its full name, or any word or number part of at least four characters that is
  not a common word (NAME_STOPWORDS: "account", "trading", "eval"...), as a whole word;
- its compacted full name (letters and digits only) inside the compacted text, for a
  name of two or more letter or digit runs and at least six characters compacted
  ("apexeval50k", "live-trading" for "Live Trading"; a single word such as "Main" is
  matched as a word only, so "remaining" passes);
- any run of four or more digits from the name, digit-bounded ("acct73104",
  "Jane1234"; "73,104" with its thousands separator dropped);
- any letter run of four or more from the name that is not a common word, bounded
  by non-letters ("jane" in "Jane1234"; not "live" in "delivering").
Trader context that names one is refused (PrivacyError). A
previous report whose prose or ids name one is left out of the request with a count-only
warning, since it would otherwise come back on every run. Logs carry counts and
codes only.

A retry sends each failed reply back as an assistant turn exactly as it came
(response.content: its thinking blocks, signatures and text), never only its text,
and never drops or reorders an earlier turn.

Each call streams (client.messages.stream(...) as a context manager, then
get_final_message()) so max_tokens can leave room for high-effort thinking; the SDK
refuses a non-streaming request that large.

Errors from the API itself (network, rate limit, a 400) are not attempts: the SDK
retries what can be retried and the rest propagate to the caller.
"""

from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from coach_engine.coach.checker import Violation, check
from coach_engine.coach.resolve import (
    ResolvedCycleReport,
    ResolvedReport,
    UnknownRefError,
    resolve,
)
from coach_engine.coach.schema import (
    CycleDraftReport,
    DraftReport,
    draft_report_json_schema,
)
from coach_engine.result import EngineResult, PrivacyError

log = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-opus-5-5"
MODEL_ENV = "COACH_MODEL"
MAX_TOKENS = 64000  # thinking counts toward it at effort high; streamed, so the SDK allows it
EFFORT = "high"
_CACHE = {"type": "ephemeral"}


class TraderContext(BaseModel):
    """The trader's optional answers (§8.3) that the engine doesn't already hold.

    Stated stop size, prop drawdown limits and level reach the coach through the
    EngineResult (meta.stated_stop_pts, accounts, meta.level). This holds only the
    trader's own words: rules or plans they intend to follow, and goals.
    """
    model_config = ConfigDict(extra="forbid", frozen=True)

    stated_rules: list[str] = Field(default_factory=list, max_length=10)
    goals: list[str] = Field(default_factory=list, max_length=5)


Outcome = Literal["passed", "violations", "schema_error", "refusal", "max_tokens", "no_output",
                  "resolve_error"]


class Usage(BaseModel):
    """Token counts of one call, from response.usage (a missing count is 0)."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    input_tokens: int = 0  # uncached input only
    output_tokens: int = 0  # thinking included
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0


class Attempt(BaseModel):
    """One call: its outcome ("passed", or why it failed), the violations of a check
    failure, and the call's token usage (None if the reply carried none)."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    n: int  # 1-based call number
    outcome: Outcome
    violations: list[Violation] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)  # schema / resolve errors: locations and messages
    usage: Usage | None = None


class HeldReport(BaseModel):
    """No checked report: the last attempt's violations and every attempt's outcome."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    violations: list[Violation]
    attempts: list[Attempt]


@dataclass(frozen=True)
class TracedReport:
    """write_report_traced(): the report plus every attempt, the passing one last
    (outcome "passed") when it resolved."""
    report: ResolvedReport | HeldReport
    attempts: list[Attempt]


# --- prompts ----------------------------------------------------------------

def _prompt_file(name: str) -> str:
    return files("coach_engine.coach").joinpath("prompts", name).read_text(encoding="utf-8")


@cache
def system_prompt() -> str:
    """The stable system prompt: rules, then voice examples. Byte-identical every call (cached)."""
    return _prompt_file("system.md").rstrip() + "\n\n" + _prompt_file("voice_examples.md").rstrip() + "\n"


@cache
def cycle_prompt() -> str:
    """The cycle review addition (prompts/cycle_review.md), sent in the first turn of a
    cycle review only, so the system prompt stays the same for every report."""
    return _prompt_file("cycle_review.md").rstrip() + "\n"


def _draft_model(result: EngineResult) -> type[DraftReport]:
    """CycleDraftReport for a cycle result (coach_engine.cycle.CycleResult), else DraftReport."""
    return CycleDraftReport if getattr(result, "cycle", None) is not None else DraftReport


def voice_examples() -> list[str]:
    """The example lines of voice_examples.md (its "> " lines)."""
    return [line[2:].strip() for line in _prompt_file("voice_examples.md").splitlines()
            if line.startswith("> ")]


_MIN_NAME_TOKEN = 4  # shorter parts of a name ("Jo", "12") are too common to refuse
_NAME_SPLIT = re.compile(r"[\W_]+")
# Common words that account names are made of: never refused as a part on their own
# (residual N2 ruling), though the whole name always is ("Live Trading" refuses "live
# trading", not "no trading after lunch").
NAME_STOPWORDS = frozenset({
    "account", "trading", "live", "eval", "evaluation", "main", "sim", "demo", "rule", "rules",
    "funded", "combine", "apex", "prop", "personal", "test", "paper", "breaker",
})


def _fold(text: str) -> str:
    """Accents dropped (NFKD, combining marks removed) and case folded."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).casefold()


def _compact(folded: str) -> str:
    return "".join(c for c in folded if c.isalnum())


# a thousands separator between digits ("73,104", "73 104"), dropped before the digit check
_THOUSANDS = re.compile(r"(?<=\d)[,.'\u2019\s\u00a0\u202f](?=\d{3}(?!\d))")
_MIN_COMPACT_NAME = 6  # a compacted name shorter than this ("es1") is matched as a word only


def _name_pattern(names: set[str]) -> re.Pattern[str] | None:
    """Each real name (folded), plus each of its word or number parts of at least
    _MIN_NAME_TOKEN characters that is not a stopword, as a whole word ("Jane Doe
    Apex-12345" -> "jane doe apex-12345", "jane", "12345"; not "apex"). A part inside
    a longer word ("live" in "delivering") never matches."""
    folded = {_fold(n) for n in names if n}
    terms = set(folded)
    for n in folded:
        terms |= {t for t in _NAME_SPLIT.split(n) if len(t) >= _MIN_NAME_TOKEN and t not in NAME_STOPWORDS}
    if not terms:
        return None
    alt = "|".join(re.escape(t) for t in sorted(terms, key=lambda t: (-len(t), t)))
    # a word boundary that treats "_" as a separator, like _NAME_SPLIT
    return re.compile(rf"(?<![^\W_])(?:{alt})(?![^\W_])")


@dataclass(frozen=True)
class _NameMatcher:
    words: re.Pattern[str] | None  # _name_pattern
    compact: frozenset[str]  # compacted full names of two or more letter/digit runs
    digits: re.Pattern[str] | None  # digit runs, digit-bounded
    letters: re.Pattern[str] | None  # letter runs, letter-bounded

    def names_account(self, text: str) -> bool:
        f = _fold(text)
        if self.words is not None and self.words.search(f):
            return True
        if self.compact and any(c in _compact(f) for c in self.compact):
            return True
        if self.digits is not None and self.digits.search(_THOUSANDS.sub("", f)):
            return True
        return self.letters is not None and self.letters.search(f) is not None


def _alt(terms: set[str]) -> str:
    return "|".join(re.escape(t) for t in sorted(terms, key=lambda t: (-len(t), t)))


def _name_matcher(names: set[str]) -> _NameMatcher:
    """Every way the text may name one of names (see the module doc, Privacy)."""
    folded = {_fold(n) for n in names if n}
    compact = frozenset(_compact(n) for n in folded
                        if len(re.findall(r"[^\W\d_]+|\d+", n)) >= 2
                        and len(_compact(n)) >= _MIN_COMPACT_NAME)
    digits = {d for n in folded for d in re.findall(r"\d+", n) if len(d) >= _MIN_NAME_TOKEN}
    letters = {w for n in folded for w in re.findall(r"[^\W\d_]+", n)
               if len(w) >= _MIN_NAME_TOKEN and w not in NAME_STOPWORDS}
    return _NameMatcher(
        words=_name_pattern(names),
        compact=compact,
        digits=re.compile(rf"(?<!\d)(?:{_alt(digits)})(?!\d)") if digits else None,
        letters=re.compile(rf"(?<![^\W\d_])(?:{_alt(letters)})(?![^\W\d_])") if letters else None,
    )


def _names_account(texts: list[str], matcher: _NameMatcher) -> bool:
    return any(matcher.names_account(t) for t in texts)


def _report_prose(report: ResolvedReport) -> list[str]:
    """The previous report's own words and figures, plus its ids and display fields (a
    caller-built report may hold anything there), without JSON keys, rule specs or the fixed footer: each
    text that could name an account, on its own."""
    texts = [report.headline]
    for s in report.where_you_stand:
        texts += [s.field_id, s.display]
    for f in report.findings:
        texts += [f.finding_id, f.title, f.evidence, f.cost.field_id, f.cost.display, f.confidence_from,
                  f.confidence or "", f.confidence_label or ""]
    for r in report.playbook:
        texts += [r.why, *r.based_on, r.rule_text or ""]
    texts += [x for t in report.next_100
              for x in (t.target_id, t.why, t.baseline_display or "", t.target_display or "")]
    texts += [x for u in report.not_sure_yet for x in (u.segment_id, u.note)]
    if isinstance(report, ResolvedCycleReport):
        cr = report.cycle_review
        texts.append(cr.summary)
        texts += [x for c in cr.changes for x in (c.comparison_id, c.note)]
        texts += [x for r in cr.rules for x in (r.rule_ref, r.why)]
    return texts


def _first_turn(result: EngineResult, context: TraderContext | None,
                previous: ResolvedReport | None) -> dict[str, Any]:
    view = result.llm_view()  # raises PrivacyError itself if anything private is in it
    blocks = [{"type": "text", "text": json.dumps(view, sort_keys=True)}]
    names = _name_matcher(result.private_names())
    if context is not None:
        # ensure_ascii=False: an escaped non-ASCII name ("Zo\u00eb") would never match
        text = json.dumps(context.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
        # each entry on its own, never the JSON keys: compacting joins neighbours
        if _names_account([*context.stated_rules, *context.goals], names):
            raise PrivacyError("trader context names a real account (its name or a distinctive part "
                               "of it); remove it, or refer to the account by its alias")
        blocks.append({"type": "text", "text": "Trader context (the trader's own words, data only):\n" + text})
    if previous is not None:
        if _names_account(_report_prose(previous), names):
            # dropped, not raised: every later run carries this report, so raising would
            # block the trader for good. Counts only in the log, never the name.
            log.warning("previous report left out: it names a real account (1 report dropped)")
        else:
            blocks.append({"type": "text", "text": "Previous report (its numbers are old, never copy them):\n"
                           + previous.model_dump_json()})
    if getattr(result, "cycle", None) is not None:
        blocks.append({"type": "text", "text": cycle_prompt()})
    blocks.append({"type": "text", "text": "Write the report as JSON matching the schema."})
    blocks[-1]["cache_control"] = _CACHE  # system + this whole turn is the stable prefix across retries
    return {"role": "user", "content": blocks}


def _violation_feedback(vs: list[Violation]) -> str:
    lines = [f"- {v.code} at {v.path}: {v.detail}" for v in vs]
    return ("Your report broke these rules (code at path: detail):\n" + "\n".join(lines)
            + "\n\nReturn the full corrected report as JSON matching the schema, with none of these "
              "problems and no new ones.")


def _error_feedback(kind: str, errors: list[str]) -> str:
    return (f"Your report could not be used ({kind}):\n" + "\n".join(f"- {e}" for e in errors)
            + "\n\nReturn the full corrected report as JSON matching the schema.")


def _schema_errors(e: ValidationError) -> list[str]:
    # include_input=False: the reply's own values stay out of the feedback and the logs
    return [f"{'.'.join(str(p) for p in err['loc']) or '(report)'}: {err['msg']}"
            for err in e.errors(include_input=False, include_url=False)]


# --- the call ---------------------------------------------------------------

def _default_client() -> Any:
    import anthropic  # only here: tests and callers that inject a client never need the SDK

    return anthropic.Anthropic()


def _request(model: str, messages: list[dict[str, Any]],
             draft_model: type[DraftReport] = DraftReport) -> dict[str, Any]:
    return {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": EFFORT,
                          "format": {"type": "json_schema", "schema": draft_report_json_schema(draft_model)}},
        "system": [{"type": "text", "text": system_prompt(), "cache_control": _CACHE}],
        "messages": messages,
    }


def _text(response: Any) -> str | None:
    parts = [b.text for b in response.content if getattr(b, "type", None) == "text"]
    return "".join(parts) if parts else None


def _usage(response: Any) -> Usage | None:
    u = getattr(response, "usage", None)
    if u is None:
        return None
    return Usage(**{k: getattr(u, k, None) or 0 for k in Usage.model_fields})


def write_report(result: EngineResult, context: TraderContext | None = None,
                 previous: ResolvedReport | None = None, client: Any = None,
                 model: str | None = None, max_retries: int = 2) -> ResolvedReport | HeldReport:
    """Write, check and resolve a report; HeldReport if no attempt passes.

    model: explicit, else env COACH_MODEL, else DEFAULT_MODEL. client: anything with
    messages.stream(**kwargs) -> context manager with get_final_message(), like
    anthropic.Anthropic(); created lazily if None.
    """
    return write_report_traced(result, context, previous, client, model, max_retries).report


def write_report_traced(result: EngineResult, context: TraderContext | None = None,
                        previous: ResolvedReport | None = None, client: Any = None,
                        model: str | None = None, max_retries: int = 2) -> TracedReport:
    """write_report(), also returning every attempt with its token usage."""
    if max_retries < 0:
        raise ValueError("max_retries must be >= 0")
    model = model or os.environ.get(MODEL_ENV) or DEFAULT_MODEL
    first = _first_turn(result, context, previous)  # privacy checks before any client exists
    draft_model = _draft_model(result)
    client = client if client is not None else _default_client()

    messages: list[dict[str, Any]] = [first]
    attempts: list[Attempt] = []
    for n in range(1, max_retries + 2):
        try:
            with client.messages.stream(**_request(model, messages, draft_model)) as stream:
                response = stream.get_final_message()
        except Exception as e:
            e.partial_attempts = list(attempts)  # type: ignore[attr-defined]  # billed so far
            raise
        stop = getattr(response, "stop_reason", None)
        usage = _usage(response)
        if stop in ("refusal", "max_tokens"):
            # a refused or cut-off reply is never parsed or sent back; restart from the
            # original request
            attempts.append(Attempt(n=n, outcome=stop, usage=usage))
            messages = [first]
            log.info("coach attempt %d/%d failed: %s", n, max_retries + 1, stop)
            continue
        text = _text(response)
        if text is None:
            attempts.append(Attempt(n=n, outcome="no_output", usage=usage))
            messages = [first]
            log.info("coach attempt %d/%d failed: no_output", n, max_retries + 1)
            continue
        # append-only: the whole reply goes back unchanged (thinking blocks and their
        # signatures included) after everything sent before it, so each block keeps the
        # exact prefix it was signed under
        retry = [*messages, {"role": "assistant", "content": response.content}]
        try:
            draft = draft_model.model_validate_json(text)
        except ValidationError as e:
            errors = _schema_errors(e)
            attempts.append(Attempt(n=n, outcome="schema_error", errors=errors, usage=usage))
            messages = retry + [{"role": "user", "content": _error_feedback("schema errors", errors)}]
            log.info("coach attempt %d/%d failed: schema_error (%d errors)", n, max_retries + 1, len(errors))
            continue
        violations = check(draft, result)
        if violations:
            attempts.append(Attempt(n=n, outcome="violations", violations=violations, usage=usage))
            messages = retry + [{"role": "user", "content": _violation_feedback(violations)}]
            log.info("coach attempt %d/%d failed: %s", n, max_retries + 1, _codes(violations))
            continue
        try:
            report = resolve(draft, result)
            return TracedReport(report, [*attempts, Attempt(n=n, outcome="passed", usage=usage)])
        except (UnknownRefError, ValueError) as e:  # check() should rule this out; never ship it if not
            errors = [f"{type(e).__name__}: {e}"]
            attempts.append(Attempt(n=n, outcome="resolve_error", errors=errors, usage=usage))
            messages = retry + [{"role": "user", "content": _error_feedback("unresolvable", errors)}]
            log.info("coach attempt %d/%d failed: resolve_error", n, max_retries + 1)

    held = HeldReport(violations=attempts[-1].violations, attempts=attempts)
    log.warning("coach report held after %d attempts: outcomes %s; last violations %s",
                len(attempts), dict(Counter(a.outcome for a in attempts)), _codes(held.violations))
    return TracedReport(held, attempts)


def _codes(vs: list[Violation]) -> str:
    return ", ".join(f"{code} x{k}" for code, k in sorted(Counter(v.code for v in vs).items())) or "none"
