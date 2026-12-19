"""Founder ruling: time held follows the stop loss and the profit target, never a
clock. The checker refuses hold-time rules (hold_time_rule) and pricing the skip of
a hold-time group (hold_time_skip); describing hold times passes."""

import pytest

from coach_engine.coach.checker import check
from coach_engine.result import EngineResult
from coach_engine.simulate import Rule
from test_checker import _with, big  # noqa: F401  (fixture)
from typing import get_args


@pytest.mark.parametrize("text", [
    "Avoid trades under a minute.",
    "Avoid trades under {find.1.n} minutes.",
    "Hold for at least {find.1.n} minutes.",
    "Hold your trades for at least a few minutes.",
    "Keep them for longer than a minute.",
    "Hold at least a minute before you decide.",
    "Hold your winners longer.",
    "Skip short trades.",
    "Stop taking quick scalps.",
    "Don't take trades shorter than your average.",
    "No trades under a minute.",
    "Never exit before a minute.",
    "Don't close a trade in under {find.1.n} seconds.",
    "Wait a few minutes before exiting.",
    "Set a minimum hold time.",
    "Use a hold-time rule.",
    "A time-based exit would help.",
    "Give each trade at least {find.1.n} minutes.",
    "Stay in each trade for at least two minutes.",
    "Stay in your trades for longer than a minute.",
    "Let trades run for at least a minute.",
    "Hold your winners longer than your losers.",
])
def test_hold_time_rules_flag(big, text):  # noqa: F811
    vs = check(_with("playbook", 0, why=text), big)
    assert "hold_time_rule" in {v.code for v in vs}, (text, vs)


@pytest.mark.parametrize("text", [
    "Your short hold times netted {find.1.net}.",
    "Trades under a minute netted {find.1.net}.",
    "You held winners for less time than losers.",
    "You held winners longer than losers.",
    "A short hold time is not the issue here.",
    "Most of your quick exits came before your stop or your target was reached.",
    "Exit only at your stop or your target.",
    "Take fewer trades within the first hour of your session.",
    "Your trades held under a minute won {find.1.win_rate}.",
    "Holding losers longer than winners cost you money.",
    "Holding losers longer than winners was your costliest habit.",
])
def test_hold_time_descriptions_pass(big, text):  # noqa: F811
    vs = check(_with("playbook", 0, why=text), big)
    assert "hold_time_rule" not in {v.code for v in vs}, (text, vs)


def _hold(result: EngineResult) -> EngineResult:
    """big with find.1 relabelled as a hold-time finding (cut "hold")."""
    f1 = result.findings[0].model_copy(update={"cut": "hold", "key": "<1m"})
    return result.model_copy(update={"findings": [f1, *result.findings[1:]]})


@pytest.mark.parametrize("text", [
    "Trades under a minute cost you {find.1.impact|abs}; skipping them would have saved you that.",
    "Skipping {find.1.label} would have saved you {find.1.impact|abs}.",
    "Those trades cost you {find.1.impact|abs}. Avoiding them would have added that back.",
    "Trades under a minute cost you {find.1.impact|abs}. Cut them and you'd keep that.",
])
def test_hold_time_skip_flags(big, text):  # noqa: F811
    vs = check(_with("findings", 0, evidence=text), _hold(big))
    assert "hold_time_skip" in {v.code for v in vs}, (text, vs)


@pytest.mark.parametrize("text", [
    "{find.1.label} cost you {find.1.impact|abs}: exits made by hand before your stop or your target.",
    "Skipping {find.2.label} would have saved you {find.2.impact|abs}.",  # not a hold-time group
])
def test_hold_time_skip_passes(big, text):  # noqa: F811
    vs = check(_with("findings", 0, evidence=text), _hold(big))
    assert "hold_time_skip" not in {v.code for v in vs}, (text, vs)


@pytest.mark.parametrize("text", [
    # The hold-time sentence system.md asks for: the finding's own cost, then exits at
    # the stop or target. A finding's impact is not an exits price (review I1 of the rereview).
    "{find.1.label} cost you {find.1.impact|abs}: exits made by hand before your stop or your target.",
    "Trades under a minute cost you {find.1.impact|abs}, mostly exits made by hand before your stop or target.",
])
def test_hold_time_cost_with_exit_plan_passes_every_check(big, text):  # noqa: F811
    vs = check(_with("findings", 0, evidence=text), _hold(big))
    assert vs == [], (text, vs)


def test_same_skip_line_on_other_finding_is_fine(big):  # noqa: F811
    text = "Skipping them would have saved you {find.1.impact|abs}."
    assert "hold_time_skip" not in {v.code for v in check(_with("findings", 0, evidence=text), big)}
    assert "hold_time_skip" in {v.code for v in check(_with("findings", 0, evidence=text), _hold(big))}


def test_no_rule_kind_on_time_held():
    """No RuleSpec kind keys on time held: the engine can't simulate or offer one."""
    for model in get_args(Rule):
        fields = set(model.model_fields)
        assert not any("hold" in f or "second" in f for f in fields), model
        assert "hold" not in model.model_fields["kind"].default
