"""The report pipeline as a job (Task 22, worker side): dedupe/merge, analyze,
write_report, store. The model is always a fake."""

from __future__ import annotations

import json
import re
import threading
import time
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
from fakes import CLEAN_DRAFT, DIGIT_DRAFT, FakeClient, StubWriterClient, clean_for, reply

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
    # needles of 6+ bytes: random ciphertext of this size holds a given 3-byte run by chance
    for needle in (b"APEX-50K", b"TOPSTEP-7731", b"core.net", b"n_trades", b'"MES"', b"headline"):
        assert needle not in enc and needle not in renc
    for (blob,) in conn.execute("SELECT payload_enc FROM fills").fetchall():
        assert b"APEX-50K" not in bytes(blob) and b'"price"' not in bytes(blob)


def _report_job_without_fills(conn) -> tuple[str, int]:
    tid = _trader(conn)
    rid = conn.execute("INSERT INTO reports (trader_id, kind) VALUES (%s, 'initial') RETURNING id",
                       (tid,)).fetchone()[0]
    uid = conn.execute("INSERT INTO uploads (trader_id, platform, source_tz) VALUES (%s, 'mapped', 'UTC')"
                       " RETURNING id", (tid,)).fetchone()[0]
    jid = jobs.enqueue(conn, tid, "report", {"upload_id": str(uid), "report_id": str(rid),
                                             "report_kind": "initial"})
    return str(rid), jid


def test_permanent_failure_fails_at_once_with_a_code(dsn, conn):
    rid, jid = _report_job_without_fills(conn)
    assert jobs.run_one(dsn, client=FakeClient([])) == jid
    assert _job(conn, jid) == ("failed", 1, "no_fills:JobError")
    assert conn.execute("SELECT locked_at FROM jobs WHERE id = %s", (jid,)).fetchone()[0] is None
    assert jobs.run_one(dsn, client=FakeClient([])) is None  # not claimed again
    assert _report(conn, rid)[0] == "failed"


def test_engine_error_is_permanent_and_never_names_an_account(dsn, conn, ready, monkeypatch):
    tid, out = ready

    def bad(*a, **k):
        raise ValueError("No commission per side for account 'APEX-50K-0001'")

    monkeypatch.setattr(jobs, "analyze", bad)
    jobs.run_one(dsn, client=FakeClient([]))
    status, attempts, error = _job(conn, out["job_id"])
    assert (status, attempts, error) == ("failed", 1, "engine_error:ValueError")
    assert _report(conn, out["report_id"])[0] == "failed"


def test_transient_failure_is_retried_then_fails(dsn, conn, ready, monkeypatch):
    tid, out = ready

    def down(*a, **k):
        raise psycopg.OperationalError("server closed the connection for APEX-50K-0001")

    monkeypatch.setattr(jobs, "analyze", down)
    for n in range(1, jobs.MAX_ATTEMPTS + 1):
        assert jobs.run_one(dsn, client=FakeClient([])) == out["job_id"]
        status, attempts, error = _job(conn, out["job_id"])
        assert attempts == n and error == "db_unavailable:OperationalError"
        assert status == ("failed" if n == jobs.MAX_ATTEMPTS else "queued")
        assert _report(conn, out["report_id"])[0] == ("failed" if n == jobs.MAX_ATTEMPTS else "pending")


@pytest.mark.parametrize("exc,code,transient", [
    (jobs.JobError("x", code="bad_payload"), "bad_payload", False),
    (ValueError("x"), "engine_error", False),
    (psycopg.OperationalError("x"), "db_unavailable", True),
    (psycopg.errors.UniqueViolation("x"), "db_error", False),
    (ConnectionError("x"), "network", True),
    (TimeoutError("x"), "network", True),
    (KeyError("x"), "internal_error", False),
])
def test_error_classification(exc, code, transient):
    assert jobs.classify(exc) == (code, transient)


def test_model_errors_are_classified():
    import anthropic
    import httpx
    req = httpx.Request("POST", "https://example.invalid")
    overloaded = anthropic.InternalServerError("overloaded", response=httpx.Response(529, request=req), body=None)
    limited = anthropic.RateLimitError("slow down", response=httpx.Response(429, request=req), body=None)
    bad = anthropic.BadRequestError("bad", response=httpx.Response(400, request=req), body=None)
    assert jobs.classify(overloaded) == ("model_unavailable", True)
    assert jobs.classify(limited) == ("model_unavailable", True)
    assert jobs.classify(anthropic.APIConnectionError(request=req)) == ("model_unavailable", True)
    assert jobs.classify(bad) == ("model_error", False)
    timeout = anthropic.APITimeoutError(request=req)
    http503 = anthropic.APIStatusError("down", response=httpx.Response(503, request=req), body=None)
    assert jobs.classify(timeout) == ("model_unavailable", True)
    assert jobs.classify(anthropic.RequestTimeoutError("t", response=httpx.Response(408, request=req), body=None)) \
        == ("model_unavailable", True)
    assert jobs.classify(http503) == ("model_unavailable", True)


def test_model_timeout_is_retried_not_failed(dsn, conn, ready):
    import anthropic
    import httpx
    tid, out = ready

    def timeout(_kwargs):
        raise anthropic.APITimeoutError(request=httpx.Request("POST", "https://example.invalid"))

    assert jobs.run_one(dsn, client=FakeClient([timeout])) == out["job_id"]
    status, attempts, error = _job(conn, out["job_id"])
    assert (status, attempts) == ("queued", 1)
    assert error == "model_unavailable:APITimeoutError"


def test_unknown_job_kind_fails(dsn, conn):
    jid = jobs.enqueue(conn, _trader(conn), "nope", {})
    jobs.run_one(dsn, client=FakeClient([]))
    assert _job(conn, jid) == ("failed", 1, "unknown_kind:JobError")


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
        raise psycopg.OperationalError("disk full")

    monkeypatch.setattr(jobs, "_finish", boom)
    jobs.run_one(dsn, client=FakeClient([reply(CLEAN_DRAFT)]))
    assert _report(conn, out["report_id"])[0] == "pending"  # the report write rolled back with it
    assert _job(conn, out["job_id"]) == ("queued", 1, "db_unavailable:OperationalError")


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


def test_risk_plan_reaches_the_engine_and_the_report(dsn, conn, e2e_csv):
    tid = _trader(conn, stated_stop_pts=4, risk_per_trade_usd=20, reward_r=2)
    out = _upload(conn, tid, e2e_csv)
    jobs.run_one(dsn, client=FakeClient([clean_for]))
    status, body, enc, _ = _report(conn, out["report_id"])
    result = _decrypt_result(enc, tid)
    assert status == "ready" and result.meta.r_source == "risk_per_trade"
    assert (result.risk.risk_usd, result.risk.reward_r) == (20, 2)
    assert [s["display"] for s in body["risk"]["plan"]] == ["$20.00", "2.00R", "$40.00", "33.3%"]


def test_stored_report_carries_the_engine_display_fields(dsn, conn, e2e_csv):
    # the web shows these strings as they are and never opens engine_result_enc
    tid = _trader(conn, stated_stop_pts=4, level="new")
    out = _upload(conn, tid, e2e_csv)
    jobs.run_one(dsn, client=FakeClient([clean_for]))
    status, body, _, _ = _report(conn, out["report_id"])
    assert status == "ready"
    assert [r["rule_text"] for r in body["playbook"]] == [
        "Trade at most 1 contract", "At most 2 trades a day", "Stop for the day once you are down 2R"]
    assert body["next_100"] == [{"target_id": "target.starter_trades", "why": "Build the record first.",
                                 "baseline_display": None, "target_display": "50"}]


def test_stub_writer_client_answers_every_call_without_running_out(dsn, conn, e2e_csv):
    # the web e2e poller (tests/e2e_poller.py) runs many jobs on one stub client
    stub = StubWriterClient()
    for _ in range(2):
        tid = _trader(conn, clerk_user_id=f"user_{_}", level="new")
        out = _upload(conn, tid, e2e_csv)
        jobs.run_one(dsn, client=stub)
        assert _report(conn, out["report_id"])[0] == "ready"
    assert len(stub.requests) == 2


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
    rows = conn.execute("SELECT status, attempts, locked_at IS NOT NULL FROM jobs").fetchall()
    assert set(rows) == {("running", 1, True)}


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
    assert _job(conn, out["job_id"]) == ("failed", 1, "report_not_found:JobError")
    assert _report(conn, out["report_id"])[0] == "pending"  # not this trader's to fail


def test_payload_without_ids_fails(dsn, conn):
    jid = jobs.enqueue(conn, _trader(conn), "report", {"report_kind": "initial"})
    jobs.run_one(dsn, client=FakeClient([]))
    assert _job(conn, jid) == ("failed", 1, "bad_payload:JobError")


# --- the job lease (docs/worker-contract.md "Job lease") -------------------------

def _set(conn, jid: int, **cols) -> None:
    sets = ", ".join(f"{k} = {v}" for k, v in cols.items())
    conn.execute(f"UPDATE jobs SET {sets} WHERE id = %s", (jid,))


def test_claim_takes_a_lease_with_the_attempt_as_token(dsn, conn):
    tid = _trader(conn)
    jid = jobs.enqueue(conn, tid, "report", {})
    job = jobs.claim(conn)
    assert (job.id, job.trader_id, job.attempts) == (jid, tid, 1)
    status, locked = conn.execute("SELECT status, locked_at FROM jobs WHERE id = %s", (jid,)).fetchone()
    assert status == "running" and locked is not None


def test_heartbeat_refreshes_only_its_own_lease(dsn, conn):
    jid = jobs.enqueue(conn, _trader(conn), "report", {})
    job = jobs.claim(conn)
    _set(conn, jid, locked_at="now() - interval '1 hour'")
    assert jobs.heartbeat(conn, job) is True
    assert conn.execute("SELECT locked_at > now() - interval '1 minute' FROM jobs").fetchone()[0]
    _set(conn, jid, attempts="attempts + 1")  # reclaimed by another worker
    assert jobs.heartbeat(conn, job) is False


def test_heartbeat_thread_beats_and_notices_a_lost_lease(dsn, conn):
    jid = jobs.enqueue(conn, _trader(conn), "report", {})
    job = jobs.claim(conn)
    _set(conn, jid, locked_at="now() - interval '1 hour'")
    hb = jobs.Heartbeat(dsn, job, interval=0.02)
    hb.start()
    try:
        deadline = time.monotonic() + 5
        while not conn.execute("SELECT locked_at > now() - interval '1 minute' FROM jobs").fetchone()[0]:
            assert time.monotonic() < deadline, "no heartbeat"
            time.sleep(0.02)
        hb.check()  # still ours
        _set(conn, jid, attempts="attempts + 1")
        assert hb.lost.wait(5)
        with pytest.raises(jobs.LeaseLost):
            hb.check()
    finally:
        hb.stop()


def test_heartbeat_thread_survives_any_error(dsn, conn, monkeypatch, caplog):
    jid = jobs.enqueue(conn, _trader(conn), "report", {})
    job = jobs.claim(conn)
    _set(conn, jid, locked_at="now() - interval '1 hour'")
    calls = []
    real = jobs.heartbeat

    def flaky(c, j):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("secret account name")
        return real(c, j)

    monkeypatch.setattr(jobs, "heartbeat", flaky)
    hb = jobs.Heartbeat(dsn, job, interval=0.02)
    hb.start()
    try:
        deadline = time.monotonic() + 5
        while not conn.execute("SELECT locked_at > now() - interval '1 minute' FROM jobs").fetchone()[0]:
            assert time.monotonic() < deadline, "no heartbeat after the error"
            time.sleep(0.02)
        assert hb._thread.is_alive()
    finally:
        hb.stop()
    assert "RuntimeError" in caplog.text and "secret account name" not in caplog.text


def test_lost_lease_rolls_back_the_store(dsn, conn, ready, monkeypatch):
    tid, out = ready
    real = jobs.write_report

    def stolen(*a, **k):
        # the lease expires mid-call; the sweep requeues and another worker claims it
        conn.execute("UPDATE jobs SET attempts = attempts + 1, locked_at = now() WHERE id = %s",
                     (out["job_id"],))
        return real(*a, **k)

    monkeypatch.setattr(jobs, "write_report", stolen)
    assert jobs.run_one(dsn, client=FakeClient([reply(CLEAN_DRAFT)])) == out["job_id"]
    assert _report(conn, out["report_id"])[:2] == ("pending", None)  # nothing stored
    assert _job(conn, out["job_id"]) == ("running", 2, None)  # the new owner's lease, untouched


def test_lost_lease_found_by_heartbeat_stops_before_the_model(dsn, conn, ready, monkeypatch):
    tid, out = ready
    real = jobs.analyze
    beats: list[jobs.Heartbeat] = []

    class Seen(jobs.Heartbeat):
        def start(self):
            beats.append(self)
            super().start()

    def analyze_then_lose(*a, **k):
        r = real(*a, **k)
        conn.execute("UPDATE jobs SET attempts = attempts + 1 WHERE id = %s", (out["job_id"],))
        assert beats[0].lost.wait(10)  # the next heartbeat finds the lease gone
        return r

    monkeypatch.setattr(jobs, "Heartbeat", Seen)
    monkeypatch.setattr(jobs, "analyze", analyze_then_lose)
    fake = FakeClient([reply(CLEAN_DRAFT)])
    jobs.run_one(dsn, client=fake, heartbeat_seconds=0.02)
    assert fake.requests == []
    assert _report(conn, out["report_id"])[0] == "pending"


def test_stale_running_job_is_requeued_and_finishes(dsn, conn, ready):
    tid, out = ready
    job = jobs.claim(conn)  # a worker claims it, then dies
    assert job.id == out["job_id"]
    assert jobs.run_one(dsn, client=FakeClient([])) is None  # lease still fresh: nobody steals it
    _set(conn, job.id, locked_at="now() - interval '11 minutes'")
    assert jobs.run_one(dsn, client=FakeClient([reply(CLEAN_DRAFT)])) == job.id
    assert _job(conn, job.id) == ("done", 2, None)
    assert _report(conn, out["report_id"])[0] == "ready"


def test_stale_job_out_of_attempts_fails_with_its_report(dsn, conn, ready):
    tid, out = ready
    jobs.claim(conn)
    _set(conn, out["job_id"], attempts=str(jobs.MAX_ATTEMPTS), locked_at="now() - interval '11 minutes'")
    assert jobs.run_one(dsn, client=FakeClient([])) is None
    assert _job(conn, out["job_id"]) == ("failed", jobs.MAX_ATTEMPTS, "lease_expired")
    assert conn.execute("SELECT locked_at FROM jobs").fetchone()[0] is None
    assert _report(conn, out["report_id"])[0] == "failed"


def test_sweep_leaves_fresh_leases_alone(dsn, conn):
    tid = _trader(conn)
    a = jobs.enqueue(conn, tid, "report", {})
    b = jobs.enqueue(conn, tid, "report", {})
    jobs.claim(conn)
    jobs.claim(conn)
    _set(conn, a, locked_at="now() - interval '11 minutes'")
    assert jobs.sweep_stale(conn, lease_seconds=600) == [a]
    assert conn.execute("SELECT id, status FROM jobs ORDER BY id").fetchall() == [(a, "queued"), (b, "running")]


def test_failure_that_cannot_be_recorded_is_recovered_by_the_sweep(dsn, conn, monkeypatch):
    rid, jid = _report_job_without_fills(conn)
    real = jobs._record_failure

    def db_gone(*a, **k):
        raise psycopg.OperationalError("connection lost")

    monkeypatch.setattr(jobs, "_record_failure", db_gone)
    assert jobs.run_one(dsn, client=FakeClient([])) == jid  # does not raise
    assert _job(conn, jid)[0] == "running"
    monkeypatch.setattr(jobs, "_record_failure", real)
    _set(conn, jid, locked_at="now() - interval '11 minutes'")
    jobs.run_one(dsn, client=FakeClient([]))
    assert _job(conn, jid) == ("failed", 2, "no_fills:JobError")


# --- M3: each report carries its own upload's warnings, once ----------------------

def test_warnings_are_not_replayed_from_earlier_uploads(dsn, conn, ready, e2e_csv):
    tid, first = ready
    conn.execute("UPDATE uploads SET warnings = %s", (json.dumps([{"message": "OLD-WARNING", "file": "a.csv"}]),))
    jobs.run_one(dsn, client=FakeClient([reply(CLEAN_DRAFT)]))
    assert any(w.message == "OLD-WARNING" for w in _decrypt_result(_report(conn, first["report_id"])[2], tid).warnings)
    for n in (2, 3):  # the same export uploaded again, twice
        out = _upload(conn, tid, e2e_csv, report_kind="cycle")
        conn.execute("UPDATE uploads SET warnings = %s WHERE id = %s",
                     (json.dumps([{"message": f"NEW-WARNING-{n}", "file": "b.csv"}]), out["upload_id"]))
        jobs.run_one(dsn, client=FakeClient([reply(CLEAN_DRAFT)]))
        msgs = [w.message for w in _decrypt_result(_report(conn, out["report_id"])[2], tid).warnings]
        assert "OLD-WARNING" not in msgs
        assert f"NEW-WARNING-{n}" in msgs and f"NEW-WARNING-{n - 1}" not in msgs
        assert sum("duplicate" in m for m in msgs) == 1, msgs
