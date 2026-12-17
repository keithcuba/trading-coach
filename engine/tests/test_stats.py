from datetime import date, datetime, timedelta
from decimal import Decimal as D

import numpy as np
import pytest

from coach_engine.metrics import core_metrics
from coach_engine.models import Decision
from coach_engine.segments import Segment
from coach_engine.stats import (
    Baseline,
    Confidence,
    bootstrap_diff_ci,
    chance_baseline,
    confidence,
    halves_agree,
)
from coach_engine.timeutil import ET

DAY0 = date(2026, 3, 2)
CENT = D("0.01")


def dec(i, net, day_idx):
    net = D(str(net)).quantize(CENT)
    day = DAY0 + timedelta(days=day_idx)
    entry = datetime(day.year, day.month, day.day, 10, 0, tzinfo=ET) + timedelta(minutes=i % 300)
    outcome = "win" if net > 0 else "loss" if net < 0 else "scratch"
    return Decision(
        id=f"D{i}", trade_ids=[f"T{i}"], accounts=["A"], root="MES", direction="long",
        entry_ts=entry, exit_ts=entry + timedelta(seconds=60), trading_day=day,
        size=D(1), gross_usd=net, costs_usd=D(0), net_usd=net, points_per_contract=net,
        outcome=outcome, n_in_day=1,
    )


def history(nets, per_day=10):
    """Decisions in order, `per_day` per trading day."""
    return [dec(i, n, i // per_day) for i, n in enumerate(nets)]


def segment(ds, ids):
    ids = set(ids)
    group = [d for d in ds if d.id in ids]
    return Segment(cut="test", key="k", label="Test", decision_ids=[d.id for d in group],
                   metrics=core_metrics(group))


def normal_nets(n, seed, sd=10.0):
    return [round(float(x), 2) for x in np.random.default_rng(seed).normal(0, sd, n)]


def is_cents(x: D) -> bool:
    return isinstance(x, D) and x == x.quantize(CENT) and x.as_tuple().exponent == -2


# --- chance baseline ------------------------------------------------------

def test_baseline_deterministic_with_seed():
    ds = history(normal_nets(200, seed=3))
    a = chance_baseline(ds, 30)
    b = chance_baseline(ds, 30)
    assert a == b
    assert chance_baseline(ds, 30, seed=8) != a
    assert a.p05 <= a.p10 <= a.p50 <= a.p90 <= a.p95
    assert a.p05 < a.p95
    assert all(is_cents(v) for v in (a.p05, a.p10, a.p50, a.p90, a.p95))


def test_baseline_is_removal_delta():
    # every net is -5, so removing any k decisions changes net by exactly +5k
    ds = history([-5] * 50)
    b = chance_baseline(ds, 7)
    assert b == Baseline(p05=D("35.00"), p10=D("35.00"), p50=D("35.00"),
                         p90=D("35.00"), p95=D("35.00"))
    assert chance_baseline(ds, 50).p50 == D("250.00")
    assert chance_baseline(ds, 0) == Baseline(p05=D("0.00"), p10=D("0.00"), p50=D("0.00"),
                                             p90=D("0.00"), p95=D("0.00"))


def test_baseline_samples_without_replacement():
    # distinct nets, k = n: only drawing every decision exactly once gives -sum
    nets = [round(0.37 * i - 9, 2) for i in range(60)]
    ds = history(nets)
    total = -sum(d.net_usd for d in ds)
    assert len({d.net_usd for d in ds}) == 60
    b = chance_baseline(ds, 60)
    assert b == Baseline(p05=total, p10=total, p50=total, p90=total, p95=total)


def test_baseline_percentile_levels():
    # one baseline against a manual np.percentile over the same rng draws
    ds = history(normal_nets(200, seed=3))
    nets = np.array([float(d.net_usd) for d in ds])
    u = np.random.default_rng(7).random((2000, 200))
    idx = np.argpartition(u, 29, axis=1)[:, :30]
    p = np.percentile(-nets[idx].sum(axis=1), [5, 10, 50, 90, 95])
    want = [D(float(x)).quantize(CENT) for x in p]
    b = chance_baseline(ds, 30)
    assert [b.p05, b.p10, b.p50, b.p90, b.p95] == want


def test_baseline_rejects_bad_k():
    ds = history([1] * 10)
    with pytest.raises(ValueError):
        chance_baseline(ds, 11)
    with pytest.raises(ValueError):
        chance_baseline(ds, -1)


def test_removing_worst_k_beats_baseline():
    ds = history(normal_nets(200, seed=5))
    worst = sorted(ds, key=lambda d: d.net_usd)[:30]
    seg = segment(ds, [d.id for d in worst])
    c = confidence(seg, ds, n_cuts_tested=1)
    assert c.delta == -sum(d.net_usd for d in worst)
    assert c.delta > c.baseline.p95
    assert c.baseline == chance_baseline(ds, 30)


def test_best_k_is_below_baseline_p05():
    ds = history(normal_nets(200, seed=5))
    best = sorted(ds, key=lambda d: d.net_usd)[-30:]
    c = confidence(segment(ds, [d.id for d in best]), ds, n_cuts_tested=1)
    assert c.delta < c.baseline.p05


# --- confidence labels ----------------------------------------------------

def test_random_segment_not_strong():
    ds = history(normal_nets(200, seed=1))
    picks = np.random.default_rng(1).choice(200, 30, replace=False)
    seg = segment(ds, [f"D{i}" for i in picks])
    c = confidence(seg, ds, n_cuts_tested=1)
    assert c.label != "strong"
    assert c.label in ("worth_testing", "none")


def test_random_large_segment_rarely_strong():
    # 60 random decisions of 200 (n >= STRONG_N), 100 seeds, one cut tested.
    # Under the null, strong should come up at most at the family alpha (0.10);
    # observed: 6 strong, 10 worth_testing, 84 none (one of the 17 that clear p10/p90
    # fails the worth-testing CI at 0.20). Without the strong gates every segment
    # clearing p10/p90 would be strong (17), failing the cap.
    labels = []
    for s in range(100):
        ds = history(normal_nets(200, seed=s))
        picks = np.random.default_rng(s).choice(200, 60, replace=False)
        labels.append(confidence(segment(ds, [f"D{i}" for i in picks]), ds, 1).label)
    assert labels.count("strong") <= 10
    assert labels.count("worth_testing") >= 5  # cleared the baseline, stopped by the gates


def test_thin_segment_too_early_with_needed():
    nets = normal_nets(100, seed=2)
    for i in range(0, 100, 8)[:12]:
        nets[i] = -100.0  # 12 large losers
    ds = history(nets)
    seg = segment(ds, [f"D{i}" for i in range(0, 100, 8)[:12]])
    c = confidence(seg, ds, n_cuts_tested=1)
    assert (c.label, c.trades_needed) == ("too_early", 8)


def test_thin_segment_not_interesting_is_none():
    ds = history([10 if i % 2 else -10 for i in range(100)])
    seg = segment(ds, [f"D{i}" for i in range(12)])  # six +10, six -10: delta 0
    c = confidence(seg, ds, n_cuts_tested=1)
    assert c.delta == D("0.00")
    assert (c.label, c.trades_needed) == ("none", None)


def test_thin_rest_too_early_counts_rest():
    nets = [10.0 if i % 2 else -10.0 for i in range(200)]
    rest = range(0, 200, 20)  # 10 decisions outside the segment, all big losers
    for i in rest:
        nets[i] = -200.0
    ds = history(nets)
    seg = segment(ds, [f"D{i}" for i in range(200) if i not in rest])
    c = confidence(seg, ds, n_cuts_tested=1)
    assert (c.label, c.trades_needed) == ("too_early", 10)


def test_halves_disagree_caps_at_worth_testing():
    # 20 days x 10. Background alternates +/-10. Segment: 3 per day, -40 in the
    # first 10 days (harmful) and +5 in the last 10 days (slightly helpful).
    nets, seg_ids = [], []
    for i in range(200):
        day, slot = divmod(i, 10)
        if slot < 3:
            nets.append(-40.0 if day < 10 else 5.0)
            seg_ids.append(f"D{i}")
        else:
            nets.append(10.0 if i % 2 else -10.0)
    ds = history(nets)
    seg = segment(ds, seg_ids)
    assert len(seg.decision_ids) == 60
    assert halves_agree(seg, ds) is False
    c = confidence(seg, ds, n_cuts_tested=1)
    assert c.delta > c.baseline.p95  # would clear the baseline for strong
    assert c.label == "worth_testing"
    assert any("halves" in r and "fail" in r for r in c.reasons)


def test_halves_pointing_against_overall_effect_not_strong():
    # Simpson's paradox: the segment beats the rest by +10 in each half, yet its
    # pooled mean is far below the rest's (it sits mostly in the bad half), so
    # removing it clears p95. The halves contradict the finding: not strong.
    nets, seg_ids = [], []
    for i in range(50):  # days 0-4
        if i % 5:
            nets.append(-10.0); seg_ids.append(f"D{i}")
        else:
            nets.append(-20.0)
    for i in range(50, 100):  # days 5-9
        if i % 5 == 0:
            nets.append(30.0); seg_ids.append(f"D{i}")
        else:
            nets.append(20.0)
    ds = history(nets)
    seg = segment(ds, seg_ids)
    assert len(seg.decision_ids) == 50
    assert halves_agree(seg, ds) is True  # agree with each other...
    c = confidence(seg, ds, n_cuts_tested=1)
    assert c.delta > c.baseline.p95  # ...but against the harmful overall effect
    assert c.label == "worth_testing"
    assert any("halves" in r and "fail" in r for r in c.reasons)


def _moderate_effect():
    """200 decisions over 20 days; a 50-decision segment whose mean is exactly 4
    below the rest's in each half (noise sd 10): about 2.5 standard errors."""
    rng = np.random.default_rng(11)

    def exact(n, mean):
        x = rng.normal(0, 10, n)
        return list((x - x.mean()) / x.std() * 10 + mean)

    nets, seg_ids = [], []
    for half in range(2):
        seg_vals, rest_vals = exact(25, -4.0), exact(75, 0.0)
        for j in range(100):
            i = half * 100 + j
            if j % 4 == 0:
                nets.append(seg_vals.pop())
                seg_ids.append(f"D{i}")
            else:
                nets.append(rest_vals.pop())
    ds = history(nets)
    return ds, segment(ds, seg_ids)


def test_moderate_effect_halves_agree():
    ds, seg = _moderate_effect()
    assert halves_agree(seg, ds) is True


def test_more_cuts_tightens_alpha():
    # The same ~2.5 SE effect: strong with 1 cut, worth testing with 10 (strong's CI at
    # 0.10/10 includes 0, worth testing's at 0.20/10 doesn't), nothing with 200.
    ds, seg = _moderate_effect()
    one = confidence(seg, ds, n_cuts_tested=1)
    ten = confidence(seg, ds, n_cuts_tested=10)
    many = confidence(seg, ds, n_cuts_tested=200)
    assert (one.label, ten.label, many.label) == ("strong", "worth_testing", "none")
    assert one.delta == many.delta and one.baseline == many.baseline
    assert any(r.startswith("bootstrap CI excludes 0: fail") for r in ten.reasons)
    assert any(r.startswith("worth-testing CI excludes 0 on the effect's side: pass") for r in ten.reasons)
    assert any("bootstrap" in r and "fail" in r for r in many.reasons)


def test_worth_testing_needs_the_corrected_ci():
    # Clears the p90/p10 baseline with n >= 20 on both sides, but with 20 cuts tested the
    # CI at 0.20/20 includes 0: before the multiplicity rule this was worth_testing.
    ds, seg = _moderate_effect()
    c = confidence(seg, ds, n_cuts_tested=20)
    assert any(r.startswith("baseline p10/p90: pass") for r in c.reasons)
    assert any(r.startswith("min sample: pass") for r in c.reasons)
    assert any(r.startswith("worth-testing CI excludes 0 on the effect's side: fail")
               and "at alpha 0.01, 20 cuts" in r for r in c.reasons)
    assert c.label == "none"


def test_worth_testing_ci_must_agree_with_the_effect(monkeypatch):
    # A harmful segment (removal clears p90) whose CI excluded 0 on the wrong side
    # (segment better than the rest) is not worth testing.
    from coach_engine import stats

    ds = history(normal_nets(200, seed=5))
    worst = sorted(ds, key=lambda d: d.net_usd)[:30]
    seg = segment(ds, [d.id for d in worst])
    assert confidence(seg, ds, 1).label == "worth_testing"
    monkeypatch.setattr(stats, "_ci", lambda diffs, alpha: (D("1.00"), D("2.00")))
    c = confidence(seg, ds, 1)
    assert c.delta > c.baseline.p90
    assert c.label == "none"
    assert any(r.startswith("worth-testing CI excludes 0 on the effect's side: fail") for r in c.reasons)


def test_small_segment_cannot_be_strong():
    # 30 worst of 200: clears p95 easily, but n < 40 caps it at worth_testing
    ds = history(normal_nets(200, seed=5))
    worst = sorted(ds, key=lambda d: d.net_usd)[:30]
    c = confidence(segment(ds, [d.id for d in worst]), ds, n_cuts_tested=1)
    assert c.label == "worth_testing"
    assert any("n_seg" in r and "fail" in r for r in c.reasons)


def test_confidence_result_shape():
    ds, seg = _moderate_effect()
    c = confidence(seg, ds, n_cuts_tested=12)
    assert isinstance(c, Confidence)
    assert c.trades_needed is None
    assert is_cents(c.delta)
    assert c.reasons and all(isinstance(r, str) for r in c.reasons)


def test_confidence_ci_uses_bonferroni_alpha():
    ds, seg = _moderate_effect()
    ids = set(seg.decision_ids)
    inside = [d.net_usd for d in ds if d.id in ids]
    rest = [d.net_usd for d in ds if d.id not in ids]
    for cuts in (1, 12):
        lo, hi = bootstrap_diff_ci(inside, rest, 0.10 / cuts)
        c = confidence(seg, ds, n_cuts_tested=cuts)
        assert any(f"[{lo}, {hi}] at alpha {0.10 / cuts:.4g}," in r for r in c.reasons)


def test_confidence_rejects_bad_input():
    ds = history([1] * 50)
    seg = segment(ds, ["D1"])
    with pytest.raises(ValueError):
        confidence(seg, ds, n_cuts_tested=0)
    stray = seg.model_copy(update={"decision_ids": ["D1", "nope"]})
    with pytest.raises(ValueError):
        confidence(stray, ds, n_cuts_tested=1)


# --- halves and bootstrap -------------------------------------------------

def test_halves_need_both_groups_in_each_half():
    ds = history([10 if i % 2 else -10 for i in range(100)])
    first_half_only = segment(ds, [f"D{i}" for i in range(0, 40)])
    assert halves_agree(first_half_only, ds) is False
    one_day = history([1, -1, 2, -2, 3])  # all on a single trading day
    assert halves_agree(segment(one_day, ["D1"]), one_day) is False


def test_halves_split_on_median_day():
    # 4 days -> median (lower middle) is day 1; days 0,1 first half, days 2,3
    # second half. The segment's only first-half decision sits on day 1, so a
    # split with "<" instead of "<=" would leave the first half without one.
    nets = [5, 5, 5, -20, 5, 5, -20, 5, 5, 5, 0, 0]
    ds = [dec(i, n, [0, 0, 0, 1, 1, 1, 2, 2, 2, 3, 3, 3][i]) for i, n in enumerate(nets)]
    seg = segment(ds, ["D3", "D6"])
    assert halves_agree(seg, ds) is True


def test_halves_exact_tie_is_not_agreement():
    # each of two days: segment {0.10, 0.20} vs rest {0.15, 0.15}. Means tie
    # exactly; float means differ by ~2.8e-17 with the same sign on both days.
    nets = [0.10, 0.20, 0.15, 0.15] * 2
    ds = [dec(i, n, i // 4) for i, n in enumerate(nets)]
    seg = segment(ds, ["D0", "D1", "D4", "D5"])
    assert halves_agree(seg, ds) is False


def test_bootstrap_ci_deterministic_and_separates():
    seg = [D(-20) + D(i % 5) for i in range(50)]
    rest = [D(10) + D(i % 7) for i in range(150)]
    lo, hi = bootstrap_diff_ci(seg, rest, alpha=0.05)
    assert (lo, hi) == bootstrap_diff_ci(seg, rest, alpha=0.05)
    assert lo <= hi < 0
    assert is_cents(lo) and is_cents(hi)
    point = sum(seg) / len(seg) - sum(rest) / len(rest)
    assert lo <= point <= hi


def test_bootstrap_ci_identical_groups_cover_zero():
    xs = [D(v) for v in normal_nets(80, seed=4)]
    lo, hi = bootstrap_diff_ci(xs, xs, alpha=0.10)
    assert lo < 0 < hi


def test_bootstrap_ci_narrows_with_larger_alpha():
    a = [D(v) for v in normal_nets(60, seed=6)]
    b = [D(v) for v in normal_nets(60, seed=9)]
    lo1, hi1 = bootstrap_diff_ci(a, b, alpha=0.20)
    lo2, hi2 = bootstrap_diff_ci(a, b, alpha=0.001)
    assert lo2 <= lo1 and hi1 <= hi2


def test_bootstrap_ci_rejects_bad_input():
    with pytest.raises(ValueError):
        bootstrap_diff_ci([], [D(1)], alpha=0.1)
    with pytest.raises(ValueError):
        bootstrap_diff_ci([D(1)], [D(1)], alpha=0)
