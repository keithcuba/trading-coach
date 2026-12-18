"""The report pipeline as a job (Task 22, worker side): dedupe/merge, analyze,
write_report, store. The model is always a fake."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

import jobs
from app import app
from coach_engine.coach.resolve import ResolvedReport
from coach_engine.result import EngineResult
from conftest import E2E_MAP, TOKEN, add_accounts
from crypto import Envelope, LocalKeyWrapper
from fakes import CLEAN_DRAFT, DIGIT_DRAFT, FakeClient, clean_for, reply

AUTH = {"X-Worker-Token": TOKEN}
ACCOUNTS = ("APEX-50K-0001", "TOPSTEP-7731")


def _trader(conn, accounts: bool = True, **cols) -> str:
    cols = {"clerk_user_id": "user_1", **cols}
    names = ", ".join(cols)
    marks = ", ".join(["%s"] * len(cols))
    tid = str(conn.execute(f"INSERT INTO traders ({names}) VALUES ({marks}) RETURNING id",
                           list(cols.values())).fetchone()[0])
    if accounts:
        add_accounts(conn, tid)
    return tid


def _upload(conn, tid: str, csv_path: Path, report_kind: str = "initial") -> dict:
    uid = conn.execute("INSERT INTO uploads (trader_id, platform, source_tz)"
                       " VALUES (%s, 'mapped', 'America/New_York') RETURNING id",
                       (tid,)).fetchone()[0]
    r = TestClient(app).post(
        "/analyze", files=[("files", (csv_path.name, csv_path.read_bytes(), "text/csv"))],
        data={"upload_id": str(uid), "column_map": json.dumps(E2E_MAP), "report_kind": report_kind},
        headers=AUTH)
    assert r.status_code == 200, r.text
    return r.json()


def _report(conn, rid: str):
    """(status, decrypted report JSON or None, engine_result_enc, kind)."""
    tid, status, report_enc, enc, kind = conn.execute(
        "SELECT trader_id, status, report_enc, engine_result_enc, kind FROM reports WHERE id = %s",
        (rid,)).fetchone()
    body = None
    if report_enc is not None:
        body = json.loads(Envelope(LocalKeyWrapper.from_env()).open(bytes(report_enc), "reports", str(tid)))
    return status, body, enc, kind


def _job(conn, jid: int):
    return conn.execute("SELECT status, attempts, error FROM jobs WHERE id = %s", (jid,)).fetchone()


def _decrypt_result(blob: bytes, tid: str) -> EngineResult:
    env = Envelope(LocalKeyWrapper.from_env())
    return EngineResult.model_validate_json(env.open(bytes(blob), "reports", tid))


@pytest.fixture
def ready(conn, e2e_csv):
    tid = _trader(conn)
    out = _upload(conn, tid, e2e_csv)
    return tid, out


# --- the brief's tests -------------------------------------------------------

def test_pipeline_produces_report_with_model_mocked(dsn, conn, ready):
    tid, out = ready
    fake = FakeClient([reply(CLEAN_DRAFT)])
    assert jobs.run_one(dsn, client=fake) == out["job_id"]
    assert _job(conn, out["job_id"]) == ("done", 1, None)
    status, report_json, enc, kind = _report(conn, out["report_id"])
    assert (status, kind) == ("ready", "initial")
    report = ResolvedReport.model_validate(report_json)
    assert report.headline.startswith("Over this record your net is ")
    assert report.footer.startswith("Not investment advice")
    result = _decrypt_result(enc, tid)
    assert result.meta.n_trades == 51 and result.meta.n == 30
    assert {a.kind for a in result.accounts} == {"eval", "funded"}
    # one model call; no account names or fill ids in it
    assert len(fake.requests) == 1
    sent = json.dumps(fake.requests, default=str)
    assert not any(a in sent for a in ACCOUNTS)
    assert not any(fid in sent for fid in result.fill_ids)


def test_held_report_never_stores_numbers(dsn, conn, ready):
    tid, out = ready
    fake = FakeClient([reply(DIGIT_DRAFT)] * 3)
    jobs.run_one(dsn, client=fake)
    assert len(fake.requests) == 3
    assert _job(conn, out["job_id"])[0] == "done"
    status, report_json, enc, _ = _report(conn, out["report_id"])
    assert status == "held"
    text = json.dumps(report_json)
    assert not re.search(r"[0-9]", text), text
    assert "412" not in text and "core.net" not in text and "dollars" not in text
    assert report_json["held"] is True
    assert [a["outcome"] for a in report_json["attempts"]] == ["violations"] * 3
    assert report_json["attempts"][0]["codes"] == ["bare_digit"]
    # the engine result is kept, encrypted, for the manual check
    assert _decrypt_result(enc, tid).meta.n_trades == 51


# --- worker extras ------------------------------------------------------------

def test_encrypted_payloads_are_not_plaintext(dsn, conn, ready):
    jobs.run_one(dsn, client=FakeClient([reply(CLEAN_DRAFT)]))
    enc, renc = (bytes(x) for x in conn.execute("SELECT engine_result_enc, report_enc FROM reports").fetchone())
    for needle in (b"APEX", b"TOPSTEP", b"core.net", b"n_trades", b"MES", b"headline"):
        assert needle not in enc and needle not in renc
    for (blob,) in conn.execute("SELECT payload_enc FROM fills").fetchall():
        assert b"APEX" not in bytes(blob) and b"price" not in bytes(blob)


def test_failing_job_records_error_and_attempts(dsn, conn):
    tid = _trader(conn)
    rid = conn.execute("INSERT INTO reports (trader_id, kind, status) VALUES (%s, 'initial', 'pending')"
                       " RETURNING id", (tid,)).fetchone()[0]
    uid = conn.execute("INSERT INTO uploads (trader_id, platform, source_tz) VALUES (%s, 'mapped', 'UTC')"
                       " RETURNING id", (tid,)).fetchone()[0]
    jid = jobs.enqueue(conn, tid, "report", {"upload_id": str(uid), "report_id": str(rid),
                                             "report_kind": "initial"})
    for n in range(1, jobs.MAX_ATTEMPTS + 1):
        assert jobs.run_one(dsn, client=FakeClient([])) == jid
        status, attempts, error = _job(conn, jid)
        assert attempts == n
        assert error and "no fills" in error
        assert status == ("failed" if n == jobs.MAX_ATTEMPTS else "queued")
    assert jobs.run_one(dsn, client=FakeClient([])) is None  # given up: not claimed again
    assert _report(conn, str(rid))[0] == "failed"


def test_unknown_job_kind_fails(dsn, conn):
    jid = jobs.enqueue(conn, _trader(conn), "nope", {})
    jobs.run_one(dsn, client=FakeClient([]))
    status, attempts, error = _job(conn, jid)
    assert attempts == 1 and "unknown job kind" in error


def test_job_is_idempotent(dsn, conn, ready):
    tid, out = ready
    jobs.run_one(dsn, client=FakeClient([reply(CLEAN_DRAFT)]))
    assert jobs.run_one(dsn, client=FakeClient([])) is None  # done jobs are never taken again
    # a retry of a job whose report is already stored (e.g. a crash after commit) stores nothing new
    conn.execute("UPDATE jobs SET status = 'queued' WHERE id = %s", (out["job_id"],))
    fake = FakeClient([])
    assert jobs.run_one(dsn, client=fake) == out["job_id"]
    assert fake.requests == []
    assert conn.execute("SELECT count(*) FROM reports").fetchone()[0] == 1
    assert _job(conn, out["job_id"])[0] == "done"


def test_store_failure_rolls_back_report_and_job(dsn, conn, ready, monkeypatch):
    tid, out = ready

    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(jobs, "_mark_done", boom)
    jobs.run_one(dsn, client=FakeClient([reply(CLEAN_DRAFT)]))
    assert _report(conn, out["report_id"])[0] == "pending"  # the report write rolled back with it
    status, attempts, error = _job(conn, out["job_id"])
    assert (status, attempts) == ("queued", 1) and "disk full" in error


def test_overlapping_uploads_are_deduped(dsn, conn, ready, e2e_csv):
    tid, first = ready
    jobs.run_one(dsn, client=FakeClient([reply(CLEAN_DRAFT)]))
    second = _upload(conn, tid, e2e_csv, report_kind="cycle")  # the same export again
    fake = FakeClient([reply(CLEAN_DRAFT)])
    assert jobs.run_one(dsn, client=fake) == second["job_id"]
    status, _, enc, kind = _report(conn, second["report_id"])
    assert (status, kind) == ("ready", "cycle")
    result = _decrypt_result(enc, tid)
    assert result.meta.n_trades == 51
    assert any("duplicate" in w.message for w in result.warnings)
    # a cycle report carries the previous one to the coach
    first_headline = _report(conn, first["report_id"])[1]["headline"]
    assert first_headline in json.dumps(fake.requests[0]["messages"][0]["content"])


def test_trader_settings_reach_the_engine(dsn, conn, e2e_csv):
    tid = _trader(conn, stated_stop_pts=4, level="new")
    out = _upload(conn, tid, e2e_csv)
    conn.execute("UPDATE accounts SET drawdown_limit = 2000, drawdown_type = 'eod'"
                 " WHERE external_name = 'APEX-50K-0001'")
    jobs.run_one(dsn, client=FakeClient([clean_for]))
    result = _decrypt_result(_report(conn, out["report_id"])[2], tid)
    assert result.meta.r_source == "stated" and result.meta.stated_stop_pts == 4
    assert result.meta.level == "new" and result.starter
    assert _report(conn, out["report_id"])[0] == "ready"
    apex = next(a for a in result.accounts if a.account == "APEX-50K-0001")
    assert apex.drawdown_limit_usd == 2000 and apex.drawdown_type == "eod"


# --- concurrency: FOR UPDATE SKIP LOCKED ---------------------------------------

def test_a_locked_job_is_skipped_not_waited_on(dsn, conn):
    tid = _trader(conn)
    ids = [jobs.enqueue(conn, tid, "report", {"n": i}) for i in range(3)]
    with psycopg.connect(dsn) as a, psycopg.connect(dsn, autocommit=True) as b:
        b.execute("SET lock_timeout = '2s'")  # without SKIP LOCKED, b would block and then fail
        with a.transaction():
            got_a = jobs.claim(a)  # a holds job 1's row lock until its transaction ends
            got_b = jobs.claim(b)
            assert got_a.id == ids[0] and got_b.id == ids[1]
        assert jobs.claim(b).id == ids[2]
        assert jobs.claim(b) is None


def test_two_workers_never_take_the_same_job(dsn, conn):
    tid = _trader(conn)
    ids = [jobs.enqueue(conn, tid, "report", {"n": i}) for i in range(60)]
    taken: list[list[int]] = [[] for _ in range(4)]
    start = threading.Barrier(4)

    def worker(k: int) -> None:
        with psycopg.connect(dsn, autocommit=True) as c:
            start.wait()
            while (job := jobs.claim(c)) is not None:
                taken[k].append(job.id)

    threads = [threading.Thread(target=worker, args=(k,)) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    flat = [i for t in taken for i in t]
    assert sorted(flat) == ids  # every job once, none twice
    rows = conn.execute("SELECT status, attempts FROM jobs").fetchall()
    assert set(rows) == {("running", 1)}


# --- contract: level, ids-only payloads, report_enc ------------------------------

@pytest.fixture
def seen_level(monkeypatch):
    seen = []
    real = jobs.analyze

    def spy(*a, **k):
        seen.append(k["level_hint"])
        return real(*a, **k)

    monkeypatch.setattr(jobs, "analyze", spy)
    return seen


def test_null_level_lets_the_engine_decide(dsn, conn, ready, seen_level):
    jobs.run_one(dsn, client=FakeClient([reply(CLEAN_DRAFT)]))
    assert seen_level == [None]


def test_chosen_level_is_passed(dsn, conn, e2e_csv, seen_level):
    tid = _trader(conn, level="experienced")
    _upload(conn, tid, e2e_csv)
    jobs.run_one(dsn, client=FakeClient([reply(CLEAN_DRAFT)]))
    assert seen_level == ["experienced"]


def test_trader_comes_from_the_job_row_not_the_payload(dsn, conn, ready):
    tid, out = ready
    other = _trader(conn, accounts=False, clerk_user_id="user_2")
    conn.execute("UPDATE jobs SET payload = payload || %s WHERE id = %s",
                 (json.dumps({"trader_id": other}), out["job_id"]))
    jobs.run_one(dsn, client=FakeClient([reply(CLEAN_DRAFT)]))
    assert _report(conn, out["report_id"])[0] == "ready"


def test_report_of_another_trader_is_refused(dsn, conn, ready):
    tid, out = ready
    other = _trader(conn, accounts=False, clerk_user_id="user_2")
    conn.execute("UPDATE jobs SET trader_id = %s WHERE id = %s", (other, out["job_id"]))
    jobs.run_one(dsn, client=FakeClient([]))
    status, attempts, error = _job(conn, out["job_id"])
    assert status != "done" and error
    assert _report(conn, out["report_id"])[0] == "pending"


def test_payload_without_ids_fails(dsn, conn):
    jid = jobs.enqueue(conn, _trader(conn), "report", {"report_kind": "initial"})
    jobs.run_one(dsn, client=FakeClient([]))
    status, attempts, error = _job(conn, jid)
    assert status != "done" and error
