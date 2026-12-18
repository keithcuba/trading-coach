import json
from decimal import Decimal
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


@pytest.mark.parametrize("extra, needle", [
    (["--stated-stop-pts", "ZZZ=5"], "unknown root 'ZZZ'"),
    (["--stated-stop-pts", "MNQ=10"], "MNQ"),  # a known root that the files never trade
    (["--account-kind", "GHOST-1=eval"], "GHOST-1"),
    (["--commission", "GHOST-2=0.5"], "GHOST-2"),
])
def test_cli_rejects_names_not_in_the_files(map_path, capsys, extra, needle):
    code, out, err = run(base_args(map_path, FIX / "engine_e2e.csv") + extra, capsys)
    assert code == 1 and out == ""
    assert err.startswith("coach-engine: error: ") and err.count("\n") == 1
    assert needle in err
    if "MNQ" in needle:
        assert "not traded" in err
    if "GHOST" in needle:
        assert "not in the files" in err


@pytest.mark.parametrize("content", [b"{not json", b'{"account": "Account"}', b"\xff\xfe\x00{bad"])
def test_cli_bad_map_file_is_one_line(tmp_path, capsys, content):
    bad = tmp_path / "map.json"
    bad.write_bytes(content)
    code, out, err = run(["analyze", str(FIX / "engine_e2e.csv"), "--map", str(bad),
                          "--tz", "America/New_York", "--commission", "0.62"], capsys)
    assert code == 1 and out == ""
    assert err.startswith("coach-engine: error: ") and err.count("\n") == 1
    assert "map file" in err and "Traceback" not in err


def test_cli_stop_only_for_other_root_needs_a_primary_loss(map_path, capsys):
    # mapped_basic trades MES (primary, by tie-break) and MNQ: a stop only for MNQ leaves MES on
    # the median-loss fallback, which here has no loss, so the run fails with a clear message.
    code, _, err = run(["analyze", str(FIX / "mapped_basic.csv"), "--map", str(map_path),
                        "--tz", "America/New_York", "--commission", "0.75",
                        "--stated-stop-pts", "MNQ=10"], capsys)
    assert code == 1
    assert "need a stated stop or at least one loss" in err and "MES" in err


# Hand count for tests/fixtures/tradovate_sample.csv (20 fills, one account ACC1, commission
# in the file). Points per contract and gross: 02-09 MESH6 short -4 (-20.00); 03-16 MESH6
# short -4 (-20.00); 03-16 MESM6 short -5 (-25.00); 03-20 MESM6 long +9.5 (+47.50); 04-20
# MESM6 short 2+1, FIFO +6.5 +5.25 -3.25 (+42.50); 05-07 ESM6 2-lot long -2.5 (-250.00);
# 08-06 MESU6 long 2, +10.5 +12.5 (+115.00); 11-27 MESZ6 short 2+2, -7.5 x2 -3.75 x2 (-112.50).
# Gross -222.50; costs (sum of fill commissions) 14.26; net -236.76. 3 wins, 5 losses.
def test_cli_tradovate_end_to_end_on_fixture(tmp_path, capsys):
    out_path = tmp_path / "result.json"
    code, _, err = run(["analyze", str(FIX / "tradovate_sample.csv"), "--platform", "tradovate",
                        "--stated-stop-pts", "MES=5", "-o", str(out_path)], capsys)
    assert code == 0, err
    data = json.loads(out_path.read_text())
    meta, core = data["meta"], data["core"]
    assert (meta["n"], meta["n_trades"], meta["n_days"], meta["n_open_positions"]) == (8, 8, 7, 0)
    assert (meta["date_from"], meta["date_to"]) == ("2026-02-09", "2026-11-27")
    assert meta["roots"] == ["ES", "MES"]
    assert (core["n_wins"], core["n_losses"], core["n_scratches"]) == (3, 5, 0)
    assert Decimal(core["gross"]) == Decimal("-222.50")
    assert Decimal(core["costs"]) == Decimal("14.26")
    assert Decimal(core["net"]) == Decimal("-236.76")
    assert [a["account"] for a in data["accounts"]] == ["ACC1"]
    assert any("clock" in w["message"] for w in data["warnings"])


def test_cli_platform_auto_detects_tradovate(capsys):
    code, out, err = run(["analyze", str(FIX / "tradovate_sample.csv"), "--platform", "auto"], capsys)
    assert code == 0, err
    assert json.loads(out)["meta"]["n_trades"] == 8


def test_cli_platform_auto_unknown_header(map_path, capsys):
    code, _, err = run(["analyze", str(FIX / "mapped_basic.csv"), "--platform", "auto"], capsys)
    assert code == 1
    assert "mapped_basic.csv" in err and "--platform mapped" in err


def test_cli_mapped_still_needs_tz(map_path, capsys):
    code, _, err = run(["analyze", str(FIX / "engine_e2e.csv"), "--map", str(map_path),
                        "--commission", "0.62"], capsys)
    assert code == 1
    assert "--tz" in err
