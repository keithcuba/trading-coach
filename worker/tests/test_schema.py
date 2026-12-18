"""sql/schema.sql mirrors web/db/schema.ts (Drizzle, the source of truth for
migrations). This guards the columns the worker reads and writes; if the Drizzle
schema changes, update sql/schema.sql and this list together."""

import psycopg

# Task 20's tables, column for column, as the plan's phase 3 lists them.
EXPECTED = {
    "traders": {"id", "clerk_user_id", "tz", "stated_stop_pts", "level"},
    "accounts": {"id", "trader_id", "external_name", "kind", "commission_per_side",
                 "drawdown_limit", "drawdown_type"},
    "uploads": {"id", "trader_id", "platform", "source_tz", "status", "warnings", "created_at"},
    "fills": {"id", "upload_id", "account_id", "payload_enc", "fingerprint", "fill_id"},
    "reports": {"id", "trader_id", "kind", "engine_result_enc", "report_json", "status", "created_at"},
    "plans": {"id"},
    "jobs": {"id", "kind", "payload", "status", "attempts", "error"},
    "share_links": {"id"},
}


def _columns(conn) -> dict[str, set[str]]:
    rows = conn.execute(
        "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public'"
    ).fetchall()
    out: dict[str, set[str]] = {}
    for table, column in rows:
        out.setdefault(table, set()).add(column)
    return out


def test_schema_has_every_listed_column(conn):
    cols = _columns(conn)
    for table, expected in EXPECTED.items():
        assert table in cols, f"missing table {table}"
        assert expected <= cols[table], f"{table} lacks {sorted(expected - cols[table])}"


def test_encrypted_columns_are_bytea(conn):
    rows = dict(((t, c), d) for t, c, d in conn.execute(
        "SELECT table_name, column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = 'public'").fetchall())
    assert rows[("fills", "payload_enc")] == "bytea"
    assert rows[("reports", "engine_result_enc")] == "bytea"
    assert rows[("uploads", "warnings")] == "jsonb"
    assert rows[("jobs", "payload")] == "jsonb"


def test_report_kind_is_checked(conn):
    tid = conn.execute("INSERT INTO traders (clerk_user_id) VALUES ('u1') RETURNING id").fetchone()[0]
    try:
        conn.execute("INSERT INTO reports (trader_id, kind, status) VALUES (%s, 'weekly', 'pending')", (tid,))
    except psycopg.errors.CheckViolation:
        return
    raise AssertionError("reports.kind accepted a value other than initial|cycle")
