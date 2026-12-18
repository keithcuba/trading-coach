"""The test database is built from web/drizzle (the web app's migrations), never a
mirror. These tests pin the parts of docs/worker-contract.md the worker relies on,
so a schema change that would break the worker fails here."""

from pathlib import Path

import psycopg
import pytest

import app
import jobs
from conftest import WORKER, migration_files


def _enum(conn, name: str) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid"
        " WHERE t.typname = %s ORDER BY e.enumsortorder", (name,)).fetchall()]


def _columns(conn) -> dict[tuple[str, str], tuple[str, str, str | None]]:
    return {(t, c): (d, n, default) for t, c, d, n, default in conn.execute(
        "SELECT table_name, column_name, data_type, is_nullable, column_default"
        " FROM information_schema.columns WHERE table_schema = 'public'").fetchall()}


def test_no_hand_written_schema_mirror():
    assert not (WORKER / "sql").exists()
    files = migration_files()
    assert files and all(p.exists() for p in files)
    assert all(Path(p).parent.name == "drizzle" for p in files)


def test_status_words_match_the_database_enums(conn):
    assert _enum(conn, "upload_status") == ["pending", "parsed", "failed"]
    assert _enum(conn, "report_status") == ["pending", "ready", "held", "failed"]
    assert _enum(conn, "job_status") == ["queued", "running", "done", "failed"]
    assert set(_enum(conn, "report_kind")) == set(app.REPORT_KINDS)
    # the engine's AccountInfo words
    assert set(_enum(conn, "account_kind")) == {"live", "eval", "funded", "sim"}
    assert set(_enum(conn, "drawdown_type")) == {"eod", "intraday_trailing", "static"}


def test_columns_the_worker_uses(conn):
    cols = _columns(conn)
    assert cols[("jobs", "id")][0] == "bigint"
    assert cols[("jobs", "trader_id")][:2] == ("uuid", "NO")
    assert cols[("jobs", "locked_at")][0] == "timestamp with time zone"
    assert cols[("fills", "trader_id")][:2] == ("uuid", "NO")
    for t, c in [("fills", "payload_enc"), ("reports", "engine_result_enc"), ("reports", "report_enc")]:
        assert cols[(t, c)][0] == "bytea"
    assert ("reports", "report_json") not in cols  # no plaintext report column
    assert cols[("traders", "level")][1] == "YES"  # NULL = the engine decides
    assert cols[("accounts", "commission_per_side")][1] == "NO"
    assert cols[("accounts", "kind")][1:] == ("NO", None)  # never defaulted


def test_job_lease_check_constraint(conn):
    tid = conn.execute("INSERT INTO traders (clerk_user_id) VALUES ('u1') RETURNING id").fetchone()[0]
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("INSERT INTO jobs (trader_id, kind, status) VALUES (%s, 'report', 'running')", (tid,))
    assert jobs.MAX_ATTEMPTS >= 1


def test_fingerprint_must_be_hmac_hex(conn):
    assert "fills_fingerprint_hmac_hex" in {r[0] for r in conn.execute(
        "SELECT conname FROM pg_constraint WHERE conrelid = 'fills'::regclass").fetchall()}
