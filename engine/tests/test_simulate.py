from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal as D

import pytest
from pydantic import TypeAdapter, ValidationError

from coach_engine import simulate as sim
from coach_engine.metrics import core_metrics
from coach_engine.models import Decision
from coach_engine.segments import build_segments
from coach_engine.simulate import (
    CapPerDay,
    Cooldown,
    DailyStop,
    MaxSize,
    NoSizeUpAfterLoss,
    RuleSpec,
    SimResult,
    SkipWindow,
    apply_rule,
    candidate_grid,
    simulate_rules,
)
from coach_engine.stats import Baseline, Confidence, split_halves
from coach_engine.timeutil import ET

DAY0 = date(2026, 3, 2)  # a Monday
R = {"MES": D(10)}  # 1R per root, dollars per contract


def dec(i, net, day=0, hm=(10, 0), hold=60, size="1", gross=None, costs="0", entry=None):
    net = D(str(net))
    costs = D(str(costs))
    gross = net + costs if gross is None else D(str(gross))
    d = DAY0 + timedelta(days=day)
    if entry is None:
        entry = datetime(d.year, d.month, d.day, hm[0], hm[1], tzinfo=ET)
    outcome = "scratch" if abs(gross) <= costs else "win" if net > 0 else "loss"
    return Decision(
        id=f"D{i}", trade_ids=[f"T{i}"], accounts=["A"], root="MES", direction="long",
        entry_ts=entry, exit_ts=entry + timedelta(seconds=hold), trading_day=d,
        size=D(size), gross_usd=gross, costs_usd=costs, net_usd=net,
        points_per_contract=net / D(size), outcome=outcome, n_in_day=0,
    )


def numbered(ds):
    counts = defaultdict(int)
    for d in sorted(ds, key=lambda x: (x.entry_ts, x.id)):
        counts[d.trading_day] += 1
        d.n_in_day = counts[d.trading_day]
    return ds


def day_of(nets, day, start=(10, 0), gap_min=5, first_id=0, hold=60):
    """Sequential decisions on one day, `gap_min` minutes apart, each held `hold` seconds."""
    base = datetime(2026, 1, 1, *start)
    out = []
    for j, n in enumerate(nets):
        t = base + timedelta(minutes=gap_min * j)
        out.append(dec(first_id + j, n, day=day, hm=(t.hour, t.minute), hold=hold))
    return out


def net(ds):
    return sum((d.net_usd for d in ds), D(0))


def ids(ds):
    return [d.id for d in ds]


# --- rule specs ---------------------------------------------------------

def test_rule_ids_are_stable():
    assert CapPerDay(n=2).id == "cap_per_day.2"
    assert DailyStop(r_multiple=D(1)).id == "daily_stop.1"
    assert DailyStop(r_multiple=D("2.0")).id == "daily_stop.2"
    assert DailyStop(r_multiple=D("1.5")).id == "daily_stop.1.5"
    assert SkipWindow(start=time(9, 50), end=time(10, 30)).id == "skip_window.0950-1030"
    assert NoSizeUpAfterLoss().id == "no_size_up_after_loss"
    assert Cooldown(minutes=10).id == "cooldown.10"
    assert MaxSize(n=1).id == "max_size.1"


def test_rulespec_union_round_trips_on_kind():
    ta = TypeAdapter(RuleSpec)
    rules = [CapPerDay(n=2), DailyStop(r_multiple=D(1)), SkipWindow(start=time(9, 50), end=time(10, 30)),
             NoSizeUpAfterLoss(), Cooldown(minutes=5), MaxSize(n=1)]
    for r in rules:
        dumped = ta.dump_python(r, mode="json")
        assert dumped["kind"] == r.kind and dumped["id"] == r.id
        assert ta.validate_python(dumped) == r
    assert isinstance(ta.validate_python({"kind": "cooldown", "minutes": 15}), Cooldown)


def test_rulespec_rejects_bad_params():
    with pytest.raises(ValidationError):
        CapPerDay(n=0)
    with pytest.raises(ValidationError):
        DailyStop(r_multiple=D(0))
    with pytest.raises(ValidationError):
        Cooldown(minutes=0)
    with pytest.raises(ValidationError):
        MaxSize(n=0)
    with pytest.raises(ValidationError):
        SkipWindow(start=time(10, 30), end=time(9, 50))
    with pytest.raises(ValidationError):
        TypeAdapter(RuleSpec).validate_python({"kind": "stop_size", "points": 4})


# --- apply_rule: brief tests -------------------------------------------

def test_cap_2():
    ds = numbered(day_of([10, -5, -8], day=0) + day_of([6], day=1, first_id=10))
    kept = apply_rule(ds, CapPerDay(n=2), R)
    assert ids(kept) == ["D0", "D1", "D10"]
    assert net(kept) - net(ds) == D(8)


def test_daily_stop_keeps_crossing_trade():
    ds = numbered(day_of([-6, -6, 20], day=0))
    kept = apply_rule(ds, DailyStop(r_multiple=D(1)), R)
    assert net(kept) == D(-12)
    assert net(kept) - net(ds) == D(-20)
    assert ids(kept) == ["D0", "D1"]


def test_skip_window():
    ds = numbered([
        dec(0, 5, hm=(9, 49)), dec(1, -7, hm=(9, 50)), dec(2, -3, hm=(10, 29)),
        dec(3, 4, hm=(10, 30)), dec(4, -2, hm=(10, 0), day=1),
    ])
    kept = apply_rule(ds, SkipWindow(start=time(9, 50), end=time(10, 30)), R)
    assert ids(kept) == ["D0", "D3"]  # [start, end): 9:50 and 10:29 dropped, 10:30 kept
    assert net(kept) - net(ds) == D(12)


def test_skip_window_uses_eastern_time():
    utc_entry = datetime(2026, 3, 2, 14, 55, tzinfo=ET).astimezone(timezone.utc)
    ds = numbered([dec(0, -5, entry=utc_entry), dec(1, 3, hm=(11, 0))])
    kept = apply_rule(ds, SkipWindow(start=time(9, 50), end=time(10, 30)), R)
    assert ids(kept) == ["D0", "D1"]  # 14:55 ET is outside the window, whatever tz it carries
    kept = apply_rule(ds, SkipWindow(start=time(14, 30), end=time(15, 0)), R)
    assert ids(kept) == ["D1"]


def test_no_size_up_rescales():
    ds = numbered([
        dec(0, -10, hm=(10, 0), size="1"),
        dec(1, -24, hm=(10, 5), size="2", gross="-20", costs="4"),
    ])
    kept = apply_rule(ds, NoSizeUpAfterLoss(), R)
    assert [k.net_usd for k in kept] == [D(-10), D(-12)]
    second = kept[1]
    assert second.size == D(1) and second.gross_usd == D(-10) and second.costs_usd == D(2)
    assert second.points_per_contract == ds[1].points_per_contract
    assert ds[1].net_usd == D(-24) and ds[1].size == D(2)  # inputs untouched
    res = {r.rule.id: r for r in simulate_rules(ds, R, [])}["no_size_up_after_loss"]
    assert res.approximate is True
    assert res.delta == D(12) and res.n_affected == 1


def test_cooldown():
    ds = numbered([
        dec(0, -5, hm=(10, 0)),               # loss, exits 10:01
        dec(1, 8, hm=(10, 11)),                # 10 min after the losing exit: dropped (inclusive)
        dec(2, -4, hm=(10, 12)),               # 11 min after: kept, loses, exits 10:13
        dec(3, 6, hm=(10, 20)),                # 7 min after D2's exit: dropped
        dec(4, 3, hm=(10, 25)),                # 12 min after: kept
        dec(5, 2, day=1, hm=(10, 2)),          # other day: no cooldown carries over
    ])
    kept = apply_rule(ds, Cooldown(minutes=10), R)
    assert ids(kept) == ["D0", "D2", "D4", "D5"]
    assert net(kept) - net(ds) == D(-14)


def test_cooldown_ignores_dropped_losers():
    # D1 is dropped by the cooldown from D0, so its loss starts no new cooldown.
    ds = numbered([
        dec(0, -5, hm=(10, 0)),                # exits 10:01
        dec(1, -5, hm=(10, 4)),                # dropped; would exit 10:05
        dec(2, 7, hm=(10, 13)),                # 12 min after D0, 8 after D1's exit
    ])
    kept = apply_rule(ds, Cooldown(minutes=10), R)
    assert ids(kept) == ["D0", "D2"]


# --- apply_rule: more semantics ----------------------------------------

def test_cap_never_mutates_and_returns_copies():
    ds = numbered(day_of([10, -5, -8], day=0))
    before = [d.model_copy(deep=True) for d in ds]
    for rule in candidate_grid([]):
        out = apply_rule(ds, rule, R)
        assert all(o is not d for o in out for d in ds)
    assert ds == before


def test_daily_stop_2r_drops_later_entries_each_day():
    ds = numbered(day_of([-6, -6, -9, 20], day=0) + day_of([-25, 4], day=1, first_id=10))
    kept = apply_rule(ds, DailyStop(r_multiple=D(2)), R)
    # day 0: cum -12 > -20 at D2 -> kept; cum -21 at D3 -> dropped. day 1: -25 -> D11 dropped.
    assert ids(kept) == ["D0", "D1", "D2", "D10"]


def test_daily_stop_counts_exits_at_entry_time():
    # D0 exits exactly when D1 enters: exit_ts <= entry_ts counts as before.
    ds = numbered([dec(0, -10, hm=(10, 0), hold=60), dec(1, 5, hm=(10, 1))])
    assert ids(apply_rule(ds, DailyStop(r_multiple=D(1)), R)) == ["D0"]


def test_daily_stop_is_sticky_once_crossed():
    # D0 (-12) exits 10:01 and crosses -1R. D1, open since 9:59, exits +15 at 10:04 and
    # lifts the day back above the line, but the stop already fired: no new entries after.
    ds = numbered([
        dec(1, 15, entry=datetime(2026, 3, 2, 9, 59, tzinfo=ET), hold=300),
        dec(0, -12, hm=(10, 0), hold=60),
        dec(2, 4, hm=(10, 10)),
    ])
    assert ids(apply_rule(ds, DailyStop(r_multiple=D(1)), R)) == ["D1", "D0"]


def test_daily_stop_simultaneous_exits_net_together():
    # Two exits at the same instant: -15 and +10 net to -5, which never crosses -1R.
    ds = numbered([
        dec(0, -15, hm=(10, 0), hold=120),
        dec(1, 10, entry=datetime(2026, 3, 2, 10, 1, tzinfo=ET), hold=60),
        dec(2, 3, hm=(10, 5)),
    ])
    assert ids(apply_rule(ds, DailyStop(r_multiple=D(1)), R)) == ["D0", "D1", "D2"]


def test_no_size_up_only_after_same_day_loss():
    ds = numbered([
        dec(0, 10, hm=(10, 0), size="1"),            # win
        dec(1, 20, hm=(10, 5), size="2"),            # sized up after a win: untouched
        dec(2, -10, hm=(10, 0), size="1", day=1),    # loss on day 1
        dec(3, -6, hm=(10, 0), size="3", day=2),     # different day: untouched
    ])
    out = apply_rule(ds, NoSizeUpAfterLoss(), R)
    assert [o.size for o in out] == [D(1), D(2), D(1), D(3)]
    assert net(out) == net(ds)


def test_no_size_up_chains_on_adjusted_size():
    # 1-lot loss, then a 2-lot loss rescaled to 1 lot, then a 3-lot: the cap is the 1 lot
    # the trader would have held under the rule.
    ds = numbered([
        dec(0, -10, hm=(10, 0), size="1"),
        dec(1, -24, hm=(10, 5), size="2"),
        dec(2, 30, hm=(10, 10), size="3"),
    ])
    out = apply_rule(ds, NoSizeUpAfterLoss(), R)
    assert [o.size for o in out] == [D(1), D(1), D(1)]
    assert [o.net_usd for o in out] == [D(-10), D(-12), D(10)]


def test_max_size_scales_down():
    ds = numbered([dec(0, 30, size="3", gross="33", costs="3"), dec(1, -5, hm=(10, 5), size="1")])
    out = apply_rule(ds, MaxSize(n=1), R)
    assert out[0].size == D(1) and out[0].net_usd == D(10)
    assert out[0].gross_usd == D(11) and out[0].costs_usd == D(1)
    assert out[1] == ds[1]


def test_apply_rule_keeps_input_order():
    ds = numbered([dec(2, -5, hm=(10, 10)), dec(0, 3, hm=(10, 0)), dec(1, 4, hm=(10, 5))])
    assert ids(apply_rule(ds, CapPerDay(n=3), R)) == ["D2", "D0", "D1"]


# --- grid ----------------------------------------------------------------

def _time_history():
    """Two windows of 20 decisions each: 10:00 bucket loses, 11:00 bucket wins."""
    ds = []
    for i in range(20):
        ds.append(dec(i, -3, day=i, hm=(10, 0)))
        ds.append(dec(100 + i, 5, day=i, hm=(11, 0)))
    return numbered(ds)


def test_candidate_grid_exact():
    ds = _time_history()
    segs = build_segments(ds, R)
    grid = candidate_grid(segs)
    assert [r.id for r in grid] == [
        "cap_per_day.1", "cap_per_day.2", "cap_per_day.3",
        "daily_stop.1", "daily_stop.2",
        "skip_window.1000-1010",
        "no_size_up_after_loss",
        "cooldown.5", "cooldown.10", "cooldown.15",
        "max_size.1",
    ]


def test_candidate_grid_skips_other_and_nontime_segments():
    ds = numbered([dec(i, -3, day=i, hm=(20, 0)) for i in range(5)])  # all "other" time
    segs = build_segments(ds, R)
    assert not any(r.kind == "skip_window" for r in candidate_grid(segs))


# --- simulate_rules -----------------------------------------------------

def test_simulate_rules_shape_and_arithmetic():
    ds = _time_history()
    results = simulate_rules(ds, R, build_segments(ds, R))
    assert [r.rule.id for r in results] == [r.id for r in candidate_grid(build_segments(ds, R))]
    for r in results:
        assert isinstance(r, SimResult)
        kept = apply_rule(ds, r.rule, R)
        assert r.net_before == net(ds) == D(40)
        assert r.net_after == net(kept)
        assert r.delta == r.net_after - r.net_before
        assert r.metrics_after == core_metrics(kept)
        assert r.approximate is (r.rule.kind in ("no_size_up_after_loss", "max_size"))
        assert isinstance(r.confidence, Confidence)
    skip = {r.rule.id: r for r in results}["skip_window.1000-1010"]
    assert skip.delta == D(60) and skip.n_affected == 20
    cap1 = {r.rule.id: r for r in results}["cap_per_day.1"]
    assert cap1.delta == D(-100) and cap1.n_affected == 20


def test_simulate_rules_deterministic():
    ds = _time_history()
    segs = build_segments(ds, R)
    assert simulate_rules(ds, R, segs) == simulate_rules(ds, R, segs)


def test_simulate_rules_rejects_bad_r():
    with pytest.raises(ValueError):
        simulate_rules([], {"MES": D(0)}, [])


def test_oos_none_when_a_half_is_empty():
    ds = numbered(day_of([10, -5, -8], day=0))  # one trading day: second half empty
    assert all(r.oos is None for r in simulate_rules(ds, R, []))
    assert all(r.confidence.label != "strong" for r in simulate_rules(ds, R, []))


def test_oos_uses_stats_median_day_split():
    ds = numbered(day_of([5, -10, -10], day=0) + day_of([5, -10, -10], day=1, first_id=10)
                  + day_of([5, 10, 10], day=2, first_id=20))
    first, second = split_halves(ds)
    assert {d.trading_day for d in first} == {DAY0, DAY0 + timedelta(days=1)}
    assert {d.trading_day for d in second} == {DAY0 + timedelta(days=2)}
    res = {r.rule.id: r for r in simulate_rules(ds, R, [])}
    # first half: cap1 +40, cap2 +20, cap3 0 -> cap1 is picked; second half cap1 -20
    for rid in ("cap_per_day.1", "cap_per_day.2", "cap_per_day.3"):
        assert res[rid].oos.chosen_on_first_half == CapPerDay(n=1)
    assert res["cap_per_day.1"].oos.delta_second_half == D(-20)
    assert res["cap_per_day.1"].oos.holds is False
    assert res["cap_per_day.2"].oos.delta_second_half == D(-10)
    assert res["cap_per_day.2"].oos.holds is False  # not the first-half pick


def test_oos_ties_go_to_earlier_grid_rule():
    # first half: cap1 removes (0, -10), cap2 removes (-10): both +10 -> tie, cap1 wins
    ds = numbered(day_of([5, 0, -10], day=0) + day_of([5, 0, -10], day=1, first_id=10))
    res = {r.rule.id: r for r in simulate_rules(ds, R, [])}
    assert res["cap_per_day.2"].oos.chosen_on_first_half == CapPerDay(n=1)
    assert res["cap_per_day.1"].oos.holds is True
    assert res["cap_per_day.1"].oos.delta_second_half == D(10)


def test_oos_skip_window_pick_ignores_second_half():
    # 10:00 loses in the first half only; 11:00 loses in the second half only and overall.
    # The grid offers only skip_window.1100-1130 (negative full-history net), but the
    # first-half pick is chosen among all time windows, so it is 1000-1010 and 1100 fails.
    ds = []
    for i in range(20):
        first = i < 10
        ds.append(dec(i, -2 if first else 3, day=i, hm=(10, 0)))
        ds.append(dec(100 + i, 1 if first else -6, day=i, hm=(11, 0)))
    ds = numbered(ds)
    res = {r.rule.id: r for r in simulate_rules(ds, R, build_segments(ds, R))}
    assert "skip_window.1000-1010" not in res
    oos = res["skip_window.1100-1130"].oos
    assert oos.chosen_on_first_half == SkipWindow(start=time(10, 0), end=time(10, 10))
    assert oos.delta_second_half == D(60)
    assert oos.holds is False


def test_oos_flags_rule_that_only_helps_first_half(monkeypatch):
    # First half: the 2nd and 3rd trades of each day lose. Second half: they win.
    ds = []
    for day in range(40):
        tail = [-20, -20] if day < 20 else [12, 12]
        ds += day_of([10] + tail, day=day, first_id=day * 10)
    ds = numbered(ds)
    res = {r.rule.id: r for r in simulate_rules(ds, R, [])}
    cap1 = res["cap_per_day.1"]
    assert cap1.oos.chosen_on_first_half == CapPerDay(n=1)
    assert cap1.oos.delta_second_half < 0
    assert cap1.oos.holds is False
    assert cap1.confidence.label != "strong"
    assert all(r.confidence.label != "strong" for r in res.values())
    # stats.confidence already rejects this history (halves disagree), so force a
    # strong base label: only the out-of-sample gate can demote cap_per_day.1 now.
    assert cap1.delta > 0  # net-improving overall, so the delta gates don't apply
    monkeypatch.setattr(sim, "confidence", lambda seg, ds, n: _fake_conf("strong"))
    cap1 = {r.rule.id: r for r in simulate_rules(ds, R, [])}["cap_per_day.1"]
    assert cap1.confidence.label == "none"  # worth testing needs the hold too
    assert any(x.startswith("out of sample: fail") for x in cap1.confidence.reasons)
    assert any(x.startswith("label none: strong needs an out-of-sample hold")
               for x in cap1.confidence.reasons)


def test_strong_rule_that_holds_out_of_sample():
    # Positive control: the 3rd trade of every day loses big in both halves.
    ds = []
    for day in range(60):
        ds += day_of([8 + day % 5, 6 + day % 3, -30 - day % 7], day=day, first_id=day * 10)
    ds = numbered(ds)
    res = {r.rule.id: r for r in simulate_rules(ds, R, [])}
    cap2 = res["cap_per_day.2"]
    assert cap2.oos.chosen_on_first_half == CapPerDay(n=2)
    assert cap2.oos.holds is True and cap2.oos.delta_second_half > 0
    assert cap2.n_affected == 60
    assert cap2.confidence.label == "strong"
    assert cap2.confidence.delta == cap2.delta


def _fake_conf(label):
    z = D("0.00")
    return Confidence(label=label, trades_needed=None, delta=z,
                      baseline=Baseline(p05=z, p10=z, p50=z, p90=z, p95=z), reasons=["stub"])


@pytest.mark.parametrize("base", ["strong", "worth_testing"])
def test_no_oos_hold_means_none(monkeypatch, base):
    # A rule that only helps where it was chosen is neither strong nor worth testing.
    monkeypatch.setattr(sim, "confidence", lambda seg, ds, n: _fake_conf(base))
    ds = numbered(day_of([5, -10, -10], day=0) + day_of([5, -10, -10], day=1, first_id=10)
                  + day_of([5, 10, 10], day=2, first_id=20))
    res = {r.rule.id: r for r in simulate_rules(ds, R, [])}
    cap1 = res["cap_per_day.1"]
    assert cap1.delta > 0 and cap1.oos.holds is False
    assert cap1.confidence.label == "none"
    assert any("out of sample" in x and "fail" in x for x in cap1.confidence.reasons)
    assert any(x.startswith(f"label none: {base} needs an out-of-sample hold")
               for x in cap1.confidence.reasons)
    one_day = numbered(day_of([5, -10], day=0))  # no later half: no out-of-sample check at all
    for r in simulate_rules(one_day, R, []):
        assert r.oos is None and r.confidence.label == "none", r.rule.id


def test_worth_testing_kept_when_oos_holds_and_rule_helps(monkeypatch):
    monkeypatch.setattr(sim, "confidence", lambda seg, ds, n: _fake_conf("worth_testing"))
    ds = numbered(day_of([5, -10], day=0) + day_of([5, -10], day=1, first_id=10))
    cap1 = {r.rule.id: r for r in simulate_rules(ds, R, [])}["cap_per_day.1"]
    assert cap1.oos.holds is True and cap1.delta > 0
    assert cap1.confidence.label == "worth_testing"


def test_strong_kept_when_oos_holds_and_rule_helps(monkeypatch):
    monkeypatch.setattr(sim, "confidence", lambda seg, ds, n: _fake_conf("strong"))
    ds = numbered(day_of([5, -10], day=0) + day_of([5, -10], day=1, first_id=10))
    res = {r.rule.id: r for r in simulate_rules(ds, R, [])}
    assert res["cap_per_day.1"].confidence.label == "strong"
    assert res["cap_per_day.2"].delta == 0
    assert res["cap_per_day.2"].confidence.label == "none"  # not the pick, and no gain


@pytest.mark.parametrize("base", ["strong", "worth_testing", "too_early"])
def test_rule_that_does_not_improve_net_is_labelled_none(monkeypatch, base):
    def fake(seg, ds, n):
        c = _fake_conf(base)
        return c.model_copy(update={"trades_needed": 5}) if base == "too_early" else c

    monkeypatch.setattr(sim, "confidence", fake)
    # The 2nd trade of each day wins: cap 1 loses money, cap 2 changes nothing.
    ds = numbered(day_of([5, 10], day=0) + day_of([5, 10], day=1, first_id=10))
    res = {r.rule.id: r for r in simulate_rules(ds, R, [])}
    for rid, want_delta in [("cap_per_day.1", D(-20)), ("cap_per_day.2", D(0))]:
        r = res[rid]
        assert r.delta == want_delta
        assert r.confidence.label == "none"
        assert r.confidence.trades_needed is None
        assert any(x.startswith("label none: the rule does not improve net") for x in r.confidence.reasons)
    assert all(r.confidence.label == "none" for r in res.values() if r.delta <= 0)


def test_already_none_gets_no_demotion_line(monkeypatch):
    monkeypatch.setattr(sim, "confidence", lambda seg, ds, n: _fake_conf("none"))
    ds = numbered(day_of([5, 10], day=0) + day_of([5, 10], day=1, first_id=10))
    cap1 = {r.rule.id: r for r in simulate_rules(ds, R, [])}["cap_per_day.1"]
    assert cap1.confidence.label == "none"
    assert not any(x.startswith("label none:") for x in cap1.confidence.reasons)


def test_strong_needs_total_delta_positive_even_when_oos_holds(monkeypatch):
    # Every cap hurts in the first half (the 2nd-4th trades win), so the family pick is
    # the least bad, cap 3 (-10 a day). In the second half the 4th trade loses 5, so
    # cap 3 gains there and holds out of sample, but its total delta is still negative.
    monkeypatch.setattr(sim, "confidence", lambda seg, ds, n: _fake_conf("strong"))
    ds = []
    for day in range(4):
        last = 10 if day < 2 else -5
        ds += day_of([0, 10, 10, last], day=day, first_id=day * 10)
    ds = numbered(ds)
    first, second = split_halves(ds)
    assert {d.trading_day for d in first} == {DAY0, DAY0 + timedelta(days=1)}
    cap3 = {r.rule.id: r for r in simulate_rules(ds, R, [])}["cap_per_day.3"]
    assert cap3.oos.chosen_on_first_half == CapPerDay(n=3)
    assert cap3.delta - cap3.oos.delta_second_half == D(-20)  # first-half delta < 0
    assert cap3.oos.delta_second_half == D(10)
    assert cap3.oos.holds is True
    assert cap3.delta == D(-10)
    assert cap3.confidence.label == "none"
    assert any(x.startswith("rule improves net: fail") for x in cap3.confidence.reasons)


def test_scaling_rules_say_confidence_delta_is_not_the_sim_delta():
    # A 1-lot loss then a 2-lot loss: both scaling rules halve the 2nd trade.
    ds = numbered([dec(0, -10, hm=(10, 0)), dec(1, -24, hm=(10, 5), size="2")])
    res = {r.rule.id: r for r in simulate_rules(ds, R, [])}
    note = "affected-set removal delta; simulated delta is SimResult.delta"
    for rid in ["no_size_up_after_loss", "max_size.1"]:
        r = res[rid]
        assert r.delta == D(12)
        assert r.confidence.delta != r.delta  # removal delta of D1 is +24
        assert any(note in x and "(12.00)" in x for x in r.confidence.reasons), rid
    assert not any(note in x for x in res["cap_per_day.1"].confidence.reasons)


def test_confidence_uses_affected_decisions_and_grid_size(monkeypatch):
    seen = []

    def spy(seg, ds, n):
        seen.append((seg.cut, seg.key, list(seg.decision_ids), n))
        return _fake_conf("none")

    monkeypatch.setattr(sim, "confidence", spy)
    ds = numbered(day_of([10, -5, -8], day=0) + day_of([6], day=1, first_id=10))
    results = simulate_rules(ds, R, [])
    n_grid = len(candidate_grid([]))
    assert len(seen) == n_grid and all(s[3] == n_grid for s in seen)
    by_key = {s[1]: s for s in seen}
    assert by_key["cap_per_day.2"][:3] == ("sim", "cap_per_day.2", ["D2"])
    assert by_key["cap_per_day.1"][2] == ["D1", "D2"]
    assert [r.confidence.label for r in results] == ["none"] * n_grid


# --- 1R per root and per contract ------------------------------------------

def test_daily_stop_is_per_contract_for_two_lots():
    # 1R = $20 per contract. One 2-lot loss of -44 is -1.1R: DailyStop(1) stops the day,
    # DailyStop(2) does not (the old dollar rule fired -2R at -40, after this one trade).
    r = {"MES": D(20)}
    ds = numbered([dec(0, -44, hm=(10, 0), size="2"), dec(1, 10, hm=(10, 5), size="2"),
                   dec(2, -6, hm=(10, 10), size="2")])
    assert ids(apply_rule(ds, DailyStop(r_multiple=D(1)), r)) == ["D0"]
    assert ids(apply_rule(ds, DailyStop(r_multiple=D(2)), r)) == ["D0", "D1", "D2"]


def test_daily_stop_uses_each_roots_own_r():
    # ES 1R = $200: an ES loss of -150 is -0.75R and does not stop the day at -1R.
    # A further MES loss of -6 (1R $20, -0.3R) takes it to -1.05R: the next entry is dropped.
    r = {"MES": D(20), "ES": D(200)}
    ds = numbered([dec(0, -150, hm=(10, 0)), dec(1, -6, hm=(10, 5)), dec(2, 9, hm=(10, 10))])
    ds[0] = ds[0].model_copy(update={"root": "ES"})
    assert ids(apply_rule(ds, DailyStop(r_multiple=D(1)), r)) == ["D0", "D1"]
    ds_mes_only = [ds[0]] + numbered([dec(2, 9, hm=(10, 10))])
    assert ids(apply_rule(ds_mes_only, DailyStop(r_multiple=D(1)), r)) == ["D0", "D2"]


def test_daily_stop_root_without_r_counts_zero():
    ds = numbered([dec(0, -500, hm=(10, 0)), dec(1, 3, hm=(10, 5))])
    ds[0] = ds[0].model_copy(update={"root": "MNQ"})
    assert ids(apply_rule(ds, DailyStop(r_multiple=D(1)), {"MES": D(20)})) == ["D0", "D1"]


def test_rules_need_a_per_root_map():
    ds = numbered(day_of([5, -10], day=0))
    with pytest.raises(TypeError):
        apply_rule(ds, CapPerDay(n=1), D(10))
    with pytest.raises(TypeError):
        simulate_rules(ds, D(10), [])


def test_day_down_1r_keys_are_exactly_the_daily_stop_1_drops():
    # One fixture through both definitions: the segment cutter's day_down_1r keys and the
    # decisions DailyStop(1) drops are the same set. 1-lot and 2-lot, MES ($20) and ES ($200).
    # Sequential trades; once a day crosses -1R it never climbs back above it.
    from coach_engine.segments import SEGMENTERS

    r = {"MES": D(20), "ES": D(200)}

    def seq(day, rows, first_id):
        out = []
        for j, (net, size, root) in enumerate(rows):
            d = dec(first_id + j, net, day=day, hm=(10, 5 * j), size=size)
            out.append(d.model_copy(update={"root": root}) if root != "MES" else d)
        return out

    ds = numbered(
        # -44 at 2 lots is -1.1R: the stop fires; +1 (2 lots, +0.025R) and -5 stay below -1R
        seq(0, [(-44, "2", "MES"), (1, "2", "MES"), (-5, "1", "MES")], 0)
        # -0.5R on MES, then -0.5R on ES: exactly -1R; the next two are after the stop
        + seq(1, [(-10, "1", "MES"), (-100, "1", "ES"), (-2, "1", "MES"), (3, "1", "MES")], 10)
        # -30 at 2 lots is only -0.75R (a dollar rule would stop here); +5 (+0.25R), then
        # -20 at 2 lots (-0.5R) reaches -1.0R; the last trade is after the stop
        + seq(2, [(-30, "2", "MES"), (5, "1", "MES"), (-20, "2", "MES"), (4, "1", "MES")], 20)
        # never reaches -1R: -0.75R, +0.1R, -0.3R
        + seq(3, [(-15, "1", "MES"), (4, "2", "MES"), (-6, "1", "MES"), (3, "1", "MES")], 30)
    )
    groups = SEGMENTERS["day_state"](ds, r)
    down = {d.id for d in groups.get("day_down_1r", [])}
    kept = {d.id for d in apply_rule(ds, DailyStop(r_multiple=D(1)), r)}
    dropped = {d.id for d in ds} - kept
    assert down == dropped == {"D1", "D2", "D12", "D13", "D23"}


# --- rule specs forbid extra keys (Task 14 review M5) -----------------------

def test_rule_specs_forbid_extra_keys():
    with pytest.raises(ValidationError) as exc:
        CapPerDay.model_validate({"kind": "cap_per_day", "n": 2, "points": 4})
    assert [e["type"] for e in exc.value.errors()] == ["extra_forbidden"]
    with pytest.raises(ValidationError):
        Cooldown(minutes=5, stop=3)
    with pytest.raises(ValidationError):
        TypeAdapter(RuleSpec).validate_python({"kind": "max_size", "n": 1, "target": 8})


def test_rule_spec_round_trips_with_its_own_id():
    # model_dump() includes the computed id; reading it back must work, and a wrong id must not
    rule = DailyStop(r_multiple=D("1.5"))
    assert DailyStop.model_validate(rule.model_dump()) == rule
    assert DailyStop.model_validate_json(rule.model_dump_json()) == rule
    with pytest.raises(ValidationError):
        DailyStop.model_validate({"kind": "daily_stop", "r_multiple": "1.5", "id": "daily_stop.2"})


# --- phase 2 final review I2: a skip window is whole minutes ----------------------

@pytest.mark.parametrize("start,end", [
    ("10:30:59", "11:00:00"),
    ("10:30:00", "11:00:59"),
    ("10:30:00.5", "11:00:00"),
    ("10:30:00+00:00", "11:00:00+00:00"),
])
def test_skip_window_times_are_whole_minutes(start, end):
    # its id (and sim ref) keeps hours and minutes only, so two windows that differ
    # only in seconds would share a sim; the model rejects them instead
    with pytest.raises(ValidationError, match="whole minutes"):
        TypeAdapter(RuleSpec).validate_python({"kind": "skip_window", "start": start, "end": end})
    assert TypeAdapter(RuleSpec).validate_python(
        {"kind": "skip_window", "start": "10:30:00", "end": "11:00"}) == SkipWindow(
        start=time(10, 30), end=time(11, 0))
