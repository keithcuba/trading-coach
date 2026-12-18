"""Shared fixtures: a throwaway Postgres 16 cluster, a fresh database per test,
and the worker's env (token, master key). No network: the model is always a fake.

The cluster lives under a temp dir and listens on a Unix socket only. Set
TEST_DATABASE_URL to use an existing server instead (each test still gets its own
database, created from a template that holds sql/schema.sql).
"""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

import psycopg
import pytest

WORKER = Path(__file__).resolve().parents[1]
SCHEMA = WORKER / "sql" / "schema.sql"
ENGINE_FIXTURES = WORKER.parent / "engine" / "tests" / "fixtures"
PG_BIN = Path(os.environ.get("PG_BIN", "/usr/lib/postgresql/16/bin"))
TEMPLATE = "worker_template"
TOKEN = "test-token-3f9a7c"


def _run(args: list[str]) -> None:
    cmd = args
    if os.geteuid() == 0:  # initdb and postgres refuse to run as root
        cmd = ["runuser", "-u", "postgres", "--", *args]
    subprocess.run(cmd, check=True, capture_output=True)


@pytest.fixture(scope="session")
def pg_server():
    """Base conninfo (no dbname) for a server the tests own."""
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        yield url
        return
    tmp = Path(tempfile.mkdtemp(prefix="worker-pg-"))
    if os.geteuid() == 0:
        shutil.chown(tmp, "postgres")
    data = tmp / "data"
    _run([str(PG_BIN / "initdb"), "-D", str(data), "-U", "postgres", "-A", "trust", "--no-sync",
          "-E", "UTF8"])
    _run([str(PG_BIN / "pg_ctl"), "-D", str(data), "-l", str(tmp / "log"), "-w", "-o",
          f"-k {tmp} -c listen_addresses='' -c fsync=off -c max_connections=50", "start"])
    try:
        yield f"host={tmp} user=postgres"
    finally:
        _run([str(PG_BIN / "pg_ctl"), "-D", str(data), "-m", "immediate", "-w", "stop"])
        shutil.rmtree(tmp, ignore_errors=True)


def _conninfo(base: str, dbname: str) -> str:
    return psycopg.conninfo.make_conninfo(base, dbname=dbname)


@pytest.fixture(scope="session")
def pg_template(pg_server):
    with psycopg.connect(_conninfo(pg_server, "postgres"), autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {TEMPLATE}")
        c.execute(f"CREATE DATABASE {TEMPLATE}")
    with psycopg.connect(_conninfo(pg_server, TEMPLATE), autocommit=True) as c:
        c.execute(SCHEMA.read_text())
    return TEMPLATE


@pytest.fixture
def dsn(pg_server, pg_template, monkeypatch):
    """A fresh database with the schema; DATABASE_URL points at it."""
    name = f"t_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(_conninfo(pg_server, "postgres"), autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name} TEMPLATE {pg_template}")
    url = _conninfo(pg_server, name)
    monkeypatch.setenv("DATABASE_URL", url)
    yield url
    with psycopg.connect(_conninfo(pg_server, "postgres"), autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


@pytest.fixture
def conn(dsn):
    with psycopg.connect(dsn, autocommit=True) as c:
        yield c


@pytest.fixture(autouse=True)
def worker_env(monkeypatch):
    monkeypatch.setenv("WORKER_TOKEN", TOKEN)
    monkeypatch.setenv("ENCRYPTION_MASTER_KEY", base64.b64encode(b"k" * 32).decode())
    monkeypatch.delenv("COACH_MODEL", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture
def e2e_csv() -> Path:
    return ENGINE_FIXTURES / "engine_e2e.csv"


@pytest.fixture
def tradovate_csv() -> Path:
    return ENGINE_FIXTURES / "tradovate_sample.csv"


# the column map for engine_e2e.csv (engine/tests/test_cli.py MAP)
E2E_MAP = {
    "account": "Account", "symbol": "Instrument", "side": "Action", "qty": "Quantity",
    "price": "Fill Price", "timestamp": "Time", "commission": "Commission", "fill_id": "ExecId",
    "timestamp_format": "%Y-%m-%d %H:%M:%S", "side_values": {"Buy": "B", "Sell": "S"},
}
