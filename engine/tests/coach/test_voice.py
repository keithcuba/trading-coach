"""The coaching voice in the writer prompts (system.md, voice_examples.md, cycle_review.md).

The examples are style samples written in refs. Each one must pass the real checker
when every ref it cites exists with the sign its wording assumes (impacts and deltas
positive, losses negative): a synthetic EngineResult built from the Task 12 fixture,
with those fields set. Every ref must also be an id the engine really registers (the
same field on a sibling item counts: find.N, a segment key, a sim parameter).
No model is called.
"""

import re
from decimal import Decimal

import pytest

from coach_engine.coach.checker import check
from coach_engine.coach.schema import REF_TOKEN, DraftReport
from coach_engine.coach.writer import _prompt_file, cycle_prompt, system_prompt, voice_examples
from coach_engine.cycle import cycle_review_result
from coach_engine.ids import safe_token
from coach_engine.ids import starter_ref
from coach_engine.result import EngineResult, Field, StarterRuleOut, analyze
from coach_engine.simulate import CapPerDay
from coach_engine.segments import _LABELS
from test_checker import _clean
from test_cycle_review import ACCT as CYCLE_ACCT
from test_cycle_review import PLAN, _fills, cycle_draft
from test_result import infos, make_fills, pattern_days

SOURCE_NAMES = ["Douglas", "Rosato", "Rostato", "Carmine", "Dante", "Trading in the Zone",
                "Disciplined Trader"]


@pytest.fixture(scope="module")
def result() -> EngineResult:
    return analyze(make_fills(pattern_days(), accounts=("ACC-A-1", "ACC-B-2")), infos("ACC-A-1", "ACC-B-2"))


@pytest.fixture(scope="module")
def cycle_result() -> EngineResult:
    return cycle_review_result(_fills(), infos(CYCLE_ACCT), PLAN, cycle_no=1)


def _cycle_examples() -> list[str]:
    return [line[2:].strip() for line in _prompt_file("cycle_review.md").splitlines()
            if line.startswith("> ")]


# The value each example ref takes in the synthetic result, by its last component:
# the sign the example's wording assumes.
_SYNTH: dict[str, Field] = {
    "impact": Field(value=Decimal("120"), kind="usd"),        # money lost: cited |abs
    "delta": Field(value=Decimal("85"), kind="usd"),          # "would have added"
    "net": Field(value=Decimal("-60"), kind="usd"),           # "netted": any sign reads
    "net_kept": Field(value=Decimal("140"), kind="usd"),
    "net_broken": Field(value=Decimal("-90"), kind="usd"),
    "median_loss": Field(value=Decimal("-21"), kind="usd"),   # "median loss was"
    "median_win": Field(value=Decimal("25"), kind="usd"),
    "r_usd": Field(value=Decimal("21"), kind="usd"),
    "win_rate": Field(value=Decimal("0.4"), kind="pct"),
    "breakeven_wr": Field(value=Decimal("0.5"), kind="pct"),
    "before": Field(value=Decimal("0.4"), kind="pct"),
    "after": Field(value=Decimal("0.45"), kind="pct"),
    "rr_achieved": Field(value=Decimal("0.9"), kind="ratio"),
    "label": Field(value="Some label", kind="text"),
}
_COUNT = Field(value=7, kind="count")  # n, n_wins, days_kept, longest_losing_streak, ...


def _synthetic(base: EngineResult, lines: list[str]) -> EngineResult:
    fields = dict(base.registry.fields)
    for line in lines:
        for m in REF_TOKEN.finditer(line):
            ref = m.group(1)
            fields[ref] = _SYNTH.get(ref.rsplit(".", 1)[-1], _COUNT)
    return base.model_copy(update={"registry": base.registry.model_copy(update={"fields": fields})})


def _seg_keys(cut: str) -> set[str]:
    return {safe_token(k) for k in _LABELS.get(cut, {})}


def _real_shape(ref: str, known: set[str]) -> bool:
    """ref is a registered id, or the same field of a sibling item that is."""
    if ref in known:
        return True
    parts = ref.split(".")
    if parts[0] == "find" and parts[1].isdigit():
        return any(re.fullmatch(rf"find\.\d+\.{re.escape('.'.join(parts[2:]))}", k) for k in known)
    if parts[0] == "seg" and len(parts) >= 4:
        cut, key, leaf = parts[1], parts[2], ".".join(parts[3:])
        if cut != "time" and key not in _seg_keys(cut):
            return False
        return any(k.startswith(f"seg.{cut}.") and k.endswith(f".{leaf}") for k in known)
    return False


def _with_starter(res: EngineResult) -> EngineResult:
    """res with a starter rule, as a level-new result has (for the starter example)."""
    rule = CapPerDay(n=2)
    return res.model_copy(update={"starter": [StarterRuleOut(ref=starter_ref(rule), rule=rule)]})


def _for_line(line: str, res: EngineResult) -> EngineResult:
    """The starter example names starter rules: check it against a result that has them."""
    return _with_starter(res) if "starter" in line.lower() else res


def _no_evidence(res: EngineResult) -> EngineResult:
    """res with no finding and no sim: nothing in the record backs edge or leak talk."""
    return res.model_copy(update={"findings": [], "sims": []})


def _check_prose(line: str, res: EngineResult) -> list[str]:
    d = _clean()
    d["not_sure_yet"] = [{"segment_id": "unsure.1", "note": line}]
    return [f"{v.code}: {v.detail}" for v in check(DraftReport.model_validate(d), res)
            if v.path.startswith("not_sure_yet")]


def test_voice_examples_are_refreshed():
    lines = voice_examples()
    assert 4 <= len(lines) <= 8
    assert any("first week" in x for x in lines)
    assert any("execution leak, not a lack of skill" in x for x in lines)
    assert any("clean data" in x.lower() for x in lines)
    assert not any("week 1" in x.lower() for x in lines)


@pytest.mark.parametrize("line", voice_examples())
def test_voice_example_cites_real_engine_fields(line, result):
    known = set(result.registry.fields)
    refs = [m.group(1) for m in REF_TOKEN.finditer(line)]
    assert refs, line
    assert [r for r in refs if not _real_shape(r, known)] == [], line


@pytest.mark.parametrize("line", voice_examples())
def test_voice_example_passes_the_real_checker(line, result):
    assert _check_prose(line, _for_line(line, _synthetic(result, voice_examples()))) == [], line


def test_clean_data_examples_pass_a_record_with_no_evidence(result):
    clean = [x for x in voice_examples() if "clean data" in x.lower()]
    assert len(clean) == 2  # one with starter rules, one without
    starter, plain = sorted(clean, key=lambda x: "starter" not in x.lower())
    assert "starter" in starter.lower() and "starter" not in plain.lower()
    bare = _no_evidence(_synthetic(result, voice_examples()))
    assert _check_prose(starter, _with_starter(bare)) == []
    assert _check_prose(plain, bare) == []
    # the starter line flags when the engine lists no starter rules
    assert [v.split(":")[0] for v in _check_prose(starter, bare)] == ["starter_not_in_engine"]


@pytest.mark.parametrize("line", _cycle_examples())
def test_cycle_example_cites_real_fields_and_passes_the_checker(line, cycle_result):
    known = set(cycle_result.registry.fields)
    refs = [m.group(1) for m in REF_TOKEN.finditer(line)]
    assert refs and [r for r in refs if r not in known] == [], line
    assert _check_prose(line, _synthetic(cycle_result, _cycle_examples())) == [], line


def test_cycle_review_prompt_has_the_voice():
    s = cycle_prompt().lower()
    assert len(_cycle_examples()) >= 2
    for must in ("adherence first", "beyond_noise", "too early", "clean-data", "keep", "drop"):
        assert must in s, must


def test_system_prompt_has_the_clean_data_rule():
    s = system_prompt()
    assert "Clean data, not an edge" in s
    low = s.lower()
    assert "follow the starter rules and collect clean data" in low
    assert "never write about an edge" in low
    assert "an execution leak, not a lack of skill" in low
    assert "your first week" in low
    assert "week 1" not in low


@pytest.mark.parametrize("name", SOURCE_NAMES)
def test_prompts_never_name_the_source_traders(name):
    for text in (system_prompt(), cycle_prompt()):
        assert name.lower() not in text.lower(), name


def test_prompt_size_budget():
    # The system prompt is sent (and cached) on every report; the cycle addition on
    # cycle reviews only. Keep both lean.
    assert len(system_prompt().split()) <= 3260  # +hold time and the exit_at_plan process rule (3246 now)
    assert len(cycle_prompt().split()) <= 900


# --- edge_without_evidence and starter_not_in_engine (voice review I5) ---------

def _codes(line: str, res: EngineResult) -> list[str]:
    return [v.split(":")[0] for v in _check_prose(line, res)]


@pytest.mark.parametrize("text", [
    "Your edge is already in the record.",
    "That is an execution leak, not a lack of skill.",
    "Stop the leak and the edges show.",
    "Those trades leak money.",
    "Those trades leaked money.",
    "You are leaking money.",
    "The leakage is in the first hour.",
    "That is a lack of skills, not a plan.",
    "That is a lack\nof   skill.",
    "That is an execution\tleak.",
    "Stop  the\nleak.",
])
def test_edge_talk_without_evidence_is_flagged(text, result):
    assert "edge_without_evidence" in _codes(text, _no_evidence(result))


@pytest.mark.parametrize("text", [
    "Over the next 100 trades, collect clean data.",
    "Hedge nothing; you pledged to log every trade.",  # word-bounded: hedge, pledged
    "You kept a ledger of every error-free day.",
    "You edged it and did not hedge.",
])
def test_ordinary_prose_without_evidence_passes(text, result):
    assert "edge_without_evidence" not in _codes(text, _no_evidence(result))


def test_edge_talk_with_evidence_passes(result):
    text = "Your edge is already in the record; the job is to stop the leak."
    assert "edge_without_evidence" not in _codes(text, result)  # the fixture has findings that cost money


def _single_finding(res: EngineResult, label: str, impact: str) -> EngineResult:
    f = res.findings[0]
    f = f.model_copy(update={"confidence": f.confidence.model_copy(update={"label": label})})
    fields = dict(res.registry.fields)
    fields[f"{f.ref}.impact"] = Field(value=Decimal(impact), kind="usd")
    return res.model_copy(update={"findings": [f], "sims": [],
                                  "registry": res.registry.model_copy(update={"fields": fields})})


@pytest.mark.parametrize(("label", "impact", "backed"), [
    ("strong", "-50", True),          # a strong finding that helped: evidence whatever its sign
    ("worth_testing", "-50", True),
    ("strong", "50", True),
    ("too_early", "-50", False),      # too early never counts, whatever its impact
    ("too_early", "50", False),
])
def test_finding_evidence(label, impact, backed, result):
    flagged = "edge_without_evidence" in _codes("Your edge shows here.", _single_finding(result, label, impact))
    assert flagged is not backed


@pytest.mark.parametrize(("label", "backed"), [("strong", True), ("worth_testing", True),
                                                ("none", False), ("too_early", False)])
def test_sim_evidence(label, backed, result):
    s = result.sims[0]
    s = s.model_copy(update={"confidence": s.confidence.model_copy(update={"label": label})})
    res = result.model_copy(update={"findings": [], "sims": [s]})
    assert ("edge_without_evidence" in _codes("Your edge shows here.", res)) is not backed


def test_sim_evidence_at_level_new_needs_a_citable_label(result):
    s = result.sims[0]
    s = s.model_copy(update={"confidence": s.confidence.model_copy(update={"label": "worth_testing"})})
    for level, backed in (("experienced", True), ("new", False)):
        res = result.model_copy(update={"findings": [], "sims": [s],
                                        "meta": result.meta.model_copy(update={"level": level})})
        assert ("edge_without_evidence" in _codes("Your edge shows here.", res)) is not backed, level


def test_starter_talk_needs_engine_starter_rules(result):
    assert not result.starter
    for text in ("Follow the starter rules.", "Keep the starter rule.", "Your starter plan holds."):
        assert "starter_not_in_engine" in _codes(text, result), text
        assert "starter_not_in_engine" not in _codes(text, _with_starter(result)), text


def test_cycle_review_is_checked_for_edge_and_starter_talk(cycle_result):
    assert not cycle_result.starter
    res = _no_evidence(cycle_result)
    rules = [{"rule_ref": r.ref, "decision": "keep", "why": "Stop the leak."} for r in res.cycle.rules]
    draft = cycle_draft(res, summary="Your edge held, and you kept the starter rules.", rules=rules)
    got = {(v.code, v.path) for v in check(draft, res)}
    assert ("edge_without_evidence", "cycle_review.summary") in got
    assert ("starter_not_in_engine", "cycle_review.summary") in got
    assert ("edge_without_evidence", "cycle_review.rules[0].why") in got
    assert check(cycle_draft(res), res) == []  # the clean cycle draft has no such talk
