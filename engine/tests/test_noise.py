"""Noise suite (spec 5: "turning noise into rules"; 9.2: thresholds must account for the
number of cuts tested).

Seeded null histories with no structure at all go through the whole engine. Any
finding or qualifying rule they produce is a false positive, so the averages are
pinned: a later threshold change can't quietly bring noise back. A positive
control plants a real effect in the same noise and checks it is still found.
"""

import random
from datetime import date, datetime, time, timedelta
from decimal import Decimal as D

import pytest

from coach_engine.contracts import parse_symbol
from coach_engine.models import AccountInfo, Fill
from coach_engine.result import analyze
from coach_engine.timeutil import ET

ACCT = "NOISE-ACCT-1"
N_NULL = 20  # null histories; about 0.85 s each
QUALIFYING = ("strong", "worth_testing")


def _weekdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def noise_fills(seed: int, n_days: int = 120, extra_pts=None) -> list[Fill]:
    """About 250 MES decisions over 120 trading days, all independent of each other:
    0-4 sequential trades a day from a random morning start, random direction, 1 or 2
    lots, hold 20 s-20 min, result N(0, 3 pts) rounded to the tick. extra_pts(j), if
    given, adds points to the day's j-th trade (0-based) without touching the noise."""
    rng = random.Random(seed)
    root, expiry = parse_symbol("MES 03-26")
    fills: list[Fill] = []
    n = 0
    for day in _weekdays(date(2026, 1, 5), n_days):
        k = rng.choices([0, 1, 2, 3, 4], weights=[5, 25, 35, 20, 15])[0]
        t = datetime(day.year, day.month, day.day, 9, 30, tzinfo=ET) + timedelta(seconds=rng.randrange(3600))
        for j in range(k):
            hold = timedelta(seconds=rng.randint(20, 1200))
            if (t + hold).time() >= time(15, 59):
                break
            long = rng.random() < 0.5
            size = 1 if rng.random() < 0.7 else 2
            pts = D(round(rng.gauss(0, 3) * 4)) / 4
            if extra_pts is not None:
                pts += extra_pts(j)
            px = D(5000) + D(rng.randrange(-400, 400)) / 4
            out_px = px + pts if long else px - pts
            for side, p, ts in (("B" if long else "S", px, t), ("S" if long else "B", out_px, t + hold)):
                n += 1
                fills.append(Fill(account=ACCT, symbol="MES 03-26", root=root, expiry=expiry, side=side,
                                  qty=size, price=p, ts=ts, commission=D("0.62") * size,
                                  fill_id=f"N{seed}-{n:05d}"))
            t = t + hold + timedelta(seconds=rng.randint(30, 3600))
    return fills


def _run(seed: int, extra_pts=None):
    return analyze(noise_fills(seed, extra_pts=extra_pts), {ACCT: AccountInfo(account=ACCT, kind="eval")})


def _rules(r) -> list[str]:
    return [s.ref for s in r.sims if s.confidence.label in QUALIFYING]


@pytest.fixture(scope="module")
def null_runs():
    return [_run(seed) for seed in range(N_NULL)]


def test_null_histories_look_like_real_traders(null_runs):
    ns = [r.meta.n for r in null_runs]
    assert 200 <= min(ns) and max(ns) <= 300 and 240 <= sum(ns) / len(ns) <= 270
    assert all(r.meta.n_cuts_tested >= 25 for r in null_runs)  # the correction has work to do


def test_noise_rarely_becomes_a_finding(null_runs):
    # Before the multiplicity-aware worth_testing rule: about 5.3 findings per history,
    # every history had at least 2. Measured after it (seeds 0-39): 0.23.
    counts = [len(r.findings) for r in null_runs]
    detail = {i: [f.seg for f in r.findings] for i, r in enumerate(null_runs) if r.findings}
    assert sum(counts) / len(counts) <= 1, detail
    assert all(f.confidence.label in QUALIFYING for r in null_runs for f in r.findings)


def test_noise_rarely_becomes_a_rule(null_runs):
    # Qualifying rules (strong or worth_testing sims): about 1.35 per history before,
    # 0.17 after (seeds 0-39). A worth_testing rule now needs an out-of-sample hold.
    counts = [len(_rules(r)) for r in null_runs]
    detail = {i: _rules(r) for i, r in enumerate(null_runs) if _rules(r)}
    assert sum(counts) / len(counts) <= 0.3, detail
    for r in null_runs:
        for s in r.sims:
            if s.confidence.label in QUALIFYING:
                assert s.oos is not None and s.oos.holds and s.delta > 0, s.ref


@pytest.mark.parametrize("seed", range(5))
def test_planted_effect_is_still_found(seed):
    # Positive control: the same noise, but every 3rd+ trade of a day loses 3 points more.
    r = _run(seed, extra_pts=lambda j: D(-3) if j >= 2 else D(0))
    found = {f.seg: f for f in r.findings}
    assert "seg.nth.3plus" in found, list(found)
    f = found["seg.nth.3plus"]
    assert f.confidence.label in QUALIFYING and f.vs_rest == "worse"
    assert f.seg_mean_net < f.rest_mean_net
    # and a rule that removes those trades qualifies: a daily cap or a daily stop
    assert any(s.rule.kind in ("cap_per_day", "daily_stop") for s in r.sims
               if s.confidence.label in QUALIFYING), _rules(r)
