"""Worker HTTP API: a FastAPI wrapper around coach_engine, called only by the web app.

Every route but /healthz needs the header X-Worker-Token equal to env WORKER_TOKEN
(constant-time compare; with WORKER_TOKEN unset every call is refused).

POST /preview  multipart: files (1+ CSVs), platform ('auto' | 'mapped' | parser name,
               default 'auto'), source_tz (IANA, optional: defaults to the parser's
               Parser.default_tz), column_map (ColumnMap JSON, optional; implies 'mapped').
    -> {"status": "ok", platform, default_tz, source_tz, n_fills, n_trades,
        date_range {from, to} (CME trading days of closed trades), first_fill_at,
        last_fill_at (ET), roots, accounts, unreadable_rows [{file, rows}],
        open_positions [...], tz_warning (the time-zone cluster warning or null),
        warnings [...]}
    -> {"status": "needs_mapping", file, header, map_fields}: no parser recognises the
       file; show the column mapper, then preview again with column_map.
    Nothing is stored; no database needed.

POST /analyze  multipart: upload_id (an uploads row made by the web app: its trader,
               platform and confirmed source_tz are used), files, column_map
               (optional), report_kind ('initial' | 'cycle', default 'initial').
    Parses the files. Every account name must already exist for the trader
    (accounts are never guessed); otherwise nothing is stored and the answer is
    needs_accounts. Then stores each fill encrypted (envelope v1, one data key per
    fill, context fills:<trader_id>) with its keyed fingerprint, marks the upload
    'parsed' with its warnings, creates a 'pending' report and queues a 'report'
    job (see jobs.py), all in one transaction. docs/worker-contract.md is the spec.
    -> {"status": "queued", upload_id, report_id, job_id (int), n_fills, warnings}
    -> {"status": "needs_accounts", upload_id, accounts: [unknown names, sorted]}:
       nothing stored, the upload stays 'pending'; create the accounts and retry.
    -> needs_mapping as above (nothing stored); 404 unknown upload; 409 upload not
       'pending'; 422 bad input.
"""

from __future__ import annotations

import hmac
import json
import os
import tempfile
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from psycopg.types.json import Jsonb
from pydantic import ValidationError

import jobs
from coach_engine.ingest import fill_fingerprint
from coach_engine.parsers.base import ColumnMap
from coach_engine.reconstruct import build_trades
from crypto import default_envelope, fingerprint_key_from_env, keyed_fingerprint
from db import connect
from parsing import BadInput, NeedsMapping, Parsed, parse_uploads

MAX_FILES = 20
MAX_FILE_BYTES = 20 * 1024 * 1024
TOKEN_ENV = "WORKER_TOKEN"
REPORT_KINDS = ("initial", "cycle")


def require_token(x_worker_token: Annotated[str | None, Header()] = None) -> None:
    expected = os.environ.get(TOKEN_ENV, "")
    given = x_worker_token or ""
    if not expected or not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="bad or missing worker token")


app = FastAPI(title="coach worker")
Authed = Depends(require_token)


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


def _column_map(raw: str | None) -> ColumnMap | None:
    if raw is None or raw == "":
        return None
    try:
        return ColumnMap.model_validate_json(raw)
    except ValidationError as e:
        err = e.errors()[0]
        where = ".".join(str(x) for x in err["loc"])
        raise BadInput(f"bad column_map: {where + ': ' if where else ''}{err['msg']}") from None


async def _save(files: list[UploadFile], into: Path) -> list[tuple[str, Path]]:
    if len(files) > MAX_FILES:
        raise BadInput(f"too many files (at most {MAX_FILES})")
    out = []
    for i, f in enumerate(files):
        data = await f.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise BadInput(f"{f.filename}: larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
        path = into / f"{i}.csv"  # never the client's name as a path
        path.write_bytes(data)
        out.append((Path(f.filename or f"file{i}.csv").name, path))
    return out


def _preview(parsed: Parsed) -> dict:
    fills = parsed.fills
    if not fills:
        raise BadInput("no readable fills in the upload")
    # commissions don't change counts: fills without one count at 0 here
    trades, open_pos = build_trades(fills, {f.account: Decimal(0) for f in fills})
    days = [t.trading_day for t in trades]
    return {
        "status": "ok",
        "platform": parsed.platform,
        "default_tz": parsed.default_tz,
        "source_tz": parsed.source_tz,
        "n_fills": len(fills),
        "n_trades": len(trades),
        "date_range": {"from": min(days).isoformat(), "to": max(days).isoformat()} if days else None,
        "first_fill_at": fills[0].ts.isoformat(),
        "last_fill_at": fills[-1].ts.isoformat(),
        "roots": sorted({f.root for f in fills}),
        "accounts": sorted({f.account for f in fills}),
        "unreadable_rows": parsed.unreadable_rows,
        "open_positions": [
            {"account": p.account, "root": p.root, "expiry": p.expiry,
             "direction": "long" if p.qty > 0 else "short", "qty": abs(p.qty),
             "since": p.since_ts.isoformat()}
            for p in sorted(open_pos, key=lambda p: (p.since_ts, p.account, p.root, p.expiry))],
        "tz_warning": parsed.tz_warning,
        "warnings": [w["message"] for w in parsed.warnings],
    }


@app.post("/preview", dependencies=[Authed])
async def preview(files: Annotated[list[UploadFile], File()],
                  platform: Annotated[str, Form()] = "auto",
                  source_tz: Annotated[str | None, Form()] = None,
                  column_map: Annotated[str | None, Form()] = None) -> dict:
    try:
        cmap = _column_map(column_map)
        with tempfile.TemporaryDirectory() as tmp:
            saved = await _save(files, Path(tmp))
            parsed = await run_in_threadpool(parse_uploads, saved, platform, source_tz or None, cmap)
            return _preview(parsed)
    except NeedsMapping as m:
        return m.response()
    except BadInput as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


def _store(upload_id: str, report_kind: str, saved: list[tuple[str, Path]],
           cmap: ColumnMap | None) -> dict:
    fp_key = fingerprint_key_from_env()
    env = default_envelope()
    with connect() as conn, conn.transaction():
        row = conn.execute("SELECT trader_id, platform, source_tz, status FROM uploads WHERE id = %s FOR UPDATE",
                           (upload_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="upload not found")
        trader_id, platform, source_tz, status = str(row[0]), row[1], row[2], row[3]
        if status != "pending":
            raise HTTPException(status_code=409, detail=f"upload is {status}, not pending")
        parsed = parse_uploads(saved, platform, source_tz, cmap)
        if not parsed.fills:
            raise BadInput("no readable fills in the upload")

        # accounts are never guessed: any unknown name -> needs_accounts, nothing stored
        names = sorted({f.account for f in parsed.fills})
        known = dict(conn.execute("SELECT external_name, id FROM accounts"
                                  " WHERE trader_id = %s AND external_name = ANY(%s)",
                                  (trader_id, names)).fetchall())
        missing = [n for n in names if n not in known]
        if missing:
            return {"status": "needs_accounts", "upload_id": upload_id, "accounts": missing}

        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO fills (trader_id, upload_id, account_id, payload_enc, fingerprint, fill_id)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                [(trader_id, upload_id, known[f.account],
                  env.seal(f.model_dump_json().encode(), "fills", trader_id),  # one data key per fill
                  keyed_fingerprint(fill_fingerprint(f), fp_key), f.fill_id) for f in parsed.fills])

        warnings = list(parsed.warnings)
        if parsed.tz_warning:
            warnings.append({"message": parsed.tz_warning, "file": None})
        conn.execute("UPDATE uploads SET status = 'parsed', warnings = %s WHERE id = %s",
                     (Jsonb(warnings), upload_id))
        report_id = str(conn.execute("INSERT INTO reports (trader_id, kind) VALUES (%s, %s)"
                                     " RETURNING id", (trader_id, report_kind)).fetchone()[0])
        job_id = jobs.enqueue(conn, trader_id, "report",
                              {"upload_id": upload_id, "report_id": report_id, "report_kind": report_kind})
    return {"status": "queued", "upload_id": upload_id, "report_id": report_id, "job_id": job_id,
            "n_fills": len(parsed.fills), "warnings": [w["message"] for w in warnings]}


@app.post("/analyze", dependencies=[Authed])
async def analyze_upload(upload_id: Annotated[str, Form()],
                         files: Annotated[list[UploadFile], File()],
                         column_map: Annotated[str | None, Form()] = None,
                         report_kind: Annotated[str, Form()] = "initial") -> dict:
    try:
        upload_id = str(uuid.UUID(upload_id))
    except ValueError:
        raise HTTPException(status_code=422, detail="upload_id is not a uuid") from None
    if report_kind not in REPORT_KINDS:
        raise HTTPException(status_code=422, detail="report_kind must be 'initial' or 'cycle'")
    try:
        cmap = _column_map(column_map)
        with tempfile.TemporaryDirectory() as tmp:
            saved = await _save(files, Path(tmp))
            return await run_in_threadpool(_store, upload_id, report_kind, saved, cmap)
    except NeedsMapping as m:
        return m.response()
    except BadInput as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
