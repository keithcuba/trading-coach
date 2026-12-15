"""Target candidates for the "next 100 trades" table (metric | baseline | target | why).

Each candidate carries the formula with its values filled in and the engine
field ids it was built from, so the coach can cite them. A candidate whose
inputs are missing is omitted. Rule-break targets wait for adopted plans.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Decimal

from pydantic import BaseModel

from coach_engine.ids import sim_ref
from coach_engine.metrics import CoreMetrics
from coach_engine.simulate import CapPerDay, SimResult

CENT = Decimal("0.01")
NANO = Decimal("1e-9")  # strips Decimal division noise before a ceiling
HUNDRED = Decimal(100)
WIN_RATE_MARGIN_PTS = Decimal("1.5")  # percentage points above break-even
QUALIFYING_LABELS = frozenset({"strong", "worth_testing"})
MINUS = "\u2212"


class TargetCandidate(BaseModel):
    metric_id: str
    baseline: Decimal | None
    target: Decimal
    arithmetic: str  # human-readable formula with the values filled in
    inputs: dict[str, str]  # input name -> engine field id


def _sign(text: str) -> str:
    return MINUS + text[1:] if text.startswith("-") else text


def _c(x: Decimal) -> str:
    """Money/rate to the cent, Unicode minus."""
    return _sign(f"{x.quantize(CENT, ROUND_HALF_EVEN):.2f}")


def _q(x: Decimal) -> Decimal:
    return x.quantize(NANO, ROUND_HALF_EVEN)


def _x(x: Decimal) -> str:
    """Value to 9 dp with trailing zeros dropped (at least 2 dp), Unicode minus."""
    text = f"{_q(x).normalize():f}"
    whole, _, frac = text.partition(".")
    return _sign(f"{whole}.{frac.ljust(2, '0')}")


def _ceil_pct(pct: Decimal) -> Decimal:
    return pct.to_integral_value(rounding=ROUND_CEILING)


def _win_rate(m: CoreMetrics) -> TargetCandidate | None:
    """max(ceil(break-even% + 1.5), ceil(current%)) / 100: never below the current rate.

    Omitted when the target would be 100% or more.
    """
    if m.breakeven_wr is None:
        return None
    be_pct = _q(m.breakeven_wr * HUNDRED)
    be_arg = _q(m.breakeven_wr * HUNDRED + WIN_RATE_MARGIN_PTS)
    pct = _ceil_pct(be_arg)
    inputs = {"breakeven_wr": "core.breakeven_wr", "baseline": "core.win_rate"}
    if m.win_rate is None:
        formula = f"ceil(break-even {_x(be_pct)} + 1.5) / 100 = ceil({_x(be_arg)}) / 100"
    else:
        wr_arg = _q(m.win_rate * HUNDRED)
        pct = max(pct, _ceil_pct(wr_arg))
        inputs["win_rate"] = "core.win_rate"
        formula = (f"max(ceil(break-even {_x(be_pct)} + 1.5), ceil(current {_x(wr_arg)})) / 100 "
                   f"= max(ceil({_x(be_arg)}), ceil({_x(wr_arg)})) / 100")
    target = pct / HUNDRED
    if target >= 1:
        return None
    return TargetCandidate(
        metric_id="win_rate", baseline=m.win_rate, target=target,
        arithmetic=f"{formula} = {_c(target)}", inputs=inputs,
    )


def _trades_per_day(m: CoreMetrics, sims: Sequence[SimResult]) -> TargetCandidate | None:
    caps = [s for s in sims
            if isinstance(s.rule, CapPerDay) and s.confidence.label in QUALIFYING_LABELS]
    if not caps:
        return None
    best = min(caps, key=lambda s: (-s.delta, s.rule.n))  # highest delta, then smaller n
    ref = sim_ref(best.rule)
    return TargetCandidate(
        metric_id="trades_per_day", baseline=m.trades_per_day, target=Decimal(best.rule.n),
        arithmetic=(f"best {best.confidence.label} daily cap: {best.rule.n} trades/day "
                    f"(simulated net change {_c(best.delta)})"),
        inputs={"n": f"{ref}.rule.n", "delta": f"{ref}.delta",
                "label": f"{ref}.confidence.label", "baseline": "core.trades_per_day"},
    )


def _scratch_parts(m: CoreMetrics) -> tuple[Decimal, Decimal]:
    """Scratch share of all decisions, and the average scratch net (0 with no scratches)."""
    assert m.avg_win is not None and m.avg_loss is not None
    if m.n_scratches == 0:
        return Decimal(0), Decimal(0)
    s = Decimal(m.n_scratches) / Decimal(m.n)
    scratch_net = m.net - m.n_wins * m.avg_win - m.n_losses * m.avg_loss
    return s, scratch_net / m.n_scratches


def expectancy_at_win_rate(m: CoreMetrics, wr: Decimal) -> Decimal | None:
    """Expectancy per decision at win rate `wr`, keeping avg win/loss and scratches as they are.

    (1 - s)(wr * avg_win - (1 - wr) * |avg_loss|) + s * avg_scratch_net, to the cent.
    At the trader's own win rate this equals their expectancy.
    """
    if m.avg_win is None or m.avg_loss is None or m.n == 0:
        return None
    s, scratch = _scratch_parts(m)
    value = (1 - s) * (wr * m.avg_win - (1 - wr) * abs(m.avg_loss)) + s * scratch
    return value.quantize(CENT, ROUND_HALF_EVEN)


def _expectancy(m: CoreMetrics, wr_target: TargetCandidate | None) -> TargetCandidate | None:
    if wr_target is None:
        return None
    twr = wr_target.target
    target = expectancy_at_win_rate(m, twr)
    if target is None:
        return None
    assert m.avg_win is not None and m.avg_loss is not None
    _, scratch = _scratch_parts(m)
    non = m.n - m.n_scratches
    shown = (twr, 1 - twr, m.avg_win, abs(m.avg_loss), scratch)
    note = "" if all(_q(v) == v for v in shown) else " (inputs rounded to 9 dp)"
    return TargetCandidate(
        metric_id="expectancy", baseline=m.expectancy, target=target,
        arithmetic=(f"({non}/{m.n}) × ({_x(twr)} × {_x(m.avg_win)} − {_x(1 - twr)} × "
                    f"{_x(abs(m.avg_loss))}) + ({m.n_scratches}/{m.n}) × {_x(scratch)} "
                    f"= {_c(target)}{note}"),
        inputs={"target_win_rate": "target.win_rate.target",
                "breakeven_wr": "core.breakeven_wr", "avg_win": "core.avg_win",
                "avg_loss": "core.avg_loss", "n": "core.n", "n_wins": "core.n_wins",
                "n_losses": "core.n_losses", "n_scratches": "core.n_scratches",
                "net": "core.net", "baseline": "core.expectancy"},
    )


def target_candidates(m: CoreMetrics, sims: Sequence[SimResult]) -> list[TargetCandidate]:
    """Candidates in order: win_rate, trades_per_day, expectancy; missing inputs are omitted."""
    wr = _win_rate(m)
    out = [wr, _trades_per_day(m, sims), _expectancy(m, wr)]
    return [c for c in out if c is not None]
