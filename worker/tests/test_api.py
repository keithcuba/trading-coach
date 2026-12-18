"""POST /preview and POST /analyze (Task 21, worker side)."""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import app
from coach_engine.cli import main as cli_main
from coach_engine.ingest import fill_fingerprint
from coach_engine.models import Fill
from conftest import E2E_MAP, FINGERPRINT_KEY, TOKEN, add_accounts
from crypto import Envelope, LocalKeyWrapper, keyed_fingerprint

AUTH = {"X-Worker-Token": TOKEN}


@pytest.fixture
def client():
    return TestClient(app)


def _files(*paths: Path):
    return [("files", (p.name, p.read_bytes(), "text/csv")) for p in paths]


def _cli(tmp_path: Path, args: list[str], capsys) -> dict:
    out = tmp_path / "cli.json"
    assert cli_main(["analyze", *args, "-o", str(out)]) == 0, capsys.readouterr().err
    return json.loads(out.read_text())


def _ct_file(src: Path, dst: Path) -> Path:
    """engine_e2e.csv as a Central-time platform would write it: every time an hour earlier."""
    rows = list(csv.DictReader(src.open(newline="")))
    for r in rows:
        r["Time"] = (datetime.strptime(r["Time"], "%Y-%m-%d %H:%M:%S") - timedelta(hours=1)
                     ).strftime("%Y-%m-%d %H:%M:%S")
    with dst.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return dst


# --- auth --------------------------------------------------------------------

@pytest.mark.parametrize("headers", [{}, {"X-Worker-Token": "wrong"}, {"X-Worker-Token": ""}])
def test_bad_token_is_401(client, e2e_csv, headers):
    for path in ("/preview", "/analyze"):
        r = client.post(path, files=_files(e2e_csv), data={"platform": "auto"}, headers=headers)
        assert r.status_code == 401, path


def test_unset_token_refuses_everything(client, e2e_csv, monkeypatch):
    monkeypatch.delenv("WORKER_TOKEN")
    r = client.post("/preview", files=_files(e2e_csv), headers={"X-Worker-Token": ""})
    assert r.status_code == 401


def test_health_needs_no_token(client):
    assert client.get("/healthz").json() == {"ok": True}


# --- preview -----------------------------------------------------------------

def test_preview_matches_cli_tradovate(client, tradovate_csv, tmp_path, capsys):
    r = client.post("/preview", files=_files(tradovate_csv), data={"platform": "auto"}, headers=AUTH)
    assert r.status_code == 200, r.text
    p = r.json()
    cli = _cli(tmp_path, [str(tradovate_csv), "--platform", "auto"], capsys)
    assert p["status"] == "ok" and p["platform"] == "tradovate"
    assert p["default_tz"] == "UTC"  # Parser.default_tz
    assert p["n_trades"] == cli["meta"]["n_trades"]
    assert p["date_range"] == {"from": cli["meta"]["date_from"], "to": cli["meta"]["date_to"]}
    assert p["roots"] == cli["meta"]["roots"]
    assert len(p["open_positions"]) == cli["meta"]["n_open_positions"]
    rows = list(csv.DictReader(tradovate_csv.open(newline="")))
    assert p["n_fills"] == sum(r["_active"].strip().lower() == "true" for r in rows)


def test_preview_matches_cli_mapped(client, e2e_csv, tmp_path, capsys):
    data = {"platform": "mapped", "column_map": json.dumps(E2E_MAP), "source_tz": "America/New_York"}
    r = client.post("/preview", files=_files(e2e_csv), data=data, headers=AUTH)
    assert r.status_code == 200, r.text
    p = r.json()
    map_path = tmp_path / "map.json"
    map_path.write_text(json.dumps(E2E_MAP))
    cli = _cli(tmp_path, [str(e2e_csv), "--map", str(map_path), "--tz", "America/New_York",
                          "--commission", "0.62"], capsys)
    assert p["n_fills"] == 107
    assert p["n_trades"] == cli["meta"]["n_trades"] == 51
    assert p["date_range"] == {"from": cli["meta"]["date_from"], "to": cli["meta"]["date_to"]}
    assert p["roots"] == cli["meta"]["roots"] == ["MES"]
    assert p["open_positions"] == [{
        "account": cli["open_positions"][0]["account"], "root": "MES", "expiry": "2026-03",
        "direction": "long", "qty": 1, "since": cli["open_positions"][0]["since"]}]
    assert p["accounts"] == ["APEX-50K-0001", "TOPSTEP-7731"]
    assert p["unreadable_rows"] == []
    assert p["tz_warning"] is None
    assert p["source_tz"] == "America/New_York"


def test_preview_lists_unreadable_rows(client, e2e_csv, tmp_path):
    lines = e2e_csv.read_text().splitlines()
    lines.insert(3, "APEX-50K-0001,NOPE 03-26,Buy,1,1.0,2026-03-02 09:35:00,0.62,X1")
    bad = tmp_path / "bad.csv"
    bad.write_text("\n".join(lines) + "\n")
    data = {"platform": "mapped", "column_map": json.dumps(E2E_MAP), "source_tz": "America/New_York"}
    p = client.post("/preview", files=_files(bad), data=data, headers=AUTH).json()
    assert p["unreadable_rows"] == [{"file": "bad.csv", "rows": [3]}]
    assert p["n_fills"] == 107


def test_ct_file_warns_then_ct_repreview_clears(client, e2e_csv, tmp_path):
    ct = _ct_file(e2e_csv, tmp_path / "ct.csv")
    data = {"platform": "mapped", "column_map": json.dumps(E2E_MAP), "source_tz": "America/New_York"}
    as_et = client.post("/preview", files=_files(ct), data=data, headers=AUTH).json()
    assert as_et["tz_warning"] and "time zone" in as_et["tz_warning"]
    assert as_et["tz_warning"] not in as_et["warnings"]  # shown once, as the cluster warning
    as_ct = client.post("/preview", files=_files(ct), data={**data, "source_tz": "America/Chicago"},
                        headers=AUTH).json()
    assert as_ct["tz_warning"] is None
    assert as_ct["source_tz"] == "America/Chicago"
    # confirming CT shifts every entry by one hour, back onto the ET original
    shift = timedelta(hours=1)
    for key in ("first_fill_at", "last_fill_at"):
        assert datetime.fromisoformat(as_ct[key]) - datetime.fromisoformat(as_et[key]) == shift
    assert as_ct["n_trades"] == as_et["n_trades"] == 51


def test_unknown_csv_goes_to_mapper_then_map_gives_preview(client, e2e_csv):
    r = client.post("/preview", files=_files(e2e_csv), data={"platform": "auto"}, headers=AUTH)
    assert r.status_code == 200
    m = r.json()
    assert m["status"] == "needs_mapping"
    assert m["file"] == "engine_e2e.csv"
    assert m["header"] == ["Account", "Instrument", "Action", "Quantity", "Fill Price", "Time",
                           "Commission", "ExecId"]
    assert m["map_fields"]["required"] == ["account", "symbol", "side", "qty", "price", "timestamp",
                                           "timestamp_format", "side_values"]
    # the client saves a ColumnMap and previews again with it
    data = {"platform": "mapped", "column_map": json.dumps(E2E_MAP)}
    p = client.post("/preview", files=_files(e2e_csv), data=data, headers=AUTH).json()
    assert p["status"] == "ok" and p["n_trades"] == 51
    assert p["default_tz"] == "America/New_York" and p["source_tz"] == "America/New_York"


def test_map_missing_columns_is_422(client, e2e_csv):
    bad = {**E2E_MAP, "price": "Avg Price"}
    r = client.post("/preview", files=_files(e2e_csv),
                    data={"platform": "mapped", "column_map": json.dumps(bad)}, headers=AUTH)
    assert r.status_code == 422 and "Avg Price" in r.json()["detail"]


@pytest.mark.parametrize("data", [
    {"platform": "mapped"},  # no map
    {"platform": "mapped", "column_map": "{not json"},
    {"platform": "ninja"},
    {"platform": "auto", "source_tz": "Mars/Olympus"},
])
def test_bad_input_is_422(client, e2e_csv, data):
    r = client.post("/preview", files=_files(e2e_csv), data=data, headers=AUTH)
    assert r.status_code == 422, r.text


def test_preview_merges_overlapping_files(client):
    from conftest import ENGINE_FIXTURES
    a = ENGINE_FIXTURES / "overlap_a.csv"
    data = {"platform": "mapped", "column_map": json.dumps(E2E_MAP), "source_tz": "America/New_York"}
    one = client.post("/preview", files=_files(a), data=data, headers=AUTH).json()
    both = client.post("/preview", files=_files(a, a), data=data, headers=AUTH).json()  # exported twice
    assert both["n_trades"] == one["n_trades"]
    assert any("duplicate" in w for w in both["warnings"])


def test_preview_has_no_database_dependency(client, e2e_csv, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "host=/nonexistent dbname=nope")
    data = {"platform": "mapped", "column_map": json.dumps(E2E_MAP)}
    assert client.post("/preview", files=_files(e2e_csv), data=data, headers=AUTH).status_code == 200


# --- analyze: store the confirmed upload, queue the report job ---------------

def _trader_and_upload(conn, platform="mapped", tz="America/New_York", accounts=True):
    tid = conn.execute("INSERT INTO traders (clerk_user_id) VALUES ('user_1') RETURNING id").fetchone()[0]
    uid = conn.execute("INSERT INTO uploads (trader_id, platform, source_tz)"
                       " VALUES (%s, %s, %s) RETURNING id", (tid, platform, tz)).fetchone()[0]
    if accounts:
        add_accounts(conn, tid)
    return tid, uid


def _analyze(client, uid, csv_path, **data):
    return client.post("/analyze", files=_files(csv_path),
                       data={"upload_id": str(uid), "column_map": json.dumps(E2E_MAP), **data}, headers=AUTH)


def _counts(conn) -> dict[str, int]:
    return {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in ("fills", "reports", "jobs", "accounts")}


def test_analyze_stores_encrypted_fills_and_queues_job(client, conn, e2e_csv):
    tid, uid = _trader_and_upload(conn)
    r = _analyze(client, uid, e2e_csv)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "queued" and out["n_fills"] == 107
    assert isinstance(out["job_id"], int)
    rows = conn.execute("SELECT trader_id, payload_enc, fingerprint FROM fills WHERE upload_id = %s",
                        (uid,)).fetchall()
    assert len(rows) == 107
    env = Envelope(LocalKeyWrapper.from_env())
    headers = set()
    fingerprints = []
    for trader_id, payload, fp in rows:
        assert trader_id == tid
        raw = bytes(payload)
        # 6+ byte needles: short ones turn up in random ciphertext by chance
        assert b"APEX-50K" not in raw and b"TOPSTEP-7731" not in raw and b'"symbol"' not in raw
        headers.add(raw[:64])  # version, wrapper id, L, wrapped key
        fill = Fill.model_validate_json(env.open(raw, "fills", str(tid)))
        assert fp == keyed_fingerprint(fill_fingerprint(fill), FINGERPRINT_KEY) != fill_fingerprint(fill)
        fingerprints.append(fp)
    assert len(headers) == 107  # one data key per fill
    status, warnings = conn.execute("SELECT status, warnings FROM uploads WHERE id = %s", (uid,)).fetchone()
    assert status == "parsed" and isinstance(warnings, list)
    jtid, kind, payload, jstatus, attempts, locked = conn.execute(
        "SELECT trader_id, kind, payload, status, attempts, locked_at FROM jobs WHERE id = %s",
        (out["job_id"],)).fetchone()
    assert (jtid, kind, jstatus, attempts, locked) == (tid, "report", "queued", 0, None)
    # ids and the report kind only
    assert payload == {"upload_id": str(uid), "report_id": out["report_id"], "report_kind": "initial"}
    rstatus, renc = conn.execute("SELECT status, report_enc FROM reports WHERE id = %s",
                                 (out["report_id"],)).fetchone()
    assert (rstatus, renc) == ("pending", None)


def test_unknown_accounts_get_needs_accounts_and_nothing_is_stored(client, conn, e2e_csv):
    tid, uid = _trader_and_upload(conn, accounts=False)
    add_accounts(conn, tid, {"APEX-50K-0001": {"kind": "eval", "commission_per_side": "0.62"}})
    before = _counts(conn)
    r = _analyze(client, uid, e2e_csv)
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "needs_accounts", "upload_id": str(uid), "accounts": ["TOPSTEP-7731"]}
    assert _counts(conn) == before  # no fills, report, job or guessed account
    assert conn.execute("SELECT status, warnings FROM uploads WHERE id = %s", (uid,)).fetchone() == ("pending", [])
    # the web creates the account, then retries the same upload: not a 409
    add_accounts(conn, tid, {"TOPSTEP-7731": {"kind": "funded", "commission_per_side": "0.62"}})
    r = _analyze(client, uid, e2e_csv)
    assert r.status_code == 200 and r.json()["status"] == "queued"
    assert conn.execute("SELECT count(*) FROM fills").fetchone()[0] == 107


def test_needs_accounts_lists_every_unknown_name_sorted(client, conn, e2e_csv):
    _, uid = _trader_and_upload(conn, accounts=False)
    r = _analyze(client, uid, e2e_csv)
    assert r.json()["accounts"] == ["APEX-50K-0001", "TOPSTEP-7731"]
    assert _counts(conn) == {"fills": 0, "reports": 0, "jobs": 0, "accounts": 0}


def test_accounts_of_another_trader_do_not_count(client, conn, e2e_csv):
    _, uid = _trader_and_upload(conn, accounts=False)
    other = conn.execute("INSERT INTO traders (clerk_user_id) VALUES ('user_2') RETURNING id").fetchone()[0]
    add_accounts(conn, other)
    r = _analyze(client, uid, e2e_csv)
    assert r.json()["status"] == "needs_accounts"
    assert conn.execute("SELECT count(*) FROM fills").fetchone()[0] == 0


def test_analyze_twice_is_409_and_stores_nothing_new(client, conn, e2e_csv):
    _, uid = _trader_and_upload(conn)
    assert _analyze(client, uid, e2e_csv).status_code == 200
    assert _analyze(client, uid, e2e_csv).status_code == 409
    assert conn.execute("SELECT count(*) FROM fills").fetchone()[0] == 107
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1


def test_analyze_failed_upload_is_409(client, conn, e2e_csv):
    _, uid = _trader_and_upload(conn)
    conn.execute("UPDATE uploads SET status = 'failed' WHERE id = %s", (uid,))
    assert _analyze(client, uid, e2e_csv).status_code == 409
    assert conn.execute("SELECT count(*) FROM fills").fetchone()[0] == 0


def test_analyze_unknown_upload_is_404(client, conn, e2e_csv):
    assert _analyze(client, "00000000-0000-0000-0000-000000000000", e2e_csv).status_code == 404


def test_analyze_unknown_format_returns_mapper(client, conn, e2e_csv):
    _, uid = _trader_and_upload(conn, platform="auto")
    r = client.post("/analyze", files=_files(e2e_csv), data={"upload_id": str(uid)}, headers=AUTH)
    assert r.status_code == 200 and r.json()["status"] == "needs_mapping"
    assert conn.execute("SELECT count(*) FROM fills").fetchone()[0] == 0


# --- M5: one platform shape for /preview and /analyze ---------------------------

def test_preview_platform_is_storable_and_listed_per_file(client, tradovate_csv, e2e_csv):
    p = client.post("/preview", files=_files(tradovate_csv), data={"platform": "auto"}, headers=AUTH).json()
    assert p["platform"] == "tradovate"
    assert p["files"] == [{"file": "tradovate_sample.csv", "platform": "tradovate"}]
    data = {"platform": "mapped", "column_map": json.dumps(E2E_MAP)}
    p = client.post("/preview", files=_files(e2e_csv), data=data, headers=AUTH).json()
    assert p["platform"] == "mapped" and p["files"] == [{"file": "engine_e2e.csv", "platform": "mapped"}]


def test_mixed_platforms_preview_as_auto(client, tradovate_csv, tmp_path, monkeypatch):
    import parsing
    from coach_engine.parsers.base import detect as real_detect

    class Other:
        name, default_tz = "otherplat", "UTC"

        def parse(self, path, tz):
            return real_detect(path).parse(path, tz)

    second = tmp_path / "second.csv"
    second.write_bytes(tradovate_csv.read_bytes())
    monkeypatch.setattr(parsing, "detect", lambda path: Other() if path.name == "1.csv" else real_detect(path))
    p = client.post("/preview", files=_files(tradovate_csv, second), data={"platform": "auto"}, headers=AUTH).json()
    assert p["platform"] == "auto"  # what the web stores in uploads.platform for a mixed upload
    assert p["files"] == [{"file": "tradovate_sample.csv", "platform": "tradovate"},
                          {"file": "second.csv", "platform": "otherplat"}]


def test_analyze_reports_platform_in_the_same_shape(client, conn, e2e_csv):
    _, uid = _trader_and_upload(conn)
    out = _analyze(client, uid, e2e_csv).json()
    assert out["platform"] == "mapped"
    assert out["files"] == [{"file": "engine_e2e.csv", "platform": "mapped"}]
