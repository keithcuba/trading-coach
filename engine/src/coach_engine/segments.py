"""Segment cuts over decisions (spec 9.1, "Cuts"). Each cut maps every decision to one key.

1R is per root and per contract (spec 6): `r_by_root` maps a root to its 1R in
dollars per contract. A decision's result in R is net / (size x that root's R),
so one full stop-out is -1R at any size; a day's progress in R is the sum over
its decisions. Roots missing from the map have no R and count 0 toward it.
An RBasis adds per-decision 1R (a matched order stop, true_r) that wins over the
decision's root R; it is still a per-root Mapping, so it passes anywhere one does.
An RBasis with per_trade (the trader's own dollar risk, risk.py) makes 1R that amount
for the whole position at any size: a decision's result in R is net / per_trade.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import time, timedelta
from decimal import Decimal
from fractions import Fraction

from pydantic import BaseModel

from coach_engine.metrics import CoreMetrics, core_metrics
from coach_engine.models import Decision
from coach_engine.timeutil import ET

Groups = dict[str, list[Decision]]
RByRoot = Mapping[str, Decimal]

MIN_BUCKET_N = 20
REENTRY = timedelta(seconds=300)
_HOLD_EDGES = (timedelta(seconds=60), timedelta(seconds=300), timedelta(seconds=900))
OTHER = "other"


class Segment(BaseModel):
    cut: str
    key: str
    label: str
    decision_ids: list[str]
    metrics: CoreMetrics


def _ordered(pairs: Iterable[tuple[str, Decision]], order: list[str] | None = None,
             sort_key: Callable[[str], object] | None = None) -> Groups:
    """Group (key, decision) pairs; keys follow `order`, else `sort_key`. Decisions keep entry order."""
    raw: Groups = defaultdict(list)
    for k, d in pairs:
        raw[k].append(d)
    if order is not None:
        unknown = set(raw) - set(order)
        if unknown:
            raise ValueError(f"unexpected segment keys {sorted(unknown)}")
        ks = [k for k in order if k in raw]
    else:
        ks = sorted(raw, key=sort_key)
    return {k: sorted(raw[k], key=lambda d: (d.entry_ts, d.id)) for k in ks}


def _by_day(ds: list[Decision]) -> dict:
    days: dict = defaultdict(list)
    for d in ds:
        days[d.trading_day].append(d)
    return days


def _exited_before(d: Decision, same_day: list[Decision]) -> list[Decision]:
    """Same-day decisions (other than d) that exited at or before d's entry."""
    return [o for o in same_day if o is not d and o.exit_ts <= d.entry_ts]


def _previous(d: Decision, same_day: list[Decision]) -> Decision | None:
    earlier = _exited_before(d, same_day)
    return max(earlier, key=lambda o: (o.exit_ts, o.entry_ts, o.id)) if earlier else None


class RBasis(Mapping[str, Decimal]):
    """1R per root (the Mapping), plus 1R per decision id that wins over its root's:
    the decision's own planned risk per contract from a matched stop order. per_trade,
    when set, is 1R in dollars for a whole position and wins over both; the Mapping
    then only says which roots have a 1R."""

    def __init__(self, by_root: Mapping[str, Decimal],
                 by_decision: Mapping[str, Decimal] | None = None,
                 per_trade: Decimal | None = None) -> None:
        self.per_trade = per_trade
        self._by_root = dict(by_root)
        self.by_decision = dict(by_decision or {})

    def __getitem__(self, root: str) -> Decimal:
        return self._by_root[root]

    def __iter__(self) -> Iterator[str]:
        return iter(self._by_root)

    def __len__(self) -> int:
        return len(self._by_root)

    def for_decision(self, d: Decision) -> Decimal | None:
        return self.by_decision.get(d.id, self._by_root.get(d.root))


def check_r(r_by_root: RByRoot) -> None:
    """A per-root map of positive 1R values (dollars per contract)."""
    if not isinstance(r_by_root, Mapping):
        raise TypeError("1R must be a per-root map {root: dollars per contract}")
    for root, r in r_by_root.items():
        if not r > 0:
            raise ValueError(f"1R for {root} must be positive")
    if isinstance(r_by_root, RBasis):
        for did, r in r_by_root.by_decision.items():
            if not r > 0:
                raise ValueError(f"1R for decision {did} must be positive")
        if r_by_root.per_trade is not None and not r_by_root.per_trade > 0:
            raise ValueError("1R per trade must be positive")


def risk_of(d: Decision, r_by_root: RByRoot) -> Fraction | None:
    """1R for d's whole position in dollars, exact: the trader's dollar risk per trade
    (RBasis.per_trade), else size x 1R per contract, the decision's own (RBasis) or its
    root's. None if none is set."""
    if isinstance(r_by_root, RBasis):
        if r_by_root.per_trade is not None:
            return Fraction(r_by_root.per_trade)
        r = r_by_root.for_decision(d)
    else:
        r = r_by_root.get(d.root)
    return None if r is None else Fraction(d.size) * Fraction(r)


def r_multiple(d: Decision, r_by_root: RByRoot) -> Fraction | None:
    """d's result in R: net / its 1R (risk_of), exact. None if it has no 1R."""
    risk = risk_of(d, r_by_root)
    return None if risk is None else Fraction(d.net_usd) / risk


def day_progress_r(ds: Iterable[Decision], r_by_root: RByRoot) -> Fraction:
    """Sum of r_multiple over ds, exact (so -1R boundaries are exact). No-R roots add 0."""
    return sum((x for d in ds if (x := r_multiple(d, r_by_root)) is not None), Fraction(0))


def _next_after(d: Decision, same_day: list[Decision]) -> Decision | None:
    """The first same-day decision entered at or after d's exit, by (entry_ts, id)."""
    later = [o for o in same_day if o is not d and o.entry_ts >= d.exit_ts]
    return min(later, key=lambda o: (o.entry_ts, o.id)) if later else None


def loss_followups(ds: list[Decision]) -> tuple[int, int]:
    """(losses followed the same day, those whose next decision was bigger).

    Counted in losses, so "sized up after X of Y losses" reads straight off it.
    A loss is followed when a same-day decision was entered at or after its exit
    (the same "before" test as everywhere else); its next decision is the first
    such one by (entry_ts, id). The size_vs_prev segments count decisions instead
    (each by the latest decision exited before it), so their sums can differ
    when trades overlap.
    """
    days = _by_day(ds)
    followed = up = 0
    for d in ds:
        if d.outcome != "loss":
            continue
        nxt = _next_after(d, days[d.trading_day])
        if nxt is not None:
            followed += 1
            up += nxt.size > d.size
    return followed, up


# --- time -------------------------------------------------------------------

_EDGES = [time(9, 30), time(9, 40), time(9, 50), time(10, 0), time(10, 10), time(10, 20), time(10, 30)]
_EDGES += [time(h, m) for h in range(11, 16) for m in (0, 30)] + [time(16, 0)]
_BUCKETS = list(zip(_EDGES[:-1], _EDGES[1:], strict=True))


def _fmt_key(t: time) -> str:
    return f"{t.hour:02d}{t.minute:02d}"


def _fmt_label(t: time) -> str:
    return f"{t.hour}:{t.minute:02d}"


def _bucket(d: Decision) -> int | None:
    t = d.entry_ts.astimezone(ET).time()
    for i, (start, end) in enumerate(_BUCKETS):
        if start <= t < end:
            return i
    return None


def seg_time(ds: list[Decision], r_by_root: RByRoot) -> Groups:
    by_bucket: dict[int, list[Decision]] = defaultdict(list)
    other: list[Decision] = []
    for d in ds:
        b = _bucket(d)
        (other if b is None else by_bucket[b]).append(d)

    closed: list[list[int]] = []
    current: list[int] = []
    for b in sorted(by_bucket):
        current.append(b)
        if sum(len(by_bucket[x]) for x in current) >= MIN_BUCKET_N:
            closed.append(current)
            current = []
    if current:
        if closed:
            closed[-1].extend(current)
        else:
            closed.append(current)

    pairs: list[tuple[str, Decision]] = []
    for group in closed:
        key = f"{_fmt_key(_BUCKETS[group[0]][0])}-{_fmt_key(_BUCKETS[group[-1]][1])}"
        pairs += [(key, d) for b in group for d in by_bucket[b]]
    order = list(dict.fromkeys(k for k, _ in pairs)) + [OTHER]
    return _ordered(pairs + [(OTHER, d) for d in other], order)


def _time_label(key: str) -> str:
    if key == OTHER:
        return "Outside 9:30–16:00"
    a, b = key.split("-")
    return f"{_fmt_label(time(int(a[:2]), int(a[2:])))}–{_fmt_label(time(int(b[:2]), int(b[2:])))}"


# --- per-decision cuts ------------------------------------------------------

def _count_key(n: int) -> str:
    return "3+" if n >= 3 else str(n)


def seg_nth(ds: list[Decision], r_by_root: RByRoot) -> Groups:
    return _ordered(((_count_key(d.n_in_day), d) for d in ds), ["1", "2", "3+"])


DAY_STATES = ["first", "after_win", "after_loss", "after_scratch", "day_down_1r", "day_up", OTHER]


def _day_state(d: Decision, same_day: list[Decision], r_by_root: RByRoot) -> str:
    """Day down 1R: the day's progress in R (decisions exited before this entry) is
    <= -1, the same measure DailyStop uses. Day up: their net dollars are above 0."""
    if d.n_in_day == 1:
        return "first"
    before = _exited_before(d, same_day)
    if day_progress_r(before, r_by_root) <= -1:
        return "day_down_1r"
    if sum((o.net_usd for o in before), Decimal(0)) > 0:
        return "day_up"
    prev = _previous(d, same_day)
    if prev is None:
        return OTHER
    return f"after_{prev.outcome}"


def seg_day_state(ds: list[Decision], r_by_root: RByRoot) -> Groups:
    days = _by_day(ds)
    return _ordered(((_day_state(d, days[d.trading_day], r_by_root), d) for d in ds), DAY_STATES)


def _size_key(size: Decimal) -> str:
    return format(size.normalize(), "f")


def seg_size(ds: list[Decision], r_by_root: RByRoot) -> Groups:
    return _ordered(((_size_key(d.size), d) for d in ds), sort_key=Decimal)


SIZE_VS_PREV = ["up_after_loss", "same_after_loss", "down_after_loss", OTHER]


def _size_vs_prev(d: Decision, same_day: list[Decision]) -> str:
    prev = _previous(d, same_day)
    if prev is None or prev.outcome != "loss":
        return OTHER
    if d.size > prev.size:
        return "up_after_loss"
    return "same_after_loss" if d.size == prev.size else "down_after_loss"


def seg_size_vs_prev(ds: list[Decision], r_by_root: RByRoot) -> Groups:
    days = _by_day(ds)
    return _ordered(((_size_vs_prev(d, days[d.trading_day]), d) for d in ds), SIZE_VS_PREV)


def seg_direction(ds: list[Decision], r_by_root: RByRoot) -> Groups:
    return _ordered(((d.direction, d) for d in ds), ["long", "short"])


def seg_root(ds: list[Decision], r_by_root: RByRoot) -> Groups:
    return _ordered(((d.root, d) for d in ds), sort_key=str)


WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def seg_weekday(ds: list[Decision], r_by_root: RByRoot) -> Groups:
    return _ordered(((WEEKDAYS[d.trading_day.weekday()], d) for d in ds), WEEKDAYS)


HOLDS = ["<1m", "1-5m", "5-15m", ">15m"]


def _hold_key(d: Decision) -> str:
    held = d.exit_ts - d.entry_ts
    for edge, key in zip(_HOLD_EDGES, HOLDS[:-1], strict=True):
        if held < edge:
            return key
    return HOLDS[-1]


def seg_hold(ds: list[Decision], r_by_root: RByRoot) -> Groups:
    return _ordered(((_hold_key(d), d) for d in ds), HOLDS)


def _is_reentry(d: Decision, same_day: list[Decision]) -> bool:
    return any(
        o.outcome == "loss" and d.entry_ts - o.exit_ts <= REENTRY
        for o in _exited_before(d, same_day)
    )


def seg_reentry(ds: list[Decision], r_by_root: RByRoot) -> Groups:
    days = _by_day(ds)
    pairs = (("reentry_5m" if _is_reentry(d, days[d.trading_day]) else "not_reentry", d) for d in ds)
    return _ordered(pairs, ["reentry_5m", "not_reentry"])


def seg_added_to_loser(ds: list[Decision], r_by_root: RByRoot) -> Groups:
    return _ordered((("yes" if d.added_to_loser else "no", d) for d in ds), ["yes", "no"])


def seg_day_count(ds: list[Decision], r_by_root: RByRoot) -> Groups:
    days = _by_day(ds)
    return _ordered(((_count_key(len(days[d.trading_day])), d) for d in ds), ["1", "2", "3+"])


SEGMENTERS: dict[str, Callable[[list[Decision], RByRoot], Groups]] = {
    "time": seg_time,
    "nth": seg_nth,
    "day_state": seg_day_state,
    "size": seg_size,
    "size_vs_prev": seg_size_vs_prev,
    "direction": seg_direction,
    "root": seg_root,
    "weekday": seg_weekday,
    "hold": seg_hold,
    "reentry": seg_reentry,
    "added_to_loser": seg_added_to_loser,
    "day_count": seg_day_count,
}

_LABELS: dict[str, dict[str, str]] = {
    "nth": {"1": "1st trade of the day", "2": "2nd trade of the day", "3+": "3rd+ trade of the day"},
    "day_state": {
        "first": "First trade of the day", "after_win": "After a win", "after_loss": "After a loss",
        "after_scratch": "After a scratch", "day_down_1r": "Day down 1R or more", "day_up": "Day up",
        OTHER: "Other",
    },
    "size_vs_prev": {
        "up_after_loss": "Sized up after a loss", "same_after_loss": "Same size after a loss",
        "down_after_loss": "Sized down after a loss", OTHER: "Other",
    },
    "direction": {"long": "Long", "short": "Short"},
    "weekday": dict(zip(WEEKDAYS, ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
                                   "Saturday", "Sunday"], strict=True)),
    "hold": {"<1m": "Under 1 min", "1-5m": "1–5 min", "5-15m": "5–15 min", ">15m": "Over 15 min"},
    "reentry": {"reentry_5m": "Re-entry within 5 min of a loss", "not_reentry": "Not a quick re-entry"},
    "added_to_loser": {"yes": "Added to a loser", "no": "Did not add to a loser"},
    "day_count": {"1": "Days with 1 trade", "2": "Days with 2 trades", "3+": "Days with 3+ trades"},
}


def _label(cut: str, key: str) -> str:
    if cut == "time":
        return _time_label(key)
    if cut == "size":
        return f"{key} contract" + ("" if key == "1" else "s")
    if cut == "root":
        return key
    return _LABELS[cut][key]


def build_segments(ds: list[Decision], r_by_root: RByRoot) -> list[Segment]:
    """Every (cut, key) with at least one decision, cuts in SEGMENTERS order, keys in natural order."""
    check_r(r_by_root)
    out: list[Segment] = []
    for cut, fn in SEGMENTERS.items():
        for key, group in fn(ds, r_by_root).items():
            out.append(Segment(
                cut=cut, key=key, label=_label(cut, key),
                decision_ids=[d.id for d in group], metrics=core_metrics(group),
            ))
    return out
