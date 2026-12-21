"""Progress after each upload and the cycle review job (plan Task 26). The coach model
is always a stub or fake (no API key exists; the real API is never called)."""

from __future__ import annotations

import json
import re
import threading
import time

import psycopg
import pytest
from coach_engine.coach.resolve import ResolvedCycleReport, load_resolved
from coach_engine.cycle import ProgressView
from conftest import TOKEN
from fakes import FakeClient
from fastapi.testclient import TestClient
from stub_writer import StubWriter, draft_for
from synth import ACCOUNT, ADOPTED_AT, cycle_uploads

import jobs
from app import app
from crypto import Envelope, EnvelopeError, LocalKeyWrapper

AUTH = {"X-Worker-Token": TOKEN}


def _env() -> Envelope:
    return Envelope(LocalKeyWrapper.from_env())


def _trader(conn) -> str:
    tid = str(conn.execute("INSERT INTO traders (clerk_user_id) VALUES ('user_cycle') RETURNING id").fetchone()[0])
    conn.execute("INSERT INTO accounts (trader_id, external_name, kind, commission_per_side)"
                 " VALUES (%s, %s, 'eval', 0.62)", (tid, ACCOUNT))
    return tid


def _upload(conn, tid: str, csv_text: str, name: str) -> dict:
    uid = conn.execute("INSERT INTO uploads (trader_id, platform, source_tz) VALUES (%s, 'tradovate', 'UTC')"
                       " RETURNING id", (tid,)).fetchone()[0]
    r = TestClient(app).post("/analyze", files=[("files", (name, csv_text.encode(), "text/csv"))],
                             data={"upload_id": str(uid)}, headers=AUTH)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "queued", r.json()
    return r.json()


def _adopt(conn, tid: str, report_id: str | None, rules: list[dict], targets: list[dict], cycle_no: int = 1,
           risk: dict | None = None) -> str:
    """A plans row exactly as web/lib/plans.ts writes it (envelope context plans:<trader_id>)."""
    body = {"rules": rules, "targets": targets, "rule_texts": [f"sentence {i}" for i, _ in enumerate(rules)]}
    if risk is not None:
        body["risk"] = risk
    blob = _env().seal(json.dumps(body).encode(), "plans", tid)
    return str(conn.execute(
        "INSERT INTO plans (trader_id, cycle_no, plan_enc, source_report_id, adopted_at)"
        " VALUES (%s, %s, %s, %s, %s) RETURNING id", (tid, cycle_no, blob, report_id, ADOPTED_AT)).fetchone()[0])


def _drain(dsn, client) -> list[int]:
    ran = []
    while (jid := jobs.run_one(dsn, client=client)) is not None:
        ran.append(jid)
    return ran


def _progress(conn, plan_id: str, tid: str) -> ProgressView | None:
    (blob,) = conn.execute("SELECT progress_enc FROM plans WHERE id = %s", (plan_id,)).fetchone()
    return None if blob is None else ProgressView.model_validate_json(_env().open(bytes(blob), "plans", tid))


def _cycle_reports(conn, tid: str):
    return conn.execute("SELECT id, status FROM reports WHERE trader_id = %s AND kind = 'cycle'", (tid,)).fetchall()


STARTER_RULES = [{"kind": "max_size", "n": 1, "id": "max_size.1"}, {"kind": "cap_per_day", "n": 2, "id": "cap_per_day.2"}]


@pytest.fixture
def first_upload(dsn, conn):
    """Upload 1 (20 decisions, before adoption) and its initial report; then the plan
    adopted from that report: both starter rules and the first-50 target."""
    tid = _trader(conn)
    a, _ = cycle_uploads()
    out = _upload(conn, tid, a, "cycle-1.csv")
    stub = StubWriter()
    _drain(dsn, stub)
    status, kind = conn.execute("SELECT status, kind FROM reports WHERE id = %s", (out["report_id"],)).fetchone()
    assert (status, kind) == ("ready", "initial")
    pid = _adopt(conn, tid, out["report_id"], STARTER_RULES, [{"metric_id": "starter_trades", "target": "50"}])
    return tid, pid, out["report_id"]


def test_replay_two_uploads_then_one_cycle_review_whose_numbers_all_resolve(dsn, conn, first_upload):
    tid, pid, _ = first_upload
    _, b = cycle_uploads()
    out = _upload(conn, tid, b, "cycle-2.csv")
    stub = StubWriter()
    ran = _drain(dsn, stub)
    assert len(ran) == 2  # the upload's report job, then the cycle review it queued
    assert [r[1] for r in conn.execute("SELECT id, kind FROM jobs WHERE id = ANY(%s) ORDER BY id",
                                       (ran,)).fetchall()] == ["report", "cycle_review"]
    assert all(s == "done" for (s,) in conn.execute("SELECT status FROM jobs WHERE id = ANY(%s)", (ran,)))

    # progress after the upload: the whole cycle
    view = _progress(conn, pid, tid)
    assert view.n_so_far == "100" and view.of == "100" and view.cycle_complete
    assert [r.rule.id for r in view.rules] == ["max_size.1", "cap_per_day.2"]
    assert [r.rule_text for r in view.rules] == ["Trade at most 1 contract", "At most 2 trades a day"]
    assert view.targets[0].metric_id == "starter_trades" and view.targets[0].of == "50"

    # exactly one cycle review, ready, linked from the plan
    (cid, status), = _cycle_reports(conn, tid)
    assert status == "ready"
    assert str(conn.execute("SELECT cycle_report_id FROM plans WHERE id = %s", (pid,)).fetchone()[0]) == str(cid)
    report_enc, result_enc = conn.execute("SELECT report_enc, engine_result_enc FROM reports WHERE id = %s",
                                          (cid,)).fetchone()
    rep = load_resolved(_env().open(bytes(report_enc), "reports", tid))
    assert isinstance(rep, ResolvedCycleReport)
    # every number in it resolved: no ref left, and each change shows the engine's verdict
    assert not re.search(r"\{[A-Za-z][A-Za-z0-9_-]*\.", rep.model_dump_json())
    keys = [c.comparison_id for c in rep.cycle_review.changes]
    assert keys == ["cycle.cmp.expectancy", "cycle.cmp.win_rate", "cycle.cmp.trades_per_day",
                    "cycle.cmp.rule_1", "cycle.cmp.rule_2"]
    assert all(c.verdict in ("beyond_noise", "suggestive", "within_noise", "too_early") for c in rep.cycle_review.changes)
    assert [r.rule.id for r in rep.cycle_review.rules] == ["max_size.1", "cap_per_day.2"]
    assert [r.rule_text for r in rep.cycle_review.rules] == ["Trade at most 1 contract", "At most 2 trades a day"]
    result = json.loads(_env().open(bytes(result_enc), "reports", tid))
    assert result["cycle"]["cycle_no"] == 1 and result["registry"]["fields"]["track.cycle.n_so_far"]["value"] == 100
    # the writer got `previous` (the report the plan came from) and the cycle prompt
    req = stub.requests[-1]
    texts = [b["text"] for b in req["messages"][0]["content"]]
    assert any(t.startswith("Previous report") for t in texts)
    assert any(t.startswith("# Cycle review") for t in texts)
    assert ACCOUNT not in json.dumps(stub.requests)
    assert out["report_id"] != str(cid)


def test_the_cycle_review_runs_once(dsn, conn, first_upload):
    tid, _, _ = first_upload
    _, b = cycle_uploads()
    _upload(conn, tid, b, "cycle-2.csv")
    _drain(dsn, StubWriter())
    # another upload (the same file again: every fill a duplicate) runs its report job only
    _upload(conn, tid, b, "cycle-2-again.csv")
    ran = _drain(dsn, StubWriter())
    assert [k for (k,) in conn.execute("SELECT kind FROM jobs WHERE id = ANY(%s)", (ran,))] == ["report"]
    assert len(_cycle_reports(conn, tid)) == 1
    assert conn.execute("SELECT count(*) FROM jobs WHERE kind = 'cycle_review'").fetchone()[0] == 1


def test_changing_the_risk_plan_mid_cycle_does_not_rejudge_it(dsn, conn, first_upload):
    # a daily stop adopted at $10 a trade; the trader then sets $100,000, which no day reaches
    tid, _, _ = first_upload
    stop_rule = [{"kind": "daily_stop", "r_multiple": "1", "id": "daily_stop.1"}]
    kept = {"risk_per_trade_usd": "10.00", "stated_stop_pts": None, "reward_r": None}
    pid = _adopt(conn, tid, None, stop_rule, [], cycle_no=2, risk=kept)
    _, b = cycle_uploads()
    views = []
    for risk in (10, 100_000):
        conn.execute("UPDATE traders SET risk_per_trade_usd = %s WHERE id = %s", (risk, tid))
        _upload(conn, tid, "\n".join(b.splitlines()[:81]) + "\n", f"part-{risk}.csv")
        _drain(dsn, StubWriter())
        views.append(_progress(conn, pid, tid))
    assert views[0] == views[1]
    assert int(views[0].rules[0].decisions_kept) < int(views[0].rules[0].decisions_total)  # it was broken


def test_no_cycle_review_before_100_decisions(dsn, conn, first_upload):
    tid, pid, _ = first_upload
    _, b = cycle_uploads()
    half = "\n".join(b.splitlines()[:81]) + "\n"  # 40 round trips
    _upload(conn, tid, half, "cycle-2-part.csv")
    ran = _drain(dsn, StubWriter())
    assert len(ran) == 1
    view = _progress(conn, pid, tid)
    assert view.n_so_far == "40" and not view.cycle_complete
    assert _cycle_reports(conn, tid) == []


def test_no_plan_no_progress_and_no_cycle(dsn, conn):
    tid = _trader(conn)
    a, b = cycle_uploads()
    _upload(conn, tid, a, "cycle-1.csv")
    _upload(conn, tid, b, "cycle-2.csv")
    assert len(_drain(dsn, StubWriter())) == 2
    assert _cycle_reports(conn, tid) == []


def test_a_cycle_review_with_digits_is_held(dsn, conn, first_upload):
    tid, _, _ = first_upload
    _, b = cycle_uploads()
    _upload(conn, tid, b, "cycle-2.csv")
    jobs.run_one(dsn, client=StubWriter())  # the report job; it queues the review

    def digits(kw):
        d = draft_for(json.loads(kw["messages"][0]["content"][0]["text"]))
        d["cycle_review"]["summary"] = "You kept the cap on 40 days."
        return d

    jobs.run_one(dsn, client=FakeClient([digits] * 3))
    (cid, status), = _cycle_reports(conn, tid)
    assert status == "held"
    (blob,) = conn.execute("SELECT report_enc FROM reports WHERE id = %s", (cid,)).fetchone()
    body = json.loads(_env().open(bytes(blob), "reports", tid))
    assert body["held"] is True and not re.search(r"[0-9]", json.dumps(body))


def test_cycle_review_job_refuses_another_traders_plan(dsn, conn, first_upload):
    _, pid, _ = first_upload
    other = str(conn.execute("INSERT INTO traders (clerk_user_id) VALUES ('user_other') RETURNING id").fetchone()[0])
    rid = str(conn.execute("INSERT INTO reports (trader_id, kind) VALUES (%s, 'cycle') RETURNING id",
                           (other,)).fetchone()[0])
    jid = jobs.enqueue(conn, other, "cycle_review", {"report_id": rid, "plan_id": pid})
    jobs.run_one(dsn, client=StubWriter())
    status, _, error = conn.execute("SELECT status, attempts, error FROM jobs WHERE id = %s", (jid,)).fetchone()
    assert status == "failed" and error.startswith("plan_not_found")
    assert conn.execute("SELECT status FROM reports WHERE id = %s", (rid,)).fetchone()[0] == "failed"


def test_progress_is_encrypted(dsn, conn, first_upload):
    tid, pid, _ = first_upload
    _, b = cycle_uploads()
    _upload(conn, tid, b, "cycle-2.csv")
    _drain(dsn, StubWriter())
    plan_enc, progress_enc = (bytes(x) for x in conn.execute(
        "SELECT plan_enc, progress_enc FROM plans WHERE id = %s", (pid,)).fetchone())
    for needle in (b"cap_per_day", b"max_size", b"n_so_far", b"starter_trades"):
        assert needle not in plan_enc and needle not in progress_enc
    with pytest.raises(EnvelopeError):
        _env().open(progress_enc, "reports", tid)  # bound to plans:<trader_id>


class _Down:
    """A model client that always fails with `exc`: RuntimeError is deterministic (the
    job fails at once); ConnectionError is transient (retried until MAX_ATTEMPTS)."""

    def __init__(self, exc=RuntimeError("model down")):
        self.messages = self
        self.exc = exc

    def stream(self, **kwargs):
        raise self.exc


def _fail_review_for_good(dsn, exc):
    for _ in range(jobs.MAX_ATTEMPTS):
        jobs.run_one(dsn, client=_Down(exc))


def test_a_failed_cycle_review_is_requeued_by_the_next_upload_exactly_once(dsn, conn, first_upload):
    tid, pid, _ = first_upload
    _, b = cycle_uploads()
    _upload(conn, tid, b, "cycle-2.csv")
    jobs.run_one(dsn, client=StubWriter())  # the report job; it queues the review
    _fail_review_for_good(dsn, ConnectionError("down"))  # a transient error, out of attempts
    (cid, status), = _cycle_reports(conn, tid)
    assert status == "failed"
    assert conn.execute("SELECT status FROM jobs WHERE kind = 'cycle_review'").fetchone()[0] == "failed"

    # the next upload re-queues it: same cycle report (the dashboard link stays), one new job
    _upload(conn, tid, b, "cycle-2-again.csv")
    stub = StubWriter()
    ran = _drain(dsn, stub)
    assert [k for (k,) in conn.execute("SELECT kind FROM jobs WHERE id = ANY(%s) ORDER BY id", (ran,))] == [
        "report", "cycle_review"]
    assert _cycle_reports(conn, tid) == [(cid, "ready")]
    assert str(conn.execute("SELECT cycle_report_id FROM plans WHERE id = %s", (pid,)).fetchone()[0]) == str(cid)
    rep = load_resolved(_env().open(bytes(conn.execute("SELECT report_enc FROM reports WHERE id = %s",
                                                        (cid,)).fetchone()[0]), "reports", tid))
    assert isinstance(rep, ResolvedCycleReport)

    # once ready, later uploads queue nothing more
    _upload(conn, tid, b, "cycle-2-third.csv")
    ran = _drain(dsn, StubWriter())
    assert [k for (k,) in conn.execute("SELECT kind FROM jobs WHERE id = ANY(%s)", (ran,))] == ["report"]
    assert conn.execute("SELECT count(*) FROM jobs WHERE kind = 'cycle_review'").fetchone()[0] == 2


def _failed_review(dsn, conn, tid, exc):
    _, b = cycle_uploads()
    _upload(conn, tid, b, "cycle-2.csv")
    jobs.run_one(dsn, client=StubWriter())  # the report job; it queues the review
    _fail_review_for_good(dsn, exc)
    (cid, status), = _cycle_reports(conn, tid)
    assert status == "failed"
    return cid, b


def test_a_deterministic_review_failure_is_not_requeued(dsn, conn, first_upload):
    tid, _, _ = first_upload
    cid, b = _failed_review(dsn, conn, tid, RuntimeError("bug"))
    _upload(conn, tid, b, "cycle-2-again.csv")
    _drain(dsn, StubWriter())
    assert _cycle_reports(conn, tid) == [(cid, "failed")]
    assert conn.execute("SELECT count(*) FROM jobs WHERE kind = 'cycle_review'").fetchone()[0] == 1


def test_a_transient_review_failure_is_requeued_at_most_three_jobs(dsn, conn, first_upload):
    tid, _, _ = first_upload
    cid, b = _failed_review(dsn, conn, tid, ConnectionError("down"))
    for k in (2, 3):  # jobs 2 and 3 are allowed
        _upload(conn, tid, b, f"cycle-2-again-{k}.csv")
        jobs.run_one(dsn, client=StubWriter())  # the report job re-queues the review
        assert _cycle_reports(conn, tid) == [(cid, "pending")]
        _fail_review_for_good(dsn, ConnectionError("down"))
        assert _cycle_reports(conn, tid) == [(cid, "failed")]
    _upload(conn, tid, b, "cycle-2-again-4.csv")
    _drain(dsn, StubWriter())
    assert _cycle_reports(conn, tid) == [(cid, "failed")]  # capped: left for an operator
    assert conn.execute("SELECT count(*) FROM jobs WHERE kind = 'cycle_review'").fetchone()[0] == 3


class _Tracked:
    n_so_far = 100


@pytest.fixture
def fake_progress(monkeypatch):
    """_store_progress without an engine run: a complete cycle and a fixed view."""
    monkeypatch.setattr(jobs, "progress_view", lambda t: ProgressView(
        n_so_far="100", of="100", cycle_complete=True, rules=[], targets=[]))
    return _Tracked()


def _race(dsn, tid: str, pid: str, tracked) -> None:
    """Two report jobs' finishing transactions for one trader, at the same time: the
    second blocks on the plan row lock until the first commits."""
    env = _env()
    a = psycopg.connect(dsn, autocommit=True)
    b = psycopg.connect(dsn, autocommit=True)
    try:
        now = a.execute("SELECT clock_timestamp()").fetchone()[0]
        done = threading.Event()

        def second():
            with b.transaction():
                jobs._store_progress(b, tid, pid, tracked, now, env)
            done.set()

        with a.transaction():
            jobs._store_progress(a, tid, pid, tracked, now, env)
            t = threading.Thread(target=second)
            t.start()
            time.sleep(0.3)
            assert not done.is_set()  # waiting on the plan row
        t.join(10)
        assert done.is_set()
    finally:
        a.close()
        b.close()


def test_two_concurrent_report_jobs_claim_the_cycle_review_once(dsn, conn, first_upload, fake_progress):
    tid, pid, _ = first_upload
    _race(dsn, tid, pid, fake_progress)
    assert len(_cycle_reports(conn, tid)) == 1
    assert conn.execute("SELECT count(*) FROM jobs WHERE kind = 'cycle_review'").fetchone()[0] == 1


def test_two_concurrent_report_jobs_requeue_a_failed_review_once(dsn, conn, first_upload, fake_progress):
    tid, pid, _ = first_upload
    _race(dsn, tid, pid, fake_progress)
    (cid, _), = _cycle_reports(conn, tid)
    conn.execute("UPDATE reports SET status = 'failed' WHERE id = %s", (cid,))
    conn.execute("UPDATE jobs SET status = 'failed', error = 'model_unavailable:APITimeoutError'"
                 " WHERE kind = 'cycle_review'")
    _race(dsn, tid, pid, fake_progress)
    assert _cycle_reports(conn, tid) == [(cid, "pending")]
    assert conn.execute("SELECT count(*) FROM jobs WHERE kind = 'cycle_review' AND status = 'queued'"
                        ).fetchone()[0] == 1


def test_a_superseded_plan_gets_no_progress_and_no_review(dsn, conn, first_upload, fake_progress):
    tid, pid, rid = first_upload
    _adopt(conn, tid, rid, STARTER_RULES[:1], [], cycle_no=2)  # confirmed re-adopt mid-job
    with conn.transaction():
        now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        jobs._store_progress(conn, tid, pid, fake_progress, now, _env())
    assert _progress(conn, pid, tid) is None
    assert _cycle_reports(conn, tid) == []


def test_older_progress_never_overwrites_newer(dsn, conn, first_upload, monkeypatch):
    tid, pid, _ = first_upload

    class Partial:
        n_so_far = 40

    def view(n):
        return ProgressView(n_so_far=n, of="100", cycle_complete=False, rules=[], targets=[])

    early = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    late = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    monkeypatch.setattr(jobs, "progress_view", lambda t: view("60"))
    with conn.transaction():
        jobs._store_progress(conn, tid, pid, Partial(), late, _env())  # the newer snapshot commits first
    monkeypatch.setattr(jobs, "progress_view", lambda t: view("40"))
    with conn.transaction():
        jobs._store_progress(conn, tid, pid, Partial(), early, _env())  # then the older one
    assert _progress(conn, pid, tid).n_so_far == "60"
