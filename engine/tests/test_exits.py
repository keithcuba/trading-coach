"""Exit classification and the exit_at_plan process rule (founder ruling: time held
follows the stop loss and the profit target, never a clock). Synthetic data only:
the Tradovate-shaped fixtures exits_tradovate_*.csv are made up."""

import json
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest

from coach_engine.cli import main
from coach_engine.coach.checker import check
from coach_engine.coach.resolve import rule_text
from coach_engine.coach.schema import DraftReport
from coach_engine.contracts import parse_symbol
from coach_engine.cycle import _kept, progress, progress_view
from coach_engine.decisions import group_decisions
from coach_engine.exits import FLATTEN_WINDOW, classify_exits, exit_stats
from coach_engine.models import AccountInfo, Fill, Order
from coach_engine.parsers.orders import OrderColumnMap, parse_orders
from coach_engine.parsers.tradovate import TradovateParser
from coach_engine.reconstruct import build_trades
from coach_engine.result import EngineResult, analyze
from coach_engine.simulate import ExitAtPlan, apply_rule
from coach_engine.timeutil import ET
from coach_engine.tracking import Plan, register_tracking, track

FIX = Path(__file__).parent / "fixtures"
ACCT = "ALPHA-ACCT-55821"
COPY = "BRAVO-ACCT-90417"
T0 = datetime(2026, 3, 2, 9, 35, tzinfo=ET)
EARLY = datetime(2026, 1, 1, tzinfo=ET)


def fill(side, qty, price, ts, *, acct=ACCT, oid=None, symbol="MES 03-26") -> Fill:
    root, expiry = parse_symbol(symbol)
    return Fill(account=acct, symbol=symbol, root=root, expiry=expiry, side=side, qty=qty,
                price=D(str(price)), ts=ts, commission=D("0.62") * qty, order_id=oid)


def order(side, type_, placed, *, acct=ACCT, oid=None, stop=None, filled=None, cancelled=None,
          status="filled", symbol="MES 03-26") -> Order:
    root, expiry = parse_symbol(symbol)
    return Order(account=acct, symbol=symbol, root=root, expiry=expiry, side=side, type=type_,
                 stop_price=D(str(stop)) if stop is not None else None, status=status,
                 placed_ts=placed, filled_ts=filled, cancelled_ts=cancelled, order_id=oid)


def s(n):
    return timedelta(seconds=n)


def classify(fills, orders):
    trades, open_pos = build_trades(fills, {})
    assert not open_pos
    return classify_exits(trades, fills, orders)


# --- the Tradovate-shaped fixture ----------------------------------------------

@pytest.fixture(scope="module")
def fx():
    fills = TradovateParser().parse(FIX / "exits_tradovate_fills.csv", "UTC").fills
    cmap = OrderColumnMap(**json.loads((FIX / "exits_tradovate_orders_map.json").read_text()))
    orders = parse_orders(FIX / "exits_tradovate_orders.csv", cmap, None)
    assert not orders.unreadable_rows
    return fills, orders.orders


def test_fixture_trades_classified(fx):
    fills, orders = fx
    trades = classify(fills, orders)
    # T1 bracket target, T2 stop, T3 market flatten, T4 target + market (partial), T5 flatten
    # limit placed 2 s before its fill, T6 target limit resting 4 min
    assert [t.exit_kind for t in trades] == ["plan", "plan", "manual", "mixed", "manual", "plan"]
    assert [t.exit_plan_share for t in trades] == [D(1), D(1), D(0), D("0.5"), D(0), D(1)]


def test_fixture_exit_fields(fx):
    fills, orders = fx
    r = analyze(fills, {}, orders=orders)
    f = r.registry.fields
    assert r.exits is not None
    want = {
        "exits.n_classified": 6, "exits.n_unclassified": 0, "exits.n_plan": 3, "exits.n_manual": 2,
        "exits.n_mixed": 1, "exits.plan.n": 3, "exits.manual.n": 3,
        "exits.short_hold.n": 2, "exits.short_hold.n_manual": 1,
    }
    for fid, v in want.items():
        assert f[fid].value == v and f[fid].kind == "count", fid
    assert (f["exits.plan_share"].value, f["exits.plan_share"].kind) == (D("0.5"), "pct")
    assert f["exits.manual_share"].value == D("0.5")
    assert f["exits.short_hold.manual_share"].value == D("0.5")
    assert f["exits.plan.net"].kind == "usd" and f["exits.manual.win_rate"].kind == "pct"
    # observed nets only: plan + manual is the whole net, no counterfactual field anywhere
    assert f["exits.plan.net"].value + f["exits.manual.net"].value == r.core.net
    assert not any(k.startswith("exits.") and ("saved" in k or "would" in k or "delta" in k) for k in f)
    # exit_at_plan is offered as a process rule, not a sim
    assert [p.ref for p in r.process] == ["process.exit_at_plan"]
    assert f["process.exit_at_plan.rule.kind"].value == "exit_at_plan"
    assert not any(x.ref.startswith("sim.exit_at_plan") for x in r.sims)
    assert not any("exit classification" in w.message for w in r.warnings)
    view = r.llm_view()  # privacy check passes with the new sections
    assert view["exits"]["n_plan"] == 3 and view["process"][0]["rule"]["kind"] == "exit_at_plan"
    assert "DEMO-EXIT-48213" not in json.dumps(view)
    # round trip
    again = EngineResult.model_validate_json(r.to_json())
    assert again.exits == r.exits and again.process == r.process


def test_cli_with_orders_writes_exits(tmp_path):
    out = tmp_path / "r.json"
    assert main(["analyze", str(FIX / "exits_tradovate_fills.csv"), "--platform", "tradovate",
                 "--orders", str(FIX / "exits_tradovate_orders.csv"),
                 "--orders-map", str(FIX / "exits_tradovate_orders_map.json"), "-o", str(out)]) == 0
    data = json.loads(out.read_text())
    assert data["exits"]["n_classified"] == 6
    assert data["process"][0]["ref"] == "process.exit_at_plan"


def test_no_orders_no_exit_sections(fx):
    fills, _ = fx
    r = analyze(fills, {})
    assert r.exits is None and r.process == []
    dumped = json.loads(r.to_json())
    assert "exits" not in dumped and "process" not in dumped
    assert "exits" not in r.llm_view() and "process" not in r.llm_view()
    assert not any(k.startswith(("exits.", "process.")) for k in r.registry.fields)


def test_all_plan_exits_offer_no_rule(fx):
    fills, orders = fx
    # keep T1, T2 and T6 only (all plan)
    trades, _ = build_trades(fills, {})
    keep = {trades[i].entry_ts for i in (0, 1, 5)}
    mine = [f for f in fills if any(abs(f.ts - e) < timedelta(minutes=7) and f.ts >= e for e in keep)]
    r = analyze(mine, {}, orders=orders)
    assert r.exits is not None and r.exits.n_plan == r.exits.n_classified == 3
    assert r.process == []


# --- classification rules --------------------------------------------------------

def test_stop_fill_by_order_id():
    fills = [fill("B", 1, 5000, T0, oid="1"), fill("S", 1, 4996, T0 + s(90), oid="2")]
    orders = [order("B", "market", T0, oid="1", filled=T0),
              order("S", "stop", T0, oid="2", stop=4996, filled=T0 + s(90))]
    (t,) = classify(fills, orders)
    assert t.exit_kind == "plan"


def test_stop_trailed_into_profit_is_still_the_stop():
    # a modify chain: the stop moved up twice; the row in force at the fill is a stop
    fills = [fill("B", 1, 5000, T0, oid="1"), fill("S", 1, 5003, T0 + s(300), oid="2")]
    orders = [order("S", "stop", T0, oid="2", stop=4996, status="other"),
              order("S", "stop", T0 + s(60), oid="2", stop=5000, status="other"),
              order("S", "stop", T0 + s(120), oid="2", stop=5003, filled=T0 + s(300))]
    (t,) = classify(fills, orders)
    assert t.exit_kind == "plan"


def test_limit_target_modified_keeps_its_first_placed_time():
    # target placed with the entry, dragged closer 1 s before it filled: still the target
    fills = [fill("B", 1, 5000, T0, oid="1"), fill("S", 1, 5004, T0 + s(200), oid="3")]
    orders = [order("S", "limit", T0, oid="3", status="other"),
              order("S", "limit", T0 + s(199), oid="3", filled=T0 + s(200))]
    (t,) = classify(fills, orders)
    assert t.exit_kind == "plan"


def test_flatten_limit_and_market_are_manual():
    lim = [fill("B", 1, 5000, T0, oid="1"), fill("S", 1, 5002, T0 + s(100), oid="4")]
    placed = T0 + s(100) - FLATTEN_WINDOW + s(1)
    (t,) = classify(lim, [order("S", "limit", placed, oid="4", filled=T0 + s(100))])
    assert t.exit_kind == "manual"
    # placed a little earlier than the flatten window: a resting target
    (t,) = classify(lim, [order("S", "limit", T0 + s(100) - FLATTEN_WINDOW, oid="4", filled=T0 + s(100))])
    assert t.exit_kind == "plan"
    mkt = [fill("B", 1, 5000, T0, oid="1"), fill("S", 1, 5002, T0 + s(100), oid="5")]
    (t,) = classify(mkt, [order("S", "market", T0 + s(100), oid="5", filled=T0 + s(100))])
    assert t.exit_kind == "manual"


def test_short_bracket_target_hit_in_seconds_is_plan():
    # a bracket target placed with the entry counts however fast it fills
    fills = [fill("S", 1, 5000, T0, oid="1"), fill("B", 1, 4998, T0 + s(3), oid="6")]
    (t,) = classify(fills, [order("B", "limit", T0 - s(0.2), oid="6", filled=T0 + s(3))])
    assert t.exit_kind == "plan"


def test_losing_side_limit_is_manual():
    fills = [fill("B", 1, 5000, T0, oid="1"), fill("S", 1, 4999, T0 + s(300), oid="7")]
    (t,) = classify(fills, [order("S", "limit", T0, oid="7", filled=T0 + s(300))])
    assert t.exit_kind == "manual"


def test_fallback_by_time_without_order_id():
    fills = [fill("B", 1, 5000, T0), fill("S", 1, 4996, T0 + s(90))]
    orders = [order("S", "stop", T0, stop=4996, filled=T0 + s(91)),  # stamped a second later
              order("S", "stop", T0, stop=4990, filled=T0 + s(95)),  # too far
              order("B", "market", T0, filled=T0 + s(90))]  # wrong side
    (t,) = classify(fills, orders)
    assert t.exit_kind == "plan"


def test_fallback_tie_between_types_is_unclassified():
    fills = [fill("B", 1, 5000, T0), fill("S", 1, 5004, T0 + s(90))]
    orders = [order("S", "limit", T0, filled=T0 + s(90)), order("S", "market", T0 + s(90), filled=T0 + s(90))]
    (t,) = classify(fills, orders)
    assert t.exit_kind is None and t.exit_plan_share is None


def test_unlinked_exit_is_unclassified_and_warned():
    fills = [fill("B", 1, 5000, T0, oid="1"), fill("S", 1, 4996, T0 + s(90), oid="99"),
             fill("B", 1, 5000, T0 + s(600), oid="2"), fill("S", 1, 4996, T0 + s(700), oid="3")]
    orders = [order("S", "stop", T0 + s(600), oid="3", stop=4996, filled=T0 + s(700))]
    r = analyze(fills, {}, orders=orders)
    assert r.exits is not None and (r.exits.n_classified, r.exits.n_unclassified) == (1, 1)
    assert any(w.message.startswith("exit classification: the exit of 1 of 2") for w in r.warnings)
    r = analyze(fills, {}, orders=[])
    assert r.exits is None
    assert any(w.message.startswith("exit classification: no trade's exit") for w in r.warnings)


def test_partial_exits_quantity_weighted():
    fills = [fill("B", 3, 5000, T0, oid="1"),
             fill("S", 1, 5004, T0 + s(60), oid="t"), fill("S", 2, 4996, T0 + s(120), oid="m")]
    orders = [order("S", "limit", T0, oid="t", filled=T0 + s(60)),
              order("S", "market", T0 + s(120), oid="m", filled=T0 + s(120))]
    (t,) = classify(fills, orders)
    assert (t.exit_kind, t.exit_plan_share) == ("mixed", D(1) / D(3))


def test_flip_fill_counts_only_its_closing_part():
    # long 1, then a market sell of 2 flips to short 1, which a stop closes
    fills = [fill("B", 1, 5000, T0, oid="1"), fill("S", 2, 5002, T0 + s(60), oid="2"),
             fill("B", 1, 5005, T0 + s(200), oid="3")]
    orders = [order("S", "market", T0 + s(60), oid="2", filled=T0 + s(60)),
              order("B", "stop", T0 + s(61), oid="3", stop=5005, filled=T0 + s(200))]
    a, b = classify(fills, orders)
    assert (a.exit_kind, b.exit_kind) == ("manual", "plan")


def test_copied_decision_mixed_across_accounts():
    fills = [fill("B", 1, 5000, T0, oid="1"), fill("S", 1, 5004, T0 + s(60), oid="2"),
             fill("B", 1, 5000, T0 + s(1), acct=COPY, oid="3"),
             fill("S", 1, 5003, T0 + s(61), acct=COPY, oid="4")]
    orders = [order("S", "limit", T0, oid="2", filled=T0 + s(60)),
              order("S", "market", T0 + s(61), acct=COPY, oid="4", filled=T0 + s(61))]
    trades = classify(fills, orders)
    (d,) = group_decisions(trades, {})
    assert d.exit_kind == "mixed"
    st = exit_stats([d])
    assert (st["n_mixed"], st["manual_share"]) == (1, D(1))


# --- the rule ---------------------------------------------------------------------

def test_rule_text_and_not_simulated():
    rule = ExitAtPlan()
    assert rule.id == "exit_at_plan"
    assert rule_text(rule) == "Exit only at your stop or your target"
    with pytest.raises(ValueError, match="process rule"):
        apply_rule([], rule, {})


def _day_history(n_days=12):
    """Per day: a target exit, then a manual flatten on odd days (2 trades a day)."""
    fills, orders, oid = [], [], 0
    days = [T0 + timedelta(days=k) for k in range(n_days * 2) if (T0 + timedelta(days=k)).weekday() < 5]
    for d, start in enumerate(days[:n_days]):
        for j, manual in enumerate((False, d % 2 == 1)):
            t = start + timedelta(minutes=30 * j)
            oid += 2
            fills += [fill("B", 1, 5000, t, oid=str(oid)),
                      fill("S", 1, 5004 if not manual else 4998, t + s(120), oid=str(oid + 1))]
            orders.append(order("S", "market" if manual else "limit", t + s(120) if manual else t,
                                oid=str(oid + 1), filled=t + s(120)))
    return fills, orders


def test_tracking_adherence_per_day():
    fills, orders = _day_history()
    from coach_engine.cycle import decisions
    ds = decisions(fills, {}, orders=orders)
    tr = track(ds, Plan(rules=[ExitAtPlan()], targets=[], adopted_at=EARLY))
    (a,) = tr.per_rule
    assert a.scope == "decision"
    assert (a.decisions_kept, a.decisions_total, a.decisions_unmeasured) == (18, 24, 0)
    assert (a.days_kept, a.days_total) == (6, 12)
    # cycle.py's day blocks: one block per trading day, unmeasured left out
    blocks = _kept(ExitAtPlan(), ds, None)
    assert len(blocks) == 12 and [len(b) for b in blocks] == [2] * 12
    # without orders every decision is unmeasured
    plain = decisions(fills, {})
    (u,) = track(plain, Plan(rules=[ExitAtPlan()], targets=[], adopted_at=EARLY)).per_rule
    assert (u.decisions_kept, u.decisions_unmeasured, u.days_unmeasured) == (0, 24, 12)
    assert _kept(ExitAtPlan(), plain, None) == [[] for _ in range(12)]


def test_progress_and_registry_with_orders():
    fills, orders = _day_history()
    plan = Plan(rules=[ExitAtPlan()], targets=[], adopted_at=EARLY)
    r = analyze(fills, {}, orders=orders)
    tr = progress(fills, {}, plan, r, orders=orders)
    view = progress_view(tr)
    assert view.rules[0].rule_text == "Exit only at your stop or your target"
    assert view.rules[0].decisions_kept == "18"
    register_tracking(r, tr)
    assert r.registry.fields["track.rule.1.decisions_kept"].value == 18


# --- the checker ------------------------------------------------------------------

def _draft(result: EngineResult, why: str, based_on=("process.exit_at_plan",), headline=None) -> DraftReport:
    return DraftReport.model_validate({
        "headline": headline or "Over {core.n} trades your net was {core.net}.",
        "where_you_stand": ["core.net"],
        "findings": [], "next_100": [], "not_sure_yet": [],
        "playbook": [{"rule": {"kind": "exit_at_plan"}, "why": why, "based_on": list(based_on)}],
    })


GOOD_WHY = ("Of your {exits.n_classified} classified trades, {exits.n_plan} ended at your stop or your "
            "target and {exits.n_manual} were closed by hand. Keep every exit at the plan.")


def _codes(vs):
    return {v.code for v in vs}


def test_checker_accepts_offered_process_rule(fx):
    fills, orders = fx
    r = analyze(fills, {}, orders=orders)
    vs = check(_draft(r, GOOD_WHY), r)
    assert not _codes(vs) & {"rule_not_simulated", "rule_sim_not_cited", "unknown_ref",
                             "process_rule_priced", "rule_sim_mismatch"}, vs


def test_checker_refuses_process_rule_not_offered(fx):
    fills, _ = fx
    r = analyze(fills, {})
    vs = check(_draft(r, "Keep every exit at the plan."), r)
    assert "unknown_ref" in _codes(vs) and "rule_not_simulated" in _codes(vs)


def test_checker_refuses_pricing_a_process_rule(fx):
    fills, orders = fx
    r = analyze(fills, {}, orders=orders)
    vs = check(_draft(r, "Exiting at the plan would have saved you {exits.manual.net}."), r)
    assert "process_rule_priced" in _codes(vs)


def test_process_rule_is_not_evidence_for_edge_talk(fx):
    fills, orders = fx
    r = analyze(fills, {}, orders=orders)
    assert not r.findings and not any(x.confidence.label in ("strong", "worth_testing") for x in r.sims)
    vs = check(_draft(r, GOOD_WHY, headline="Your edge shows when you keep the plan, over {core.n} trades."), r)
    assert "edge_without_evidence" in _codes(vs)
