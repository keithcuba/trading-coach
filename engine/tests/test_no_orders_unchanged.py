"""Ruling I1 (Task 29b review): with no order history, analyze output is byte-identical
to the engine before true R (commit 220022a, main at the time).

The hashes below are sha256 of the outputs that 220022a produced for these synthetic
fixtures, computed by the same steps as _outputs() (the CLI's -o file, i.e. to_json, and
llm_view as sorted, indented JSON). If a later task changes analyze output on purpose,
regenerate them from that task's code and say so in its report. e2e_stated_new was
regenerated when a stated stop began to add the `risk` section (risk.py): without that
section and its risk.* fields the output still hashed to the 220022a values.
"""
import hashlib
import json
from pathlib import Path

import pytest

from coach_engine.cli import main
from coach_engine.result import EngineResult

FIX = Path(__file__).parent / "fixtures"
MAP = {
    "account": "Account", "symbol": "Instrument", "side": "Action", "qty": "Quantity",
    "price": "Fill Price", "timestamp": "Time", "commission": "Commission", "fill_id": "ExecId",
    "timestamp_format": "%Y-%m-%d %H:%M:%S", "side_values": {"Buy": "B", "Sell": "S"},
}
E2E = ["--tz", "America/New_York", "--commission", "0.62",
       "--account-kind", "APEX-50K-0001=eval", "--account-kind", "TOPSTEP-7731=funded"]

# case -> (args after the csv, sha256 of to_json, sha256 of llm_view or None)
BEFORE = {
    "e2e": (E2E, "e8964384ee19f30c110aaedc3c7f74ff34323990c2ae7d8f3c25846a8b9379aa",
            "9c0fa390440a3877d290bd06f350c9d417b51cff01326be3e32a976ef58bdc75"),
    "e2e_stated_new": ([*E2E, "--stated-stop-pts", "5", "--level-hint", "new"],
                       "cb7fc46dd11f381b1b8461cde3f95fe475aaf829c6cde7e3994be5e3fe6feecb",
                       "8c44677de704ecbac1d75516f0f87d0b4af175e42c7ff7e854d1258686f37a8a"),
    # llm_view refuses this fixture (a short account name), before and after: to_json only
    "tradovate": (["--platform", "tradovate"],
                  "ff0b1ecd635d1a53fbd94da6c0b3888f67c96f1ee5505f369d0c6f978125c528", None),
}
CSV = {"e2e": "engine_e2e.csv", "e2e_stated_new": "engine_e2e.csv", "tradovate": "tradovate_sample.csv"}


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.mark.parametrize("case", sorted(BEFORE))
def test_analyze_without_orders_is_byte_identical(case, tmp_path):
    extra, want_json, want_view = BEFORE[case]
    if case.startswith("e2e"):
        (tmp_path / "map.json").write_text(json.dumps(MAP))
        extra = ["--map", str(tmp_path / "map.json"), *extra]
    out = tmp_path / "result.json"
    assert main(["analyze", str(FIX / CSV[case]), *extra, "-o", str(out)]) == 0
    assert _sha(out.read_bytes()) == want_json
    if want_view is not None:
        view = EngineResult.model_validate_json(out.read_text()).llm_view()
        assert _sha((json.dumps(view, indent=2, sort_keys=True) + "\n").encode()) == want_view
