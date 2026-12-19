# coach worker

FastAPI wrapper around `coach_engine` (path dependency on `../engine`) plus the job
poller that turns stored fills into reports. Deployed on Render as two processes
from this directory:

- web service: `uv run uvicorn app:app --host 0.0.0.0 --port $PORT`
- background worker: `uv run python jobs.py`

## Environment

| Variable | Used by | Meaning |
|---|---|---|
| `WORKER_TOKEN` | app | shared secret; the web app sends it as `X-Worker-Token` (unset = every call refused). Checked, with a request-size cap (`MAX_BODY_BYTES`, 20 files x 20 MB + 1 MB), in an ASGI middleware before any body is read; set the same cap at the Render proxy |
| `DATABASE_URL` | app (/analyze), jobs | Postgres conninfo or URL |
| `ENCRYPTION_MASTER_KEY` | app, jobs | base64 of 32 random bytes; wraps the data keys (envelope v1, `docs/encryption-format.md`); same value as the web app |
| `FINGERPRINT_KEY` | app (/analyze) | base64 of 32 random bytes; HMAC key for `fills.fingerprint`; same value as the web app |
| `ANTHROPIC_API_KEY` | jobs | the coach writer's client |
| `COACH_MODEL` | jobs | optional model override (engine default otherwise) |
| `JOB_POLL_SECONDS` | jobs | idle poll interval, default 2 |
| `JOB_LEASE_SECONDS` | jobs | job lease, default 600; heartbeats every third of it |

Generate a master key: `python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"`.

## Flow

`docs/worker-contract.md` is the spec (tables, status words, needs_accounts, lease).

1. Web creates an `uploads` row (status `pending`), sends the CSV(s) to `POST /preview`
   (nothing stored) and shows counts, the time-zone select (prefilled from
   `default_tz`), `tz_warning` and the account names found. `platform` is one value to
   store in `uploads.platform` (`auto` for a mixed upload); `files` lists each file's
   parser. A `needs_mapping` answer means: show the column mapper, save the
   `ColumnMap`, preview again with `column_map`.
2. On confirm, web stores the confirmed `source_tz` on the upload and sends the files
   to `POST /analyze`. If any account name is unknown for the trader, the answer is
   `needs_accounts` (sorted names) and nothing is stored; the web creates the
   accounts (kind, commission, optional drawdown) and calls `/analyze` again.
   Otherwise fills are stored encrypted, the upload becomes `parsed`, and a `pending`
   report and a `report` job are created. Web polls the report row
   (`pending` -> `ready` | `held` | `failed`) and decrypts `report_enc` to render.
3. `jobs.py` sweeps stale leases, claims jobs with `FOR UPDATE SKIP LOCKED` under a
   lease (heartbeat, lease-guarded finish), runs dedupe -> analyze -> write_report,
   and stores the encrypted `EngineResult` and report (`report_enc`). A held report
   stores status `held` and outcome codes only (no numbers). Each report carries its
   own upload's warnings only.

See the module docstrings of `app.py` and `jobs.py` for request and payload shapes.

## Schema

`web/db/schema.ts` (Drizzle) and its migrations (`web/drizzle/*.sql`) are the single
source of truth; `docs/worker-contract.md` says which tables, columns and status words
the worker reads and writes. The worker keeps no schema mirror: its tests build their
database by applying the migrations in journal order (`tests/conftest.py`), and
`tests/test_schema.py` pins what the worker relies on.

## Encryption

`crypto.py` implements envelope v1 (`docs/encryption-format.md`) byte for byte: one
random data key per record, wrapped under `ENCRYPTION_MASTER_KEY` (local-aes-gcm,
wrapper id 0x01), AAD = header || `"<table>:<trader_id>"`. Tests reproduce every
vector in `web/lib/crypto.vectors.json`. The KMS wrapper (0x02) is reserved, not
built. `fills.fingerprint` is HMAC-SHA256 under `FINGERPRINT_KEY` of the engine's
`fill_fingerprint`.

## Tests

`uv run pytest -q` starts a throwaway Postgres 16 cluster under /tmp (initdb +
pg_ctl; `PG_BIN` overrides the binaries path, `TEST_DATABASE_URL` uses an existing
server) and builds the schema from `web/drizzle`. The Anthropic client is always a fake; no network.

`tests/e2e_poller.py` is a test-only poller for the web e2e suite: the real
`jobs.run_one` loop with `fakes.StubWriterClient` as the writer (a draft built from
the request's `llm_view`, no network). It refuses to start without
`E2E_STUB_WRITER=1` and is never deployed; production runs `jobs.py`.
