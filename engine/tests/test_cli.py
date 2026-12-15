import json
from pathlib import Path

import pytest

from coach_engine.cli import main

FIX = Path(__file__).parent / "fixtures"

MAP = {
    "account": "Account", "symbol": "Instrument", "side": "Action", "qty": "Quantity",
    "price": "Fill Price", "timestamp": "Time", "commission": "Commission", "fill_id": "ExecId",
    "timestamp_format": "%Y-%m-%d %H:%M:%S", "side_values": {"Buy": "B", "Sell": "S"},
}

# Hand count for tests/fixtures/engine_e2e.csv (107 fills, MES 03-26, 12 trading days,
# 2026-03-02 .. 2026-03-17). Accounts APEX-50K-0001 (eval) and TOPSTEP-7731 (funded).
# Each day's decisions, in order. C = copied onto both accounts 1 s apart (2 trades, 4 fills),
# S = copied scale-in, 1 + 1 contract then one exit (2 trades, 6 fills), A = APEX only and
# T = TOPSTEP only (1 trade, 2 fills):
#   03-02 CCA  03-03 CT   03-04 CCC  03-05 SA   03-06 CCT  03-09 CAT
#   03-10 CC   03-11 CCA  03-12 CCA  03-13 SC   03-16 CT   03-17 CC
# C 19 + S 2 + A 5 + T 4 = 30 decisions; closed trades = 2 * 21 + 9 = 51;
# fills = 4 * 19 + 6 * 2 + 2 * 9 + 1 = 107, the last being an APEX buy at 15:20 on 03-17
# that is never closed (an open position: a warning, not a trade).
# APEX rows carry a commission; TOPSTEP rows are blank, so --commission is needed.
HAND_DECISIONS = 30
HAND_TRADES = 51


@pytest.fixture
def map_path(tmp_path) -> Path:
    p = tmp_path / "map.json"
    p.write_text(json.dumps(MAP))
    return p


def run(args, capsys) -> tuple[int, str, str]:
    code = main(args)
    out, err = capsys.readouterr()
    return code, out, err


def base_args(map_path, *csvs) -> list[str]:
    return ["analyze", *[str(c) for c in csvs], "--map", str(map_path), "--tz", "America/New_York",
            "--commission", "0.62", "--account-kind", "APEX-50K-0001=eval",
            "--account-kind", "TOPSTEP-7731=funded"]


def test_cli_end_to_end_on_fixture(map_path, tmp_path, capsys):
    out_path = tmp_path / "result.json"
    code, _, err = run(base_args(map_path, FIX / "engine_e2e.csv") + ["-o", str(out_path)], capsys)
    assert code == 0, err
    data = json.loads(out_path.read_text())
    fields = data["registry"]["fields"]
    assert fields["core.n"] == {"value": HAND_DECISIONS, "kind": "count"}
    assert data["core"]["n"] == data["meta"]["n"] == HAND_DECISIONS
    assert data["meta"]["n_trades"] == HAND_TRADES
    assert data["meta"]["n_days"] == 12
    assert (data["meta"]["date_from"], data["meta"]["date_to"]) == ("2026-03-02", "2026-03-17")
    assert data["meta"]["level"] == "experienced"
    assert data["meta"]["r_source"] == "median_loss"
    assert [a["kind"] for a in data["accounts"]] == ["eval", "funded"]
    assert [a["n_trades"] for a in data["accounts"]] == [26, 25]
    assert data["meta"]["n_open_positions"] == 1
    assert any("still open" in w["message"] and w["account"] == "APEX-50K-0001"
               for w in data["warnings"])


def test_cli_stdout_and_stated_stop(map_path, capsys):
    code, out, err = run(base_args(map_path, FIX / "engine_e2e.csv") + ["--stated-stop-pts", "5"],
                         capsys)
    assert code == 0, err
    data = json.loads(out)
    assert (data["meta"]["r_usd"], data["meta"]["r_source"]) == ("25", "stated")


def test_cli_same_file_twice_is_deduped(map_path, capsys):
    code, out, err = run(base_args(map_path, FIX / "engine_e2e.csv", FIX / "engine_e2e.csv"),
                         capsys)
    assert code == 0, err
    data = json.loads(out)
    assert data["core"]["n"] == HAND_DECISIONS
    assert any("107 duplicate fill(s)" in w["message"] for w in data["warnings"])


def test_cli_mapped_basic(map_path, capsys):
    # mapped_basic.csv: MES round trip (A1, A2), MES short opened by A3 whose closing row (A4)
    # is unreadable, MNQ round trip (A5, A6): 2 decisions, both winners, one open position.
    code, out, err = run(["analyze", str(FIX / "mapped_basic.csv"), "--map", str(map_path),
                          "--tz", "America/New_York", "--commission", "0.75",
                          "--stated-stop-pts", "MES=4"], capsys)
    assert code == 0, err
    data = json.loads(out)
    assert data["registry"]["fields"]["core.n"]["value"] == 2
    msgs = [w["message"] for w in data["warnings"]]
    assert "1 row(s) could not be read and were skipped." in msgs
    assert any("still open" in m for m in msgs)
    assert data["meta"]["r_usd"] == "20"


@pytest.mark.parametrize("extra, needle", [
    (["--tz", "Mars/Olympus"], "time zone"),
    (["--account-kind", "X=demo"], "account kind"),
    (["--commission", "abc"], "commission"),
    (["--platform", "nosuch"], "platform"),
])
def test_cli_bad_input_exits_nonzero(map_path, capsys, extra, needle):
    code, _, err = run(base_args(map_path, FIX / "engine_e2e.csv") + extra, capsys)
    assert code != 0
    assert needle in err.lower()


def test_cli_missing_file_and_map(map_path, tmp_path, capsys):
    code, _, err = run(base_args(map_path, tmp_path / "nope.csv"), capsys)
    assert code != 0 and "nope.csv" in err
    code, _, err = run(["analyze", str(FIX / "engine_e2e.csv"), "--tz", "America/New_York"], capsys)
    assert code != 0 and "--map" in err


def test_cli_missing_commission_is_clear(map_path, capsys):
    args = base_args(map_path, FIX / "engine_e2e.csv")
    i = args.index("--commission")
    del args[i:i + 2]
    code, _, err = run(args, capsys)
    assert code != 0
    assert "commission" in err.lower() and "TOPSTEP-7731" in err


def test_cli_no_losses_without_stop(map_path, capsys):
    code, _, err = run(["analyze", str(FIX / "mapped_basic.csv"), "--map", str(map_path),
                        "--tz", "America/New_York", "--commission", "0.75"], capsys)
    assert code != 0
    assert "need a stated stop or at least one loss" in err
