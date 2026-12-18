"""The report pipeline as a job, and the poller that runs jobs.

Jobs live in the Postgres `jobs` table and follow docs/worker-contract.md "Job lease".
Each poll first sweeps stale leases (a dead worker's `running` job goes back to
`queued`, or `failed` once out of attempts), then claims the oldest queued job with
FOR UPDATE SKIP LOCKED, counting the attempt and starting a lease (locked_at). The
returned attempt count is the lease token. A heartbeat thread refreshes the lease
during the job; storing the result and marking the job done commit in one
transaction guarded by the token, so a worker whose lease was lost rolls back.
Deterministic failures fail at once; transient ones (database, network, model
overload) are requeued until MAX_ATTEMPTS. jobs.error holds '<code>:<ExceptionType>'
only, never a message (messages can name accounts).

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
ANTHROPIC_API_KEY; optional COACH_MODEL, JOB_POLL_SECONDS, JOB_LEASE_SECONDS (default 600)).
"""

from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

try:
    import anthropic
except ImportError:  # pragma: no cover - the engine depends on it
    anthropic = None

from coach_engine.coach.resolve import ResolvedReport
from coach_engine.coach.writer import HeldReport, write_report
from coach_engine.ingest import dedupe
from coach_engine.models import AccountInfo, Fill
from coach_engine.result import PrivacyError, WarningItem, analyze
from crypto import Envelope, EnvelopeError, default_envelope
from db import connect, dsn

log = logging.getLogger("worker.jobs")

MAX_ATTEMPTS = 3
LEASE_SECONDS = float(os.environ.get("JOB_LEASE_SECONDS", "600"))  # > the longest gap between heartbeats


class JobError(RuntimeError):
    """A job that can't run as given: permanent. jobs.error gets its code, never the message."""

    def __init__(self, message: str, code: str = "job_error"):
        super().__init__(message)
        self.code = code


class LeaseLost(RuntimeError):
    """Another worker owns the job now (our lease expired and it was reclaimed): stop, roll back."""


@dataclass(frozen=True)
class Job:
    id: int
    trader_id: str
    kind: str
    payload: dict[str, Any]
    attempts: int  # the lease token: every claim increments it


# --- queue and lease -----------------------------------------------------------

def enqueue(conn: psycopg.Connection, trader_id: str, kind: str, payload: dict[str, Any]) -> int:
    """Queue a job. payload holds ids and the report kind only (docs/worker-contract.md)."""
    return conn.execute("INSERT INTO jobs (trader_id, kind, payload) VALUES (%s, %s, %s) RETURNING id",
                        (trader_id, kind, Jsonb(payload))).fetchone()[0]


def claim(conn: psycopg.Connection) -> Job | None:
    """Take the oldest queued job: mark it running, count the attempt, start the lease.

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


def heartbeat(conn: psycopg.Connection, job: Job) -> bool:
    """Refresh the lease. False: the lease was lost (the job was requeued or reclaimed)."""
    return conn.execute("UPDATE jobs SET locked_at = now()"
                        " WHERE id = %s AND status = 'running' AND attempts = %s RETURNING id",
                        (job.id, job.attempts)).fetchone() is not None


class Heartbeat:
    """Refreshes a job's lease every `interval` seconds on its own connection, in a
    thread, while the job runs (model calls can take minutes). `lost` is set once
    the lease is gone; the job calls check() between steps to stop early."""

    def __init__(self, url: str, job: Job, interval: float):
        self.url, self.job, self.interval = url, job, interval
        self.lost = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"heartbeat-{job.id}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()

    def check(self) -> None:
        if self.lost.is_set():
            raise LeaseLost(f"job {self.job.id}: lease lost")

    def _run(self) -> None:
        conn: psycopg.Connection | None = None
        try:
            while not self._stop.wait(self.interval):
                try:
                    if conn is None or conn.closed:
                        conn = connect(self.url)
                    if not heartbeat(conn, self.job):
                        self.lost.set()
                        return
                except Exception as exc:  # any error: try again next beat; the finish guard is the backstop
                    log.warning("job %s heartbeat failed: %s", self.job.id, type(exc).__name__)
                    if conn is not None:
                        conn.close()
                    conn = None
        finally:
            if conn is not None:
                conn.close()


def sweep_stale(conn: psycopg.Connection, lease_seconds: float = LEASE_SECONDS,
                max_attempts: int = MAX_ATTEMPTS) -> list[int]:
    """Requeue (or fail, when out of attempts) running jobs whose lease expired: the
    worker died. Fails the reports of jobs it fails. Returns the swept job ids."""
    with conn.transaction():
        rows = conn.execute(
            """UPDATE jobs SET status = CASE WHEN attempts >= %(max)s THEN 'failed'::job_status
                                             ELSE 'queued'::job_status END,
                               locked_at = NULL,
                               error = CASE WHEN attempts >= %(max)s THEN 'lease_expired' ELSE error END
               WHERE status = 'running' AND locked_at < now() - %(lease)s
               RETURNING id, trader_id, kind, payload, status""",
            {"max": max_attempts, "lease": timedelta(seconds=lease_seconds)}).fetchall()
        for jid, trader_id, kind, payload, status in rows:
            log.warning("job %s: lease expired, %s", jid, "failed" if status == "failed" else "requeued")
            if status == "failed":
                _fail_report(conn, kind, payload, str(trader_id))
    return sorted(r[0] for r in rows)


def _report_id(payload: Any) -> str | None:
    try:
        return str(uuid.UUID(str(payload["report_id"])))
    except (TypeError, KeyError, ValueError):
        return None


def _fail_report(conn: psycopg.Connection, kind: str, payload: Any, trader_id: str) -> None:
    report_id = _report_id(payload) if kind == "report" else None
    if report_id:
        conn.execute("UPDATE reports SET status = 'failed'"
                     " WHERE id = %s AND trader_id = %s AND status = 'pending'", (report_id, trader_id))


def _finish(conn: psycopg.Connection, job: Job) -> None:
    """Mark the job done under its lease, inside the caller's transaction (which also
    stores the report). Raises LeaseLost, rolling that transaction back, if another
    worker owns the job now."""
    row = conn.execute("UPDATE jobs SET status = 'done', locked_at = NULL, error = NULL"
                       " WHERE id = %s AND status = 'running' AND attempts = %s RETURNING id",
                       (job.id, job.attempts)).fetchone()
    if row is None:
        raise LeaseLost(f"job {job.id}: lease lost before finish")


def classify(exc: BaseException) -> tuple[str, bool]:
    """(error code, transient?). Only transient errors (database, network, model
    overload) are retried; everything else is deterministic and fails at once."""
    if isinstance(exc, JobError):
        return exc.code, False
    if isinstance(exc, EnvelopeError):
        return "decrypt_error", False
    if isinstance(exc, PrivacyError):
        return "privacy_error", False
    if isinstance(exc, psycopg.OperationalError):
        return "db_unavailable", True
    if isinstance(exc, psycopg.Error):
        return "db_error", False
    if anthropic is not None:
        # APITimeoutError is an APIConnectionError; a 408/409/429/5xx status is the
        # API asking the caller to try again (the SDK's own retry set)
        if isinstance(exc, (anthropic.APIConnectionError, anthropic.RateLimitError,
                            anthropic.InternalServerError, anthropic.RequestTimeoutError,
                            anthropic.ConflictError)):
            return "model_unavailable", True
        if isinstance(exc, anthropic.APIStatusError) and exc.status_code >= 500:
            return "model_unavailable", True
        if isinstance(exc, anthropic.APIError):
            return "model_error", False
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return "network", True
    if isinstance(exc, ValueError):  # the engine's ValueError, pydantic ValidationError
        return "engine_error", False
    return "internal_error", False


def _record_failure(conn: psycopg.Connection, job: Job, exc: BaseException) -> None:
    """Requeue (transient, attempts left) or fail the job under its lease. jobs.error
    gets '<code>:<ExceptionType>' only: messages can name accounts."""
    code, transient = classify(exc)
    final = not transient or job.attempts >= MAX_ATTEMPTS
    with conn.transaction():
        row = conn.execute("UPDATE jobs SET status = %s, locked_at = NULL, error = %s"
                           " WHERE id = %s AND status = 'running' AND attempts = %s RETURNING id",
                           ("failed" if final else "queued", f"{code}:{type(exc).__name__}",
                            job.id, job.attempts)).fetchone()
        if row is not None and final:
            _fail_report(conn, job.kind, job.payload, job.trader_id)


# --- the report job ----------------------------------------------------------

def _load_fills(conn: psycopg.Connection, trader_id: str, upload_id: str,
                env: Envelope) -> tuple[list[Fill], list[WarningItem]]:
    # Decrypts the trader's whole history on every job (one unwrap per fill): fine
    # for v1; the cost grows with the history (review M10).
    rows = conn.execute(
        """SELECT u.id, u.warnings, f.payload_enc
           FROM fills f JOIN uploads u ON u.id = f.upload_id AND u.trader_id = f.trader_id
           WHERE f.trader_id = %s
           ORDER BY u.created_at, u.id""", (trader_id,)).fetchall()
    by_upload: dict[Any, list[Fill]] = {}
    upload_warnings: dict[Any, list] = {}
    for uid, stored, blob in rows:
        by_upload.setdefault(uid, []).append(
            Fill.model_validate_json(env.open(bytes(blob), "fills", trader_id)))
        upload_warnings[uid] = stored or []
    # every earlier upload's fills are merged in for the analysis, but only this
    # upload's warnings (and its own duplicate count) belong in this report
    fills: list[Fill] = []
    warnings: list[WarningItem] = []
    for uid, batch in by_upload.items():
        fills, dropped = dedupe(fills, sorted(batch, key=lambda f: f.ts))
        if str(uid) != upload_id:
            continue
        warnings += [WarningItem(message=w["message"], file=w.get("file")) for w in upload_warnings[uid]]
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


def _uuid(payload: dict[str, Any], key: str) -> str:
    try:
        return str(uuid.UUID(str(payload[key])))
    except (KeyError, ValueError):
        raise JobError(f"payload needs a uuid {key}", code="bad_payload") from None


def run_report_job(conn: psycopg.Connection, job: Job, client: Any = None,
                   envelope: Envelope | None = None, lease: Heartbeat | None = None) -> None:
    trader_id = job.trader_id  # from the jobs row, never the payload
    p = job.payload if isinstance(job.payload, dict) else {}
    report_id, upload_id = _uuid(p, "report_id"), _uuid(p, "upload_id")
    kind = p.get("report_kind", "initial")
    if kind not in ("initial", "cycle"):
        raise JobError("bad report_kind", code="bad_payload")
    check = lease.check if lease is not None else (lambda: None)
    row = conn.execute("SELECT status FROM reports WHERE id = %s AND trader_id = %s",
                       (report_id, trader_id)).fetchone()
    if row is None:
        raise JobError("report not found for this trader", code="report_not_found")
    if row[0] in ("ready", "held"):  # stored by an earlier run of this job
        with conn.transaction():
            _finish(conn, job)
        return
    trader = conn.execute("SELECT stated_stop_pts, level FROM traders WHERE id = %s", (trader_id,)).fetchone()
    if trader is None:
        raise JobError("trader not found", code="trader_not_found")
    stop_pts, level = trader  # level NULL -> None: the engine decides from the record size
    env = envelope or default_envelope()

    fills, warnings = _load_fills(conn, trader_id, upload_id, env)
    if not fills:
        raise JobError("no fills for this trader", code="no_fills")
    stops = {root: Decimal(stop_pts) for root in {f.root for f in fills}} if stop_pts else None
    result = analyze(fills, _accounts(conn, trader_id), stated_stop_pts=stops, level_hint=level,
                     input_warnings=warnings)
    previous = _previous(conn, trader_id, report_id, env) if kind == "cycle" else None
    check()  # don't spend model calls on a job another worker owns
    report = write_report(result, None, previous, client=client)
    check()

    if isinstance(report, ResolvedReport):
        status, body = "ready", report.model_dump(mode="json")
    else:
        status, body = "held", held_json(report)
    report_enc = env.seal(json.dumps(body).encode(), "reports", trader_id)
    result_enc = env.seal(result.to_json().encode(), "reports", trader_id)
    with conn.transaction():
        _finish(conn, job)  # lease-guarded: LeaseLost rolls the report write back too
        conn.execute("UPDATE reports SET status = %s, report_enc = %s, engine_result_enc = %s"
                     " WHERE id = %s AND trader_id = %s", (status, report_enc, result_enc, report_id, trader_id))
    log.info("job %s: report %s", job.id, status)


HANDLERS = {"report": run_report_job}


# --- the poller --------------------------------------------------------------

def run_one(url: str | None = None, client: Any = None, envelope: Envelope | None = None,
            lease_seconds: float | None = None, heartbeat_seconds: float | None = None) -> int | None:
    """Sweep stale leases, then claim and run one job. Returns its id, or None if no
    job was queued."""
    url = url or dsn()
    lease_seconds = lease_seconds or LEASE_SECONDS
    with connect(url) as conn:
        sweep_stale(conn, lease_seconds)
        job = claim(conn)
        if job is None:
            return None
        hb = Heartbeat(url, job, heartbeat_seconds or lease_seconds / 3)
        hb.start()
        try:
            handler = HANDLERS.get(job.kind)
            if handler is None:
                raise JobError("unknown job kind", code="unknown_kind")
            handler(conn, job, client=client, envelope=envelope, lease=hb)
        except LeaseLost:
            log.warning("job %s attempt %d: lease lost, dropped", job.id, job.attempts)
        except Exception as exc:  # recorded on the job; the poller keeps going
            # the log gets the type only: messages can name accounts
            log.warning("job %s attempt %d failed: %s", job.id, job.attempts, type(exc).__name__)
            try:
                _record_failure(conn, job, exc)
            except psycopg.Error as rec:  # the stale sweep recovers the job once its lease expires
                log.warning("job %s: could not record the failure: %s", job.id, type(rec).__name__)
        finally:
            hb.stop()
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
