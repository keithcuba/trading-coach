from datetime import date, datetime, time, timedelta
from decimal import Decimal as D

import pytest
from pydantic import ValidationError

from coach_engine.contracts import parse_symbol
from coach_engine.decisions import group_decisions
from coach_engine.ids import FIELD_ID
from coach_engine.models import AccountInfo, Decision, Fill
from coach_engine.reconstruct import build_trades
from coach_engine.result import analyze
from coach_engine.simulate import (
    CapPerDay,
    Cooldown,
    DailyStop,
    MaxSize,
    NoSizeUpAfterLoss,
    SkipWindow,
)
from coach_engine.timeutil import ET
from coach_engine.tracking import (
    CYCLE_LEN,
    MIN_DECISIONS,
    Plan,
    PlanTarget,
    RuleAdherence,
    TargetProgress,
    Tracking,
    register_tracking,
    track,
)

DAY0 = date(2026, 3, 2)  # a Monday
EARLY = datetime(2026, 1, 1, tzinfo=ET)  # adopted before every fixture decision
R = {"MES": D(10)}


def _weekdays(n: int, start: date = DAY0) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def dec(i, net, day: date, hm=(10, 0), hold=60, size="1", costs="0", n_in_day=0,
        root="MES") -> Decision:
    net, costs = D(str(net)), D(str(costs))
    gross = net + costs
    entry = datetime(day.year, day.month, day.day, hm[0], hm[1], tzinfo=ET)
    outcome = "scratch" if abs(gross) <= costs else "win" if net > 0 else "loss"
    return Decision(
        id=f"D{i}", trade_ids=[f"T{i}"], accounts=["A"], root=root, direction="long",
        entry_ts=entry, exit_ts=entry + timedelta(seconds=hold), trading_day=day,
        size=D(size), gross_usd=gross, costs_usd=costs, net_usd=net,
        points_per_contract=net / D(size), outcome=outcome, n_in_day=n_in_day,
    )


def days_of(per_day: list[list], start: date = DAY0, gap_min=10) -> list[Decision]:
    """per_day[i] lists the nets of day i's decisions, `gap_min` minutes apart from 10:00."""
    out: list[Decision] = []
    for day, nets in zip(_weekdays(len(per_day), start), per_day, strict=True):
        for j, n in enumerate(nets):
            t = datetime.combine(day, time(10), tzinfo=ET) + timedelta(minutes=gap_min * j)
            out.append(dec(len(out), n, day, hm=(t.hour, t.minute), n_in_day=j + 1))
    return out


def plan(rules=(), targets=(), adopted_at=EARLY) -> Plan:
    return Plan(rules=list(rules), targets=list(targets), adopted_at=adopted_at)


# --- the brief's tests ---------------------------------------------------------

def test_cap_adherence():
    per_day = [[50, -20] for _ in range(21)]
    broken_days = {4: [30, -25, -40], 11: [-10, 15, -35], 17: [20, 20, 5]}
    for i, nets in broken_days.items():
        per_day[i] = nets
    t = track(days_of(per_day), plan([CapPerDay(n=2)]))
    (a,) = t.per_rule
    assert a.rule == CapPerDay(n=2)
    assert (a.days_kept, a.days_total) == (18, 21)
    hand_broken = D(30 - 25 - 40) + D(-10 + 15 - 35) + D(20 + 20 + 5)
    assert a.net_broken == hand_broken == D(-20)
    assert a.net_kept == D(18 * 30)
    assert a.scope == "day"


def test_target_too_early_under_20():
    ds = days_of([[50, -20]] * 9 + [[50]])  # 19 decisions
    t = track(ds, plan(targets=[PlanTarget(metric_id="win_rate", target=D("0.4"))]))
    (p,) = t.per_target
    assert p.n_so_far == 19 == MIN_DECISIONS - 1
    assert p.of == CYCLE_LEN == 100
    assert p.status == "too_early"
    assert p.value == D(10) / D(19)  # still computed, just not judged


def test_status_on_track():
    ds = days_of([[50, 50, -20]] * 10)  # 30 decisions, win rate 2/3, 3 trades/day
    targets = [PlanTarget(metric_id="win_rate", target=D("0.6")),
               PlanTarget(metric_id="expectancy", target=D(25)),
               PlanTarget(metric_id="trades_per_day", target=D(3))]
    t = track(ds, plan(targets=targets))
    by = {p.metric_id: p for p in t.per_target}
    assert by["win_rate"].value == D(2) / D(3) and by["win_rate"].status == "on_track"
    assert by["expectancy"].value == D(80) / D(3) and by["expectancy"].status == "on_track"
    assert by["trades_per_day"].value == D(3) and by["trades_per_day"].status == "on_track"
    assert all(p.n_so_far == 30 for p in t.per_target)


def test_status_behind():
    ds = days_of([[50, 50, -20]] * 10)
    targets = [PlanTarget(metric_id="win_rate", target=D("0.7")),
               PlanTarget(metric_id="expectancy", target=D(30)),
               PlanTarget(metric_id="trades_per_day", target=D(2))]  # lower is better
    by = {p.metric_id: p for p in track(ds, plan(targets=targets)).per_target}
    assert {m: p.status for m, p in by.items()} == {
        "win_rate": "behind", "expectancy": "behind", "trades_per_day": "behind"}


def test_status_boundaries_at_20_decisions():
    ds = days_of([[50, -20]] * 10)  # 20 decisions: win rate 1/2, expectancy 15, 2 a day
    exact = [PlanTarget(metric_id="win_rate", target=D("0.5")),
             PlanTarget(metric_id="expectancy", target=D(15)),
             PlanTarget(metric_id="trades_per_day", target=D(2))]
    by = {p.metric_id: p for p in track(ds, plan(targets=exact)).per_target}
    assert {p.n_so_far for p in by.values()} == {MIN_DECISIONS} == {20}
    assert (by["win_rate"].value, by["expectancy"].value, by["trades_per_day"].value) == (
        D("0.5"), D(15), D(2))
    # value == target meets it, and n == 20 is the first judged count
    assert {m: p.status for m, p in by.items()} == dict.fromkeys(by, "on_track")
    above = [PlanTarget(metric_id="win_rate", target=D("0.51")),
             PlanTarget(metric_id="expectancy", target=D("15.01")),
             PlanTarget(metric_id="trades_per_day", target=D("1.99"))]
    by = {p.metric_id: p for p in track(ds, plan(targets=above)).per_target}
    assert {m: p.status for m, p in by.items()} == dict.fromkeys(by, "behind")


# --- the new-trader starter target ------------------------------------------------

def _starter_plan() -> tuple[Plan, dict]:
    """A Plan built from a level-new analyze() result: its starter rules and targets."""
    fills = _fills(4)  # 12 decisions: level new
    accts = {"ACCT-X": AccountInfo(account="ACCT-X", kind="eval")}
    result = analyze(fills, accts, stated_stop_pts={"MES": D(4)})
    assert result.meta.level == "new"
    p = Plan(rules=[s.rule for s in result.starter],
             targets=[PlanTarget(metric_id=t.metric_id, target=t.target) for t in result.targets],
             adopted_at=EARLY)
    assert [t.metric_id for t in p.targets] == ["starter_trades"]
    assert p.rules == [MaxSize(n=1), CapPerDay(n=2), DailyStop(r_multiple=D(2))]
    return p, {k: v.usd for k, v in result.meta.r.items() if v.usd}


def test_starter_trades_from_a_level_new_result():
    p, r = _starter_plan()
    assert r == {"MES": D(20)}  # 4 points x $5
    # 20 decisions, every one keeps every rule (1 contract, 2 a day, never down 2R)
    (s,) = track(days_of([[10, -5]] * 10), p, r_by_root=r).per_target
    assert (s.metric_id, s.target, s.value, s.n_so_far, s.of) == (
        "starter_trades", D(50), D(20), 20, 50)
    assert s.status == "on_track"
    # 19 decisions: too early
    (s,) = track(days_of([[10, -5]] * 9 + [[10]]), p, r_by_root=r).per_target
    assert (s.value, s.n_so_far, s.status) == (D(19), 19, "too_early")
    # 25 decisions, 5 break the cap: 20/25 = 0.8 kept is on track
    (s,) = track(days_of([[10, -5, 10]] * 5 + [[10, -5]] * 5), p, r_by_root=r).per_target
    assert (s.value, s.n_so_far, s.status) == (D(20), 25, "on_track")
    # 26 decisions, 6 break the cap: 20/26 < 0.8 is behind
    (s,) = track(days_of([[10, -5, 10]] * 6 + [[10, -5]] * 4), p, r_by_root=r).per_target
    assert (s.value, s.n_so_far, s.status) == (D(20), 26, "behind")


def test_starter_trades_counts_every_rule_and_stops_at_50():
    p, r = _starter_plan()
    d1 = _weekdays(1)[0]
    # D0 keeps everything; D1 breaks max size only; D2 breaks the cap only
    ds = [dec(0, 10, d1), dec(1, 10, d1, hm=(10, 10), size="2"), dec(2, 10, d1, hm=(10, 20))]
    (s,) = track(ds, p, r_by_root=r).per_target
    assert (s.value, s.n_so_far) == (D(1), 3)
    (s,) = track(days_of([[10, -5]] * 30), p, r_by_root=r).per_target  # 60 decisions
    assert (s.value, s.n_so_far, s.of) == (D(50), 50, 50)


def test_register_starter_target():
    fills = _fills(4)
    accts = {"ACCT-X": AccountInfo(account="ACCT-X", kind="eval")}
    result = analyze(fills, accts, stated_stop_pts={"MES": D(4)})
    p, r = _starter_plan()
    register_tracking(result, track(days_of([[10, -5]] * 10), p, r_by_root=r))
    f = result.registry.fields
    assert (f["track.target.starter_trades.value"].kind, f["track.target.starter_trades.value"].value) == (
        "count", D(20))
    assert f["track.target.starter_trades.target"].kind == "count"
    assert f["track.target.starter_trades.of"].value == 50
    assert f["track.target.starter_trades.status"].value == "on_track"


# --- decision rules ------------------------------------------------------------

def test_max_size_adherence_per_decision():
    d1, d2, d3 = _weekdays(3)
    ds = [dec(0, 40, d1, size="1"), dec(1, -30, d1, hm=(10, 10), size="2"),
          dec(2, 25, d2, size="1"), dec(3, 10, d2, hm=(10, 10), size="1"),
          dec(4, -15, d3, size="3")]
    (a,) = track(ds, plan([MaxSize(n=1)])).per_rule
    assert a.scope == "decision"
    assert (a.decisions_kept, a.decisions_total) == (3, 5)
    # a day is kept only when every decision that day kept the rule
    assert (a.days_kept, a.days_total) == (1, 3)
    # decision rules split net by decision, not by day
    assert a.net_kept == D(40 + 25 + 10)
    assert a.net_broken == D(-30 - 15)


def test_cooldown_counts_every_actual_loss():
    d1, d2 = _weekdays(2)
    # D0 loses at 10:01; D1 enters 10:04 (inside 5 min): broken, and loses at 10:05;
    # D2 enters 10:08, inside 5 min of D1's actual loss: broken too (a replay would
    # have dropped D1 and let D2 through). D3 enters 10:30: kept.
    ds = [dec(0, -10, d1, hm=(10, 0)), dec(1, -20, d1, hm=(10, 4)),
          dec(2, 15, d1, hm=(10, 8)), dec(3, 30, d1, hm=(10, 30)),
          dec(4, -10, d2, hm=(10, 0)), dec(5, 5, d2, hm=(10, 20))]
    (a,) = track(ds, plan([Cooldown(minutes=5)])).per_rule
    assert (a.decisions_kept, a.decisions_total) == (4, 6)
    assert (a.days_kept, a.days_total) == (1, 2)
    assert a.net_broken == D(-20 + 15)
    assert a.net_kept == D(-10 + 30 - 10 + 5)


def test_no_size_up_after_loss_uses_actual_sizes():
    d1 = _weekdays(1)[0]
    ds = [dec(0, -10, d1, size="1"), dec(1, -20, d1, hm=(10, 10), size="2"),
          dec(2, 5, d1, hm=(10, 20), size="2")]
    (a,) = track(ds, plan([NoSizeUpAfterLoss()])).per_rule
    assert (a.decisions_kept, a.decisions_total) == (2, 3)
    assert a.net_broken == D(-20)


# --- day rules -----------------------------------------------------------------

def test_skip_window_is_a_day_rule():
    d1, d2 = _weekdays(2)
    ds = [dec(0, 10, d1, hm=(9, 35)), dec(1, -5, d1, hm=(10, 30)),
          dec(2, 20, d2, hm=(10, 30))]
    (a,) = track(ds, plan([SkipWindow(start=time(9, 30), end=time(9, 45))])).per_rule
    assert a.scope == "day"
    assert (a.days_kept, a.days_total) == (1, 2)
    assert (a.decisions_kept, a.decisions_total) == (2, 3)
    assert a.net_broken == D(5)  # the whole broken day
    assert a.net_kept == D(20)


def test_daily_stop_uses_actual_day_in_r():
    d1, d2 = _weekdays(2)
    # 1R = $10/contract. Day 1: -15 then -10 (= -2.5R) then an entry: broken.
    ds = [dec(0, -15, d1, hm=(10, 0)), dec(1, -10, d1, hm=(10, 10)), dec(2, 40, d1, hm=(10, 20)),
          dec(3, -15, d2, hm=(10, 0)), dec(4, 30, d2, hm=(10, 10))]
    (a,) = track(ds, plan([DailyStop(r_multiple=D(2))]), r_by_root=R).per_rule
    assert (a.days_kept, a.days_total) == (1, 2)
    assert a.net_broken == D(15)
    assert a.net_kept == D(15)


def test_daily_stop_days_unmeasured():
    d1, d2, d3 = _weekdays(3)
    # 1R only for MES. Day 1: an MNQ loss exits before a MES entry, so the stop can't
    # be measured for that entry: the day is unmeasured, never kept.
    ds = [dec(0, -15, d1, root="MNQ"), dec(1, 5, d1, hm=(10, 10)),
          dec(2, 7, d2),
          dec(3, -15, d3), dec(4, -10, d3, hm=(10, 10)), dec(5, 40, d3, hm=(10, 20))]
    t = track(ds, plan([DailyStop(r_multiple=D(2))], [PlanTarget(metric_id="starter_trades",
                                                                   target=D(50))]), r_by_root=R)
    (a,) = t.per_rule
    assert (a.days_kept, a.days_unmeasured, a.days_total) == (1, 1, 3)
    # D0 had nothing exited before it (kept); D1 unmeasured; D5 broken
    assert (a.decisions_kept, a.decisions_unmeasured, a.decisions_total) == (4, 1, 6)
    assert (a.net_kept, a.net_unmeasured, a.net_broken) == (D(7), D(-10), D(15))
    assert t.per_target[0].value == D(4)  # an unmeasured decision is not kept
    # other rules are always measured
    (c,) = track(ds, plan([CapPerDay(n=2)])).per_rule
    assert (c.days_unmeasured, c.decisions_unmeasured, c.net_unmeasured) == (0, 0, D(0))


def test_daily_stop_needs_r():
    ds = days_of([[10]])
    with pytest.raises(ValueError, match="1R"):
        track(ds, plan([DailyStop(r_multiple=D(2))]))


# --- the cycle -----------------------------------------------------------------

def test_decisions_before_adopted_at_are_ignored():
    ds = days_of([[50, -20, 10]] * 4)  # 4 days of 3: every day breaks a cap of 2
    adopted = datetime(*(_weekdays(3)[2].timetuple()[:3]), 0, 0, tzinfo=ET)
    t = track(ds, plan([CapPerDay(n=2)], [PlanTarget(metric_id="win_rate", target=D("0.5"))],
                       adopted_at=adopted))
    (a,) = t.per_rule
    assert (a.days_kept, a.days_total) == (0, 2)
    assert t.n_so_far == 6
    assert t.per_target[0].n_so_far == 6
    assert t.cycle_start == ds[6].entry_ts


def test_cycle_starts_mid_day_and_renumbers_the_day():
    d1 = _weekdays(1)[0]
    ds = days_of([[10, 10, 10, 10]])
    adopted = datetime(d1.year, d1.month, d1.day, 10, 15, tzinfo=ET)  # after the 2nd entry
    (a,) = track(ds, plan([CapPerDay(n=2)], adopted_at=adopted)).per_rule
    assert (a.days_kept, a.days_total, a.decisions_total) == (1, 1, 2)


def test_cycle_stops_at_100_decisions():
    ds = days_of([[10, -5]] * 60)  # 120 decisions
    t = track(ds, plan(targets=[PlanTarget(metric_id="trades_per_day", target=D(2))]))
    assert t.n_so_far == 100
    assert t.per_target[0].n_so_far == 100


def test_no_decisions_after_adoption():
    ds = days_of([[10]])
    t = track(ds, plan([CapPerDay(n=1)], [PlanTarget(metric_id="win_rate", target=D("0.5"))],
                       adopted_at=datetime(2027, 1, 1, tzinfo=ET)))
    assert t.n_so_far == 0 and t.cycle_start is None
    (a,) = t.per_rule
    assert (a.days_kept, a.days_total, a.net_kept, a.net_broken) == (0, 0, D(0), D(0))
    (p,) = t.per_target
    assert p.value is None and p.status == "too_early"


def test_plan_with_no_rules():
    t = track(days_of([[10, -5]] * 3), plan())
    assert t == Tracking(per_rule=[], per_target=[], n_so_far=6, of=100,
                         cycle_start=t.cycle_start)


# --- the plan model ------------------------------------------------------------

def test_plan_validation():
    with pytest.raises(ValidationError):
        Plan(rules=[], targets=[], adopted_at=datetime(2026, 1, 1))  # noqa: DTZ001 (naive on purpose)
    with pytest.raises(ValidationError):
        plan(targets=[PlanTarget(metric_id="win_rate", target=D("0.5")),
                      PlanTarget(metric_id="win_rate", target=D("0.6"))])
    with pytest.raises(ValidationError):
        PlanTarget(metric_id="profit_factor", target=D(2))
    with pytest.raises(ValidationError):
        Plan(rules=[{"kind": "cap_per_day", "n": 2, "extra": 1}], targets=[], adopted_at=EARLY)
    p = Plan.model_validate_json(
        plan([CapPerDay(n=2)], [PlanTarget(metric_id="win_rate", target=D("0.5"))]).model_dump_json())
    assert p.rules == [CapPerDay(n=2)]


# --- money is Decimal ----------------------------------------------------------

def test_money_is_decimal():
    ds = days_of([[D("12.37"), D("-7.13")]] * 12)
    t = track(ds, plan([CapPerDay(n=1), MaxSize(n=1)],
                       [PlanTarget(metric_id="expectancy", target=D(2))]))
    for a in t.per_rule:
        assert type(a.net_kept) is D and type(a.net_broken) is D
    cap, size = t.per_rule  # every day breaks the cap (judged whole); every size is kept
    assert (cap.net_kept, cap.net_broken) == (D(0), D("62.88"))
    assert (size.net_kept, size.net_broken) == (D("62.88"), D(0))
    (p,) = t.per_target
    assert type(p.value) is D and p.value == D("2.62")
    assert p.status == "on_track"


# --- registry ------------------------------------------------------------------

def _fills(n_days: int) -> list[Fill]:
    root, expiry = parse_symbol("MES 03-26")
    out: list[Fill] = []
    for k, day in enumerate(_weekdays(n_days, date(2026, 1, 5))):
        for j, pts in enumerate((6, -3, -4)):
            entry = datetime(day.year, day.month, day.day, 9, 35, tzinfo=ET) + timedelta(minutes=30 * j)
            for side, px, ts in (("B", D(5000), entry), ("S", D(5000) + pts, entry + timedelta(minutes=4))):
                out.append(Fill(account="ACCT-X", symbol="MES 03-26", root=root, expiry=expiry,
                                side=side, qty=1, price=px, ts=ts, commission=D("0.62"),
                                fill_id=f"F{k}-{j}-{side}"))
    return out


def test_register_tracking_ids_and_kinds():
    fills = _fills(12)
    accts = {"ACCT-X": AccountInfo(account="ACCT-X", kind="eval")}
    result = analyze(fills, accts)
    before = dict(result.registry.fields)
    trades, _ = build_trades(fills, {"ACCT-X": D("0.62")})
    ds = group_decisions(trades, accts)
    p = plan([CapPerDay(n=2), DailyStop(r_multiple=D("1.5")),
              SkipWindow(start=time(9, 30), end=time(9, 45)), MaxSize(n=1)],
             [PlanTarget(metric_id="win_rate", target=D("0.4")),
              PlanTarget(metric_id="trades_per_day", target=D(2)),
              PlanTarget(metric_id="expectancy", target=D(1))])
    t = track(ds, p, r_by_root={k: v.usd for k, v in result.meta.r.items() if v.usd})
    register_tracking(result, t)
    f = result.registry.fields
    new = {k: v for k, v in f.items() if k not in before}
    assert all(before[k] == f[k] for k in before)  # analyze()'s fields untouched
    assert all(FIELD_ID.fullmatch(k) for k in new)
    assert all(k.startswith(("track.rule.", "track.target.", "track.cycle.")) for k in new)
    kinds = {k: v.kind for k, v in new.items()}
    assert kinds["track.rule.1.days_kept"] == "count"
    assert kinds["track.rule.1.days_total"] == "count"
    assert kinds["track.rule.1.decisions_kept"] == "count"
    assert kinds["track.rule.1.net_kept"] == "usd"
    assert kinds["track.rule.1.net_broken"] == "usd"
    assert kinds["track.rule.1.scope"] == "text"
    assert kinds["track.rule.2.days_unmeasured"] == "count"
    assert kinds["track.rule.2.decisions_unmeasured"] == "count"
    assert kinds["track.rule.2.net_unmeasured"] == "usd"
    assert kinds["track.rule.1.rule.n"] == "count"
    assert kinds["track.rule.1.rule.id"] == "text"
    assert kinds["track.rule.2.rule.r_multiple"] == "r"
    assert f["track.rule.3.rule.start"].value == "09:30"
    assert f["track.rule.1.days_total"].value == 12
    assert f["track.rule.1.days_kept"].value == 0
    assert kinds["track.target.win_rate.value"] == "pct"
    assert kinds["track.target.win_rate.target"] == "pct"
    assert kinds["track.target.trades_per_day.value"] == "num"
    assert kinds["track.target.expectancy.value"] == "usd"
    assert kinds["track.target.expectancy.n_so_far"] == "count"
    assert kinds["track.target.expectancy.of"] == "count"
    assert kinds["track.target.expectancy.status"] == "text"
    assert f["track.target.trades_per_day.value"].value == D(3)
    assert f["track.target.trades_per_day.status"].value == "behind"  # 3 a day vs at most 2
    assert kinds["track.cycle.n_so_far"] == "count"
    assert f["track.cycle.n_so_far"].value == 36
    # registering twice is a duplicate-id error, never a silent overwrite
    with pytest.raises(ValueError, match="duplicate"):
        register_tracking(result, t)


def test_tracking_models_round_trip():
    t = track(days_of([[10, -5]] * 3), plan([CapPerDay(n=1)],
                                             [PlanTarget(metric_id="win_rate", target=D("0.5"))]))
    assert Tracking.model_validate_json(t.model_dump_json()) == t
    assert isinstance(t.per_rule[0], RuleAdherence) and isinstance(t.per_target[0], TargetProgress)


def test_plan_parses_the_web_plan_envelope_body():
    """plans.plan_enc as web/lib/plans.ts writes it (RuleSpec dumps with their computed
    ids, targets as decimal strings) plus the adopted_at column is a Plan."""
    body = {
        "rules": [{"kind": "cap_per_day", "n": 2, "id": "cap_per_day.2"},
                  {"kind": "skip_window", "start": "09:30:00", "end": "09:40:00",
                   "id": "skip_window.0930-0940"},
                  {"kind": "daily_stop", "r_multiple": "2", "id": "daily_stop.2"}],
        "targets": [{"metric_id": "win_rate", "target": "0.45"},
                    {"metric_id": "starter_trades", "target": "50"}],
    }
    plan = Plan.model_validate({**body, "adopted_at": "2026-12-01T14:30:00+00:00"})
    assert [r.id for r in plan.rules] == ["cap_per_day.2", "skip_window.0930-0940", "daily_stop.2"]
    assert plan.targets[0].target == D("0.45")
    # a rule id that doesn't match its spec is refused
    bad = {**body, "rules": [{"kind": "cap_per_day", "n": 3, "id": "cap_per_day.2"}]}
    with pytest.raises(ValidationError):
        Plan.model_validate({**bad, "adopted_at": "2026-12-01T14:30:00+00:00"})
