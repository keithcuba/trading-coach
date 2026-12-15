from pathlib import Path

from coach_engine.ingest import dedupe, fill_fingerprint
from coach_engine.parsers.base import detect
from coach_engine.parsers.mapped import parse_mapped

FIX = Path(__file__).parent / "fixtures"
NY = "America/New_York"


def _a(cmap):
    return parse_mapped(FIX / "overlap_a.csv", cmap, NY).fills


def _b(cmap):
    cm = cmap.model_copy(update={"fill_id": None})
    return parse_mapped(FIX / "overlap_b_noids.csv", cm, NY).fills


def test_dedupe_by_fill_id(cmap):
    a = _a(cmap)
    merged, dropped = dedupe(a, a[5:])
    assert dropped == 5 and len(merged) == 10


def test_dedupe_same_fingerprint_different_ids_kept(cmap):
    a = _a(cmap)
    twin = a[0].model_copy(update={"fill_id": "OTHER"})
    assert fill_fingerprint(twin) == fill_fingerprint(a[0])
    merged, dropped = dedupe(a, [twin])
    assert dropped == 0 and len(merged) == 11


def test_dedupe_by_fingerprint_when_ids_missing(cmap):
    a, b = _a(cmap), _b(cmap)
    assert len(a) == 10 and len(b) == 7
    merged, dropped = dedupe(a, b)
    assert len(merged) == 13
    assert dropped == 4
    assert [f.ts for f in merged] == sorted(f.ts for f in merged)


def test_dedupe_is_idempotent(cmap):
    a, b = _a(cmap), _b(cmap)
    merged, _ = dedupe(a, b)
    again, dropped = dedupe(merged, b)
    assert dropped == 7 and len(again) == 13


def test_detect_with_empty_registry_returns_none():
    assert detect(FIX / "mapped_basic.csv") is None
