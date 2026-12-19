"""Cycle review inputs (plan Task 26): before vs after comparisons with the Task 9
alpha rule, the cycle's EngineResult (tracking + comparisons registered), progress view."""

from datetime import date, datetime, time
from decimal import Decimal as D

import numpy as np
import pytest
from test_result import ACCT, infos, make_fills
from test_tracking import days_of

from coach_engine.cycle import (
    MIN_DAYS,
    CycleResult,
    _compare_one,
    compare,
    cycle_review_result,
    decisions,
    progress_view,
    split_at_adoption,
)
from coach_engine.ids import FIELD_ID
from coach_engine.result import analyze
from coach_engine.simulate import CapPerDay, MaxSize
from coach_engine.stats import (
    FAMILY_ALPHA,
    WORTH_ALPHA,
    block_bootstrap_diff_ci,
    bootstrap_diff_ci,
)
from coach_engine.timeutil import ET
from coach_engine.tracking import Plan, PlanTarget, track

ADOPT = datetime(2026, 1, 1, tzinfo=ET)


def _nets(rng, n, mean, sd=30):
    return [round(float(x), 2) for x in rng.normal(mean, sd, n)]


def _history(before_nets, after_nets, per_day=3):
    """Decisions: before_nets dated before the adoption day, after_nets after it."""
    chunk = lambda xs: [xs[i:i + per_day] for i in range(0, len(xs), per_day)]
    before = days_of(chunk(before_nets), start=date(2025, 9, 1))
    after = days_of(chunk(after_nets), start=date(2026, 1, 5))
    for k, d in enumerate(after):  # unique ids across both halves
        after[k] = d.model_copy(update={"id": f"A{k}"})
    return before + after


def _plan(rules=(), targets=()):
    return Plan(rules=list(rules), targets=list(targets), adopted_at=ADOPT)


def test_split_at_adoption_takes_the_cycle_and_the_100_before_it():
    rng = np.random.default_rng(1)
    ds = _history(_nets(rng, 150, 0), _nets(rng, 120, 0))
    before, cycle = split_at_adoption(ds, _plan())
    assert len(before) == 100 and len(cycle) == 100
    assert all(d.entry_ts < ADOPT for d in before) and all(d.entry_ts >= ADOPT for d in cycle)
    # the 100 just before adoption, and the first 100 after it
    assert before[-1].entry_ts == max(d.entry_ts for d in ds if d.entry_ts < ADOPT)
    assert cycle == sorted((d for d in ds if d.entry_ts >= ADOPT), key=lambda d: (d.entry_ts, d.id))[:100]


def test_real_improvement_is_beyond_noise():
    rng = np.random.default_rng(2)
    ds = _history(_nets(rng, 100, -15), _nets(rng, 100, 25))
    cmp = {c.key: c for c in compare(*split_at_adoption(ds, _plan()), _plan())}
    e = cmp["expectancy"]
    assert (e.n_before, e.n_after) == (100, 100)
    assert e.delta == e.after - e.before > 0
    assert e.verdict == "beyond_noise" and e.direction == "better"


def test_same_distribution_is_within_noise():
    rng = np.random.default_rng(3)
    ds = _history(_nets(rng, 100, 5), _nets(rng, 100, 5))
    cmp = {c.key: c for c in compare(*split_at_adoption(ds, _plan()), _plan())}
    assert cmp["expectancy"].verdict == "within_noise"


def test_alpha_rule_is_task_9s_split_across_comparisons():
    rng = np.random.default_rng(4)
    ds = _history(_nets(rng, 100, -5), _nets(rng, 100, 8))
    before, cycle = split_at_adoption(ds, _plan())
    out = compare(before, cycle, _plan([CapPerDay(n=2)]))
    n = len(out)
    assert n == 4  # expectancy, win rate, trades per day, the cap's adherence
    e = next(c for c in out if c.key == "expectancy")
    assert e.n_tested == n

    def by_day(ds):  # the trading days' nets, in order: the bootstrap's blocks
        days: dict = {}
        for d in sorted(ds, key=lambda d: (d.entry_ts, d.id)):
            days.setdefault(d.trading_day, []).append(d.net_usd)
        return list(days.values())

    assert (e.days_before, e.days_after) == (len(by_day(before)), len(by_day(cycle)))
    lo, hi = block_bootstrap_diff_ci(by_day(cycle), by_day(before), FAMILY_ALPHA / n)
    assert (e.ci_low, e.ci_high) == (lo, hi)
    w_lo, w_hi = block_bootstrap_diff_ci(by_day(cycle), by_day(before), WORTH_ALPHA / n)
    excl = lambda a, b: a > 0 or b < 0
    expected = ("beyond_noise" if excl(lo, hi) else "suggestive" if excl(w_lo, w_hi) else "within_noise")
    assert e.verdict == expected


def test_thin_side_is_too_early():
    rng = np.random.default_rng(5)
    ds = _history(_nets(rng, 12, -20), _nets(rng, 100, 30))
    cmp = {c.key: c for c in compare(*split_at_adoption(ds, _plan()), _plan())}
    assert cmp["expectancy"].verdict == "too_early"
    assert cmp["expectancy"].n_before == 12


def test_rule_adherence_and_trades_per_day_compare_before_and_after():
    # before: 4 trades a day (the cap of 2 broken every day); after: 2 a day (kept)
    ds = days_of([[10, -5, 10, -5]] * 25, start=date(2025, 9, 1)) + [
        d.model_copy(update={"id": f"A{k}"}) for k, d in enumerate(days_of([[10, -5]] * 50, start=date(2026, 1, 5)))]
    plan = _plan([CapPerDay(n=2)])
    cmp = {c.key: c for c in compare(*split_at_adoption(ds, plan), plan)}
    kept = cmp["rule_1"]
    assert kept.before == D("0.5") and kept.after == D(1)  # share of decisions that kept the cap
    assert kept.direction == "better" and kept.verdict == "beyond_noise"
    tpd = cmp["trades_per_day"]
    assert (tpd.before, tpd.after) == (D(4), D(2))
    assert tpd.direction == "better"  # fewer trades a day: lower is better
    assert (tpd.n_before, tpd.n_after) == (25, 50)  # its samples are trading days
    assert tpd.verdict == "beyond_noise"


def _fills_around(n_before_days: int, n_after_days: int):
    before = make_fills([[6, -3, -4]] * n_before_days, accounts=(ACCT,), start=date(2025, 10, 6))
    after = make_fills([[6, -3]] * n_after_days, accounts=(ACCT,), start=date(2026, 1, 5))
    # make_fills numbers its fill ids from 1 each call: keep them unique
    after = [f.model_copy(update={"fill_id": f"B-{f.fill_id}"}) for f in after]
    return before + after


def test_decisions_are_analyzes():
    fills = _fills_around(10, 10)
    assert len(decisions(fills, infos(ACCT))) == analyze(fills, infos(ACCT)).meta.n


def test_cycle_review_result_registers_tracking_and_comparisons():
    fills = _fills_around(34, 50)  # 102 decisions before, 100 after
    plan = Plan(rules=[CapPerDay(n=2), MaxSize(n=1)],
                targets=[PlanTarget(metric_id="win_rate", target=D("0.5"))], adopted_at=ADOPT)
    base = analyze(fills, infos(ACCT))
    out = cycle_review_result(fills, infos(ACCT), plan, cycle_no=1)
    assert isinstance(out, CycleResult)
    fields = out.registry.fields
    # analyze()'s own fields are untouched
    assert {k: v for k, v in fields.items() if k in base.registry.fields} == base.registry.fields
    assert fields["track.cycle.n_so_far"].value == 100
    assert fields["track.rule.1.days_kept"].value == 50
    assert fields["cycle.cmp.expectancy.verdict"].kind == "text"
    assert fields["cycle.cmp.rule_1.after"].kind == "pct"
    # the 100 decisions before adoption span 34 days, the first one partly: that edge
    # day (1 of its 3 trades in the window) is left out of trades per day
    assert fields["cycle.cmp.trades_per_day.before"].value == D(3)
    assert fields["cycle.cmp.trades_per_day.n_before"].value == 33
    assert fields["cycle.cmp.expectancy.days_before"].value == 34
    assert fields["cycle.cmp.trades_per_day.after"].value == D(2)
    assert fields["cycle.no"].value == 1
    new = set(fields) - set(base.registry.fields)
    assert all(FIELD_ID.fullmatch(k) for k in new)
    assert all(k.startswith(("track.", "cycle.")) for k in new)
    view = out.llm_view()
    assert view["cycle"]["cycle_no"] == 1
    assert [c["ref"] for c in view["cycle"]["comparisons"]] == [
        "cycle.cmp.expectancy", "cycle.cmp.win_rate", "cycle.cmp.trades_per_day",
        "cycle.cmp.rule_1", "cycle.cmp.rule_2"]
    assert [r["ref"] for r in view["cycle"]["rules"]] == ["track.rule.1", "track.rule.2"]
    assert view["cycle"]["rules"][0]["rule"]["id"] == "cap_per_day.2"
    # the stored JSON round-trips as a CycleResult; an initial result's JSON is unchanged
    again = CycleResult.model_validate_json(out.to_json())
    assert again.registry.fields == out.registry.fields
    assert "cycle" not in base.to_json()


def test_cycle_review_needs_a_full_cycle():
    fills = _fills_around(10, 20)  # 40 decisions after adoption
    plan = Plan(rules=[CapPerDay(n=2)], targets=[], adopted_at=ADOPT)
    with pytest.raises(ValueError, match="100"):
        cycle_review_result(fills, infos(ACCT), plan, cycle_no=1)


def test_progress_view_is_display_strings_from_tracking():
    ds = days_of([[50, -20, 10]] * 7)  # 21 decisions
    plan = Plan(rules=[CapPerDay(n=2)],
                targets=[PlanTarget(metric_id="win_rate", target=D("0.6")),
                         PlanTarget(metric_id="expectancy", target=D(10))],
                adopted_at=datetime.combine(date(2026, 3, 1), time(0), tzinfo=ET))
    view = progress_view(track(ds, plan))
    assert view.n_so_far == "21" and view.of == "100"
    (r,) = view.rules
    assert r.rule.id == "cap_per_day.2" and r.rule_text == "At most 2 trades a day"
    assert (r.days_kept, r.days_total) == ("0", "7")
    assert r.net_kept == "$0" and r.net_broken == "+$280"
    by = {t.metric_id: t for t in view.targets}
    assert by["win_rate"].value == "66.7%" and by["win_rate"].target == "60.0%"
    assert by["win_rate"].status == "on_track"
    assert by["expectancy"].value == "+$13.33" and by["expectancy"].status == "on_track"
    assert view.cycle_complete is False
    full = progress_view(track(days_of([[50, -20]] * 50), plan))
    assert full.cycle_complete is True and full.n_so_far == "100"


def test_adherence_resamples_whole_days_so_clustered_flags_are_not_beyond_noise():
    """A rule is kept or broken for a whole day at once (here 4 decisions a day share
    one flag). Resampling decisions as if independent counts each day 4 times and
    calls the change beyond noise; resampling days does not."""
    one = lambda kept: [D(int(kept))] * 4
    before = [one(k < 15) for k in range(30)]  # kept on 15 of 30 days: 50%
    after = [one(k < 23) for k in range(30)]  # 23 of 30: 76.7%
    n = 5
    flat = lambda days: [x * 100 for g in days for x in g]
    i_lo, _ = bootstrap_diff_ci(flat(after), flat(before), FAMILY_ALPHA / n)
    assert i_lo > 0  # the old, decision-level bootstrap: "beyond_noise"
    c = _compare_one("rule_1", "rule_kept", before, after, n)
    assert (c.n_before, c.n_after, c.days_before, c.days_after) == (120, 120, 30, 30)
    assert c.direction == "better"
    assert c.ci_low <= 0 < c.ci_high
    assert c.verdict != "beyond_noise"


def test_too_few_days_is_too_early_whatever_the_decision_count():
    days = lambda k, v: [[D(v)] * 10 for _ in range(k)]
    c = _compare_one("expectancy", "expectancy", days(MIN_DAYS - 1, -5), days(30, 5), 3)
    assert c.n_before == 10 * (MIN_DAYS - 1) and c.verdict == "too_early"


def test_trades_per_day_leaves_out_partial_edge_days_given_the_whole_record():
    # 4 a day before and after; adoption falls mid-day, so the last before day and the
    # first cycle day each hold part of a day
    ds = days_of([[10, -5, 10, -5]] * 30, start=date(2025, 9, 1))
    mid = ds[-2].entry_ts  # the last day's 3rd decision
    plan = Plan(rules=[], targets=[], adopted_at=mid)
    tail = [d.model_copy(update={"id": f"A{k}"}) for k, d in
            enumerate(days_of([[10, -5, 10, -5]] * 30, start=date(2025, 11, 3)))]
    full = ds + tail
    before, cycle = split_at_adoption(full, plan)
    plain = {c.key: c for c in compare(before, cycle, plan)}["trades_per_day"]
    assert plain.before < 4 and plain.after < 4  # edges pull it down
    edged = {c.key: c for c in compare(before, cycle, plan, full=full)}["trades_per_day"]
    assert (edged.before, edged.after) == (D(4), D(4))
    assert edged.verdict == "within_noise"
