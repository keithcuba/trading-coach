from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from coach_engine.metrics import core_metrics
from coach_engine.models import Decision
from coach_engine.segments import SEGMENTERS, Segment, build_segments, loss_followups
from coach_engine.timeutil import ET

MON = date(2026, 3, 2)  # a Monday
R = {"MES": D(25)}  # 1R per root, dollars per contract


def dec(i, hm=(10, 0), sec=0, hold=60, net="10", day=MON, size="1", direction="long",
        root="MES", atl=False, outcome=None, entry=None):
    net = D(str(net))
    if outcome is None:
        outcome = "win" if net > 0 else "loss" if net < 0 else "scratch"
    if entry is None:
        entry = datetime(day.year, day.month, day.day, hm[0], hm[1], sec, tzinfo=ET)
    return Decision(
        id=f"D{i}", trade_ids=[f"T{i}"], accounts=["A"], root=root, direction=direction,
        entry_ts=entry, exit_ts=entry + timedelta(seconds=hold), trading_day=day,
        size=D(size), gross_usd=net, costs_usd=D(0), net_usd=net, points_per_contract=net,
        outcome=outcome, n_in_day=0, added_to_loser=atl,
    )


def numbered(ds):
    """Set n_in_day per trading day by entry order, as group_decisions does."""
    counts = defaultdict(int)
    for d in sorted(ds, key=lambda x: x.entry_ts):
        counts[d.trading_day] += 1
        d.n_in_day = counts[d.trading_day]
    return ds


def keys(cut, ds, r=R):
    """Map decision id -> key for one cut."""
    return {d.id: k for k, group in SEGMENTERS[cut](ds, r).items() for d in group}


# --- time ---------------------------------------------------------------

def test_time_buckets_and_merge():
    ds = [dec(i, (9, 31)) for i in range(25)] + [dec(100 + i, (9, 45)) for i in range(3)]
    groups = SEGMENTERS["time"](numbered(ds), R)
    assert list(groups) == ["0930-0950"]
    assert len(groups["0930-0950"]) == 28
    seg, = [s for s in build_segments(ds, R) if s.cut == "time"]
    assert seg.key == "0930-0950" and seg.label == "9:30–9:50"


def test_time_bucket_edges_and_other():
    ds = numbered([
        dec(0, (9, 29), 59), dec(1, (9, 30)), dec(2, (9, 39), 59), dec(3, (9, 40)),
        dec(4, (10, 29), 59), dec(5, (10, 30)), dec(6, (10, 59), 59), dec(7, (11, 0)),
        dec(8, (15, 59), 59), dec(9, (16, 0)), dec(10, (20, 0)),
    ])
    # every bucket is thin, so all in-session buckets merge into one group
    assert keys("time", ds) == {
        "D0": "other", "D1": "0930-1600", "D2": "0930-1600", "D3": "0930-1600",
        "D4": "0930-1600", "D5": "0930-1600", "D6": "0930-1600", "D7": "0930-1600",
        "D8": "0930-1600", "D9": "other", "D10": "other",
    }


def test_time_unmerged_buckets_with_enough_samples():
    ds = []
    starts = [(9, 30), (9, 40), (9, 50), (10, 0), (10, 10), (10, 20), (10, 30), (11, 0), (15, 30)]
    for b, hm in enumerate(starts):
        ds += [dec(f"{b}_{i}", hm, sec=i) for i in range(20)]
    groups = SEGMENTERS["time"](numbered(ds), R)
    assert list(groups) == [
        "0930-0940", "0940-0950", "0950-1000", "1000-1010", "1010-1020", "1020-1030",
        "1030-1100", "1100-1130", "1530-1600",
    ]
    assert all(len(g) == 20 for g in groups.values())


def test_time_merge_rules():
    # 5 @9:30, 16 @9:40 -> 21 closes; 20 @10:00 closes alone;
    # 3 @11:00 and 4 @14:00 stay < 20 and fold into the previous closed group
    ds = ([dec(f"a{i}", (9, 30), i) for i in range(5)] + [dec(f"b{i}", (9, 40), i) for i in range(16)]
          + [dec(f"c{i}", (10, 0), i) for i in range(20)] + [dec(f"d{i}", (11, 0), i) for i in range(3)]
          + [dec(f"e{i}", (14, 0), i) for i in range(4)] + [dec(f"o{i}", (8, 0), i) for i in range(2)])
    groups = SEGMENTERS["time"](numbered(ds), R)
    assert {k: len(v) for k, v in groups.items()} == {"0930-0950": 21, "1000-1430": 27, "other": 2}
    assert list(groups) == ["0930-0950", "1000-1430", "other"]
    labels = {s.key: s.label for s in build_segments(ds, R) if s.cut == "time"}
    assert labels["1000-1430"] == "10:00–14:30"


def test_time_all_thin_without_closed_group_stays_one_group():
    ds = numbered([dec(0, (9, 31)), dec(1, (12, 5))])
    assert keys("time", ds) == {"D0": "0930-1230", "D1": "0930-1230"}


def test_time_uses_eastern_clock():
    utc_entry = datetime(2026, 3, 2, 14, 35, tzinfo=timezone.utc)  # 9:35 EST
    ds = numbered([dec(0, entry=utc_entry)])
    assert keys("time", ds) == {"D0": "0930-0940"}


# --- nth / day_count / weekday / direction / root / hold / atl / size -------

def test_nth_keys():
    ds = numbered([dec(i, (10, i)) for i in range(4)] + [dec(9, (10, 0), day=date(2026, 3, 3))])
    assert keys("nth", ds) == {"D0": "1", "D1": "2", "D2": "3+", "D3": "3+", "D9": "1"}


def test_day_count_keys():
    tue, wed = date(2026, 3, 3), date(2026, 3, 4)
    ds = numbered([
        dec("m1", (10, 0)),
        dec("t1", (10, 0), day=tue), dec("t2", (10, 5), day=tue),
        dec("w1", (10, 0), day=wed), dec("w2", (10, 5), day=wed), dec("w3", (10, 9), day=wed),
        dec("w4", (11, 0), day=wed),
    ])
    assert keys("day_count", ds) == {
        "Dm1": "1", "Dt1": "2", "Dt2": "2", "Dw1": "3+", "Dw2": "3+", "Dw3": "3+", "Dw4": "3+",
    }


def test_weekday_from_trading_day():
    # Sunday-evening entry belongs to Monday's session
    sun_eve = datetime(2026, 3, 1, 18, 30, tzinfo=ET)
    ds = numbered([dec(0, entry=sun_eve, day=MON), dec(1, day=date(2026, 3, 6))])
    assert keys("weekday", ds) == {"D0": "Mon", "D1": "Fri"}


def test_direction_and_root():
    ds = numbered([dec(0, root="MNQ", direction="short"), dec(1, (10, 5))])
    assert keys("direction", ds) == {"D0": "short", "D1": "long"}
    assert keys("root", ds) == {"D0": "MNQ", "D1": "MES"}


def test_hold_buckets():
    holds = [0, 59, 60, 299, 300, 899, 900, 5000]
    ds = numbered([dec(i, (10, i), hold=h) for i, h in enumerate(holds)])
    k = keys("hold", ds)
    assert [k[f"D{i}"] for i in range(len(holds))] == ["<1m", "<1m", "1-5m", "1-5m", "5-15m", "5-15m", ">15m", ">15m"]


def test_added_to_loser():
    ds = numbered([dec(0, atl=True), dec(1, (10, 5)), dec(2, (10, 10), atl=True)])
    groups = SEGMENTERS["added_to_loser"](ds, R)
    assert {k: [d.id for d in v] for k, v in groups.items()} == {"yes": ["D0", "D2"], "no": ["D1"]}
    assert [s.key for s in build_segments(ds, R) if s.cut == "added_to_loser"] == ["yes", "no"]


def test_size_keys_normalized_and_ordered():
    ds = numbered([dec(0, size="2"), dec(1, (10, 5), size="1.0"), dec(2, (10, 9), size="1.50"),
                   dec(3, (10, 20), size="10")])
    assert keys("size", ds) == {"D0": "2", "D1": "1", "D2": "1.5", "D3": "10"}
    assert [s.key for s in build_segments(ds, R) if s.cut == "size"] == ["1", "1.5", "2", "10"]


# --- size_vs_prev -------------------------------------------------------

def test_size_vs_prev_keys():
    ds = numbered([
        dec(0, (10, 0), net=-10, size="1"),   # first -> other
        dec(1, (10, 5), net=-10, size="2"),   # prev D0 lost, 2 > 1 -> up
        dec(2, (10, 10), net=5, size="2"),    # prev D1 lost, same
        dec(3, (10, 15), net=-5, size="1"),   # prev D2 won -> other
        dec(4, (10, 20), size="1", outcome="scratch", net="-1"),  # prev D3 lost, same
        dec(5, (10, 25), size="3"),           # prev D4 scratch -> other
        dec(6, (10, 30), net=-5, size="3"),
        dec(7, (10, 35), size="2"),           # prev D6 lost, down
    ])
    assert keys("size_vs_prev", ds) == {
        "D0": "other", "D1": "up_after_loss", "D2": "same_after_loss", "D3": "other",
        "D4": "same_after_loss", "D5": "other", "D6": "other", "D7": "down_after_loss",
    }


def test_up_after_loss_counts_only_same_day_followups():
    tue = date(2026, 3, 3)
    ds = numbered([
        dec("m1", (10, 0), net=-10, size="1"),           # Monday's last decision, a loss
        dec("t1", (9, 35), size="3", day=tue),           # Tuesday's first, bigger size
        dec("t2", (9, 40), net=-10, size="1", day=tue),
        dec("t3", (9, 45), size="2", day=tue),           # same-day follow-up after a loss
    ])
    k = keys("size_vs_prev", ds)
    assert k["Dt1"] == "other"
    assert k["Dt3"] == "up_after_loss"
    assert k["Dm1"] == "other" and k["Dt2"] == "other"


def test_previous_decision_must_have_exited():
    # D0 still open when D1 enters: D1 has no previous decision yet
    ds = numbered([dec(0, (10, 0), hold=600, net=-10), dec(1, (10, 5), size="2")])
    assert keys("size_vs_prev", ds)["D1"] == "other"
    assert keys("day_state", ds)["D1"] == "other"
    assert keys("reentry", ds)["D1"] == "not_reentry"


def test_previous_is_latest_by_exit():
    # D0 enters first but exits last (a loss); D1 enters later, exits earlier (a win)
    ds = numbered([
        dec(0, (10, 0), hold=600, net=-30),   # exits 10:10
        dec(1, (10, 1), hold=60, net=50),     # exits 10:02
        dec(2, (10, 15), size="2"),
    ])
    assert keys("size_vs_prev", ds)["D2"] == "up_after_loss"
    assert keys("day_state", ds)["D2"] == "day_up"  # cum +20


# --- day_state ----------------------------------------------------------

def test_day_down_1r_uses_stated_r():
    ds = numbered([dec(0, (10, 0), net=-30), dec(1, (10, 5))])
    assert keys("day_state", ds, {"MES": D(25)})["D1"] == "day_down_1r"
    assert keys("day_state", ds, {"MES": D(40)})["D1"] == "after_loss"


def test_day_down_1r_boundary_is_inclusive():
    ds = numbered([dec(0, (10, 0), net=-25), dec(1, (10, 5))])
    assert keys("day_state", ds, {"MES": D(25)})["D1"] == "day_down_1r"


def test_day_state_priority_and_keys():
    tue = date(2026, 3, 3)
    ds = numbered([
        dec(0, (10, 0), net=-30),                        # first
        dec(1, (10, 5), net=40),                         # cum -30 <= -25 -> day_down_1r
        dec(2, (10, 10), net=-20),                       # cum +10 -> day_up (beats after_win)
        dec(3, (10, 15), net=1),                         # cum -10, prev lost -> after_loss
        dec(4, (10, 20), net="-1", outcome="scratch"),   # cum -9, prev won -> after_win
        dec(5, (10, 25), net=5),                         # cum -10, prev scratch -> after_scratch
        dec(6, (10, 0), day=tue, net=-5),
        dec(7, (10, 5), day=tue, net=5),                 # cum -5, prev lost -> after_loss
        dec(8, (10, 10), day=tue),                       # cum 0, prev won -> after_win
    ])
    assert keys("day_state", ds) == {
        "D0": "first", "D1": "day_down_1r", "D2": "day_up", "D3": "after_loss",
        "D4": "after_win", "D5": "after_scratch", "D6": "first", "D7": "after_loss", "D8": "after_win",
    }


def test_day_state_first_ignores_previous_day():
    tue = date(2026, 3, 3)
    ds = numbered([dec(0, (10, 0), net=-100), dec(1, (9, 35), day=tue)])
    assert keys("day_state", ds)["D1"] == "first"


# --- reentry ------------------------------------------------------------

def test_reentry_keys():
    tue = date(2026, 3, 3)
    ds = numbered([
        dec(0, (10, 0), hold=60, net=-10),     # exits 10:01
        dec(1, (10, 6), sec=0, hold=60),       # 300 s after loss exit -> reentry
        dec(2, (10, 12), sec=1, hold=60),      # last loss exit 10:01 -> 661 s; D1 won -> not
        dec(3, (10, 20), hold=60, net=-10),    # exits 10:21
        dec(4, (10, 26), sec=1),               # 301 s -> not
        dec(5, (9, 31), day=tue),              # next day, no same-day loss -> not
    ])
    assert keys("reentry", ds) == {
        "D0": "not_reentry", "D1": "reentry_5m", "D2": "not_reentry", "D3": "not_reentry",
        "D4": "not_reentry", "D5": "not_reentry",
    }


def test_reentry_any_recent_loss_counts_even_if_previous_won():
    ds = numbered([
        dec(0, (10, 0), hold=60, net=-10),     # loss exits 10:01
        dec(1, (10, 0), sec=30, hold=60),      # win exits 10:01:30
        dec(2, (10, 3)),                       # 120 s after the loss -> reentry
    ])
    assert keys("reentry", ds)["D2"] == "reentry_5m"


def test_reentry_does_not_cross_days():
    # Monday-session loss exits 17:58:30; Tuesday-session entry at 18:01 is 150 s later
    ds = numbered([
        dec(0, entry=datetime(2026, 3, 2, 17, 58, tzinfo=ET), hold=30, net=-10),
        dec(1, entry=datetime(2026, 3, 2, 18, 1, tzinfo=ET), day=date(2026, 3, 3)),
    ])
    assert keys("reentry", ds)["D1"] == "not_reentry"


# --- build_segments -----------------------------------------------------

def test_build_segments_shape_and_order():
    ds = numbered([dec(0, (10, 0), net=-30), dec(1, (10, 5), size="2", direction="short")])
    segs = build_segments(ds, R)
    assert all(isinstance(s, Segment) for s in segs)
    cuts = [s.cut for s in segs]
    assert list(dict.fromkeys(cuts)) == list(SEGMENTERS)
    assert list(SEGMENTERS) == [
        "time", "nth", "day_state", "size", "size_vs_prev", "direction", "root",
        "weekday", "hold", "reentry", "added_to_loser", "day_count",
    ]
    nth = [s for s in segs if s.cut == "nth"]
    assert [(s.key, s.decision_ids) for s in nth] == [("1", ["D0"]), ("2", ["D1"])]
    assert nth[0].metrics == core_metrics([ds[0]], R)
    # every cut partitions the decisions
    for cut in SEGMENTERS:
        ids = sorted(i for s in segs if s.cut == cut for i in s.decision_ids)
        assert ids == ["D0", "D1"], cut
    assert all(s.label for s in segs)
    # no empty segments
    assert all(s.decision_ids for s in segs)


def test_build_segments_key_order_within_cut():
    tue, fri = date(2026, 3, 3), date(2026, 3, 6)
    ds = numbered([
        dec(0, day=fri, direction="short", root="MNQ", hold=1000),
        dec(1, day=tue, root="MES", hold=10, net=-5),
        dec(2, (10, 5), day=tue, hold=100, net=5),
        dec(3, (10, 10), day=tue, hold=400),
    ])
    segs = build_segments(ds, R)
    order = lambda c: [s.key for s in segs if s.cut == c]  # noqa: E731
    assert order("weekday") == ["Tue", "Fri"]
    assert order("direction") == ["long", "short"]
    assert order("root") == ["MES", "MNQ"]
    assert order("hold") == ["<1m", "1-5m", "5-15m", ">15m"]
    assert order("nth") == ["1", "2", "3+"]
    assert order("day_count") == ["1", "3+"]
    assert order("day_state") == ["first", "after_win", "after_loss"]


def test_build_segments_empty():
    assert build_segments([], R) == []


def test_build_segments_rejects_nonpositive_r():
    with pytest.raises(ValueError):
        build_segments(numbered([dec(0)]), {"MES": D(0)})


# --- losses followed the same day -----------------------------------------

def test_loss_followups_hand_count():
    tue, wed = date(2026, 3, 3), date(2026, 3, 4)
    ds = numbered([
        dec(0, (10, 0), hold=60, net=-10, size="1"),          # loss, exits 10:01
        dec(1, (10, 0), sec=30, hold=600, net=8, size="3"),   # entered before D0's exit: not D0's next
        dec(2, (10, 5), net=6, size="2"),                     # D0's next: 2 > 1, sized up
        dec(3, (10, 20), hold=60, net=-10, size="2"),         # loss, exits 10:21
        dec(4, (10, 21), net=4, size="2"),                    # entered at D3's exit: next, same size
        dec(5, (10, 30), net=-10, size="1"),                  # loss, last of the day: not followed
        dec(6, (9, 35), day=tue, net=-10, size="1"),          # loss, nothing after it on Tuesday
        dec(7, (9, 35), day=wed, net=-10, size="1"),          # loss, exits 9:36
        dec(8, (9, 50), day=wed, net=3, size="1.5"),          # next: 1.5 > 1, sized up
        dec(9, (9, 55), day=wed, net=3, size="4"),            # a later follow-up, not the next
    ])
    # losses: D0, D3, D5, D6, D7. Followed the same day: D0, D3, D7. Sized up next: D0, D7.
    assert loss_followups(ds) == (3, 2)
    # the next decision is the first entered at or after the loss's exit, by (entry_ts, id)
    assert keys("size_vs_prev", ds)["D2"] == "up_after_loss"
    assert keys("size_vs_prev", ds)["D8"] == "up_after_loss"


def test_loss_followups_empty_and_no_losses():
    assert loss_followups([]) == (0, 0)
    assert loss_followups(numbered([dec(0), dec(1, (10, 5), size="2")])) == (0, 0)


# --- 1R per root and per contract -----------------------------------------

def test_day_down_1r_is_per_contract_for_two_lots():
    # 1R = $20 per contract. A 2-lot loss of -44 is -1.1R: day down 1R. A 2-lot loss of
    # -30 is -0.75R: not yet (the old dollar rule called -30 <= -20 "down 1R").
    r = {"MES": D(20)}
    big = numbered([dec(0, (10, 0), net=-44, size="2"), dec(1, (10, 5), size="2")])
    assert keys("day_state", big, r)["D1"] == "day_down_1r"
    half = numbered([dec(0, (10, 0), net=-30, size="2"), dec(1, (10, 5), size="2")])
    assert keys("day_state", half, r)["D1"] == "after_loss"


def test_day_down_1r_uses_each_roots_own_r():
    # ES 1R = 4 pts x $50 = $200; MES 1R = $20. An ES loss of -150 is -0.75R even though
    # it is far more than MES's $20. Then an MES loss of -6 (-0.3R) takes the day to -1.05R.
    r = {"MES": D(20), "ES": D(200)}
    ds = numbered([
        dec(0, (10, 0), net=-150, root="ES"),
        dec(1, (10, 5), net=-6),
        dec(2, (10, 10)),
    ])
    k = keys("day_state", ds, r)
    assert (k["D1"], k["D2"]) == ("after_loss", "day_down_1r")


def test_day_down_1r_boundary_is_exact():
    # Three -10 losses at 1R = $30 are -1/3 R each: exactly -1R in total, which Decimal
    # division (0.333...3 x 3) would miss.
    ds = numbered([dec(i, (10, 5 * i), net=-10) for i in range(3)] + [dec(3, (10, 20))])
    assert keys("day_state", ds, {"MES": D(30)})["D3"] == "day_down_1r"


def test_root_without_r_counts_zero_toward_day_progress():
    ds = numbered([dec(0, (10, 0), net=-500, root="MNQ"), dec(1, (10, 5))])
    assert keys("day_state", ds, {"MES": D(20)})["D1"] == "after_loss"


def test_build_segments_needs_a_per_root_map():
    with pytest.raises(TypeError):
        build_segments(numbered([dec(0)]), D(25))
    with pytest.raises(ValueError):
        build_segments(numbered([dec(0)]), {"MES": D(25), "ES": D(-1)})
