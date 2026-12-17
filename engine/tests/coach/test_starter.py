"""New-trader starter plan (§9.6): fixed starter rules, a "first 50 trades" goal,
and only strong findings at level "new". Synthetic fixtures only."""

from decimal import Decimal as D

import pytest
from test_result import ACCT, COPY, infos, make_fills, pattern_days

import coach_engine.result as result_mod
from coach_engine.coach.checker import check
from coach_engine.coach.schema import DraftReport
from coach_engine.coach.starter import STARTER_TRADES, finding_labels, starter_rules
from coach_engine.result import EngineResult, analyze
from coach_engine.simulate import CapPerDay, DailyStop, MaxSize

STOP = {"MES": D(4)}


@pytest.fixture(scope="module")
def mixed_labels():
    """Run analyze with the time-of-day segments downgraded to worth_testing, so the
    fixture has both strong (nth, ...) and worth_testing (time) findings."""
    real = result_mod.confidence

    def downgraded(seg, ds, n_cuts):
        c = real(seg, ds, n_cuts)
        if seg.cut == "time" and c.label == "strong":
            return c.model_copy(update={"label": "worth_testing"})
        return c

    mp = pytest.MonkeyPatch()
    mp.setattr(result_mod, "confidence", downgraded)
    try:
        def run(**kw) -> EngineResult:
            return analyze(make_fills(pattern_days(), accounts=(ACCT, COPY)), infos(ACCT, COPY), **kw)
        yield {"new": run(stated_stop_pts=STOP, level_hint="new"),
               "exp": run(stated_stop_pts=STOP),
               "new_no_stop": run(level_hint="new")}
    finally:
        mp.undo()


# --- the brief's tests --------------------------------------------------------

def test_new_level_report_only_strong_findings(mixed_labels):
    new, exp = mixed_labels["new"], mixed_labels["exp"]
    assert new.meta.level == "new" and exp.meta.level == "experienced"
    exp_labels = {f.confidence.label for f in exp.findings}
    assert exp_labels == {"strong", "worth_testing"}, "fixture needs both labels"
    # the engine data the writer sees holds strong findings only
    assert new.findings and {f.confidence.label for f in new.findings} == {"strong"}
    assert [f.seg for f in new.findings] == [f.seg for f in exp.findings if f.confidence.label == "strong"]
    assert [f.ref for f in new.findings] == [f"find.{i}" for i in range(1, len(new.findings) + 1)]
    view = new.llm_view()
    assert {f["confidence"]["label"] for f in view["findings"]} == {"strong"}
    find_labels = {k: v["value"] for k, v in view["fields"].items()
                   if k.startswith("find.") and k.endswith(".confidence.label")}
    assert find_labels and set(find_labels.values()) == {"strong"}
    assert finding_labels("new") == {"strong"}
    assert finding_labels("experienced") == {"strong", "worth_testing"}


def test_starter_rules_present(mixed_labels):
    assert starter_rules(D(4)) == [MaxSize(n=1), CapPerDay(n=2), DailyStop(r_multiple=D(2))]
    new = mixed_labels["new"]
    assert [s.rule for s in new.starter] == starter_rules(D(4))
    assert [s.ref for s in new.starter] == ["starter.max_size.1", "starter.cap_per_day.2",
                                            "starter.daily_stop.2"]
    f = new.registry.fields
    assert (f["starter.max_size.1.rule.n"].value, f["starter.max_size.1.rule.n"].kind) == (1, "count")
    assert (f["starter.cap_per_day.2.rule.n"].value, f["starter.cap_per_day.2.rule.n"].kind) == (2, "count")
    assert f["starter.daily_stop.2.rule.r_multiple"].value == 2
    assert f["starter.daily_stop.2.rule.r_multiple"].kind == "r"
    # 1R behind the daily stop is the trader's own stated stop
    assert (new.meta.r_source, new.meta.stated_stop_pts) == ("stated", D(4))
    assert [s["ref"] for s in new.llm_view()["starter"]] == [s.ref for s in new.starter]


def test_first_50_target_present(mixed_labels):
    new = mixed_labels["new"]
    t = next(t for t in new.targets if t.ref == "target.starter_trades")
    assert (t.metric_id, t.target, t.baseline) == ("starter_trades", D(STARTER_TRADES), None)
    assert STARTER_TRADES == 50
    f = new.registry.fields
    assert (f["target.starter_trades.target"].value, f["target.starter_trades.target"].kind) == (50, "count")
    for fid in t.inputs.values():
        assert fid in f, fid
    assert {"max_size", "cap_per_day", "daily_stop"} <= set(t.inputs)


# --- controller's extra tests -------------------------------------------------

@pytest.mark.parametrize("bad", [None, D(0), D(-1), D("-0.25")])
def test_starter_rules_need_a_positive_stated_stop(bad):
    with pytest.raises(ValueError, match="stated stop"):
        starter_rules(bad)


def test_non_new_levels_unchanged(mixed_labels):
    exp = mixed_labels["exp"]
    assert exp.starter == []
    assert "target.starter_trades" not in {t.ref for t in exp.targets}
    assert not any(k.startswith("starter.") for k in exp.registry.fields)
    assert exp.llm_view()["starter"] == []
    assert any(f.confidence.label == "worth_testing" for f in exp.findings)


def test_new_level_without_stated_stop_has_no_starter_plan(mixed_labels):
    r = mixed_labels["new_no_stop"]
    assert r.meta.level == "new" and r.meta.r_source == "median_loss"
    assert r.starter == []
    assert "target.starter_trades" not in {t.ref for t in r.targets}
    assert any("starter plan" in w.message for w in r.warnings)
    assert {f.confidence.label for f in r.findings} == {"strong"}  # still strong only


def _starter_draft(**over) -> DraftReport:
    d = {
        "headline": "For the first 50 trades, follow the starter rules and log every trade; "
                    "you made {core.net} so far.",
        "where_you_stand": ["core.net", "core.win_rate"],
        "findings": [{"finding_id": "find.1", "title": "{find.1.label}",
                      "evidence": "{find.1.n} trades won {find.1.win_rate}.",
                      "cost": "find.1.impact", "confidence_from": "find.1.confidence"}],
        "playbook": [
            {"rule": {"kind": "max_size", "n": 1},
             "why": "Trade at most {starter.max_size.1.rule.n} contract while you build a record.",
             "based_on": ["starter.max_size.1"]},
            {"rule": {"kind": "cap_per_day", "n": 2},
             "why": "Stop after {starter.cap_per_day.2.rule.n} trades a day.",
             "based_on": ["starter.cap_per_day.2"]},
            {"rule": {"kind": "daily_stop", "r_multiple": "2"},
             "why": "Stop for the day at {starter.daily_stop.2.rule.r_multiple} down, with 1R "
                    "set by your stated stop of {meta.stated_stop_pts}.",
             "based_on": ["starter.daily_stop.2"]},
        ],
        "next_100": [{"target_id": "target.starter_trades",
                      "why": "Your first 50 trades goal: {target.starter_trades.target} trades under "
                             "the starter rules."}],
        "not_sure_yet": [],
    }
    return DraftReport.model_validate(d | over)


def test_checker_accepts_starter_plan_at_level_new(mixed_labels):
    new = mixed_labels["new"]
    assert new.findings[0].confidence.label == "strong"
    assert check(_starter_draft(), new) == []


def test_checker_rejects_starter_refs_without_a_starter_plan(mixed_labels):
    exp = mixed_labels["exp"]
    codes = {(v.code, v.path) for v in check(_starter_draft(), exp)}
    assert ("unknown_ref", "playbook[0].based_on[0]") in codes
    assert ("target_not_in_candidates", "next_100[0].target_id") in codes


def test_checker_rejects_mismatched_starter_ref(mixed_labels):
    d = _starter_draft()
    d.playbook[0].based_on = ["starter.cap_per_day.2"]
    codes = {(v.code, v.path) for v in check(d, mixed_labels["new"])}
    assert ("rule_sim_mismatch", "playbook[0].based_on[0]") in codes


def test_checker_flags_non_strong_finding_at_level_new(mixed_labels):
    exp = mixed_labels["exp"]
    weak = next(f.ref for f in exp.findings if f.confidence.label == "worth_testing")
    # an EngineResult at level new that still holds a worth_testing finding (e.g. read
    # from older JSON): the checker must catch it even if the engine filter is bypassed
    as_new = exp.model_copy(update={"meta": exp.meta.model_copy(update={"level": "new"})})
    draft = DraftReport.model_validate({
        "headline": "Your record so far: {core.net}.",
        "where_you_stand": ["core.net"],
        "findings": [{"finding_id": weak, "title": "{" + weak + ".label}", "evidence": "{" + weak + ".n} trades.",
                      "cost": f"{weak}.impact", "confidence_from": f"{weak}.confidence"}],
        "playbook": [{"rule": {"kind": "cap_per_day", "n": 1}, "why": "It added {sim.cap_per_day.1.delta}.",
                      "based_on": [weak, "sim.cap_per_day.1"]}],
        "next_100": [], "not_sure_yet": [],
    })
    got = {(v.code, v.path) for v in check(draft, as_new)}
    assert ("finding_not_strong", "findings[0].finding_id") in got
    assert ("finding_not_strong", "playbook[0].based_on[0]") in got
    # the same draft at level experienced has no such violation
    assert not any(v.code == "finding_not_strong" for v in check(draft, exp))
