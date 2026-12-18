"""The report pipeline as a job, and the poller that runs jobs.

Jobs live in the Postgres `jobs` table. A worker claims the oldest queued job with
FOR UPDATE SKIP LOCKED (two workers never take the same job and never wait on each
other), counts the attempt, runs it, then either stores the result and marks the job
done in one transaction, or records the error and requeues it (failed after
MAX_ATTEMPTS).

Job kind 'report', payload {upload_id, report_id, report_kind} (ids only; the trader
is the jobs.trader_id column):
    1. load every fill the trader has uploaded, decrypt, dedupe/merge upload by
       upload in upload order (coach_engine.ingest.dedupe, as the CLI does per file)
    2. coach_engine.result.analyze, with the trader's accounts and settings
    3. coach_engine.coach.writer.write_report (a cycle report gets the previous one)
    4. store: the report row gets the encrypted EngineResult (engine_result_enc) and
       the encrypted ResolvedReport (report_enc), or status 'held' with report_enc =
       outcome codes only (no numbers, no draft text)

Idempotent: a job whose report is already ready or held is marked done without
calling the model again, and the store and the done mark commit together.

Run the poller:  uv run python jobs.py   (env DATABASE_URL, ENCRYPTION_MASTER_KEY, FINGERPRINT_KEY,
ANTHROPIC_API_KEY; optional COACH_MODEL, JOB_POLL_SECONDS).
"""

from __future__ import annotations

import json
import logging
import os
import signal
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from coach_engine.coach.resolve import ResolvedReport
from coach_engine.coach.writer import HeldReport, write_report
from coach_engine.ingest import dedupe
from coach_engine.models import AccountInfo, Fill
from coach_engine.result import WarningItem, analyze
from crypto import Envelope, default_envelope
from db import connect

log = logging.getLogger("worker.jobs")

MAX_ATTEMPTS = 3
ERROR_MAX = 2000


class JobError(RuntimeError):
    """A job that can't run as given (recorded on the job)."""


@dataclass(frozen=True)
class Job:
    id: int
    trader_id: str
    kind: str
    payload: dict[str, Any]
    attempts: int


# --- queue -------------------------------------------------------------------

def enqueue(conn: psycopg.Connection, trader_id: str, kind: str, payload: dict[str, Any]) -> int:
    """Queue a job. payload holds ids and the report kind only (docs/worker-contract.md)."""
    return conn.execute("INSERT INTO jobs (trader_id, kind, payload) VALUES (%s, %s, %s) RETURNING id",
                        (trader_id, kind, Jsonb(payload))).fetchone()[0]


def claim(conn: psycopg.Connection) -> Job | None:
    """Take the oldest queued job: mark it running and count the attempt.

    Inside a caller's open transaction the row lock is held until it ends; other
    workers skip the locked row instead of waiting on it.
    """
    with conn.transaction():
        row = conn.execute(
            """UPDATE jobs SET status = 'running', attempts = attempts + 1, locked_at = now()
               WHERE id = (SELECT id FROM jobs WHERE status = 'queued'
                           ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED)
               RETURNING id, trader_id, kind, payload, attempts""").fetchone()
    if row is None:
        return None
    jid, trader_id, kind, payload, attempts = row
    return Job(id=jid, trader_id=str(trader_id), kind=kind, payload=payload, attempts=attempts)


def _mark_done(conn: psycopg.Connection, job_id: int) -> None:
    conn.execute("UPDATE jobs SET status = 'done', locked_at = NULL, error = NULL WHERE id = %s", (job_id,))


def _record_failure(conn: psycopg.Connection, job: Job, exc: BaseException) -> None:
    final = job.attempts >= MAX_ATTEMPTS
    error = f"{type(exc).__name__}: {exc}"[:ERROR_MAX]
    with conn.transaction():
        conn.execute("UPDATE jobs SET status = %s, locked_at = NULL, error = %s WHERE id = %s",
                     ("failed" if final else "queued", error, job.id))
        report_id = job.payload.get("report_id") if job.kind == "report" else None
        if final and report_id:
            conn.execute("UPDATE reports SET status = 'failed' WHERE id = %s AND status = 'pending'",
                         (report_id,))


# --- the report job ----------------------------------------------------------

def _load_fills(conn: psycopg.Connection, trader_id: str, env: Envelope) -> tuple[list[Fill], list[WarningItem]]:
    rows = conn.execute(
        """SELECT u.id, u.warnings, f.payload_enc
           FROM uploads u JOIN fills f ON f.upload_id = u.id
           WHERE u.trader_id = %s
           ORDER BY u.created_at, u.id""", (trader_id,)).fetchall()
    by_upload: dict[Any, list[Fill]] = {}
    upload_warnings: dict[Any, list] = {}
    for upload_id, warnings, blob in rows:
        by_upload.setdefault(upload_id, []).append(
            Fill.model_validate_json(env.open(bytes(blob), "fills", trader_id)))
        upload_warnings[upload_id] = warnings or []
    fills: list[Fill] = []
    warnings: list[WarningItem] = []
    for upload_id, batch in by_upload.items():
        warnings += [WarningItem(message=w["message"], file=w.get("file")) for w in upload_warnings[upload_id]]
        fills, dropped = dedupe(fills, sorted(batch, key=lambda f: f.ts))
        if dropped:
            warnings.append(WarningItem(message=f"{dropped} duplicate fill(s) already loaded from an earlier "
                                                "upload were skipped."))
    return fills, warnings


def _accounts(conn: psycopg.Connection, trader_id: str) -> dict[str, AccountInfo]:
    rows = conn.execute(
        """SELECT external_name, kind, commission_per_side, drawdown_limit, drawdown_type
           FROM accounts WHERE trader_id = %s""", (trader_id,)).fetchall()
    return {name: AccountInfo(account=name, kind=kind, commission_per_side=cps,
                              drawdown_limit_usd=dd, drawdown_type=dd_type)
            for name, kind, cps, dd, dd_type in rows}


def _previous(conn: psycopg.Connection, trader_id: str, report_id: str,
              env: Envelope) -> ResolvedReport | None:
    row = conn.execute(
        """SELECT report_enc FROM reports
           WHERE trader_id = %s AND status = 'ready' AND id <> %s AND report_enc IS NOT NULL
           ORDER BY created_at DESC, id DESC LIMIT 1""", (trader_id, report_id)).fetchone()
    if row is None:
        return None
    return ResolvedReport.model_validate_json(env.open(bytes(row[0]), "reports", trader_id))


def held_json(held: HeldReport) -> dict[str, Any]:
    """What a held report stores: outcome and violation codes only, never numbers or draft text."""
    return {"held": True,
            "attempts": [{"outcome": a.outcome, "codes": sorted({v.code for v in a.violations})}
                         for a in held.attempts]}


def run_report_job(conn: psycopg.Connection, job: Job, client: Any = None,
                   envelope: Envelope | None = None) -> None:
    trader_id = job.trader_id  # from the jobs row, never the payload
    p = job.payload
    report_id, upload_id = p.get("report_id"), p.get("upload_id")
    kind = p.get("report_kind", "initial")
    if not report_id or not upload_id:
        raise JobError("payload needs upload_id and report_id")
    row = conn.execute("SELECT status FROM reports WHERE id = %s AND trader_id = %s",
                       (report_id, trader_id)).fetchone()
    if row is None:
        raise JobError("report not found for this trader")
    if row[0] in ("ready", "held"):  # stored by an earlier run of this job
        _mark_done(conn, job.id)
        return
    trader = conn.execute("SELECT stated_stop_pts, level FROM traders WHERE id = %s", (trader_id,)).fetchone()
    if trader is None:
        raise JobError("trader not found")
    stop_pts, level = trader  # level NULL -> None: the engine decides from the record size
    env = envelope or default_envelope()

    fills, warnings = _load_fills(conn, trader_id, env)
    if not fills:
        raise JobError("no fills for this trader")
    stops = {root: Decimal(stop_pts) for root in {f.root for f in fills}} if stop_pts else None
    result = analyze(fills, _accounts(conn, trader_id), stated_stop_pts=stops, level_hint=level,
                     input_warnings=warnings)
    previous = _previous(conn, trader_id, report_id, env) if kind == "cycle" else None
    report = write_report(result, None, previous, client=client)

    if isinstance(report, ResolvedReport):
        status, body = "ready", report.model_dump(mode="json")
    else:
        status, body = "held", held_json(report)
    report_enc = env.seal(json.dumps(body).encode(), "reports", trader_id)
    result_enc = env.seal(result.to_json().encode(), "reports", trader_id)
    with conn.transaction():
        conn.execute("UPDATE reports SET status = %s, report_enc = %s, engine_result_enc = %s"
                     " WHERE id = %s AND trader_id = %s", (status, report_enc, result_enc, report_id, trader_id))
        _mark_done(conn, job.id)
    log.info("job %s: report %s", job.id, status)


HANDLERS = {"report": run_report_job}


# --- the poller --------------------------------------------------------------

def run_one(url: str | None = None, client: Any = None, envelope: Envelope | None = None) -> int | None:
    """Claim and run one job. Returns its id, or None if no job was queued."""
    with connect(url) as conn:
        job = claim(conn)
        if job is None:
            return None
        try:
            handler = HANDLERS.get(job.kind)
            if handler is None:
                raise JobError(f"unknown job kind {job.kind!r}")
            handler(conn, job, client=client, envelope=envelope)
        except Exception as exc:  # recorded on the job; the poller keeps going
            # the log gets the type only: messages can name accounts; they go to jobs.error
            log.warning("job %s attempt %d failed: %s", job.id, job.attempts, type(exc).__name__)
            _record_failure(conn, job, exc)
        return job.id


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    interval = float(os.environ.get("JOB_POLL_SECONDS", "2"))
    stop = False

    def _stop(*_: Any) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    default_envelope()  # fail fast on a missing or bad master key
    while not stop:
        try:
            if run_one() is None:  # a fresh envelope (and data key) per job
                time.sleep(interval)
        except psycopg.OperationalError:
            log.exception("database unavailable; retrying")
            time.sleep(interval)


if __name__ == "__main__":
    main()
