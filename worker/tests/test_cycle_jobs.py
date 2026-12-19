"""Progress after each upload and the cycle review job (plan Task 26). The coach model
is always a stub or fake (no API key exists; the real API is never called)."""

from __future__ import annotations

import json
import re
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


def _adopt(conn, tid: str, report_id: str | None, rules: list[dict], targets: list[dict], cycle_no: int = 1) -> str:
    """A plans row exactly as web/lib/plans.ts writes it (envelope context plans:<trader_id>)."""
    body = {"rules": rules, "targets": targets, "rule_texts": [f"sentence {i}" for i, _ in enumerate(rules)]}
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


