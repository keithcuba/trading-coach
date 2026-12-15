"""Outcome classification (spec 9.1): scratch is tested first."""

from __future__ import annotations

from .models import Outcome, Trade


def classify(t: Trade) -> Outcome:
    """Scratch if |gross| <= round-trip costs; otherwise win if net > 0, else loss."""
    if abs(t.gross_usd) <= t.costs_usd:
        return "scratch"
    return "win" if t.net_usd > 0 else "loss"
