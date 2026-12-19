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
from coach_engine.result import EngineResult, Field, analyze
from coach_engine.segments import _LABELS
from test_checker import _clean
from test_cycle_review import ACCT as CYCLE_ACCT
from test_cycle_review import PLAN, _fills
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


def _check_prose(line: str, res: EngineResult) -> list[str]:
    d = _clean()
    d["not_sure_yet"] = [{"segment_id": "unsure.1", "note": line}]
    return [f"{v.code}: {v.detail}" for v in check(DraftReport.model_validate(d), res)
            if v.path.startswith("not_sure_yet")]


def test_voice_examples_are_refreshed():
    lines = voice_examples()
    assert 4 <= len(lines) <= 6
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
    assert _check_prose(line, _synthetic(result, voice_examples())) == [], line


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
    assert len(system_prompt().split()) <= 3400
    assert len(cycle_prompt().split()) <= 900
