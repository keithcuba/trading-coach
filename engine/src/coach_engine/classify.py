"""Outcome classification (spec 9.1): scratch is tested first."""

from __future__ import annotations

from decimal import Decimal

from .models import Outcome, Trade


def outcome(gross: Decimal, costs: Decimal, net: Decimal) -> Outcome:
    """Scratch if |gross| <= round-trip costs; otherwise win if net > 0, else loss.

    The one definition of the outcome rule, shared by trades and decisions.
    """
    if abs(gross) <= costs:
        return "scratch"
    return "win" if net > 0 else "loss"


def classify(t: Trade) -> Outcome:
    return outcome(t.gross_usd, t.costs_usd, t.net_usd)
