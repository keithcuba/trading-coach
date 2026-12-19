"""Cycle review (plan Task 26) through the coach: the cycle draft's schema, the
checker's cycle rules, the resolver, and the writer (always a fake client)."""

import json
import re
from datetime import date, datetime
from decimal import Decimal as D

import pytest
from test_result import ACCT, infos, make_fills, pattern_days
from test_writer import FakeClient, _reply

from coach_engine.coach.checker import check
from coach_engine.coach.resolve import (
    ResolvedCycleReport,
    ResolvedReport,
    load_resolved,
    resolve,
)
from coach_engine.coach.schema import (
    CycleDraftReport,
    DraftReport,
    draft_report_json_schema,
)
from coach_engine.coach.writer import write_report
from coach_engine.cycle import CycleResult, cycle_review_result
from coach_engine.result import EngineResult, analyze
from coach_engine.simulate import CapPerDay, MaxSize
from coach_engine.timeutil import ET
from coach_engine.tracking import Plan, PlanTarget

ADOPT = datetime(2026, 1, 1, tzinfo=ET)
PLAN = Plan(rules=[CapPerDay(n=2), MaxSize(n=1)], targets=[PlanTarget(metric_id="win_rate", target=D("0.5"))],
            adopted_at=ADOPT)


def _fills():
    before = make_fills(pattern_days(40), accounts=(ACCT,), start=date(2025, 9, 1))
    after = make_fills([[6, -3]] * 50, accounts=(ACCT,), start=date(2026, 1, 5))
    return before + [f.model_copy(update={"fill_id": f"B-{f.fill_id}"}) for f in after]


@pytest.fixture(scope="module")
def cyc() -> CycleResult:
    return cycle_review_result(_fills(), infos(ACCT), PLAN, cycle_no=1)


@pytest.fixture(scope="module")
def initial() -> EngineResult:
    return analyze(_fills(), infos(ACCT))


def base_draft(result: EngineResult) -> dict:
    """A minimal valid report for any result: one hurtful finding (experienced), or the
    starter rules and target (level new)."""
    fields = result.registry.fields
    draft = {"headline": "Over this record your net is {core.net}.",
             "where_you_stand": ["core.net", "core.win_rate"],
             "findings": [], "playbook": [], "next_100": [], "not_sure_yet": []}
    hurt = [f.ref for f in result.findings if fields[f"{f.ref}.impact"].value > 0][:1]
    draft["findings"] = [{"finding_id": r, "title": f"The {{{r}.label}} trades",
                          "evidence": f"They netted {{{r}.net}} over {{{r}.n}} trades.",
                          "cost": f"{r}.impact", "confidence_from": f"{r}.confidence"} for r in hurt]
    return draft


def cycle_section(result: CycleResult) -> dict:
    fields = result.registry.fields
    changes = []
    for c in result.cycle.comparisons:
        refs = [f"{{{c.ref}.{x}}}" for x in ("before", "after") if f"{c.ref}.{x}" in fields]
        changes.append({"comparison_id": c.ref, "note": "From " + " to ".join(refs) + " this cycle."})
    rules = [{"rule_ref": r.ref, "decision": "keep",
              "why": f"You kept it on {{{r.ref}.days_kept}} of {{{r.ref}.days_total}} days."}
             for r in result.cycle.rules]
    return {"summary": "This cycle your expectancy moved from {cycle.cmp.expectancy.before} to "
                       "{cycle.cmp.expectancy.after}.",
            "changes": changes, "rules": rules}


def cycle_draft(result: CycleResult, **over) -> CycleDraftReport:
    d = {**base_draft(result), "cycle_review": {**cycle_section(result), **over}}
    return CycleDraftReport.model_validate(d)


def codes(vs):
    return [(v.code, v.path) for v in vs]


def test_clean_cycle_draft_passes_and_every_number_resolves(cyc):
    draft = cycle_draft(cyc)
    assert check(draft, cyc) == []
    rep = resolve(draft, cyc)
    assert isinstance(rep, ResolvedCycleReport)
    text = rep.model_dump_json()
    assert not re.search(r"\{[A-Za-z]", text.replace('{"', ""))  # no ref left anywhere
    cr = rep.cycle_review
    assert cr.cycle_no.display == "1"
    assert [c.comparison_id for c in cr.changes] == [c.ref for c in cyc.cycle.comparisons]
    by = {c.comparison_id: c for c in cr.changes}
    exp = next(c for c in cyc.cycle.comparisons if c.key == "expectancy")
    assert by["cycle.cmp.expectancy"].verdict == exp.verdict
    assert by["cycle.cmp.expectancy"].after.display in by["cycle.cmp.expectancy"].note
    assert [r.rule.id for r in cr.rules] == ["cap_per_day.2", "max_size.1"]
    assert cr.rules[0].days_kept.display == "50"
    # the same display fields as an initial report: rule sentences, confidence names, target strings
    assert [r.rule_text for r in cr.rules] == ["At most 2 trades a day", "Trade at most 1 contract"]
    assert all(r.rule_text for r in rep.playbook)
    assert all(f.confidence_label for f in rep.findings)
    assert all(t.target_display for t in rep.next_100)
    # stored and read back as the right class
    again = load_resolved(rep.model_dump_json())
    assert isinstance(again, ResolvedCycleReport) and again == rep
    plain = load_resolved(ResolvedReport(**rep.model_dump(exclude={"cycle_review"})).model_dump_json())
    assert type(plain) is ResolvedReport


def test_cycle_result_needs_a_cycle_review(cyc, initial):
    plain = DraftReport.model_validate(base_draft(cyc))
    assert ("cycle_review_missing", "cycle_review") in codes(check(plain, cyc))
    stray = CycleDraftReport.model_validate({**base_draft(initial), "cycle_review": cycle_section(cyc)})
    assert ("cycle_review_unexpected", "cycle_review") in codes(check(stray, initial))


def test_every_comparison_once_and_only_engine_ones(cyc):
    sec = cycle_section(cyc)
    missing = cycle_draft(cyc, changes=sec["changes"][1:])
    assert ("comparison_missing", "cycle_review.changes") in codes(check(missing, cyc))
    dup = cycle_draft(cyc, changes=[*sec["changes"], sec["changes"][0]])
    assert ("duplicate_item", f"cycle_review.changes[{len(sec['changes'])}].comparison_id") in codes(check(dup, cyc))
    bogus = cycle_draft(cyc, changes=[*sec["changes"], {"comparison_id": "cycle.cmp.profit_factor", "note": "Hm."}])
    assert ("comparison_not_in_engine", f"cycle_review.changes[{len(sec['changes'])}].comparison_id") in codes(
        check(bogus, cyc))


def test_every_plan_rule_kept_or_dropped_once(cyc):
    sec = cycle_section(cyc)
    missing = cycle_draft(cyc, rules=sec["rules"][:1])
    assert ("rule_verdict_missing", "cycle_review.rules") in codes(check(missing, cyc))
    extra = cycle_draft(cyc, rules=[*sec["rules"], {"rule_ref": "track.rule.9", "decision": "drop", "why": "Gone."}])
    assert ("rule_verdict_not_in_plan", "cycle_review.rules[2].rule_ref") in codes(check(extra, cyc))


def test_cycle_prose_follows_the_no_numbers_rule(cyc):
    sec = cycle_section(cyc)
    changes = [dict(sec["changes"][0], note="Your expectancy rose by 12 dollars."), *sec["changes"][1:]]
    vs = check(cycle_draft(cyc, changes=changes), cyc)
    assert ("bare_digit", "cycle_review.changes[0].note") in codes(vs)
    vs = check(cycle_draft(cyc, summary="You made {cycle.cmp.nope.after} more."), cyc)
    assert ("unknown_ref", "cycle_review.summary") in codes(vs)


def test_a_change_within_noise_cannot_be_called_real(cyc):
    sec = cycle_section(cyc)
    weak = [i for i, c in enumerate(cyc.cycle.comparisons) if c.verdict != "beyond_noise"]
    strong = [i for i, c in enumerate(cyc.cycle.comparisons) if c.verdict == "beyond_noise"]
    assert weak and strong, [c.verdict for c in cyc.cycle.comparisons]
    changes = [dict(c) for c in sec["changes"]]
    changes[weak[0]]["note"] = "A real, significant improvement."
    changes[strong[0]]["note"] = "A real change, beyond noise."
    vs = codes(check(cycle_draft(cyc, changes=changes), cyc))
    assert ("noise_overclaim", f"cycle_review.changes[{weak[0]}].note") in vs
    assert ("noise_overclaim", f"cycle_review.changes[{strong[0]}].note") not in vs


def test_writer_sends_the_cycle_schema_prompt_and_previous_report(cyc, initial):
    previous = resolve(DraftReport.model_validate(base_draft(initial)), initial)
    client = FakeClient([_reply(cycle_draft(cyc).model_dump_json())])
    rep = write_report(cyc, None, previous, client=client)
    assert isinstance(rep, ResolvedCycleReport)
    (req,) = client.requests
    schema = req["output_config"]["format"]["schema"]
    assert "cycle_review" in schema["properties"] and "cycle_review" in schema["required"]
    assert schema == draft_report_json_schema(CycleDraftReport)
    texts = [b["text"] for b in req["messages"][0]["content"]]
    assert any(t.startswith("Previous report") for t in texts)
    assert any(t.startswith("# Cycle review") for t in texts)
    view = json.loads(texts[0])
    assert "cycle" in view and "cycle.cmp.expectancy.verdict" in view["fields"]


def test_initial_request_is_unchanged(initial):
    client = FakeClient([_reply(json.dumps(base_draft(initial)))])
    rep = write_report(initial, client=client)
    assert type(rep) is ResolvedReport
    (req,) = client.requests
    assert "cycle_review" not in req["output_config"]["format"]["schema"]["properties"]
    assert req["output_config"]["format"]["schema"] == draft_report_json_schema()
    assert not any(b["text"].startswith("# Cycle review") for b in req["messages"][0]["content"])


def test_a_held_cycle_review_when_the_model_writes_digits(cyc):
    bad = cycle_draft(cyc).model_dump()
    bad["cycle_review"]["summary"] = "You improved by 40 dollars."
    client = FakeClient([_reply(json.dumps(bad))] * 3)
    rep = write_report(cyc, client=client)
    assert type(rep).__name__ == "HeldReport"


def test_the_summary_cannot_call_a_change_within_noise_real(cyc):
    weak = next(c for c in cyc.cycle.comparisons if c.verdict != "beyond_noise")
    strong = next(c for c in cyc.cycle.comparisons if c.verdict == "beyond_noise")
    bad = f"Your {weak.key} moved to {{{weak.ref}.after}}, a significant change."
    vs = codes(check(cycle_draft(cyc, summary=bad), cyc))
    assert ("noise_overclaim", "cycle_review.summary") in vs
    # a sentence about a change that is beyond noise may say so; an uncited sentence is left alone
    ok = f"Your {strong.key} moved to {{{strong.ref}.after}}, a real change. Keep going, really."
    assert ("noise_overclaim", "cycle_review.summary") not in codes(check(cycle_draft(cyc, summary=ok), cyc))


def test_a_note_cannot_contradict_the_engines_direction(cyc):
    sec = cycle_section(cyc)
    changes = [dict(c) for c in sec["changes"]]
    by_dir = {c.direction: i for i, c in enumerate(cyc.cycle.comparisons)}
    assert "better" in by_dir, [c.direction for c in cyc.cycle.comparisons]
    i = by_dir["better"]
    changes[i]["note"] = "This got worse over the cycle."
    vs = codes(check(cycle_draft(cyc, changes=changes), cyc))
    assert ("direction_contradicts", f"cycle_review.changes[{i}].note") in vs
    changes[i]["note"] = "This did not get worse; it improved."
    assert ("direction_contradicts", f"cycle_review.changes[{i}].note") not in codes(
        check(cycle_draft(cyc, changes=changes), cyc))


def test_clear_and_confirmed_are_ordinary_words(cyc):
    sec = cycle_section(cyc)
    weak = next(i for i, c in enumerate(cyc.cycle.comparisons) if c.verdict != "beyond_noise")
    changes = [dict(c) for c in sec["changes"]]
    changes[weak]["note"] = "Not a clear picture yet; the sim confirmed the cap's cost."
    assert ("noise_overclaim", f"cycle_review.changes[{weak}].note") not in codes(
        check(cycle_draft(cyc, changes=changes), cyc))
