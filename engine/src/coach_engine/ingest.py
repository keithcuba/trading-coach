"""Fill fingerprints and merging of overlapping uploads."""

from __future__ import annotations

import hashlib
from collections import defaultdict

from coach_engine.models import Fill


def fill_fingerprint(f: Fill) -> str:
    """sha256 of account|symbol|side|qty|price|ts-to-the-second."""
    price = format(f.price.normalize(), "f")
    ts = f.ts.replace(microsecond=0).isoformat()
    raw = f"{f.account}|{f.symbol}|{f.side}|{f.qty}|{price}|{ts}"
    return hashlib.sha256(raw.encode()).hexdigest()


def dedupe(existing: list[Fill], new: list[Fill]) -> tuple[list[Fill], int]:
    """Merge new fills into existing. Returns (merged sorted by ts, number of new fills dropped).

    If both fills have a fill_id, only the id decides. Otherwise the fingerprint decides.
    Each existing fill can absorb at most one new fill, so genuinely repeated identical fills survive.
    """
    by_id: dict[str, list[int]] = defaultdict(list)
    by_fp_noid: dict[str, list[int]] = defaultdict(list)  # existing fills without an id
    by_fp_all: dict[str, list[int]] = defaultdict(list)
    for i, e in enumerate(existing):
        fp = fill_fingerprint(e)
        by_fp_all[fp].append(i)
        if e.fill_id:
            by_id[e.fill_id].append(i)
        else:
            by_fp_noid[fp].append(i)

    used: set[int] = set()
    kept: list[Fill] = []
    dropped = 0
    for f in new:
        if f.fill_id:
            candidates = by_id.get(f.fill_id, []) + by_fp_noid.get(fill_fingerprint(f), [])
        else:
            candidates = by_fp_all.get(fill_fingerprint(f), [])
        match = next((i for i in candidates if i not in used), None)
        if match is None:
            kept.append(f)
        else:
            used.add(match)
            dropped += 1
    merged = sorted(existing + kept, key=lambda f: f.ts)  # stable: existing first on ties
    return merged, dropped
