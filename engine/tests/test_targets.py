from datetime import date, datetime, timedelta
from decimal import Decimal as D

from coach_engine.metrics import CoreMetrics, core_metrics
from coach_engine.models import Decision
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
    c = by_id(target_candidates(metrics(breakeven_wr=D("0.314")), []))["win_rate"]
    assert c.target == D("0.33")
    assert c.baseline == D(6) / D(18)
    assert c.inputs["breakeven_wr"] == "core.breakeven_wr"
    assert "31.40" in c.arithmetic and "0.33" in c.arithmetic


def test_winrate_target_ceiling_edges():
    def t(be):
        return by_id(target_candidates(metrics(breakeven_wr=D(be)), []))["win_rate"].target
    assert t("0.315") == D("0.33")  # 33.0 exactly -> 33
    assert t("0.305") == D("0.32")  # 32.0 exactly -> 32, not 33
    assert t("0.30500001") == D("0.33")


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
    assert "4.10" in c.arithmetic and "2/20" in c.arithmetic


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
