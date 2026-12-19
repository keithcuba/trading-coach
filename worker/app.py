"""Worker HTTP API: a FastAPI wrapper around coach_engine, called only by the web app.

Every route but /healthz needs the header X-Worker-Token equal to env WORKER_TOKEN
(constant-time compare; with WORKER_TOKEN unset every call is refused). The check,
and a request-size cap (MAX_BODY_BYTES), run in the Guard ASGI middleware before
any body is read. Unexpected errors answer a bare 500 and log the type only.

POST /preview  multipart: files (1+ CSVs), platform ('auto' | 'mapped' | parser name,
               default 'auto'), source_tz (IANA, optional: defaults to the parser's
               Parser.default_tz), column_map (ColumnMap JSON, optional; implies 'mapped'),
               orders (one Tradovate orders export CSV, optional; counts toward MAX_FILES).
    -> {"status": "ok", platform (a parser name, 'mapped', or 'auto' when the files
        differ: the value to store in uploads.platform), files [{file, platform}], default_tz, source_tz, n_fills, n_trades,
        date_range {from, to} (CME trading days of closed trades), first_fill_at,
        last_fill_at (ET), roots, accounts, unreadable_rows [{file, rows}],
        open_positions [...], tz_warning (the time-zone cluster warning or null),
        warnings [...], orders (null without an orders file, else {file, n_orders,
        n_stop_orders, accounts, unreadable_rows, source_tz, warnings})}
    Every 422 detail about the orders file starts with "[orders] " (ORDERS_PREFIX).
    An orders file that isn't a Tradovate Orders export (header signature: engine
    parsers/orders.py TRADOVATE_ORDERS_SIGNATURE) or holds no readable order -> 422.
    Its times are placed in the zone that matches its filled orders to the uploaded
    fills (by order id), else fixed UTC-5 when none join; orders.source_tz says which.
    Filled orders that join but fit no zone: the orders are left out (n_orders 0,
    source_tz null) with a warning, not read in a wrong zone.
    -> {"status": "needs_mapping", file, header, map_fields}: no parser recognises the
       file; show the column mapper, then preview again with column_map.
    Nothing is stored; no database needed.

POST /analyze  multipart: upload_id (an uploads row made by the web app: its trader,
               platform and confirmed source_tz are used), files, column_map
               (optional), report_kind ('initial' | 'cycle', default 'initial'),
               orders (optional orders export, as for /preview).
    Parses the files. Every account name must already exist for the trader
    (accounts are never guessed); otherwise nothing is stored and the answer is
    needs_accounts. Then stores each fill encrypted (envelope v1, one data key per
    fill, context fills:<trader_id>) with its keyed fingerprint, stores each order
    on one of the trader's accounts encrypted (context orders:<trader_id>; orders on
    other accounts are skipped with a count-only warning, never stored or guessed
    onto an account: an order-only account would need its own account settings, and
    a typo'd account must not become a new one; unreadable order rows are skipped
    with a count-only warning too), marks the upload
    'parsed' with its warnings, creates a 'pending' report and queues a 'report'
    job (see jobs.py), all in one transaction. docs/worker-contract.md is the spec.
    -> {"status": "queued", upload_id, report_id, job_id (int), platform, files, n_fills,
        n_orders, warnings} (platform and files as for /preview)
    -> {"status": "needs_accounts", upload_id, accounts: [unknown names, sorted]}:
       nothing stored, the upload stays 'pending'; create the accounts and retry.
    -> needs_mapping as above (nothing stored); 404 unknown upload; 409 upload not
       'pending'; 422 bad input.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import tempfile
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import ValidationError

import jobs
from coach_engine.ingest import fill_fingerprint
from coach_engine.parsers.base import ColumnMap
from coach_engine.reconstruct import build_trades
from crypto import default_envelope, fingerprint_key_from_env, keyed_fingerprint
from db import connect
from parsing import BadInput, NeedsMapping, Parsed, ParsedOrders, parse_orders_upload, parse_uploads

MAX_FILES = 20
MAX_FILE_BYTES = 20 * 1024 * 1024
ORDERS_PREFIX = "[orders] "  # starts every 422 detail about the orders file (web lib/worker.ts)
MAX_BODY_BYTES = MAX_FILES * MAX_FILE_BYTES + 1024 * 1024  # every file at its cap, plus form overhead
TOKEN_ENV = "WORKER_TOKEN"
REPORT_KINDS = ("initial", "cycle")


log = logging.getLogger("worker.app")
OPEN_PATHS = frozenset({"/healthz"})


async def _reject(send, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode()),
                            (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": body})


class _BodyTooLarge(Exception):
    pass


class Guard:
    """Pure ASGI middleware in front of the API, so it runs before FastAPI parses a
    multipart body:

    - every path but /healthz needs X-Worker-Token equal to env WORKER_TOKEN
      (constant-time compare; unset = every call refused) -> 401 without reading
      the body;
    - a Content-Length above MAX_BODY_BYTES -> 413 without reading the body; a body
      without one (chunked) is counted as it arrives and cut off with 413 once past
      the cap;
    - any unexpected exception -> a bare 500; the log gets the exception type only
      (messages and tracebacks can hold trader data).
    """

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.inner(scope, receive, send)
            return
        headers: dict[bytes, bytes] = {}
        for k, v in scope.get("headers", []):
            headers.setdefault(k.lower(), v)
        if scope["path"] not in OPEN_PATHS:
            expected = os.environ.get(TOKEN_ENV, "").encode()
            given = headers.get(b"x-worker-token", b"")
            if not expected or not hmac.compare_digest(given, expected):
                await _reject(send, 401, "bad or missing worker token")
                return
        cap = MAX_BODY_BYTES
        if b"content-length" in headers:
            try:
                length = int(headers[b"content-length"])
            except ValueError:
                await _reject(send, 400, "bad content-length")
                return
            if length > cap:
                await _reject(send, 413, f"request body larger than {cap} bytes")
                return

        state = {"started": False, "hijacked": False, "seen": 0}

        async def capped_receive():
            message = await receive()
            if message["type"] == "http.request":
                state["seen"] += len(message.get("body", b""))
                if state["seen"] > cap:
                    if not state["started"]:
                        state["started"] = state["hijacked"] = True
                        await _reject(send, 413, f"request body larger than {cap} bytes")
                    raise _BodyTooLarge
            return message

        async def guarded_send(message):
            if state["hijacked"]:
                return  # we already answered 413; drop the app's own response
            if message["type"] == "http.response.start":
                state["started"] = True
            await send(message)

        try:
            await self.inner(scope, capped_receive, guarded_send)
        except _BodyTooLarge:
            pass
        except Exception as exc:  # noqa: BLE001 - the last line of defence
            if state["hijacked"]:
                return
            log.error("unhandled %s on %s %s", type(exc).__name__, scope.get("method"), scope["path"])
            if not state["started"]:
                await _reject(send, 500, "internal error")


api = FastAPI(title="coach worker")
app = Guard(api)


@api.exception_handler(Exception)
async def _internal_error(request, exc):  # Starlette re-raises after this; Guard logs the type
    return JSONResponse({"detail": "internal error"}, status_code=500)


@api.get("/healthz")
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


async def _save(files: list[UploadFile], into: Path, orders: UploadFile | None = None,
                ) -> tuple[list[tuple[str, Path]], tuple[str, Path] | None]:
    """Write the fills files (and the orders file, if any) to `into`. The orders file
    counts toward MAX_FILES, so the request still fits MAX_BODY_BYTES."""
    if len(files) + (orders is not None) > MAX_FILES:
        raise BadInput(f"too many files (at most {MAX_FILES})")
    out = []
    for i, f in enumerate([*files, *([orders] if orders is not None else [])]):
        data = await f.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            mark = ORDERS_PREFIX if orders is not None and i == len(files) else ""
            raise BadInput(f"{mark}{f.filename}: larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
        path = into / f"{i}.csv"  # never the client's name as a path
        path.write_bytes(data)
        out.append((Path(f.filename or f"file{i}.csv").name, path))
    if orders is not None:
        return out[:-1], out[-1]
    return out, None


def _orders_file(orders: UploadFile | None) -> UploadFile | None:
    """The optional orders form field: absent or an empty part (no file chosen) -> None."""
    if orders is None or not getattr(orders, "filename", None):
        return None
    return orders


def _preview(parsed: Parsed, orders: ParsedOrders | None = None) -> dict:
    fills = parsed.fills
    if not fills:
        raise BadInput("no readable fills in the upload")
    # commissions don't change counts: fills without one count at 0 here
    trades, open_pos = build_trades(fills, {f.account: Decimal(0) for f in fills})
    days = [t.trading_day for t in trades]
    return {
        "status": "ok",
        "platform": parsed.platform,
        "files": parsed.files,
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
        "orders": orders.summary() if orders is not None else None,
    }


def _parse_both(saved: list[tuple[str, Path]], orders: tuple[str, Path] | None, platform: str,
                source_tz: str | None, cmap: ColumnMap | None) -> tuple[Parsed, ParsedOrders | None]:
    parsed = parse_uploads(saved, platform, source_tz, cmap)
    if orders is None:
        return parsed, None
    try:
        return parsed, parse_orders_upload(*orders, parsed.fills)
    except BadInput as e:  # marked, so a fills file of the same name is never blamed
        raise BadInput(f"{ORDERS_PREFIX}{e}") from None


@api.post("/preview")
async def preview(files: Annotated[list[UploadFile], File()],
                  platform: Annotated[str, Form()] = "auto",
                  source_tz: Annotated[str | None, Form()] = None,
                  column_map: Annotated[str | None, Form()] = None,
                  orders: Annotated[UploadFile | None, File()] = None) -> dict:
    try:
        cmap = _column_map(column_map)
        with tempfile.TemporaryDirectory() as tmp:
            saved, order_file = await _save(files, Path(tmp), _orders_file(orders))
            parsed, parsed_orders = await run_in_threadpool(_parse_both, saved, order_file, platform,
                                                            source_tz or None, cmap)
            return _preview(parsed, parsed_orders)
    except NeedsMapping as m:
        return m.response()
    except BadInput as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


def _store(upload_id: str, report_kind: str, saved: list[tuple[str, Path]],
           cmap: ColumnMap | None, order_file: tuple[str, Path] | None = None) -> dict:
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
        parsed, parsed_orders = _parse_both(saved, order_file, platform, source_tz, cmap)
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
        n_orders = 0
        if parsed_orders is not None:
            # orders on the trader's accounts only (never guessed); the rest are skipped
            order_names = sorted({o.account for o in parsed_orders.orders})
            known_any = dict(conn.execute("SELECT external_name, id FROM accounts"
                                          " WHERE trader_id = %s AND external_name = ANY(%s)",
                                          (trader_id, order_names)).fetchall())
            keep = [o for o in parsed_orders.orders if o.account in known_any]
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO orders (trader_id, upload_id, account_id, payload_enc) VALUES (%s, %s, %s, %s)",
                    [(trader_id, upload_id, known_any[o.account],
                      env.seal(o.model_dump_json().encode(), "orders", trader_id)) for o in keep])
            n_orders = len(keep)
            warnings += parsed_orders.warnings
            if parsed_orders.unreadable_rows:  # a count only, never the rows' content
                warnings.append({"message": f"{len(parsed_orders.unreadable_rows)} order row(s) in the orders "
                                            "export couldn't be read and were skipped.",
                                 "file": parsed_orders.file})
            if len(keep) < len(parsed_orders.orders):
                warnings.append({"message": f"{len(parsed_orders.orders) - len(keep)} order row(s) on accounts "
                                            "you haven't added were skipped.", "file": parsed_orders.file})
        if parsed.tz_warning:
            warnings.append({"message": parsed.tz_warning, "file": None})
        conn.execute("UPDATE uploads SET status = 'parsed', warnings = %s WHERE id = %s",
                     (Jsonb(warnings), upload_id))
        report_id = str(conn.execute("INSERT INTO reports (trader_id, kind) VALUES (%s, %s)"
                                     " RETURNING id", (trader_id, report_kind)).fetchone()[0])
        job_id = jobs.enqueue(conn, trader_id, "report",
                              {"upload_id": upload_id, "report_id": report_id, "report_kind": report_kind})
    return {"status": "queued", "upload_id": upload_id, "report_id": report_id, "job_id": job_id,
            "platform": parsed.platform, "files": parsed.files,
            "n_fills": len(parsed.fills), "n_orders": n_orders,
            "warnings": [w["message"] for w in warnings]}


@api.post("/analyze")
async def analyze_upload(upload_id: Annotated[str, Form()],
                         files: Annotated[list[UploadFile], File()],
                         column_map: Annotated[str | None, Form()] = None,
                         report_kind: Annotated[str, Form()] = "initial",
                         orders: Annotated[UploadFile | None, File()] = None) -> dict:
    try:
        upload_id = str(uuid.UUID(upload_id))
    except ValueError:
        raise HTTPException(status_code=422, detail="upload_id is not a uuid") from None
    if report_kind not in REPORT_KINDS:
        raise HTTPException(status_code=422, detail="report_kind must be 'initial' or 'cycle'")
    try:
        cmap = _column_map(column_map)
        with tempfile.TemporaryDirectory() as tmp:
            saved, order_file = await _save(files, Path(tmp), _orders_file(orders))
            return await run_in_threadpool(_store, upload_id, report_kind, saved, cmap, order_file)
    except NeedsMapping as m:
        return m.response()
    except BadInput as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
