"""Target candidates for the "next 100 trades" table (metric | baseline | target | why).

Each candidate carries the formula with its values filled in and the engine
field ids it was built from, so the coach can cite them. A candidate whose
inputs are missing is omitted. Rule-break targets wait for adopted plans.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Decimal

from pydantic import BaseModel

from coach_engine.metrics import CoreMetrics
from coach_engine.simulate import CapPerDay, SimResult

CENT = Decimal("0.01")
HUNDRED = Decimal(100)
WIN_RATE_MARGIN_PTS = Decimal("1.5")  # percentage points above break-even
QUALIFYING_LABELS = frozenset({"strong", "worth_testing"})


class TargetCandidate(BaseModel):
    metric_id: str
    baseline: Decimal | None
    target: Decimal
    arithmetic: str  # human-readable formula with the values filled in
    inputs: dict[str, str]  # input name -> engine field id


def _c(x: Decimal) -> str:
    return f"{x.quantize(CENT, ROUND_HALF_EVEN):.2f}"


def _target_win_rate(breakeven_wr: Decimal) -> Decimal:
    pct = (breakeven_wr * HUNDRED + WIN_RATE_MARGIN_PTS).to_integral_value(rounding=ROUND_CEILING)
    return pct / HUNDRED


def _win_rate(m: CoreMetrics) -> TargetCandidate | None:
    if m.breakeven_wr is None:
        return None
    target = _target_win_rate(m.breakeven_wr)
    be_pct = m.breakeven_wr * HUNDRED
    return TargetCandidate(
        metric_id="win_rate", baseline=m.win_rate, target=target,
        arithmetic=(f"ceil(break-even {_c(be_pct)} + 1.5) / 100 "
                    f"= ceil({_c(be_pct + WIN_RATE_MARGIN_PTS)}) / 100 = {_c(target)}"),
        inputs={"breakeven_wr": "core.breakeven_wr", "baseline": "core.win_rate"},
    )


def _trades_per_day(m: CoreMetrics, sims: Sequence[SimResult]) -> TargetCandidate | None:
    caps = [s for s in sims
            if isinstance(s.rule, CapPerDay) and s.confidence.label in QUALIFYING_LABELS]
    if not caps:
        return None
    best = min(caps, key=lambda s: (-s.delta, s.rule.n))  # highest delta, then smaller n
    rid = best.rule.id
    return TargetCandidate(
        metric_id="trades_per_day", baseline=m.trades_per_day, target=Decimal(best.rule.n),
        arithmetic=(f"best {best.confidence.label} daily cap: {best.rule.n} trades/day "
                    f"(simulated net change {_c(best.delta)})"),
        inputs={"n": f"sim.{rid}.rule.n", "delta": f"sim.{rid}.delta",
                "label": f"sim.{rid}.confidence.label", "baseline": "core.trades_per_day"},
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
    return TargetCandidate(
        metric_id="expectancy", baseline=m.expectancy, target=target,
        arithmetic=(f"({non}/{m.n}) × ({_c(twr)} × {_c(m.avg_win)} − {_c(1 - twr)} × "
                    f"{_c(abs(m.avg_loss))}) + ({m.n_scratches}/{m.n}) × {_c(scratch)} "
                    f"= {_c(target)}"),
        inputs={"breakeven_wr": "core.breakeven_wr", "avg_win": "core.avg_win",
                "avg_loss": "core.avg_loss", "n": "core.n", "n_wins": "core.n_wins",
                "n_losses": "core.n_losses", "n_scratches": "core.n_scratches",
                "net": "core.net", "baseline": "core.expectancy"},
    )


def target_candidates(m: CoreMetrics, sims: Sequence[SimResult]) -> list[TargetCandidate]:
    """Candidates in order: win_rate, trades_per_day, expectancy; missing inputs are omitted."""
    wr = _win_rate(m)
    out = [wr, _trades_per_day(m, sims), _expectancy(m, wr)]
    return [c for c in out if c is not None]
