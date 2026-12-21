"""The trader's own risk plan (risk.py): dollar risk per trade, stated points, reward in R."""
import json
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from coach_engine.cli import main
from coach_engine.coach.resolve import format_value, load_resolved, resolve, risk_section
from coach_engine.coach.schema import DraftReport
from coach_engine.cycle import decisions, progress
from coach_engine.models import AccountInfo, Fill
from coach_engine.result import EngineResult, Field, analyze
from coach_engine.risk import ticks
from coach_engine.segments import RBasis, r_multiple
from coach_engine.simulate import DailyStop
from coach_engine.tracking import Plan
from test_true_r import _history, _stops_for, stop
from test_true_r import T0

D = Decimal
ACCOUNT = "RISK-0001"


def trades(rows, symbol="ES 03-26", commission="0"):
    """One long per (points, contracts), three a day."""
    out = []
    for i, (pts, qty) in enumerate(rows):
        at = T0 + timedelta(days=(i // 3) + 2 * (i // 15), minutes=20 * (i % 3))
        for side, price, ts in (("B", D(5000), at), ("S", 5000 + D(str(pts)), at + timedelta(minutes=5))):
            root = symbol.split()[0]
            out.append(Fill(account=ACCOUNT, symbol=symbol, root=root, expiry="2026-03", side=side, qty=qty,
                            price=price, ts=ts, commission=D(commission) * qty))
    return out


def run(rows, symbol="ES 03-26", commission="0", **kw):
    return analyze(trades(rows, symbol, commission), {}, **kw)


@pytest.mark.parametrize("contracts,points", [(1, "4"), (2, "2"), (3, "1.25"), (4, "1"), (20, "0")])
def test_200_dollars_in_points_on_es(contracts, points):
    # the founder's example: $200 is 4 points on 1 ES, 2 points on 2; never above the plan
    assert ticks(D(200), "ES", contracts) == D(points)


def test_dollar_risk_is_1r_at_any_size():
    # -4 pts on 1 ES and -2 pts on 2 ES are both -$200; +8 on 1 and +4 on 2 both +$400
    r = run([(-4, 1), (-2, 2), (8, 1), (4, 2)], risk_per_trade_usd=D(200), reward_r=D(2))
    k = r.risk
    assert (r.meta.r_usd, r.meta.r_source) == (D(200), "risk_per_trade")
    assert (k.basis, k.risk_usd, k.reward_r, k.target_usd) == ("usd", 200, 2, 400)
    assert (k.avg_loss_r, k.avg_win_r, k.net_r, k.expectancy_r, k.worst_r) == (-1, 2, 2, D("0.5"), -1)
    assert (k.n_at_target, k.n_wins, k.n_over_risk, k.n_losses) == (2, 2, 0, 2)
    assert k.target_breakeven_wr == Fraction(1, 3) or abs(k.target_breakeven_wr - D(1) / 3) < D("1e-20")
    assert [(s.root, s.contracts, s.stop_pts, s.risk_usd, s.target_pts, s.n) for s in k.sizes] == [
        ("ES", 1, 4, 200, 8, 2), ("ES", 2, 2, 200, 4, 2)]


def test_points_basis_keeps_the_stop_and_scales_the_dollars():
    r = run([(-4, 1), (-4, 2), (12, 1), (4, 2)], stated_stop_pts={"ES": D(4)}, reward_r=D(3))
    k = r.risk
    assert (k.basis, k.stop_pts, k.target_pts, k.risk_usd, k.target_usd) == ("points", 4, 12, None, None)
    assert (k.avg_loss_r, k.avg_win_r) == (-1, 2)
    assert k.n_at_target == 1  # +3R did, +1R did not
    assert [(s.contracts, s.stop_pts, s.risk_usd, s.target_pts) for s in k.sizes] == [
        (1, 4, 200, 12), (2, 4, 400, 12)]


@pytest.mark.parametrize("target,reached", [("1", 4), ("2", 3), ("3", 2), ("4", 1), ("5", 0), ("1.5", 3)])
def test_each_trader_is_measured_at_their_own_multiple(target, reached):
    r = run([(4, 1), (8, 1), (12, 1), (16, 1), (-4, 1)], risk_per_trade_usd=D(200), reward_r=D(target))
    assert (r.risk.n_at_target, r.risk.n_wins) == (reached, 4)


def test_target_and_overrun_use_gross_with_slippage_room():
    # costs push a full 2R win to 1.98R net, and a tick of slippage a stop to -1.06R: both on plan
    r = run([(8, 1), ("7.5", 1), (-4, 1), ("-4.25", 1), (-5, 1)], commission="2",
            risk_per_trade_usd=D(200), reward_r=D(2))
    assert r.risk.n_at_target == 1  # 7.5 pts is 1.875R
    assert r.risk.n_over_risk == 1  # -5 pts is -1.25R
    assert r.risk.avg_win_r == D("1.9175")  # net of costs


def test_dollars_win_over_points_and_order_stops():
    fills, entries = _history(n_days=5)
    r = analyze(fills, {}, risk_per_trade_usd=D(20), stated_stop_pts={"MES": D(3)}, orders=_stops_for(entries, 15))
    assert r.meta.r_source == "risk_per_trade" and r.meta.stated_stop_pts is None
    assert (r.meta.r["MES"].n_matched, r.meta.r["MES"].n_trades) == (15, 15)
    assert (r.risk.n_stops, r.risk.n_stops_over_risk) == (15, 0)  # 2 pts x $5 = $10 stops


def test_order_stops_wider_than_the_plan_are_counted():
    fills, entries = _history(n_days=5)
    wide = [stop("S", D(4994) if i < 4 else D(4996), t + timedelta(seconds=1)) for i, t in enumerate(entries)]
    r = analyze(fills, {}, risk_per_trade_usd=D(20), orders=wide)
    assert (r.risk.n_stops, r.risk.n_stops_over_risk) == (15, 4)  # $30 on four, $20 on the rest


def test_a_trade_copied_across_accounts_is_one_decision():
    fills, entries = _history(n_days=5)
    accts = ["COPY-A", "COPY-B", "COPY-C"]
    copies = [f.model_copy(update={"account": a}) for a in accts for f in fills]
    wide = [stop("S", D(4994), t + timedelta(seconds=1)).model_copy(update={"account": a})
            for a in accts for t in entries]
    k = analyze(copies, {}, risk_per_trade_usd=D(20), orders=wide).risk
    assert (k.n, k.n_stops, k.n_stops_over_risk, k.sizes[0].n) == (15, 15, 15, 15)


def test_sizes_leave_out_copies_of_different_sizes():
    one, three = trades([(8, 1), (-4, 1)]), trades([(8, 3), (-4, 3)])
    fills = one + [f.model_copy(update={"account": "RISK-0002"}) for f in three]
    assert analyze(fills, {}, risk_per_trade_usd=D(200)).risk.sizes == []  # not "2 ES", which nobody traded


@pytest.mark.parametrize("value,text", [("200", "$200"), ("187.5", "$187.50"), ("25.00", "$25"), ("1200", "$1,200")])
def test_amounts_show_the_traders_own_number(value, text):
    assert format_value(Field(value=D(value), kind="amount")) == text


def test_reward_alone_is_measured_in_the_records_1r():
    r = run([(-4, 1), (8, 1), (4, 1)], reward_r=D(2))
    assert (r.risk.basis, r.meta.r_source) == ("record", "median_loss")
    assert (r.risk.n_at_target, r.risk.n_over_risk, r.risk.sizes) == (1, None, [])


def test_points_for_some_roots_measure_those_only():
    fills = trades([(-4, 1), (8, 1)]) + trades([(-100, 1)], symbol="NQ 03-26")
    r = analyze(fills, {}, stated_stop_pts={"ES": D(4)}, reward_r=D(2))
    assert r.risk.n == 2 and {s.root for s in r.risk.sizes} == {"ES"}


def test_no_plan_leaves_no_trace():
    r = run([(-4, 1), (8, 1)])
    assert r.risk is None and '"risk"' not in r.to_json() and "risk" not in r.llm_view()


@pytest.mark.parametrize("kw", [{"risk_per_trade_usd": D(0)}, {"risk_per_trade_usd": D(-5)}, {"reward_r": D(0)},
                                {"reward_r": D("NaN")}])
def test_bad_values_raise(kw):
    with pytest.raises(ValueError, match="positive"):
        run([(-4, 1)], **kw)


def test_r_is_exact_at_odd_sizes():
    # 200 / 3 has no exact Decimal; three contracts losing $200 must be exactly -1R
    fills = trades([(-4, 3)])
    d = decisions(fills, {})[0]
    assert r_multiple(d.model_copy(update={"net_usd": D(-200)}), RBasis({"ES": D(200)}, per_trade=D(200))) == -1


def test_daily_stop_and_tracking_count_the_whole_position():
    # -2 pts on 2 ES is -1R under $200 a trade: the stop at 1R ends the day after the first trade
    rows = [(-2, 2), (1, 1), (1, 1)] * 10
    r = run(rows, risk_per_trade_usd=D(200))
    assert {s.ref: s for s in r.sims}["sim.daily_stop.1"].n_affected == 20
    fills = trades(rows)
    plan = Plan(rules=[DailyStop(r_multiple=D(1))], targets=[], adopted_at=fills[0].ts - timedelta(days=1))
    kept = progress(fills, {ACCOUNT: AccountInfo(account=ACCOUNT, kind="live")}, plan, r).per_rule[0]
    assert (kept.decisions_kept, kept.decisions_total) == (10, 30)


def test_new_trader_gets_the_daily_stop_from_dollars():
    r = run([(-4, 1), (8, 1)], risk_per_trade_usd=D(200))
    assert "starter.daily_stop.2" in [s.ref for s in r.starter]
    assert not any("no daily stop" in w.message for w in r.warnings)


def test_registry_and_round_trip():
    r = run([(-4, 1), (-2, 2), (8, 1)], risk_per_trade_usd=D(200), reward_r=D(2))
    f = r.registry.fields
    assert f["risk.risk_usd"] == Field(value=D(200), kind="amount") and format_value(f["risk.risk_usd"]) == "$200"
    assert format_value(f["risk.size.ES.2.stop_pts"]) == "2.00 pt"
    again = EngineResult.model_validate_json(r.to_json())
    assert again.risk == r.risk and again.registry == r.registry
    assert r.llm_view()["risk"]["sizes"][0]["root"] == "ES"


def test_resolved_report_carries_the_section():
    r = run([(-4, 1), (-6, 1), (8, 1), (4, 1)], risk_per_trade_usd=D(200), reward_r=D(2))
    draft = DraftReport(headline="Your net is {core.net} at {risk.risk_usd} a trade.", where_you_stand=["core.net"],
                        findings=[], playbook=[], next_100=[], not_sure_yet=[])
    out = resolve(draft, r)
    assert out.headline == "Your net is +$100 at $200 a trade."
    shown = {s.field_id: s.display for s in [*out.risk.plan, *out.risk.results]}
    assert shown["risk.reward_r"] == "2.00R" and shown["risk.target_usd"] == "$400"
    assert shown["risk.n_at_target"] == "1 of 2 (50.0%)" and shown["risk.n_over_risk"] == "1 of 2 (50.0%)"
    assert out.risk.sizes[0].model_dump() == {"root": "ES", "contracts": "1", "stop": "4.00 pt", "risk": "$200",
                                              "target": "8.00 pt", "n": "4"}
    tiny = risk_section(run([(-4, 1), (8, 1)], risk_per_trade_usd=D(10), reward_r=D(2))).sizes[0]
    assert (tiny.stop, tiny.risk, tiny.target) == ("Under a tick", "$0", None)
    assert load_resolved(out.model_dump_json()) == out
    bare = resolve(draft.model_copy(update={"headline": "{core.net}"}), run([(-4, 1), (8, 1)]))
    assert bare.risk is None and "risk" not in bare.model_dump()
    assert risk_section(run([(8, 1), (-4, 1)], reward_r=D(2))).basis == "record"


def test_prompt_explains_the_plan_and_forbids_advising_another():
    from coach_engine.coach import starter
    system = (Path(starter.__file__).parent / "prompts" / "system.md").read_text()
    assert "risk_per_trade" in system and "never say another multiple" in system


def test_cli_flags(tmp_path, capsys):
    csv = Path(__file__).parent / "fixtures" / "tradovate_sample.csv"
    args = ["analyze", str(csv), "--platform", "tradovate"]
    assert main([*args, "--risk-usd", "50", "--reward-r", "3"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert (data["risk"]["risk_usd"], data["risk"]["reward_r"]) == ("50", "3")
    assert main([*args, "--risk-usd", "0"]) == 1 and "above 0" in capsys.readouterr().err
    assert main([*args, "--reward-r", "x"]) == 1 and "not a number" in capsys.readouterr().err
