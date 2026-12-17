from datetime import date, datetime, timedelta
from decimal import Decimal as D

from coach_engine.metrics import CoreMetrics, core_metrics
from coach_engine.models import Decision
from coach_engine import targets
from coach_engine.simulate import CapPerDay, Cooldown, SimResult
from coach_engine.stats import Baseline, Confidence
from coach_engine.targets import (
    TargetCandidate,
    expectancy_at_win_rate,
    target_candidates,
)
from coach_engine.timeutil import ET


def metrics(**kw) -> CoreMetrics:
    return CoreMetrics(**{
        "n": 20, "n_wins": 6, "n_losses": 12, "n_scratches": 2,
        "win_rate": D(6) / D(18), "avg_win": D(150), "avg_loss": D(-100),
        "median_win": None, "median_loss": None, "avg_win_pts": None, "avg_loss_pts": None,
        "median_win_pts": None, "median_loss_pts": None,
        "rr_achieved": None, "breakeven_wr": D("0.4"),
        "net": D(-308), "gross": D(0), "costs": D(0), "expectancy": D("-15.4"),
        "expectancy_per_contract": None, "profit_factor": None, "cost_share_of_gross": None,
        "max_drawdown": D(0), "longest_losing_streak": 0, "trades_per_day": D(5),
        "median_hold_s": None, **kw,
    })


def sim_result(rule, delta, label) -> SimResult:
    z = D(0)
    conf = Confidence(label=label, trades_needed=None, delta=z,
                      baseline=Baseline(p05=z, p10=z, p50=z, p90=z, p95=z), reasons=[])
    return SimResult(rule=rule, net_before=z, net_after=D(delta), delta=D(delta),
                     metrics_after=metrics(), approximate=False, n_affected=1, oos=None,
                     confidence=conf)


def dec(i, net, gross=None, costs="0") -> Decision:
    net, costs = D(net), D(costs)
    gross = net + costs if gross is None else D(gross)
    entry = datetime(2026, 3, 2, 10, 0, tzinfo=ET) + timedelta(minutes=5 * i)
    outcome = "scratch" if abs(gross) <= costs else "win" if net > 0 else "loss"
    return Decision(
        id=f"D{i}", trade_ids=[f"T{i}"], accounts=["A"], root="MES", direction="long",
        entry_ts=entry, exit_ts=entry + timedelta(seconds=60), trading_day=date(2026, 3, 2),
        size=D(1), gross_usd=gross, costs_usd=costs, net_usd=net,
        points_per_contract=net, outcome=outcome, n_in_day=0,
    )


def by_id(cands: list[TargetCandidate]) -> dict[str, TargetCandidate]:
    return {c.metric_id: c for c in cands}


def test_winrate_target_matches_reference_style():
    c = by_id(target_candidates(metrics(breakeven_wr=D("0.314"), win_rate=D("0.30")), []))[
        "win_rate"]
    assert c.target == D("0.33")
    assert c.baseline == D("0.30")
    assert c.inputs["breakeven_wr"] == "core.breakeven_wr"
    assert c.inputs["win_rate"] == "core.win_rate"
    assert c.arithmetic == ("max(ceil(break-even 31.40 + 1.5), ceil(current 30.00)) / 100 "
                            "= max(ceil(32.90), ceil(30.00)) / 100 = 0.33")


def test_winrate_target_ceiling_edges():
    def t(be):
        m = metrics(breakeven_wr=D(be), win_rate=D("0.25"))
        return by_id(target_candidates(m, []))["win_rate"].target
    assert t("0.315") == D("0.33")  # 33.0 exactly -> 33
    assert t("0.305") == D("0.32")  # 32.0 exactly -> 32, not 33
    assert t("0.30500001") == D("0.33")


def test_winrate_arithmetic_shows_unrounded_ceil_argument():
    m = metrics(breakeven_wr=D("0.305001"), win_rate=D("0.25"))
    c = by_id(target_candidates(m, []))["win_rate"]
    assert c.target == D("0.33")
    assert "ceil(32.0001)" in c.arithmetic and "ceil(32.00)" not in c.arithmetic


def test_winrate_target_ignores_decimal_division_noise():
    # true break-even = 110.67 / 266.67 = 0.415 -> ceil(43.0) = 43, not 44
    ds = [dec(0, "156"), dec(1, "-100"), dec(2, "-110"), dec(3, "-122")]
    m = core_metrics(ds)
    assert m.breakeven_wr != D("0.415")  # the raw value carries division noise
    c = by_id(target_candidates(m, []))["win_rate"]
    assert c.target == D("0.43")
    assert "ceil(43.00)" in c.arithmetic


def test_winrate_target_never_below_current_rate():
    # win rate 4/7 = 57.14% is above break-even 44.44% + 1.5 -> target = ceil(57.14) = 58%
    ds = [dec(i, "100") for i in range(4)] + [dec(10 + i, "-80") for i in range(3)]
    m = core_metrics(ds)
    assert m.win_rate * 100 > m.breakeven_wr * 100 + D("1.5")
    cands = by_id(target_candidates(m, []))
    assert cands["win_rate"].target == D("0.58")
    assert "ceil(current 57.142857143)" in cands["win_rate"].arithmetic
    e = cands["expectancy"]
    assert e.target == D("24.40")  # 0.58*100 - 0.42*80
    assert e.target >= e.baseline


def test_win_rate_and_expectancy_omitted_at_or_above_100_percent():
    for be in ("0.985", "0.99"):  # ceil(100.0) = 100, ceil(100.5) = 101
        assert target_candidates(metrics(breakeven_wr=D(be)), []) == []
    m = metrics(breakeven_wr=D("0.4"), win_rate=D("0.995"))  # current rate ceil -> 100
    assert target_candidates(m, []) == []


def test_expectancy_target_arithmetic():
    # breakeven 0.4 -> twr = ceil(41.5)/100 = 0.42
    # scratch net = -308 - 6*150 - 12*(-100) = -8 over 2 scratches -> -4 each; s = 2/20 = 0.1
    # target = 0.9 * (0.42*150 - 0.58*100) + 0.1 * (-4) = 0.9 * 5 - 0.4 = 4.10
    c = by_id(target_candidates(metrics(), []))["expectancy"]
    assert c.target == D("4.10")
    assert c.baseline == D("-15.4")
    assert c.inputs["avg_win"] == "core.avg_win"
    assert c.inputs["avg_loss"] == "core.avg_loss"
    assert c.inputs["breakeven_wr"] == "core.breakeven_wr"
    assert c.inputs["target_win_rate"] == "target.win_rate.target"
    assert c.arithmetic == "(18/20) × (0.42 × 150.00 − 0.58 × 100.00) + (2/20) × −4.00 = 4.10"


def test_expectancy_arithmetic_flags_rounded_inputs():
    m = metrics(avg_win=D(1000) / D(3), net=D(-308) - 6 * D(150) + 6 * D(1000) / D(3))
    c = by_id(target_candidates(m, []))["expectancy"]
    assert "333.333333333" in c.arithmetic
    assert c.arithmetic.endswith("(inputs rounded to 9 dp)")
    assert "-" not in c.arithmetic.replace("break-even", "")


def test_expectancy_target_no_scratches():
    m = metrics(n=18, n_scratches=0, net=D(-300), expectancy=D(-300) / D(18))
    c = by_id(target_candidates(m, []))["expectancy"]
    assert c.target == D("5.00")  # 0.42*150 - 0.58*100


def test_expectancy_identity_at_actual_win_rate():
    """Plugging the trader's own win rate back in reproduces expectancy to the cent."""
    nets = ["137.13", "212.40", "88.05", "-91.47", "-60.25", "-133.10", "-75.00",
            "151.90", "-42.42", "-99.99", "63.33", "-120.01"]
    ds = [dec(i, n) for i, n in enumerate(nets)]
    ds += [dec(100, "-3.62", gross="1.00", costs="4.62"), dec(101, "-1.25", gross="-0.50", costs="0.75"),
           dec(102, "-0.10", gross="0.40", costs="0.50")]
    m = core_metrics(ds)
    assert m.n_scratches == 3 and m.n_wins == 5 and m.n_losses == 7  # win rate 5/12, non-terminating
    assert expectancy_at_win_rate(m, m.win_rate) == m.expectancy.quantize(D("0.01"))


def test_trades_per_day_picks_best_qualifying_cap():
    sims = [
        sim_result(CapPerDay(n=1), "500", "too_early"),   # not qualifying
        sim_result(CapPerDay(n=4), "200", "strong"),
        sim_result(CapPerDay(n=3), "300", "worth_testing"),
        sim_result(CapPerDay(n=2), "300", "strong"),      # ties n=3 -> smaller n wins
        sim_result(CapPerDay(n=5), "900", "none"),
        sim_result(Cooldown(minutes=5), "1000", "strong"),  # other kind
    ]
    c = by_id(target_candidates(metrics(), sims))["trades_per_day"]
    assert c.target == D(2)
    assert c.baseline == D(5)
    assert c.inputs["delta"] == "sim.cap_per_day.2.delta"
    assert c.inputs["n"] == "sim.cap_per_day.2.rule.n"
    assert c.inputs["label"] == "sim.cap_per_day.2.confidence.label"
    assert c.arithmetic == "best strong daily cap: 2 trades/day (simulated net change 300.00)"


def test_trades_per_day_arithmetic_uses_unicode_minus():
    sims = [sim_result(CapPerDay(n=3), "-12.5", "strong")]
    c = by_id(target_candidates(metrics(), sims))["trades_per_day"]
    assert c.arithmetic.endswith("(simulated net change −12.50)")


def test_order_win_rate_trades_per_day_expectancy():
    sims = [sim_result(CapPerDay(n=3), "100", "strong")]
    ids = [c.metric_id for c in target_candidates(metrics(), sims)]
    assert ids == ["win_rate", "trades_per_day", "expectancy"]


def test_none_inputs_omitted():
    # no break-even (no losses or no wins): no win-rate target, so no expectancy target
    m = metrics(breakeven_wr=None, avg_loss=None)
    assert target_candidates(m, []) == []
    # break-even known but avg_win missing -> expectancy omitted, win rate kept
    m2 = metrics(avg_win=None)
    assert [c.metric_id for c in target_candidates(m2, [])] == ["win_rate"]
    # no qualifying cap -> no trades_per_day
    sims = [sim_result(CapPerDay(n=2), "100", "too_early")]
    assert "trades_per_day" not in by_id(target_candidates(metrics(), sims))


def test_all_decimal():
    sims = [sim_result(CapPerDay(n=3), "100", "strong")]
    for c in target_candidates(metrics(), sims):
        assert isinstance(c.target, D)
        assert c.baseline is None or isinstance(c.baseline, D)


def test_trades_per_day_inputs_use_the_shared_sim_ref(monkeypatch):
    # targets.py and result.py must name a sim the same way: both go through ids.sim_ref
    monkeypatch.setattr(targets, "sim_ref", lambda rule: f"sim.SHARED_{rule.kind}")
    c = by_id(target_candidates(metrics(), [sim_result(CapPerDay(n=3), "100", "strong")]))
    assert c["trades_per_day"].inputs["delta"] == "sim.SHARED_cap_per_day.delta"
    assert c["trades_per_day"].inputs["n"] == "sim.SHARED_cap_per_day.rule.n"
