"""New-trader starter plan (§9.6): fixed starter rules, a "first 50 trades" goal,
and only strong findings at level "new". Synthetic fixtures only."""

import json
from decimal import Decimal as D

import pytest
from test_result import ACCT, COPY, infos, make_fills, pattern_days

import coach_engine.result as result_mod
from coach_engine.coach.checker import check
from coach_engine.coach.schema import DraftReport
from coach_engine.coach.starter import (
    STARTER_TRADES,
    hidden_labels,
    shown_labels,
    starter_rules,
)
from coach_engine.ids import sim_ref
from coach_engine.result import EngineResult, analyze
from coach_engine.simulate import CapPerDay, DailyStop, MaxSize

STOP = {"MES": D(4)}


WEAK_SIM = "sim.cap_per_day.1"  # strong in the fixture; downgraded to worth_testing


_REAL_CONFIDENCE = result_mod.confidence
_REAL_SIMULATE = result_mod.simulate_rules


def _downgraded(seg, ds, n_cuts):
    c = _REAL_CONFIDENCE(seg, ds, n_cuts)
    if seg.cut == "time" and c.label == "strong":
        return c.model_copy(update={"label": "worth_testing"})
    return c


def _sims_downgraded(*a, **kw):
    out = []
    for s in _REAL_SIMULATE(*a, **kw):
        if sim_ref(s.rule) == WEAK_SIM:
            assert s.confidence.label == "strong", "fixture expects a strong cap_per_day.1"
            s = s.model_copy(update={"confidence": s.confidence.model_copy(update={"label": "worth_testing"})})
        out.append(s)
    return out


def _downgrade(mp: pytest.MonkeyPatch) -> None:
    """Time-of-day segments and WEAK_SIM become worth_testing."""
    mp.setattr(result_mod, "confidence", _downgraded)
    mp.setattr(result_mod, "simulate_rules", _sims_downgraded)


@pytest.fixture(scope="module")
def mixed_labels():
    """Run analyze with the time-of-day segments and WEAK_SIM downgraded to
    worth_testing, so the fixture has both strong (nth, ...) and worth_testing (time)
    findings and segments, and strong and worth_testing sims."""
    mp = pytest.MonkeyPatch()
    _downgrade(mp)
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
    assert shown_labels("new") == {"strong"}
    assert shown_labels("experienced") == {"strong", "worth_testing"}
    assert hidden_labels("new") == {"worth_testing"} and hidden_labels("experienced") == set()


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

@pytest.mark.parametrize("bad", [D(0), D(-1), D("-0.25"), D("NaN"), D("Infinity"), 4, 4.0])
def test_starter_rules_need_a_positive_stated_stop(bad):
    with pytest.raises(ValueError, match="stated stop"):
        starter_rules(bad)


def test_starter_rules_without_a_stated_stop_leave_out_the_daily_stop_only():
    assert starter_rules(None) == [MaxSize(n=1), CapPerDay(n=2)]


def _hidden_at_new(exp: EngineResult) -> list[str]:
    """Refs of the sims and segments level new must not show: not strong (too-early
    segments stay, for not_sure_yet)."""
    return ([s.ref for s in exp.sims if s.confidence.label != "strong"]
            + [s.ref for s in exp.segments if s.confidence.label not in ("strong", "too_early")])


def test_new_level_shows_only_strong_sims_and_segments(mixed_labels):
    new, exp = mixed_labels["new"], mixed_labels["exp"]
    assert {s.confidence.label for s in exp.sims} >= {"strong", "worth_testing", "none"}
    assert {s.confidence.label for s in exp.segments} >= {"strong", "worth_testing", "none"}
    # the engine data: strong sims only; strong segments, plus too-early ones for not_sure_yet
    assert new.sims and {s.confidence.label for s in new.sims} == {"strong"}
    assert [s.ref for s in new.sims] == [s.ref for s in exp.sims if s.confidence.label == "strong"]
    assert WEAK_SIM not in {s.ref for s in new.sims}
    assert {s.confidence.label for s in new.segments} <= {"strong", "too_early"}
    assert [s.ref for s in new.segments] == [s.ref for s in exp.segments
                                             if s.confidence.label in ("strong", "too_early")]
    # every finding's and not-sure-yet item's segment is still there
    seg_refs = {s.ref for s in new.segments}
    assert {f.seg for f in (*new.findings, *new.not_sure_yet)} <= seg_refs
    # no target built from a hidden sim: the daily-cap target came from WEAK_SIM
    assert "target.trades_per_day" in {t.ref for t in exp.targets}
    assert "target.trades_per_day" not in {t.ref for t in new.targets}
    for t in new.targets:
        for fid in t.inputs.values():
            assert fid in new.registry.fields, fid
    # neither the registry nor llm_view holds any ref to a hidden sim or segment
    hidden = _hidden_at_new(exp)
    assert WEAK_SIM in hidden and any(h.startswith("seg.time.") for h in hidden)
    view = new.llm_view()
    text = json.dumps(view)
    for ref in hidden:
        assert not any(k == ref or k.startswith(ref + ".") for k in new.registry.fields), ref
        assert f'"{ref}"' not in text and f'"{ref}.' not in text, ref
    assert {s["confidence"]["label"] for s in view["sims"]} == {"strong"}
    assert {s["confidence"]["label"] for s in view["segments"]} <= {"strong", "too_early"}


def test_non_new_levels_unchanged(mixed_labels, monkeypatch):
    exp = mixed_labels["exp"]
    assert exp.starter == []
    assert "target.starter_trades" not in {t.ref for t in exp.targets}
    assert not any(k.startswith("starter.") for k in exp.registry.fields)
    assert exp.llm_view()["starter"] == []
    assert any(f.confidence.label == "worth_testing" for f in exp.findings)
    # every sim and segment is kept, whatever its label, and reaches llm_view
    view = exp.llm_view()
    assert {s["confidence"]["label"] for s in view["sims"]} >= {"strong", "worth_testing", "none"}
    assert {s["confidence"]["label"] for s in view["segments"]} >= {"strong", "worth_testing", "none"}
    assert any(k.startswith(WEAK_SIM + ".") for k in exp.registry.fields)
    # the level filter is a no-op at experienced level: with it switched off, the
    # result is identical
    monkeypatch.setattr(result_mod, "hidden_labels", lambda level: frozenset())
    monkeypatch.setattr(result_mod, "shown_labels",
                        lambda level: frozenset({"strong", "worth_testing"}))
    _downgrade(monkeypatch)  # the fixture's labels, so both runs see the same ones
    unfiltered = analyze(make_fills(pattern_days(), accounts=(ACCT, COPY)), infos(ACCT, COPY),
                         stated_stop_pts=STOP)
    assert unfiltered.to_json() == exp.to_json()


def test_new_level_without_stated_stop_has_a_stop_free_starter_plan(mixed_labels):
    r = mixed_labels["new_no_stop"]
    assert r.meta.level == "new" and r.meta.r_source == "median_loss"
    assert r.meta.stated_stop_pts is None
    # MaxSize(1), CapPerDay(2) and the first-50 goal; no daily stop
    assert [s.rule for s in r.starter] == [MaxSize(n=1), CapPerDay(n=2)]
    assert [s.ref for s in r.starter] == ["starter.max_size.1", "starter.cap_per_day.2"]
    assert not any(k.startswith("starter.daily_stop") for k in r.registry.fields)
    t = next(t for t in r.targets if t.ref == "target.starter_trades")
    assert t.target == D(STARTER_TRADES)
    assert set(t.inputs) == {"max_size", "cap_per_day"}
    for fid in t.inputs.values():
        assert fid in r.registry.fields, fid
    # the warning still asks for the stop
    stop_warnings = [w.message for w in r.warnings if "no stated stop" in w.message]
    assert len(stop_warnings) == 1 and "daily stop" in stop_warnings[0]
    assert "State a stop" in stop_warnings[0]
    assert {f.confidence.label for f in r.findings} == {"strong"}  # still strong only
    assert {s.confidence.label for s in r.sims} <= {"strong"}


def test_new_level_with_stated_stop_has_the_full_starter_plan_and_no_stop_warning(mixed_labels):
    r = mixed_labels["new"]
    assert [s.rule for s in r.starter] == [MaxSize(n=1), CapPerDay(n=2), DailyStop(r_multiple=D(2))]
    t = next(t for t in r.targets if t.ref == "target.starter_trades")
    assert set(t.inputs) == {"max_size", "cap_per_day", "daily_stop"}
    assert not any("no stated stop" in w.message for w in r.warnings)


def _starter_draft(**over) -> DraftReport:
    d = {
        "headline": "For the first 50 trades, follow the starter rules and log every trade; "
                    "your net so far is {core.net}.",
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


def test_checker_accepts_stop_free_starter_plan_at_level_new(mixed_labels):
    r = mixed_labels["new_no_stop"]
    d = _starter_draft()
    d.playbook = d.playbook[:2]
    d.next_100[0].why = "Your first 50 trades goal: {target.starter_trades.target} trades."
    assert check(d, r) == []
    # the daily stop is not a starter rule here
    codes = {(v.code, v.path) for v in check(_starter_draft(), r)}
    assert ("unknown_ref", "playbook[2].based_on[0]") in codes


def test_checker_flags_non_strong_sims_and_segments_at_level_new(mixed_labels):
    exp = mixed_labels["exp"]
    weak_seg = next(s.ref for s in exp.segments if s.confidence.label == "worth_testing")
    none_seg = next(s.ref for s in exp.segments if s.confidence.label == "none")
    early_seg = next(s.ref for s in exp.segments if s.confidence.label == "too_early")
    strong_sim = next(s.ref for s in exp.sims if s.confidence.label == "strong")
    strong_rule = next(s.rule for s in exp.sims if s.ref == strong_sim)
    # an EngineResult at level new that still holds non-strong sims and segments
    as_new = exp.model_copy(update={"meta": exp.meta.model_copy(update={"level": "new"})})
    draft = DraftReport.model_validate({
        "headline": "Your " + "{" + weak_seg + ".label} trades made {" + weak_seg + ".net|abs}.",
        "where_you_stand": ["core.net", f"{none_seg}.win_rate"],
        "findings": [],
        "playbook": [
            {"rule": {"kind": "cap_per_day", "n": 1}, "why": "It added {" + WEAK_SIM + ".delta|abs}.",
             "based_on": [WEAK_SIM]},
            {"rule": strong_rule.model_dump(mode="json"), "why": "It added {" + strong_sim + ".delta|abs}.",
             "based_on": [strong_sim]},
        ],
        "next_100": [{"target_id": "target.trades_per_day",
                      "why": "Aim for {target.trades_per_day.target}."}],
        "not_sure_yet": [{"segment_id": "unsure.1",
                          "note": "Needs {unsure.1.confidence.trades_needed} more; so far {"
                                  + early_seg + ".n}."}],
    })
    got = [(v.code, v.path) for v in check(draft, as_new)]
    flagged = {p for c, p in got if c == "evidence_not_strong"}
    assert flagged == {"headline", "where_you_stand[1]", "playbook[0].why",
                       "playbook[0].based_on[0]", "next_100[0].target_id"}, got
    # the strong sim's rule and the too-early segment in not_sure_yet are fine
    assert not any(p.startswith(("playbook[1]", "not_sure_yet")) for _, p in got), got
    # the same draft at level experienced has no such violation
    assert not any(v.code == "evidence_not_strong" for v in check(draft, exp))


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
        "playbook": [{"rule": {"kind": "cap_per_day", "n": 1}, "why": "It added {sim.cap_per_day.1.delta|abs}.",
                      "based_on": [weak, "sim.cap_per_day.1"]}],
        "next_100": [], "not_sure_yet": [],
    })
    got = {(v.code, v.path) for v in check(draft, as_new)}
    assert ("finding_not_strong", "findings[0].finding_id") in got
    assert ("finding_not_strong", "playbook[0].based_on[0]") in got
    # the same draft at level experienced has no such violation
    assert not any(v.code == "finding_not_strong" for v in check(draft, exp))


# --- phase 2 final review I3 (ruling): level new gets the first-50 target only --------

def test_new_level_targets_are_the_first_50_goal_only(mixed_labels):
    # targets built from under 30 trades are noise; a new trader's next_100 is the
    # first-50 goal of following the starter rules
    for key in ("new", "new_no_stop"):
        r = mixed_labels[key]
        assert [t.ref for t in r.targets] == ["target.starter_trades"], key
        assert not any(k.startswith("target.") and not k.startswith("target.starter_trades.")
                       for k in r.registry.fields), key
    # experienced traders keep the core-based targets
    assert {"target.win_rate", "target.expectancy"} <= {t.ref for t in mixed_labels["exp"].targets}


# --- phase 2 final review I3 (ruling): the starter plan must be in a new trader's report

def test_level_new_report_must_hold_every_starter_rule(mixed_labels):
    new = mixed_labels["new"]
    d = _starter_draft()
    d.playbook = d.playbook[:1]
    got = [(v.code, v.path) for v in check(d, new)]
    assert got.count(("starter_rule_missing", "playbook")) == 2, got
    details = " ".join(v.detail for v in check(d, new))
    assert "starter.cap_per_day.2" in details and "starter.daily_stop.2" in details
    # without a stated stop there is no daily stop to require
    r = mixed_labels["new_no_stop"]
    d = _starter_draft()
    d.playbook = d.playbook[:2]
    d.next_100[0].why = "Your first 50 trades goal: {target.starter_trades.target} trades."
    assert check(d, r) == []


def test_level_new_report_must_start_next_100_with_the_first_50_goal(mixed_labels):
    new = mixed_labels["new"]
    got = [(v.code, v.path) for v in check(_starter_draft(next_100=[]), new)]
    assert got == [("starter_target_missing", "next_100")]


def test_starter_rule_spec_must_be_the_engines(mixed_labels):
    d = _starter_draft()
    d.playbook[2].rule = DailyStop(r_multiple=D("2.0"))  # same id, not the engine's spec
    got = [(v.code, v.path) for v in check(d, mixed_labels["new"])]
    assert got == [("rule_spec_differs", "playbook[2].rule")]


# --- phase 2 final review T18 A: too-early segments only under not_sure_yet at level new

def test_too_early_segment_cited_outside_not_sure_yet_at_level_new(mixed_labels):
    new = mixed_labels["new"]
    early = next(s.ref for s in new.segments if s.confidence.label == "too_early")
    d = _starter_draft(headline="So far {" + early + ".n} trades there; your net is {core.net}.")
    assert [(v.code, v.path) for v in check(d, new)] == [("evidence_not_strong", "headline")]
    d = _starter_draft(not_sure_yet=[{"segment_id": "unsure.1",
                                      "note": "Only {" + early + ".n} trades so far."}])
    assert "unsure.1" in {u.ref for u in new.not_sure_yet}
    assert check(d, new) == []
