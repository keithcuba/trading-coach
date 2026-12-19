"""Chance baseline and confidence labels for segment findings (spec 9.2).

Guards against turning noise into rules (spec 5, 9.2). Every label accounts for
the number of cuts tested:

- worth_testing: removing the segment moves net P&L further than removing the
  same number of random decisions (beyond p90/p10 of the chance baseline), both
  sides have at least MIN_N decisions, and the bootstrap CI of the mean
  difference (segment - rest) excludes 0 at WORTH_ALPHA / n_cuts_tested, on the
  side of the effect.
- strong: also n >= STRONG_N, beyond p95/p05, both halves of the history agree
  with the effect, and the CI excludes 0 at FAMILY_ALPHA / n_cuts_tested.

Thresholds are fixed and the same for every trader. numpy floats are used
internally; every returned number is a Decimal quantized to cents.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Literal

import numpy as np
from pydantic import BaseModel

from coach_engine.models import Decision
from coach_engine.segments import Segment

CENT = Decimal("0.01")
MIN_N = 20  # below this on either side: too early
STRONG_N = 40
FAMILY_ALPHA = 0.10  # strong: split across cuts tested (Bonferroni)
WORTH_ALPHA = 0.20  # worth_testing: looser, but also split across cuts tested
_CHUNK_CELLS = 1_000_000  # bound on random numbers held in memory at once
BOOT_DRAWS = 4000
BOOT_SEED = 7

Label = Literal["strong", "worth_testing", "too_early", "none"]


class Baseline(BaseModel):
    """Percentiles of the net-P&L removal delta for k random decisions."""
    p05: Decimal
    p10: Decimal
    p50: Decimal
    p90: Decimal
    p95: Decimal


class Confidence(BaseModel):
    label: Label
    trades_needed: int | None
    delta: Decimal
    baseline: Baseline
    reasons: list[str]


def _cents(x: float | Decimal) -> Decimal:
    return Decimal(x if isinstance(x, Decimal) else float(x)).quantize(CENT, ROUND_HALF_EVEN)


def _nets(ds: Sequence[Decision]) -> np.ndarray:
    return np.array([float(d.net_usd) for d in ds], dtype=float)


def _split(seg: Segment, ds: Sequence[Decision]) -> tuple[list[Decision], list[Decision]]:
    """(segment decisions, rest) from the full history; every segment id must be in ds."""
    ids = set(seg.decision_ids)
    known = {d.id for d in ds}
    missing = ids - known
    if missing:
        raise ValueError(f"segment ids not in decisions: {sorted(missing)[:5]}")
    inside = [d for d in ds if d.id in ids]
    rest = [d for d in ds if d.id not in ids]
    return inside, rest


def removal_delta(inside: Sequence[Decision]) -> Decimal:
    """Net after removing the set minus net before = -sum(net). Positive: the set hurts."""
    return -sum((d.net_usd for d in inside), Decimal(0))


def chance_baseline(ds: Sequence[Decision], k: int, draws: int = 2000, seed: int = 7) -> Baseline:
    """Removal delta of k decisions drawn without replacement, over `draws` draws."""
    n = len(ds)
    if not 0 <= k <= n:
        raise ValueError(f"k={k} must be between 0 and {n}")
    if draws < 1:
        raise ValueError("draws must be positive")
    if k == 0:
        z = _cents(Decimal(0))
        return Baseline(p05=z, p10=z, p50=z, p90=z, p95=z)
    nets = _nets(ds)
    rng = np.random.default_rng(seed)
    rows = max(1, _CHUNK_CELLS // n)
    deltas: list[np.ndarray] = []
    done = 0
    while done < draws:
        m = min(rows, draws - done)
        # the k smallest of n iid uniforms are a uniform random k-subset
        idx = np.argpartition(rng.random((m, n)), k - 1, axis=1)[:, :k]
        deltas.append(-nets[idx].sum(axis=1))
        done += m
    p = np.percentile(np.concatenate(deltas), [5, 10, 50, 90, 95])
    return Baseline(p05=_cents(p[0]), p10=_cents(p[1]), p50=_cents(p[2]),
                    p90=_cents(p[3]), p95=_cents(p[4]))


def _mean(xs: Sequence[Decision]) -> Decimal:
    return sum((d.net_usd for d in xs), Decimal(0)) / len(xs)


def _sign(x: Decimal) -> int:
    return (x > 0) - (x < 0)


def split_halves(ds: Sequence[Decision]) -> tuple[list[Decision], list[Decision]]:
    """(earlier, later) halves of the history, each in input order.

    Split at the median distinct trading day (lower middle for an even count):
    days on or before it are the earlier half. Whole days stay together. An
    empty history gives two empty halves; a single day gives an empty later half.
    """
    days = sorted({d.trading_day for d in ds})
    if not days:
        return [], []
    cut = days[(len(days) - 1) // 2]
    return [d for d in ds if d.trading_day <= cut], [d for d in ds if d.trading_day > cut]


def _half_diffs(seg: Segment, ds: Sequence[Decision]) -> tuple[Decimal, Decimal] | None:
    """(segment mean - rest mean) in the earlier and later half (see split_halves).

    None if either half lacks a segment or a rest decision. Means are taken in
    Decimal, so an exact tie gives exactly 0 (equal rationals round to the same
    Decimal quotient), never a float residue with a sign.
    """
    inside, _ = _split(seg, ds)
    ids = {d.id for d in inside}
    diffs = []
    for half in split_halves(ds):
        s = [d for d in half if d.id in ids]
        r = [d for d in half if d.id not in ids]
        if not s or not r:
            return None
        diffs.append(_mean(s) - _mean(r))
    return diffs[0], diffs[1]


def halves_agree(seg: Segment, ds: Sequence[Decision]) -> bool:
    """Both halves show the segment differing from the rest with the same non-zero sign."""
    diffs = _half_diffs(seg, ds)
    if diffs is None:
        return False
    a, b = _sign(diffs[0]), _sign(diffs[1])
    return a != 0 and a == b


def _boot_means(x: np.ndarray, rng: np.random.Generator, draws: int) -> np.ndarray:
    n = len(x)
    rows = max(1, _CHUNK_CELLS // n)
    out: list[np.ndarray] = []
    done = 0
    while done < draws:
        m = min(rows, draws - done)
        out.append(x[rng.integers(0, n, size=(m, n))].mean(axis=1))
        done += m
    return np.concatenate(out)


def _boot_diffs(seg_nets: Sequence[Decimal], rest_nets: Sequence[Decimal],
                draws: int, seed: int) -> np.ndarray:
    if not seg_nets or not rest_nets:
        raise ValueError("both groups need at least one value")
    if draws < 1:
        raise ValueError("draws must be positive")
    rng = np.random.default_rng(seed)
    s = _boot_means(np.array([float(v) for v in seg_nets]), rng, draws)
    r = _boot_means(np.array([float(v) for v in rest_nets]), rng, draws)
    return s - r


def _ci(diffs: np.ndarray, alpha: float) -> tuple[Decimal, Decimal]:
    if not 0 < alpha < 1:
        raise ValueError("alpha must be in (0, 1)")
    lo, hi = np.percentile(diffs, [100 * alpha / 2, 100 * (1 - alpha / 2)])
    return _cents(lo), _cents(hi)


def bootstrap_diff_ci(seg_nets: Sequence[Decimal], rest_nets: Sequence[Decimal], alpha: float,
                      draws: int = BOOT_DRAWS, seed: int = BOOT_SEED) -> tuple[Decimal, Decimal]:
    """Two-sided percentile CI at level 1 - alpha for mean(seg) - mean(rest).

    Each group is resampled independently with replacement at its own size.
    """
    if not 0 < alpha < 1:
        raise ValueError("alpha must be in (0, 1)")
    return _ci(_boot_diffs(seg_nets, rest_nets, draws, seed), alpha)


def _block_means(groups: Sequence[Sequence[Decimal]], rng: np.random.Generator, draws: int) -> np.ndarray:
    """Pooled means of `draws` resamples of whole groups (with replacement, as many
    groups as there are): sum of the drawn groups' values / their count."""
    sums = np.array([float(sum(g, Decimal(0))) for g in groups])
    counts = np.array([len(g) for g in groups], dtype=float)
    k = len(groups)
    rows = max(1, _CHUNK_CELLS // k)
    out: list[np.ndarray] = []
    done = 0
    while done < draws:
        m = min(rows, draws - done)
        idx = rng.integers(0, k, size=(m, k))
        out.append(sums[idx].sum(axis=1) / counts[idx].sum(axis=1))
        done += m
    return np.concatenate(out)


def block_bootstrap_diff_ci(after: Sequence[Sequence[Decimal]], before: Sequence[Sequence[Decimal]],
                            alpha: float, draws: int = BOOT_DRAWS,
                            seed: int = BOOT_SEED) -> tuple[Decimal, Decimal]:
    """Two-sided percentile CI at level 1 - alpha for pooled mean(after) - pooled
    mean(before), where each side is a list of blocks (a trading day's values).

    A block bootstrap: whole blocks are resampled, each side independently at its own
    number of blocks, so values that move together within a day (a cap broken for
    every trade past it, a day's tilt) don't pass for independent evidence.
    """
    if not 0 < alpha < 1:
        raise ValueError("alpha must be in (0, 1)")
    a, b = [g for g in after if g], [g for g in before if g]
    if not a or not b:
        raise ValueError("both groups need at least one value")
    if draws < 1:
        raise ValueError("draws must be positive")
    rng = np.random.default_rng(seed)
    return _ci(_block_means(a, rng, draws) - _block_means(b, rng, draws), alpha)


def confidence(seg: Segment, ds: Sequence[Decision], n_cuts_tested: int) -> Confidence:
    """Label a segment finding. Order: too_early/none on thin samples, then strong,
    then worth_testing if it clears the p90/p10 baseline and its CI at
    WORTH_ALPHA / n_cuts_tested excludes 0 on the effect's side, else none."""
    if n_cuts_tested < 1:
        raise ValueError("n_cuts_tested must be at least 1")
    inside, rest = _split(seg, ds)
    n_seg, n_rest = len(inside), len(rest)
    delta = _cents(removal_delta(inside))
    base = chance_baseline(ds, n_seg)
    harmful, helpful = delta > base.p90, delta < base.p10
    interesting = harmful or helpful
    reasons = [
        f"baseline p10/p90: {'pass' if interesting else 'fail'} "
        f"(delta {delta} vs {base.p10}..{base.p90})"
    ]

    if n_seg < MIN_N or n_rest < MIN_N:
        needed = max(MIN_N - n_seg, MIN_N - n_rest, 0)
        reasons.append(f"min sample: fail (n_seg {n_seg}, n_rest {n_rest}, need {MIN_N} each)")
        if interesting:
            return Confidence(label="too_early", trades_needed=needed, delta=delta,
                              baseline=base, reasons=reasons)
        return Confidence(label="none", trades_needed=None, delta=delta,
                          baseline=base, reasons=reasons)
    reasons.append(f"min sample: pass (n_seg {n_seg}, n_rest {n_rest})")

    # Strong checks, all evaluated so `reasons` can say why a finding isn't strong.
    # The effect's direction must agree across the baseline, both halves and the CI.
    big = n_seg >= STRONG_N
    reasons.append(f"n_seg >= {STRONG_N}: {'pass' if big else 'fail'} (n_seg {n_seg})")

    beyond = delta > base.p95 or delta < base.p05
    reasons.append(f"baseline p05/p95: {'pass' if beyond else 'fail'} "
                   f"(delta {delta} vs {base.p05}..{base.p95})")
    # removal delta above the baseline <=> the segment's mean is below the rest's
    want = -1 if delta > base.p50 else 1 if delta < base.p50 else 0

    diffs = _half_diffs(seg, ds)
    agree = want != 0 and diffs is not None and all(_sign(x) == want for x in diffs)
    halves_txt = "n/a" if diffs is None else f"{diffs[0]:+.2f}, {diffs[1]:+.2f}"
    reasons.append(f"halves agree with effect direction: {'pass' if agree else 'fail'} "
                   f"(seg - rest by half: {halves_txt})")

    # one set of resamples for both CIs, so the strong CI always contains the worth-testing one
    diffs = _boot_diffs([d.net_usd for d in inside], [d.net_usd for d in rest], BOOT_DRAWS, BOOT_SEED)
    alpha = FAMILY_ALPHA / n_cuts_tested
    lo, hi = _ci(diffs, alpha)
    excludes = (want == -1 and hi < 0) or (want == 1 and lo > 0)
    reasons.append(f"bootstrap CI excludes 0: {'pass' if excludes else 'fail'} "
                   f"([{lo}, {hi}] at alpha {alpha:.4g}, {n_cuts_tested} cuts)")

    # worth testing: the CI at the looser corrected level excludes 0 on the side the
    # baseline points to (harmful: segment mean below the rest's; helpful: above)
    w_alpha = WORTH_ALPHA / n_cuts_tested
    w_lo, w_hi = _ci(diffs, w_alpha)
    w_excludes = (harmful and w_hi < 0) or (helpful and w_lo > 0)
    reasons.append(f"worth-testing CI excludes 0 on the effect's side: "
                   f"{'pass' if w_excludes else 'fail'} "
                   f"([{w_lo}, {w_hi}] at alpha {w_alpha:.4g}, {n_cuts_tested} cuts)")

    if big and beyond and agree and excludes:
        label: Label = "strong"
    elif interesting and w_excludes:
        label = "worth_testing"
    else:
        label = "none"
    return Confidence(label=label, trades_needed=None, delta=delta, baseline=base, reasons=reasons)
