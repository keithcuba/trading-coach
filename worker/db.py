"""Postgres access (psycopg 3, plain SQL). DATABASE_URL names the database."""

from __future__ import annotations

import os

import psycopg


def dsn() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    return url


def connect(url: str | None = None) -> psycopg.Connection:
    """An autocommit connection: callers group writes with conn.transaction()."""
    return psycopg.connect(url or dsn(), autocommit=True)
