"""Golden test: the engine on the founder's real export vs an independent hand check.

The data and the expected values live only in the gitignored golden/ folder at the
repo root (golden/expected.yaml, built from golden/handcheck.yaml). Without them
the test is skipped, so CI never needs the data. This file holds no trade figures.
"""
import json
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest
import yaml

from coach_engine.cli import main

GOLDEN = Path(__file__).resolve().parents[2] / "golden"
EXPECTED = GOLDEN / "expected.yaml"

pytestmark = pytest.mark.skipif(not EXPECTED.is_file(),
                                reason="golden/expected.yaml absent (private trader data)")

CENT = Decimal("0.01")
RATIO_TOL = Decimal("0.0001")


@pytest.fixture(scope="module")
def spec() -> dict:
    return yaml.safe_load(EXPECTED.read_text())


@pytest.fixture(scope="module")
def fields(spec, tmp_path_factory) -> dict:
    out = tmp_path_factory.mktemp("golden") / "result.json"
    args = ["analyze", str(GOLDEN / spec["csv"]), *spec["engine_args"], "-o", str(out)]
    assert main(args) == 0
    return json.loads(out.read_text())["registry"]["fields"]


def _value(fields: dict, fid: str) -> Decimal:
    assert fid in fields, f"engine has no field {fid}"
    v = fields[fid]["value"]
    assert v is not None, f"engine field {fid} is null"
    return Decimal(str(v))


def _engine(entry: dict, fields: dict) -> Decimal | None:
    if "id" in entry:
        return _value(fields, entry["id"])
    if "sum" in entry:
        return sum((_value(fields, f) for f in entry["sum"]), Decimal(0))
    if "num" in entry:
        num = sum((_value(fields, f) for f in entry["num"]), Decimal(0))
        den = sum((_value(fields, f) for f in entry["den"]), Decimal(0))
        return num / den
    if "absent" in entry:
        return None
    raise ValueError(f"entry has no engine side: {entry}")


def _mismatch(entry: dict, fields: dict) -> str | None:
    """None when the entry holds, else a one-line description."""
    kind, want = entry["kind"], Decimal(str(entry["expected"]))
    if "absent" in entry:
        if entry["absent"] in fields:
            return f"{entry['hand']}: {entry['absent']} exists, expected no such segment"
        return None if want == 0 else f"{entry['hand']}: absent engine field cannot give {want}"
    got = _engine(entry, fields)
    if kind == "usd":
        ok = got.quantize(CENT, rounding=ROUND_HALF_UP) == want
    elif kind in ("pct", "ratio", "pts"):
        ok = abs(got - want) <= RATIO_TOL
    elif kind == "count":
        ok = got == got.to_integral_value() and got == want
    else:
        raise ValueError(f"unknown kind {kind!r} in {entry['hand']}")
    if "id" in entry and fields[entry["id"]]["kind"] != kind:
        return f"{entry['hand']}: registry kind {fields[entry['id']]['kind']!r} != {kind!r}"
    return None if ok else f"{entry['hand']}: hand {want} vs engine {got}"


def test_golden_matches_handcheck(spec, fields):
    entries = spec["fields"]
    assert entries, "expected.yaml lists no fields"
    bad = [m for e in entries if (m := _mismatch(e, fields)) is not None]
    assert not bad, f"{len(bad)} of {len(entries)} golden fields differ:\n" + "\n".join(bad)
