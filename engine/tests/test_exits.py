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
from coach_engine.models import Fill, Order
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


def test_limit_target_dragged_inside_the_flatten_window_is_manual():
    # target placed with the entry, modified 1 s before it filled: dragged to the market
    fills = [fill("B", 1, 5000, T0, oid="1"), fill("S", 1, 5004, T0 + s(200), oid="3")]
    orders = [order("S", "limit", T0, oid="3", status="other"),
              order("S", "limit", T0 + s(199), oid="3", filled=T0 + s(200))]
    (t,) = classify(fills, orders)
    assert t.exit_kind == "manual"
    # modified earlier than the window: still the resting target
    orders = [order("S", "limit", T0, oid="3", status="other"),
              order("S", "limit", T0 + s(200) - FLATTEN_WINDOW, oid="3", filled=T0 + s(200))]
    (t,) = classify(fills, orders)
    assert t.exit_kind == "plan"


def _stop_chain(prices_at, *, type_="stop", fill_at=300, fill_price=None):
    """A long from 5000 whose sell stop (order id "2") is modified at the given
    (seconds, price) steps, the last one filling at fill_at."""
    last = prices_at[-1][1]
    fills = [fill("B", 1, 5000, T0, oid="1"),
             fill("S", 1, fill_price if fill_price is not None else last, T0 + s(fill_at), oid="2")]
    orders = [order("S", type_, T0 + s(at), oid="2", stop=p, status="other") for at, p in prices_at[:-1]]
    at, p = prices_at[-1]
    orders.append(order("S", type_, T0 + s(at), oid="2", stop=p, filled=T0 + s(fill_at)))
    return fills, orders


def test_stop_dragged_to_the_market_inside_the_window_is_manual():
    # stop at 4996 from the entry, dragged up to 5003 one second before it filled
    fills, orders = _stop_chain([(0, 4996), (299, 5003)])
    (t,) = classify(fills, orders)
    assert t.exit_kind == "manual"
    # the same single move made before the window: a stop moved and then hit
    fills, orders = _stop_chain([(0, 4996), (300 - FLATTEN_WINDOW.total_seconds(), 5003)])
    (t,) = classify(fills, orders)
    assert t.exit_kind == "plan"


def test_stop_modified_without_a_price_change_stays_the_stop():
    fills, orders = _stop_chain([(0, 4996), (299, 4996)], fill_price=4996)
    (t,) = classify(fills, orders)
    assert t.exit_kind == "plan"


def test_trailing_stop_updated_inside_the_window_is_the_stop():
    fills, orders = _stop_chain([(0, 4996), (120, 4999), (299, 5002)], type_="trailing_stop")
    (t,) = classify(fills, orders)
    assert t.exit_kind == "plan"


def test_stop_trail_step_inside_the_window_is_the_stop():
    # trailed up before the window, then one more protective step just before the fill
    fills, orders = _stop_chain([(0, 4996), (120, 4999), (299, 5002)])
    (t,) = classify(fills, orders)
    assert t.exit_kind == "plan"
    # a late move away from the market (widened) is not a trail step
    fills, orders = _stop_chain([(0, 4996), (120, 4999), (299, 4995)], fill_price=4995)
    (t,) = classify(fills, orders)
    assert t.exit_kind == "manual"


def _without_fill_ids(fills):
    return [f.model_copy(update={"order_id": None}) for f in fills]


@pytest.mark.parametrize("case", ["dragged_target", "resting_target", "dragged_stop", "moved_stop",
                                  "trailing", "trail_step", "flatten_limit", "same_price"])
def test_order_id_and_time_fallback_classify_alike(case):
    lim = [fill("B", 1, 5000, T0, oid="1"), fill("S", 1, 5004, T0 + s(200), oid="3")]
    histories = {
        "dragged_target": (lim, [order("S", "limit", T0, oid="3", status="other"),
                                 order("S", "limit", T0 + s(199), oid="3", filled=T0 + s(200))]),
        "resting_target": (lim, [order("S", "limit", T0, oid="3", filled=T0 + s(200))]),
        "flatten_limit": (lim, [order("S", "limit", T0 + s(198), oid="3", filled=T0 + s(200))]),
        "dragged_stop": _stop_chain([(0, 4996), (299, 5003)]),
        "moved_stop": _stop_chain([(0, 4996), (200, 5003)]),
        "trailing": _stop_chain([(0, 4996), (120, 4999), (299, 5002)], type_="trailing_stop"),
        "trail_step": _stop_chain([(0, 4996), (120, 4999), (299, 5002)]),
        "same_price": _stop_chain([(0, 4996), (299, 4996)], fill_price=4996),
    }
    fills, orders = histories[case]
    (by_id,) = classify(fills, orders)
    (by_time,) = classify(_without_fill_ids(fills), orders)
    assert by_id.exit_kind is not None
    assert (by_time.exit_kind, by_time.exit_plan_share) == (by_id.exit_kind, by_id.exit_plan_share)


def test_stale_target_from_the_previous_position_is_not_a_target():
    # a profit-side sell limit left working from an earlier long fills this long's exit
    fills = [fill("B", 1, 5000, T0, oid="1"), fill("S", 1, 4998, T0 + s(60), oid="2"),
             fill("B", 1, 5000, T0 + s(120), oid="3"), fill("S", 1, 5004, T0 + s(400), oid="9")]
    orders = [order("S", "market", T0 + s(60), oid="2", filled=T0 + s(60)),
              order("S", "limit", T0, oid="9", filled=T0 + s(400))]  # placed with the first entry
    a, b = classify(fills, orders)
    assert (a.exit_kind, b.exit_kind) == ("manual", "manual")
    # placed after the previous exit, before this entry: this trade's resting target
    orders[1] = order("S", "limit", T0 + s(90), oid="9", filled=T0 + s(400))
    a, b = classify(fills, orders)
    assert b.exit_kind == "plan"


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


def test_fallback_tie_between_classes_is_unclassified():
    fills = [fill("B", 1, 5000, T0), fill("S", 1, 5004, T0 + s(90))]
    orders = [order("S", "limit", T0, filled=T0 + s(90)), order("S", "market", T0 + s(90), filled=T0 + s(90))]
    (t,) = classify(fills, orders)
    assert t.exit_kind is None and t.exit_plan_share is None
    # two tied limits, one resting (target) and one placed to flatten (manual): none links
    orders = [order("S", "limit", T0, filled=T0 + s(90)), order("S", "limit", T0 + s(89), filled=T0 + s(90))]
    (t,) = classify(fills, orders)
    assert t.exit_kind is None
    # two tied orders of different types but the same class (stop, trailing stop): links
    fills = [fill("B", 1, 5000, T0), fill("S", 1, 4996, T0 + s(90))]
    orders = [order("S", "stop", T0, stop=4996, filled=T0 + s(90)),
              order("S", "trailing_stop", T0, stop=4996, filled=T0 + s(90))]
    (t,) = classify(fills, orders)
    assert t.exit_kind == "plan"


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
    # The model-facing schema is static (schema.py): it offers exit_at_plan to every
    # report, so the checker refuses it wherever the engine didn't offer it.
    fills, orders = fx
    r = analyze(fills, {})
    vs = check(_draft(r, "Keep every exit at the plan."), r)
    assert "unknown_ref" in _codes(vs) and "rule_not_simulated" in _codes(vs)
    for based_on in (["find.1"], ["sim.exit_at_plan"]):
        assert "rule_not_simulated" in _codes(check(_draft(r, "Keep every exit at the plan.", based_on), r))
    # offered, but based_on doesn't cite its process ref: no sim stands behind it either
    r = analyze(fills, {}, orders=orders)
    assert "rule_not_simulated" in _codes(check(_draft(r, GOOD_WHY, ["find.1"]), r))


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


# --- process_rule_priced anywhere in the report (review I1) ----------------------

def _report(**fields) -> DraftReport:
    base = {"headline": "Over {core.n} trades your net was {core.net}.", "where_you_stand": ["core.net"],
            "findings": [], "next_100": [], "not_sure_yet": [], "playbook": []}
    return DraftReport.model_validate({**base, **fields})


def _priced_paths(vs):
    return {v.path for v in vs if v.code == "process_rule_priced"}


PRICED = [
    "Leaving exits to your stop or target would have saved you {exits.manual.net}, over {core.n} trades.",
    "Over {core.n} trades, exiting at your stop or target would add {exits.manual.net}.",
    "{exits.n_manual} trades were closed by hand. Leaving them alone would have added back plenty.",
    "Exiting only at your stop or your target would have made you more money.",
    "If you had kept every exit at the plan you would have saved money.",
    "Closing by hand cost you {exits.manual.net}.",
    "Exits made by hand before your stop or target cost you {exits.manual.net}.",
    "Leaving exits to your stop or target would have saved you {exits.manual.net}",
    "Your hand exits netted {exits.manual.net}, and {sim.cap_per_day.2.delta} is what changes.",
]


@pytest.mark.parametrize("text", PRICED)
def test_exit_money_claim_flags_in_headline(fx, text):
    fills, orders = fx
    r = analyze(fills, {}, orders=orders)
    assert "headline" in _priced_paths(check(_report(headline=text), r)), text


def test_exit_money_claim_flags_in_every_prose_field(fx):
    fills, orders = fx
    r = analyze(fills, {}, orders=orders)
    text = PRICED[1]
    d = _report(
        findings=[{"finding_id": "find.1", "title": "Exits", "evidence": text, "cost": "core.net",
                   "confidence_from": "find.1.confidence"}],
        next_100=[{"target_id": "target.x", "why": text}],
        not_sure_yet=[{"segment_id": "unsure.1", "note": text}],
        playbook=[{"rule": {"kind": "exit_at_plan"}, "why": GOOD_WHY + " " + text,
                   "based_on": ["process.exit_at_plan"]}])
    paths = _priced_paths(check(d, r))
    assert {"findings[0].evidence", "next_100[0].why", "not_sure_yet[0].note", "playbook[0].why"} <= paths


@pytest.mark.parametrize("text", [
    GOOD_WHY,
    ("Trades you closed by hand netted {exits.manual.net}; trades that ended at your stop or target "
     "netted {exits.plan.net}."),
    "Over {core.n} trades your net was {core.net}. Exit only at your stop or your target.",
    "Holding size steady after a loss would have added {sim.cap_per_day.2.delta}.",  # no exit talk
])
def test_exit_descriptions_pass(fx, text):
    fills, orders = fx
    r = analyze(fills, {}, orders=orders)
    assert not _priced_paths(check(_report(headline=text), r)), text


def test_exit_money_claim_flags_in_cycle_review():
    fills, orders = _day_history(50)
    from coach_engine.coach.schema import CycleDraftReport
    from coach_engine.cycle import cycle_review_result
    plan = Plan(rules=[ExitAtPlan()], targets=[], adopted_at=EARLY)
    r = cycle_review_result(fills, {}, plan, 1, orders=orders)
    d = CycleDraftReport.model_validate({
        "headline": "Over {core.n} trades your net was {core.net}.", "where_you_stand": ["core.net"],
        "findings": [], "next_100": [], "not_sure_yet": [], "playbook": [],
        "cycle_review": {"summary": "Exiting at your stop or target would have added {exits.manual.net}.",
                         "changes": [], "rules": [{"rule_ref": "track.rule.1", "decision": "keep",
                                                   "why": "Keeping exits at the plan saves you money."}]}})
    paths = _priced_paths(check(d, r))
    assert {"cycle_review.summary", "cycle_review.rules[0].why"} <= paths


def test_level_new_with_orders_offers_starter_and_process_rules_together(fx):
    """Level new with an order history: the playbook holds every starter rule and the
    process rule side by side (review minor 9); the process rule is never evidence."""
    fills, orders = fx
    r = analyze(fills, {}, orders=orders)
    assert r.meta.level == "new" and r.starter and [p.ref for p in r.process] == ["process.exit_at_plan"]
    playbook = [{"rule": x.rule.model_dump(mode="json"), "why": "A fixed safe default while you collect "
                 "clean data, not drawn from your record.", "based_on": [x.ref]} for x in r.starter]
    playbook.append({"rule": {"kind": "exit_at_plan"}, "why": GOOD_WHY, "based_on": ["process.exit_at_plan"]})
    d = _report(headline="Over {core.n} trades nothing stands out from chance yet; this is not a verdict "
                         "on you. Follow the starter rules and collect clean data.",
                playbook=playbook,
                next_100=[{"target_id": "target.starter_trades",
                           "why": "Follow the starter rules for {target.starter_trades.target} trades."}])
    assert check(d, r) == []
    # leaving a starter rule out still flags, process rule or not
    d2 = d.model_copy(update={"playbook": d.playbook[1:]})
    assert "starter_rule_missing" in _codes(check(d2, r))
