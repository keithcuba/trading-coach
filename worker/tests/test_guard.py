"""The ASGI guard in front of the API: the worker token and the body-size cap are
checked before any request body is read, and unexpected errors never put a
message (which could hold trader data) in the logs or the response."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest
from fastapi.testclient import TestClient

import app as app_module
from app import app
from conftest import E2E_MAP, TOKEN

AUTH = {"X-Worker-Token": TOKEN}


def _call(path: str, headers: dict[str, str], chunks: list[bytes] | None = None):
    """Drive the ASGI app directly. Returns (status, body, number of receive() calls)."""
    chunks = list(chunks or [b""])
    calls = 0
    sent: list[dict] = []

    async def receive():
        nonlocal calls
        calls += 1
        if chunks:
            body = chunks.pop(0)
            return {"type": "http.request", "body": body, "more_body": bool(chunks)}
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "client": ("127.0.0.1", 1), "server": ("test", 80),
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }
    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], body, calls


BIG = str(10 * 1024 ** 3)  # a 10 GB multipart upload, as announced


@pytest.mark.parametrize("path", ["/preview", "/analyze", "/nope"])
def test_unauthenticated_large_body_is_refused_without_reading(path):
    headers = {"content-type": "multipart/form-data; boundary=x", "content-length": BIG}
    status, body, calls = _call(path, headers, [b"x" * 1024])
    assert status == 401
    assert calls == 0  # not one byte of the body was read


def test_wrong_token_is_refused_without_reading():
    headers = {"x-worker-token": "wrong", "content-length": BIG, "content-type": "multipart/form-data; boundary=x"}
    assert _call("/preview", headers, [b"x"])[::2] == (401, 0)


def test_unset_token_refuses_without_reading(monkeypatch):
    monkeypatch.delenv("WORKER_TOKEN")
    headers = {"x-worker-token": "", "content-length": "10"}
    assert _call("/preview", headers, [b"x" * 10])[::2] == (401, 0)


def test_authenticated_oversized_content_length_is_413_without_reading():
    headers = {**{k.lower(): v for k, v in AUTH.items()}, "content-length": BIG,
               "content-type": "multipart/form-data; boundary=x"}
    status, _, calls = _call("/preview", headers, [b"x"])
    assert (status, calls) == (413, 0)


def test_bad_content_length_is_400():
    headers = {**{k.lower(): v for k, v in AUTH.items()}, "content-length": "lots"}
    assert _call("/preview", headers, [b"x"])[::2] == (400, 0)


def test_chunked_body_over_the_cap_is_cut_off(monkeypatch):
    monkeypatch.setattr(app_module, "MAX_BODY_BYTES", 10_000)
    headers = {**{k.lower(): v for k, v in AUTH.items()}, "transfer-encoding": "chunked",
               "content-type": "multipart/form-data; boundary=x"}
    status, _, calls = _call("/preview", headers, [b"x" * 4096] * 100)
    assert status == 413
    assert calls <= 4  # stopped as soon as the running total passed the cap


def test_health_needs_no_token():
    status, body, _ = _call("/healthz", {}, [b""])
    assert status in (200, 405)  # GET-only route; reached without a token
    assert TestClient(app).get("/healthz").json() == {"ok": True}


def test_cap_covers_the_largest_legal_upload():
    assert app_module.MAX_BODY_BYTES >= app_module.MAX_FILES * app_module.MAX_FILE_BYTES


# --- M1: no 500s or tracebacks with trader data -------------------------------

def test_huge_csv_field_is_422_not_500(tmp_path):
    bad = b"Account," + b"A" * 200_000 + b"\nx,y\n"
    r = TestClient(app).post("/preview", files=[("files", ("big.csv", bad, "text/csv"))],
                             data={"platform": "auto"}, headers=AUTH)
    assert r.status_code == 422, r.text
    r = TestClient(app).post("/preview", files=[("files", ("big.csv", bad, "text/csv"))],
                             data={"platform": "mapped", "column_map": json.dumps(E2E_MAP)}, headers=AUTH)
    assert r.status_code == 422, r.text


def test_unexpected_parser_error_is_422_and_logs_the_type_only(e2e_csv, monkeypatch, caplog):
    from coach_engine.parsers import mapped as mapped_mod

    def boom(*a, **k):
        raise RuntimeError("row for APEX-50K-0001 at 5001.25")

    monkeypatch.setattr("parsing.parse_mapped", boom)
    assert mapped_mod.parse_mapped is not boom
    caplog.set_level(logging.DEBUG)
    r = TestClient(app).post("/preview", files=[("files", ("e.csv", e2e_csv.read_bytes(), "text/csv"))],
                             data={"platform": "mapped", "column_map": json.dumps(E2E_MAP)}, headers=AUTH)
    assert r.status_code == 422
    assert "APEX" not in r.text and "5001" not in r.text
    assert "APEX" not in caplog.text and "RuntimeError" in caplog.text


def test_unexpected_error_is_a_bare_500_with_the_type_logged(e2e_csv, monkeypatch, caplog):
    def boom(*a, **k):
        raise KeyError("APEX-50K-0001")

    monkeypatch.setattr(app_module, "_preview", boom)
    caplog.set_level(logging.DEBUG)
    r = TestClient(app).post("/preview", files=[("files", ("e.csv", e2e_csv.read_bytes(), "text/csv"))],
                             data={"platform": "mapped", "column_map": json.dumps(E2E_MAP)}, headers=AUTH)
    assert r.status_code == 500
    assert r.json() == {"detail": "internal error"}
    assert "APEX" not in caplog.text and "KeyError" in caplog.text
