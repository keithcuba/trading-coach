import json
import random
import re
from collections import Counter
from types import SimpleNamespace
from datetime import date, datetime, timedelta
from decimal import Decimal as D

import pytest

from coach_engine.contracts import parse_symbol
from coach_engine.models import AccountInfo, Fill
from coach_engine.ids import safe_token, sim_ref
from coach_engine.result import (
    NOT_FINDINGS,
    EngineResult,
    Field,
    FieldRegistry,
    WarningItem,
    _register,
    _sim_out,
    analyze,
    finding_eligibility,
)
from coach_engine.simulate import CapPerDay, DailyStop, NoSizeUpAfterLoss, SkipWindow
from coach_engine.timeutil import ET

ACCT = "ALPHA-ACCT-55821"
COPY = "BRAVO-ACCT-90417"


def _days(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def make_fills(per_day: list[list[float]], *, accounts=(ACCT,), qty=1, symbol="MES 03-26",
               start=date(2026, 1, 5)) -> list[Fill]:
    """One long round trip per entry in per_day[i]: the value is the exit minus entry, in points.

    Every trade is copied onto each account in `accounts`, one second apart. Commission 0.62/side.
    """
    root, expiry = parse_symbol(symbol)
    fills: list[Fill] = []
    n = 0
    for day, pts_list in zip(_days(start, len(per_day)), per_day, strict=True):
        for j, pts in enumerate(pts_list):
            entry = datetime(day.year, day.month, day.day, 9, 35, tzinfo=ET) + timedelta(minutes=30 * j)
            price = D("5000") + D(n % 40)
            for a_i, acct in enumerate(accounts):
                lag = timedelta(seconds=a_i)
                for side, px, ts in (("B", price, entry + lag),
                                     ("S", price + D(str(pts)), entry + lag + timedelta(minutes=4))):
                    n += 1
                    fills.append(Fill(account=acct, symbol=symbol, root=root, expiry=expiry, side=side,
                                      qty=qty, price=px, ts=ts, commission=D("0.62") * qty,
                                      fill_id=f"FX-{n:05d}"))
    return fills


def infos(*accts, kind="eval") -> dict[str, AccountInfo]:
    return {a: AccountInfo(account=a, kind=kind) for a in accts}


def pattern_days(n_days: int = 40) -> list[list[float]]:
    """1st/2nd trades of the day mostly win; 3rd+ trades mostly lose (a harmful nth=3+ pattern)."""
    out = []
    for i in range(n_days):
        first = 6 if i % 3 else -3
        second = 3 if i % 2 else -3
        rest = [-4 if (i + k) % 4 else 2 for k in range(1 + i % 2)]
        out.append([first, second, *rest])
    return out


@pytest.fixture(scope="module")
def big() -> EngineResult:
    return analyze(make_fills(pattern_days(), accounts=(ACCT, COPY)), infos(ACCT, COPY))


# --- the brief's tests ---------------------------------------------------------

def _expected_ids(data: dict) -> list[tuple[str, object]]:
    """(field id, value) for every number in the result's sections, following the id grammar:
    an item's `ref` is its prefix, `metrics` folds into the prefix, `metrics_after` becomes `after`."""
    out: list[tuple[str, object]] = []

    def walk(prefix: str, node) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k in ("decision_ids", "inputs", "reasons"):
                    continue
                if k == "metrics":
                    walk(prefix, v)
                elif k == "metrics_after":
                    walk(f"{prefix}.after", v)
                else:
                    walk(f"{prefix}.{k}", v)
        elif isinstance(node, bool) or node is None:
            return
        elif isinstance(node, (int, D)):
            out.append((prefix, node))
        elif isinstance(node, list):
            assert all(isinstance(x, str) for x in node), f"unexpected list at {prefix}"

    walk("meta", data["meta"])
    walk("core", data["core"])
    for section in ("segments", "findings", "sims", "targets", "not_sure_yet", "starter", "accounts",
                    "open_positions"):
        for item in data[section]:
            walk(item["ref"], {k: v for k, v in item.items() if k != "ref"})
    return out


def _number_leaves(node, path="") -> list[tuple[str, object]]:
    if isinstance(node, dict):
        return [x for k, v in node.items() for x in _number_leaves(v, f"{path}.{k}")]
    if isinstance(node, list):
        return [x for i, v in enumerate(node) for x in _number_leaves(v, f"{path}[{i}]")]
    if isinstance(node, (int, D)) and not isinstance(node, bool):
        return [(path, node)]
    return []


def test_every_numeric_value_has_field_id(big):
    data = big.model_dump(exclude={"registry"})
    fields = big.registry.fields
    expected = _expected_ids(data)
    assert len(expected) > 500
    for fid, value in expected:
        assert fid in fields, fid
        assert fields[fid].value == value, fid
    # and nothing numeric hides outside the walked sections (lists of numbers, stray fields)
    assert len(_number_leaves(data)) == len(expected)
    # every registered number is a real value of the result (no orphans)
    numeric_ids = {f for f, fld in fields.items() if fld.kind not in ("text", "date")}
    assert numeric_ids <= {f for f, _ in expected}


def test_field_ids_stable_across_runs():
    fills = make_fills(pattern_days(30), accounts=(ACCT, COPY))
    a = analyze(fills, infos(ACCT, COPY))
    shuffled = fills[:]
    random.Random(3).shuffle(shuffled)
    b = analyze(shuffled, infos(ACCT, COPY))
    assert list(a.registry.fields) == list(b.registry.fields)
    assert a.to_json() == b.to_json()
    assert json.dumps(a.llm_view(), sort_keys=True) == json.dumps(b.llm_view(), sort_keys=True)


def test_new_level_under_30():
    def run(n, hint=None):
        days = [[3, -2, 1] for _ in range(n // 3)] + ([[3, -2, 1][: n % 3]] if n % 3 else [])
        return analyze(make_fills(days), infos(ACCT), level_hint=hint)

    r29 = run(29)
    assert (r29.meta.n, r29.meta.level) == (29, "new")
    assert r29.registry.fields["meta.level"] == Field(value="new", kind="text")
    assert run(30).meta.level == "experienced"
    assert run(30, hint="new").meta.level == "new"
    assert run(29, hint="experienced").meta.level == "new"  # the hint can't lift a small sample
    with pytest.raises(ValueError, match="level_hint"):
        run(30, hint="pro")


def test_no_raw_fills_or_account_ids_in_llm_view(big):
    view = big.llm_view()
    text = json.dumps(view)
    for secret in (ACCT, COPY, "ALPHA", "BRAVO", "55821", "90417", "FX-"):
        assert secret not in text, secret
    assert [a["alias"] for a in view["accounts"]] == ["ACC1", "ACC2"]
    assert "acct.ACC1.max_dd_eod" in view["fields"]
    assert "decision_ids" not in text
    # the full result keeps the real names and decision ids for the app
    full = big.to_json()
    assert ACCT in full and "decision_ids" in full


def test_no_account_or_fill_ids_in_llm_view_of_csv_fixture(cmap):
    from pathlib import Path

    from coach_engine.parsers.mapped import parse_mapped

    path = Path(__file__).parent / "fixtures" / "engine_e2e.csv"
    fills = parse_mapped(path, cmap, "America/New_York").fills
    r = analyze(fills, {}, commission_per_side={"TOPSTEP-7731": D("0.62")})
    text = json.dumps(r.llm_view())
    secrets = {f.account for f in fills} | {f.fill_id for f in fills if f.fill_id}
    assert len(secrets) == 2 + 107
    for s in sorted(secrets):
        assert s not in text, s
    assert "F7Q2" not in text and "APEX" not in text and "TOPSTEP" not in text
    assert any(w.startswith("ACC1: position still open") for w in r.llm_view()["warnings"])


# --- registry contents ---------------------------------------------------------

def test_id_grammar_and_examples(big):
    fields = big.registry.fields
    for fid in fields:
        assert re.fullmatch(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)+", fid), fid
    for fid in ("core.win_rate", "core.n", "meta.n", "meta.r_usd", "meta.n_cuts_tested",
                "meta.date_from", "meta.date_to", "seg.nth.3plus.win_rate", "seg.nth.1.net",
                "seg.size.1.n", "seg.hold.1-5m.n", "seg.nth.3plus.impact",
                "seg.nth.3plus.confidence.label", "seg.day_count.3plus.n", "sim.cap_per_day.2.delta",
                "sim.cap_per_day.2.rule.n", "sim.cap_per_day.2.after.net",
                "sim.cap_per_day.2.net_before", "sim.cap_per_day.2.net_after",
                "sim.cap_per_day.2.n_affected", "sim.daily_stop.1.rule.r_multiple",
                "target.win_rate.target", "target.win_rate.baseline", "find.1.impact",
                "find.1.n", "find.1.confidence.label", "acct.ACC1.max_dd_eod",
                "acct.ACC2.max_dd_realized"):
        assert fid in fields, fid
    eligible = finding_eligibility(big.segments, big.meta.n, big.core.net)
    assert 0 < big.meta.n_cuts_tested == sum(eligible) < len(big.segments)
    assert fields["meta.n_cuts_tested"].value == sum(eligible)


def test_kinds(big):
    k = {f: fld.kind for f, fld in big.registry.fields.items()}
    assert k["core.win_rate"] == k["core.breakeven_wr"] == k["core.cost_share_of_gross"] == "pct"
    assert k["core.net"] == k["core.avg_loss"] == k["meta.r_usd"] == k["find.1.impact"] == "usd"
    assert k["core.avg_win_pts"] == "pts"
    assert k["core.n"] == k["seg.nth.1.n"] == k["sim.cap_per_day.2.n_affected"] == "count"
    assert k["core.rr_achieved"] == "ratio"
    assert k["core.profit_factor"] == "num"  # a plain multiple, not "x:1"
    assert k["core.median_hold_s"] == "time"
    assert k["meta.date_from"] == "date"
    assert k["meta.r_source"] == k["seg.nth.1.label"] == k["sim.cap_per_day.2.rule.kind"] == "text"
    assert k["target.win_rate.target"] == "pct"
    # trades_per_day is an average of counts, so it can be fractional: a plain number, not a count
    assert k["core.trades_per_day"] == k["seg.nth.1.trades_per_day"] == "num"
    assert big.core.trades_per_day != big.core.trades_per_day.to_integral_value()
    if "target.trades_per_day.target" in k:
        assert k["target.trades_per_day.target"] == k["target.trades_per_day.baseline"] == "num"
    # a daily stop's threshold is in R
    r_ids = [f for f in k if f.startswith("sim.daily_stop.") and f.endswith(".rule.r_multiple")]
    assert r_ids and all(k[f] == "r" for f in r_ids)


def test_trades_per_day_target_kind_is_num(big):
    t = next((t for t in big.targets if t.metric_id == "trades_per_day"), None)
    assert t is not None, "fixture should produce a trades_per_day target"
    assert big.registry.fields["target.trades_per_day.baseline"].kind == "num"
    assert big.registry.fields["target.trades_per_day.target"].kind == "num"


def test_every_target_input_resolves(big):
    assert big.targets
    for t in big.targets:
        assert big.registry.fields[f"{t.ref}.target"].value == t.target
        for fid in t.inputs.values():
            assert fid in big.registry.fields, fid


def test_sim_delta_is_the_display_number(big):
    fields = big.registry.fields
    for s in big.sims:
        assert fields[f"{s.ref}.delta"].value == s.delta == s.net_after - s.net_before
        assert f"{s.ref}.confidence.delta" not in fields  # removal delta is named apart
    scaling = next(s for s in big.sims if s.rule.kind == "max_size")
    assert scaling.approximate
    assert fields[f"{scaling.ref}.approximate"].value == "true"


def test_none_values_not_registered():
    # every decision loses: with no wins, avg_win and rr_achieved are None and not registered
    r = analyze(make_fills([[-2, -3, -1]] * 3), infos(ACCT))
    assert r.core.avg_win is None
    assert "core.avg_win" not in r.registry.fields
    assert "core.rr_achieved" not in r.registry.fields
    assert r.core.avg_loss is not None and "core.avg_loss" in r.registry.fields


def test_size_keys_sanitized():
    # one account trades 2 contracts, its copy trades 1: the decision's size averages to 1.5
    a = make_fills([[3, -2]] * 25, accounts=(ACCT,), qty=2)
    b = make_fills([[3, -2]] * 25, accounts=(COPY,), qty=1)
    for f in b:
        f.ts += timedelta(seconds=1)
        f.fill_id = "B" + (f.fill_id or "")
    r = analyze(a + b, infos(ACCT, COPY))
    assert [s.key for s in r.segments if s.cut == "size"] == ["1.5"]
    assert next(s.ref for s in r.segments if s.cut == "size") == "seg.size.1_5"
    assert "seg.size.1_5.n" in r.registry.fields
    assert r.registry.fields["seg.size.1_5.n"].value == 50


def test_registry_rejects_bad_and_duplicate_ids():
    reg = FieldRegistry()
    reg.add("core.n", 3, "count")
    reg.add("core.x", None, "usd")
    assert "core.x" not in reg.fields
    for bad in ("core.n", "seg.a b.n", "seg.{x}.n", "core..n", "core", "seg.nth.3+.n",
                "seg.hold.<1m.n", "seg.hold.>15m.n", "acct.ACC1:x.n", "seg.é.n"):
        with pytest.raises(ValueError):
            reg.add(bad, 1, "count")


# --- findings, unsure ---------------------------------------------------------

WEIGHT = {"strong": D(1), "worth_testing": D("0.5")}


def test_findings_sorted_and_numbered(big):
    assert big.findings
    scores = [abs(f.impact) * WEIGHT[f.confidence.label] for f in big.findings]
    assert scores == sorted(scores, reverse=True)
    assert [f.ref for f in big.findings] == [f"find.{i}" for i in range(1, len(big.findings) + 1)]
    seg_by_ref = {s.ref: s for s in big.segments}
    eligible = finding_eligibility(big.segments, big.meta.n, big.core.net)
    qualifying = [s for s, ok in zip(big.segments, eligible, strict=True) if ok and s.confidence.label in WEIGHT]
    assert {f.seg for f in big.findings} == {s.ref for s in qualifying}
    for f in big.findings:
        seg = seg_by_ref[f.seg]
        assert (f.impact, f.metrics, f.confidence.label) == (seg.impact, seg.metrics, seg.confidence.label)
        n_rest = big.meta.n - seg.metrics.n
        assert f.seg_mean_net == seg.metrics.net / seg.metrics.n == seg.metrics.expectancy
        assert f.rest_mean_net == (big.core.net - seg.metrics.net) / n_rest
        assert f.vs_rest == ("worse" if f.seg_mean_net < f.rest_mean_net else "better")
        assert big.registry.fields[f"{f.ref}.impact"].value == f.impact
        assert big.registry.fields[f"{f.ref}.seg"].value == f.seg
        assert big.registry.fields[f"{f.ref}.vs_rest"] == Field(value=f.vs_rest, kind="text")
        assert big.registry.fields[f"{f.ref}.seg_mean_net"] == Field(value=f.seg_mean_net, kind="usd")
        assert big.registry.fields[f"{f.ref}.rest_mean_net"] == Field(value=f.rest_mean_net, kind="usd")
        assert f"{f.ref}.direction" not in big.registry.fields
    nth3 = next(f for f in big.findings if f.seg == "seg.nth.3plus")
    assert nth3.vs_rest == "worse" and nth3.seg_mean_net < 0 < nth3.rest_mean_net


def test_vs_rest_compares_mean_net_not_the_chance_baseline(big):
    # The review's case: a net-losing trader, and a segment that lost money but less per
    # decision than the rest. Removing it lowers net (impact > 0, above the baseline's p90,
    # which the old `direction` called "harmful"), yet per decision it did better than the
    # rest: vs_rest is "better", and both means are there to cite.
    from coach_engine.result import _ranked

    seg = big.segments[0].model_copy(deep=True)
    seg.metrics = seg.metrics.model_copy(update={"n": 50, "net": D(-50)})
    seg.impact = D("50.00")
    seg.confidence.baseline = seg.confidence.baseline.model_copy(update={"p90": D("40.00")})
    f, = _ranked([seg], "find", n_total=200, net_total=D(-400))
    assert (f.vs_rest, f.seg_mean_net, f.rest_mean_net) == ("better", D(-1), D(-350) / 150)
    # the mirror: a profitable trader, a segment that made money but less than the rest
    seg.metrics = seg.metrics.model_copy(update={"n": 50, "net": D(50)})
    f, = _ranked([seg], "find", n_total=200, net_total=D(400))
    assert (f.vs_rest, f.seg_mean_net, f.rest_mean_net) == ("worse", D(1), D(350) / 150)


def test_not_sure_yet_are_too_early_segments():
    r = analyze(make_fills(pattern_days(12)), infos(ACCT))
    eligible = finding_eligibility(r.segments, r.meta.n, r.core.net)
    too_early = [s for s, ok in zip(r.segments, eligible, strict=True) if ok and s.confidence.label == "too_early"]
    assert {u.seg for u in r.not_sure_yet} == {s.ref for s in too_early}
    assert too_early, "fixture should produce at least one too_early segment"
    for i, u in enumerate(r.not_sure_yet, start=1):
        assert u.ref == f"unsure.{i}"
        assert u.confidence.trades_needed and u.confidence.trades_needed > 0
        assert r.registry.fields[f"unsure.{i}.confidence.trades_needed"].value == u.confidence.trades_needed
    assert not r.findings or all(f.confidence.label in WEIGHT for f in r.findings)


def test_findings_exclude_catch_alls_duplicates_and_default_sides(big):
    listed = [*big.findings, *big.not_sure_yet]
    assert listed
    for f in listed:
        assert f.key != "other" and (f.cut, f.key) not in NOT_FINDINGS, f.seg
    # the excluded segments still exist, with their labels
    refs = {s.ref for s in big.segments}
    assert {"seg.day_state.first", "seg.reentry.not_reentry", "seg.added_to_loser.no"} <= refs
    # a two-key cut lists at most one side
    keys_per_cut = Counter(s.cut for s in big.segments)
    for cut, n in keys_per_cut.items():
        if n == 2:
            assert sum(f.cut == cut for f in listed) <= 1, cut


def _seg(cut, key, n, net):
    return SimpleNamespace(cut=cut, key=key, metrics=SimpleNamespace(n=n, net=D(net)))


def test_finding_eligibility_rules():
    # 100 decisions, net -100 (mean -1)
    segs = [
        _seg("time", "0930-1000", 60, "-90"), _seg("time", "other", 40, "-10"),  # other: never
        _seg("nth", "1", 50, "-20"), _seg("nth", "2", 50, "-80"),                # 2 keys: larger |delta|
        _seg("day_state", "first", 50, "-20"), _seg("day_state", "after_loss", 30, "-70"),
        _seg("day_state", "other", 20, "-10"),
        _seg("reentry", "reentry_5m", 10, "-30"), _seg("reentry", "not_reentry", 90, "-70"),
        _seg("added_to_loser", "yes", 5, "-1"), _seg("added_to_loser", "no", 95, "-99"),
        _seg("direction", "long", 100, "-100"),                                   # holds everything
        _seg("root", "MES", 50, "-50"), _seg("root", "ES", 50, "-50"),           # same mean as rest
        _seg("weekday", "Mon", 50, "30"), _seg("weekday", "Tue", 50, "-130"),    # |30| < |-130|
        _seg("hold", "<1m", 30, "-60"), _seg("hold", "1-5m", 30, "-35"), _seg("hold", ">15m", 40, "-5"),
        _seg("day_count", "1", 30, "-30"), _seg("day_count", "3+", 70, "-70"),  # mean = rest's: out
        _seg("size", "1", 70, "-50"), _seg("size", "2", 30, "-50"),              # |delta| tie: first
    ]
    ok = finding_eligibility(segs, 100, D(-100))
    got = {(s.cut, s.key) for s, e in zip(segs, ok, strict=True) if e}
    assert got == {
        ("time", "0930-1000"),          # its pair is `other`, already out
        ("nth", "2"),
        ("day_state", "after_loss"),
        ("reentry", "reentry_5m"),      # not_reentry is out, so no pairing
        ("added_to_loser", "yes"),
        ("weekday", "Tue"),
        ("hold", "<1m"), ("hold", "1-5m"), ("hold", ">15m"),  # three keys: all stay
        ("size", "1"),
    }


def test_tiny_history_with_no_comparable_cut_still_runs():
    # two identical trades on Mon and Tue: every cut has one key, only excluded keys, or
    # two keys with the same mean (weekday), so nothing can be compared
    r = analyze(make_fills([[4]] * 2), infos(ACCT), stated_stop_pts={"MES": D(4)})
    assert r.meta.n_cuts_tested == 0
    assert r.findings == [] and r.not_sure_yet == []
    assert r.registry.fields["meta.n_cuts_tested"].value == 0


# --- r_usd, inputs, warnings -------------------------------------------------

def test_core_loss_followups_and_median_points_registered():
    # per day: +4, -2, -3, +1 pts, 1 lot, in sequence. Both losses are followed the same
    # day (by -3 and by +1), none at a bigger size: 10 losses followed, 0 sized up.
    r = analyze(make_fills([[4, -2, -3, 1]] * 5), infos(ACCT))
    f = r.registry.fields
    assert f["core.n_losses_followed_same_day"] == Field(value=10, kind="count")
    assert f["core.n_size_up_after_loss"] == Field(value=0, kind="count")
    # points per contract: wins 4 and 1 -> median 2.5; losses -2 and -3 -> median -2.5
    assert f["core.median_win_pts"] == Field(value=D("2.5"), kind="pts")
    assert f["core.median_loss_pts"] == Field(value=D("-2.5"), kind="pts")
    # the counts are trader-level only: segments don't carry them
    assert not any(k.startswith("seg.") and k.endswith(".n_losses_followed_same_day") for k in f)


def test_r_usd_stated_and_median_loss():
    fills = make_fills([[4, -2, -3, 1]] * 5)
    stated = analyze(fills, infos(ACCT), stated_stop_pts={"MES": D(5)})
    assert (stated.meta.r_usd, stated.meta.r_source) == (D(25), "stated")
    assert stated.registry.fields["meta.r_source"].value == "stated"
    median = analyze(fills, infos(ACCT))
    # losses per contract: -2pts -> -10 - 1.24 = -11.24; -3pts -> -15 - 1.24 = -16.24; median -13.74
    assert (median.meta.r_usd, median.meta.r_source) == (D("13.74"), "median_loss")
    other_root = analyze(fills, infos(ACCT), stated_stop_pts={"MNQ": D(10)})
    assert other_root.meta.r_source == "median_loss"


def test_median_loss_uses_primary_root_only():
    # MES is the primary root (8 decisions); MNQ (4 decisions) has much bigger losses.
    mes = make_fills([[4, -2, -3, 1]] * 2)
    mnq = make_fills([[-40, -50]] * 2, symbol="MNQ 03-26")
    for f in mnq:
        f.ts += timedelta(minutes=10)
        f.fill_id = "Q" + (f.fill_id or "")
    r = analyze(mes + mnq, infos(ACCT))
    assert (r.meta.primary_root, r.meta.roots) == ("MES", ["MES", "MNQ"])
    # MES losses only: -11.24 and -16.24 per contract, median -13.74 (MNQ's -81.24/-101.24 ignored)
    assert (r.meta.r_usd, r.meta.r_source) == (D("13.74"), "median_loss")


def test_stop_only_for_other_root_falls_back_with_warning():
    mes = make_fills([[4, -2, -3, 1]] * 2)
    mnq = make_fills([[-4, 5]] * 1, symbol="MNQ 03-26")
    for f in mnq:
        f.ts += timedelta(minutes=10)
        f.fill_id = "Q" + (f.fill_id or "")
    r = analyze(mes + mnq, infos(ACCT), stated_stop_pts={"MNQ": D(10)})
    assert (r.meta.r_usd, r.meta.r_source, r.meta.stated_stop_pts) == (D("13.74"), "median_loss", None)
    msgs = [w.message for w in r.warnings]
    assert any("MNQ" in m and "MES" in m and "median loss" in m for m in msgs), msgs
    assert any("median loss" in w for w in r.llm_view()["warnings"])
    # a stop for the primary root gives no such warning
    ok = analyze(mes + mnq, infos(ACCT), stated_stop_pts={"MES": D(5), "MNQ": D(10)})
    assert ok.meta.r_source == "stated"
    assert not any("median loss" in w.message for w in ok.warnings)


def test_need_stop_or_loss():
    fills = make_fills([[4, 2]] * 3)
    with pytest.raises(ValueError, match="need a stated stop or at least one loss"):
        analyze(fills, infos(ACCT))
    assert analyze(fills, infos(ACCT), stated_stop_pts={"MES": D(4)}).meta.r_usd == D(20)


def test_open_position_is_a_warning_not_a_stat():
    fills = make_fills([[4, -2, 1]] * 4)
    root, expiry = parse_symbol("MES 03-26")
    fills.append(Fill(account=ACCT, symbol="MES 03-26", root=root, expiry=expiry, side="S", qty=2,
                      price=D("5100"), ts=datetime(2026, 1, 8, 15, 0, tzinfo=ET),
                      commission=D("1.24"), fill_id="FX-OPEN"))
    r = analyze(fills, infos(ACCT))
    assert r.meta.n == 12 and r.meta.n_open_positions == 1
    op = r.open_positions
    assert len(op) == 1 and (op[0].direction, op[0].qty) == ("short", 2)
    assert any(w.account == ACCT and "still open" in w.message and "short 2 MES" in w.message
               for w in r.warnings)
    llm_lines = r.llm_view()["warnings"]
    assert any(ln.startswith("ACC1: ") and "still open" in ln for ln in llm_lines)
    assert ACCT not in json.dumps(r.llm_view())


def test_commission_fallbacks():
    fills = make_fills([[4, -2]] * 3)
    for f in fills:
        f.commission = None
    with pytest.raises(ValueError, match="commission"):
        analyze(fills, infos(ACCT))
    via_arg = analyze(fills, infos(ACCT), commission_per_side={ACCT: D("0.62")})
    via_info = analyze(fills, {ACCT: AccountInfo(account=ACCT, kind="eval", commission_per_side=D("0.62"))})
    assert via_arg.core.costs == via_info.core.costs == D("0.62") * 2 * 6


def test_sim_accounts_left_out_but_listed():
    fills = make_fills([[4, -2, 1]] * 4, accounts=(ACCT,)) + make_fills(
        [[1, 1]] * 4, accounts=(COPY,), start=date(2026, 2, 2))
    r = analyze(fills, {ACCT: AccountInfo(account=ACCT, kind="eval"),
                        COPY: AccountInfo(account=COPY, kind="sim")})
    assert r.meta.n == 12
    assert [(a.alias, a.account, a.kind, a.n_trades) for a in r.accounts] == [
        ("ACC1", ACCT, "eval", 12), ("ACC2", COPY, "sim", 8)]
    assert any(w.account == COPY and "sim" in w.message for w in r.warnings)


def test_input_warnings_flow_through_without_file_names():
    r = analyze(make_fills([[4, -2, 1]] * 4), infos(ACCT),
                input_warnings=[WarningItem(message="1 row(s) could not be read and were skipped.",
                                            file="ALPHA-ACCT-55821_export.csv")])
    assert "1 row(s) could not be read and were skipped." in r.llm_view()["warnings"]
    assert "export.csv" not in json.dumps(r.llm_view())
    assert r.registry.fields["warn.1"].value == "1 row(s) could not be read and were skipped."


def test_warning_accounts_not_in_fills_are_aliased():
    secret = "SECRET-ACCT-999"
    r = analyze(make_fills([[4, -2, 1]] * 4), infos(ACCT),
                input_warnings=[WarningItem(message="3 rows unreadable", account=secret),
                                WarningItem(message="1 row late", account=ACCT)])
    view = r.llm_view()
    text = json.dumps(view)
    assert secret not in text and "SECRET" not in text and "999" not in text
    assert ACCT not in text
    # fill accounts keep ACC1..; accounts named only in warnings come after them
    assert view["warnings"][:2] == ["ACC2: 3 rows unreadable", "ACC1: 1 row late"]
    assert r.registry.fields["warn.1"].value == "ACC2: 3 rows unreadable"
    assert all(secret not in str(f.value) for f in r.registry.fields.values())
    assert [a.alias for a in r.accounts] == ["ACC1"]
    # the full result keeps the real name for the app
    assert r.warnings[0].account == secret and r.warnings[0].alias == "ACC2"


def test_warning_text_never_uses_the_real_name():
    w = WarningItem(message="3 rows unreadable", account="SECRET-ACCT-999")
    assert w.text() == "3 rows unreadable"
    assert w.model_copy(update={"alias": "ACC4"}).text() == "ACC4: 3 rows unreadable"


def test_safe_token():
    assert [safe_token(k) for k in ("3+", "<1m", "1-5m", "5-15m", ">15m", "1.5", "0930-0940",
                                    "after_loss", "MES")] == [
        "3plus", "lt1m", "1-5m", "5-15m", "gt15m", "1_5", "0930-0940", "after_loss", "MES"]
    with pytest.raises(ValueError):
        safe_token("")


def test_sim_ref_is_shared_and_safe(big):
    assert sim_ref(DailyStop(r_multiple=D("1.5"))) == "sim.daily_stop.1_5"
    assert sim_ref(CapPerDay(n=2)) == "sim.cap_per_day.2"
    assert sim_ref(NoSizeUpAfterLoss()) == "sim.no_size_up_after_loss"
    assert sim_ref(SkipWindow(start=datetime(2026, 1, 1, 9, 30).time(),
                              end=datetime(2026, 1, 1, 9, 40).time())) == "sim.skip_window.0930-0940"
    # result.py names every simulation with the same helper
    for s in big.sims:
        assert s.ref == sim_ref(s.rule)


def test_sim_out_ref_for_fractional_daily_stop():
    from coach_engine.simulate import SimResult
    from coach_engine.stats import Baseline, Confidence

    z = D(0)
    m = analyze(make_fills([[4, -2, 1]] * 4), infos(ACCT)).core
    sim = SimResult(rule=DailyStop(r_multiple=D("1.5")), net_before=z, net_after=z, delta=z,
                    metrics_after=m, approximate=False, n_affected=0, oos=None,
                    confidence=Confidence(label="none", trades_needed=None, delta=z,
                                          baseline=Baseline(p05=z, p10=z, p50=z, p90=z, p95=z),
                                          reasons=[]))
    out = _sim_out(sim)
    assert out.ref == "sim.daily_stop.1_5"
    reg = FieldRegistry()
    _register(reg, out.ref, out.model_dump())
    assert reg.fields["sim.daily_stop.1_5.rule.r_multiple"].value == D("1.5")
    assert reg.fields["sim.daily_stop.1_5.rule.id"].value == "daily_stop.1.5"


def test_json_round_trip_and_decimal_strings(big):
    text = big.to_json()
    data = json.loads(text)
    assert isinstance(data["meta"]["r_usd"], str)
    assert isinstance(data["registry"]["fields"]["core.net"]["value"], str)
    assert data["registry"]["fields"]["core.n"]["value"] == big.core.n
    again = EngineResult.model_validate_json(text)
    assert again == big
    assert again.llm_view() == big.llm_view()


def test_llm_view_is_json_safe(big):
    view = big.llm_view()
    assert json.loads(json.dumps(view)) == view
    assert set(view) == {"meta", "core", "segments", "findings", "sims", "targets",
                         "not_sure_yet", "starter", "accounts", "open_positions", "warnings", "fields"}
    assert view["fields"]["core.n"] == {"value": big.core.n, "kind": "count"}
    assert view["meta"]["date_from"] == big.meta.date_from.isoformat()


def test_no_decisions_is_a_clear_error():
    fills = make_fills([[4, -2]] * 2)
    with pytest.raises(ValueError, match="no closed trades"):
        analyze(fills, infos(ACCT, kind="sim"))


def test_multi_root_core_has_no_points_but_root_segments_do(monkeypatch):
    # 12 decisions is level new, which shows strong segments only; this test is about
    # the root cuts themselves, so it runs at the full (experienced) level
    import coach_engine.result as result_mod
    monkeypatch.setattr(result_mod, "NEW_TRADER_N", 0)
    mes = make_fills([[4, -2, -3, 1]] * 2)
    mnq = make_fills([[-4, 5]] * 2, symbol="MNQ 03-26")
    for f in mnq:
        f.ts += timedelta(minutes=10)
        f.fill_id = "Q" + (f.fill_id or "")
    r = analyze(mes + mnq, infos(ACCT))
    f = r.registry.fields
    for name in ("avg_win_pts", "avg_loss_pts", "median_win_pts", "median_loss_pts",
                 "expectancy_per_contract"):
        assert getattr(r.core, name) is None and f"core.{name}" not in f, name
        assert f"seg.root.MES.{name}" in f and f"seg.root.MNQ.{name}" in f, name
    assert f["seg.root.MNQ.avg_loss_pts"].value == D(-4)


# --- 1R per root ---------------------------------------------------------------

def _mes_and_mnq(mnq_days):
    mes = make_fills([[4, -2, -3, 1]] * 2)
    mnq = make_fills(mnq_days, symbol="MNQ 03-26")
    for f in mnq:
        f.ts += timedelta(minutes=10)
        f.fill_id = "Q" + (f.fill_id or "")
    return mes + mnq


def test_r_per_root_registered():
    # MES stated 5 pts x $5 = $25; MNQ median loss: -4 pts x $2 - 1.24 = -9.24 per contract
    r = analyze(_mes_and_mnq([[-4, 5]] * 2), infos(ACCT), stated_stop_pts={"MES": D(5)})
    f = r.registry.fields
    assert (r.meta.r_usd, r.meta.r_source, r.meta.stated_stop_pts) == (D(25), "stated", D(5))
    assert f["meta.r.MES.usd"] == Field(value=D(25), kind="usd")
    assert f["meta.r.MES.source"] == Field(value="stated", kind="text")
    assert f["meta.r.MNQ.usd"] == Field(value=D("9.24"), kind="usd")
    assert f["meta.r.MNQ.source"] == Field(value="median_loss", kind="text")
    assert any("not for MNQ" in w.message and "median loss" in w.message for w in r.warnings)


def test_stated_stop_for_a_non_primary_root_is_used():
    r = analyze(_mes_and_mnq([[-4, 5]] * 2), infos(ACCT), stated_stop_pts={"MNQ": D(10)})
    assert (r.meta.r_usd, r.meta.r_source) == (D("13.74"), "median_loss")  # MES, primary
    assert r.meta.r["MNQ"].model_dump(include={"usd", "source"}) == {"usd": D(20), "source": "stated"}  # 10 pts x $2


def test_root_with_no_stop_and_no_loss_has_no_r():
    r = analyze(_mes_and_mnq([[3, 5]] * 2), infos(ACCT))
    assert r.meta.r["MNQ"].model_dump(include={"usd", "source"}) == {"usd": None, "source": "none"}
    assert "meta.r.MNQ.usd" not in r.registry.fields
    assert r.registry.fields["meta.r.MNQ.source"].value == "none"
    assert any("no stated stop and no losing trade on MNQ" in w for w in r.llm_view()["warnings"])


def test_two_lot_day_measures_in_r_per_contract():
    # 2-lot MES, stated stop 4 pts: 1R = $20 per contract, $40 per 2-lot stop-out.
    # Each day: -2, +1, -4, +1, +1 pts at 2 lots, costs 2.48 per trade:
    #   -22.48 (-0.562R) -> +7.52 (+0.188R) -> -42.48 (-1.062R): the day is at -1.436R
    #   before the 4th trade and -1.248R before the 5th.
    # So 2 day_down_1r decisions a day and DailyStop(1) drops those two; DailyStop(2) never
    # fires. (The old dollar rule keyed 3 a day as down 1R and fired -2R = -$40 on 2 lots.)
    days = 6
    r = analyze(make_fills([[-2, 1, -4, 1, 1]] * days, qty=2), infos(ACCT),
                stated_stop_pts={"MES": D(4)})
    assert r.meta.r_usd == D(20)
    seg = {s.ref: s for s in r.segments}
    assert seg["seg.day_state.day_down_1r"].metrics.n == 2 * days
    assert seg["seg.day_state.after_loss"].metrics.n == days
    sims = {s.ref: s for s in r.sims}
    assert sims["sim.daily_stop.1"].n_affected == 2 * days
    assert sims["sim.daily_stop.2"].n_affected == 0


# --- privacy guard -------------------------------------------------------------

def test_real_account_names_in_warning_messages_become_aliases():
    # A parser could write a name into a message (Task 4 parsers will be new code).
    secret = "SECRET-ACCT-999"
    r = analyze(make_fills([[4, -2, 1]] * 4), infos(ACCT),
                input_warnings=[WarningItem(message=f"3 rows unreadable in {ACCT}'s export"),
                                WarningItem(message=f"{secret} and {ACCT}: 1 row late", account=secret)])
    view = r.llm_view()
    assert view["warnings"][:2] == ["3 rows unreadable in ACC1's export", "ACC2: ACC2 and ACC1: 1 row late"]
    assert ACCT not in json.dumps(view) and secret not in json.dumps(view)
    # the app keeps the real name in the warning's account field
    assert r.warnings[1].account == secret and secret not in r.warnings[1].message


def test_longer_names_are_replaced_before_their_prefixes():
    short, long_ = "DESK-ACCT-1", "DESK-ACCT-12"
    fills = make_fills([[4, -2]] * 3, accounts=(short,)) + make_fills(
        [[3, -1]] * 3, accounts=(long_,), start=date(2026, 2, 2))
    for f in fills[len(fills) // 2:]:
        f.fill_id = "L" + (f.fill_id or "")
    r = analyze(fills, infos(short, long_),
                input_warnings=[WarningItem(message=f"{long_} then {short}")])
    assert r.llm_view()["warnings"][0] == "ACC2 then ACC1"


def test_llm_view_refuses_to_leak_a_name_fill_id_or_decision_id():
    from coach_engine.result import PrivacyError

    fills = make_fills([[4, -2, 1]] * 4)
    base = analyze(fills, infos(ACCT))
    assert base.fill_ids == sorted(f.fill_id for f in fills)
    base.llm_view()  # clean

    leaks = {
        "account": lambda r: r.warnings.append(WarningItem(message=f"late row for {ACCT}")),
        "fill id": lambda r: setattr(r.segments[0], "label", f"from fill {fills[3].fill_id}"),
        "decision id": lambda r: setattr(r.segments[1], "label", r.segments[0].decision_ids[0]),
    }
    for kind, leak in leaks.items():
        r = base.model_copy(deep=True)
        leak(r)
        with pytest.raises(PrivacyError) as e:
            r.llm_view()
        assert kind in str(e.value)
        assert ACCT not in str(e.value) and "FX-" not in str(e.value)  # the error leaks nothing


def test_llm_view_guard_has_no_false_positives_on_numbers():
    # Numeric fill ids can coincide with digits inside long decimals ("0.4123456789..."),
    # and short ids ("12") with counts: neither is a leak. A long numeric id in text is.
    from coach_engine.result import PrivacyError

    r = analyze(make_fills([[4, -2, 1]] * 4), infos(ACCT))
    text = json.dumps(r.llm_view())
    long_decimal = max(re.findall(r'"-?\d+\.(\d{12,})"', text), key=len)
    inside = long_decimal[2:11]  # 9 digits from the middle of a decimal
    assert inside in text
    r.fill_ids = [*r.fill_ids, inside, "12", "2026"]
    r.llm_view()  # no error
    r.warnings.append(WarningItem(message=f"fill {inside} could not be matched"))
    with pytest.raises(PrivacyError, match="fill id"):
        r.llm_view()
