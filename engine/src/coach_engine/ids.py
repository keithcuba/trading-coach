"""Field id helpers shared by every module that builds or cites field ids.

A field id is dot-joined components of [A-Za-z0-9_-], at least two, and starts with
a letter ("seg.nth.3plus.win_rate"), so a number such as "5.0" is never a field id.
Segment keys and rule parameters are free text ("3+", "<1m", "1.5"), so each
becomes one safe token through safe_token(); sim_ref() gives a rule's id prefix.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from coach_engine.simulate import Rule

FIELD_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)+")
_SAFE_CHARS = re.compile(r"[A-Za-z0-9_-]")
_WORDS = {"+": "plus", "<": "lt", ">": "gt"}


def safe_token(key: str) -> str:
    """One id component: "3+" -> "3plus", "<1m" -> "lt1m", ">15m" -> "gt15m", "1.5" -> "1_5".

    Any other character outside [A-Za-z0-9_-] becomes "_". The registry rejects a
    duplicate id, so two keys that map to the same token fail loudly.
    """
    if not key:
        raise ValueError("empty id component")
    return "".join(c if _SAFE_CHARS.fullmatch(c) else _WORDS.get(c, "_") for c in key)


def sim_ref(rule: Rule) -> str:
    """A rule's id prefix: "sim.<kind>" plus its parameter as one safe token
    ("sim.cap_per_day.2", "sim.daily_stop.1_5", "sim.no_size_up_after_loss")."""
    kind, rid = rule.kind, rule.id
    if rid == kind:
        return f"sim.{kind}"
    if not rid.startswith(f"{kind}."):
        raise ValueError(f"rule id {rid!r} does not start with its kind {kind!r}")
    return f"sim.{kind}.{safe_token(rid[len(kind) + 1:])}"


def process_ref(rule: Rule) -> str:
    """A process rule's id prefix (EngineResult.process): sim_ref() with "process"
    for "sim" ("process.exit_at_plan")."""
    return "process." + sim_ref(rule).removeprefix("sim.")


def starter_ref(rule: Rule) -> str:
    """A starter rule's id prefix: sim_ref() with "starter" for "sim"
    ("starter.max_size.1", "starter.daily_stop.2")."""
    return "starter." + sim_ref(rule).removeprefix("sim.")
