# Worker contract

The web app (Next.js, `web/`) and the Python worker (FastAPI + job poller)
share one Postgres database. This document says which tables, columns and
status words the worker reads and writes, how accounts get created, how jobs
are leased, and which secrets both sides need.

**Source of truth.** `web/db/schema.ts` and the migrations generated from it
(`web/drizzle/*.sql`) define the database (progress.md "Ruling
(integration)"). The worker builds its test database by applying those
migrations in order, never from a hand-written mirror. Enum values live in
`web/db/enums.ts`. If this document and the schema disagree, the schema wins
and this document gets fixed.

Encrypted columns follow `docs/encryption-format.md` (envelope v1, AAD bound to
`"<table>:<trader_id>"`). Both sides test against `web/lib/crypto.vectors.json`.

## Secrets and settings

| Variable                | Web | Worker | Value                                                                   |
|-------------------------|-----|--------|-------------------------------------------------------------------------|
| `DATABASE_URL`          | ✓   | ✓      | The shared Postgres.                                                    |
| `ENCRYPTION_MASTER_KEY` | ✓   | ✓      | Base64 of 32 random bytes; the KEK for envelopes. Same value on both.   |
| `FINGERPRINT_KEY`       | ✓   | ✓      | Base64 of 32 random bytes; the HMAC key for `fills.fingerprint`. Same value on both. The web only needs it if it ever writes fills. |
| `WORKER_TOKEN`          | ✓   | ✓      | Shared secret. The web sends it as `X-Worker-Token`; the worker compares in constant time and refuses every call when it is unset. |
| `WORKER_URL`            | ✓   |        | The worker's base URL.                                                  |

Neither key may be rotated casually: rotating `ENCRYPTION_MASTER_KEY` follows
the plan in `docs/encryption-format.md`; rotating `FINGERPRINT_KEY` means
recomputing every stored fingerprint (decrypt each fill, re-run the engine's
`fill_fingerprint`, HMAC with the new key), or cross-upload dedupe stops
matching.

## Tables

Ids are uuids printed in canonical lowercase form, except `jobs.id` (bigint).
"W" = the worker writes it, "R" = the worker only reads it, "—" = the worker
doesn't touch it.

### `traders` (R)

| Column                        | Worker use                                                              |
|-------------------------------|-------------------------------------------------------------------------|
| `id`                          | The trader. Part of every envelope context.                             |
| `tz`                          | The trader's own time zone. Not the upload's source time zone.          |
| `risk_per_trade_usd`          | 1R in dollars for a whole position at any size, when given (engine input). Wins over `stated_stop_pts`; the web form stores one and clears the other. |
| `stated_stop_pts`             | 1R in points, when given (engine input).                                |
| `reward_r`                    | The trader's target as a multiple of 1R, when given (engine input).     |
| `level`                       | `new` \| `experienced` \| **NULL**. NULL means "let the engine decide from the record size": pass `level_hint=None`. Pass `"new"` only when the column says so, because the engine makes `new` sticky. |
| `platform`, `default_commission_per_side` | — (profile settings for the web forms).                     |

### `accounts` (R)

The worker never inserts accounts (see "needs_accounts" below).

| Column                | Worker use                                                                     |
|-----------------------|--------------------------------------------------------------------------------|
| `id`, `trader_id`     | Matched by `(trader_id, external_name)`, which is unique.                       |
| `external_name`       | The account name exactly as it appears in the platform export.                  |
| `kind`                | `live` \| `eval` \| `funded` \| `sim` → `AccountInfo.kind`, same words.          |
| `commission_per_side` | NOT NULL, numeric(10,4), USD per contract per side → `AccountInfo.commission_per_side`. Used only for fills that carry no commission. |
| `drawdown_limit`      | numeric(12,2) USD or NULL → `AccountInfo.drawdown_limit_usd`.                    |
| `drawdown_type`       | `eod` \| `intraday_trailing` \| `static` or NULL → `AccountInfo.drawdown_type`. Set exactly when `drawdown_limit` is set (CHECK). |

Numeric columns come back as `Decimal`; never convert them to float.

### `uploads` (R, W status/warnings)

The web creates the row (status `pending`) before calling `/analyze`.

| Column      | Who | Meaning                                                                      |
|-------------|-----|------------------------------------------------------------------------------|
| `platform`  | R   | `auto`, `mapped`, or a parser name. Mixed-platform uploads are stored as `auto`. |
| `source_tz` | R   | IANA zone the trader confirmed at preview.                                   |
| `status`    | W   | `pending` → `parsed` (worker, in the transaction that stores the fills). `failed` is set by the web when `/analyze` rejects the files (HTTP 422). `needs_mapping` and `needs_accounts` answers leave it `pending`. |
| `warnings`  | W   | jsonb list of `{message, file}` written with `parsed`. Messages must not name accounts. |

An upload abandoned at `needs_mapping` or `needs_accounts` stays `pending` with no fills. When the
trader starts a new upload, the web deletes their own uploads that are still `pending`, at least a
day old and without fills. Since `parsed` is set in the transaction that stores the fills, none of
these holds data. A `/analyze` retry that finds its upload gone gets 404, and a retry of one no longer
`pending` gets 409; for both the web tells the trader to start a new upload and offers no retry.

### `fills` (W, R)

| Column        | Value                                                                        |
|---------------|------------------------------------------------------------------------------|
| `trader_id`   | The upload's trader. **Composite foreign keys** `(upload_id, trader_id)` → `uploads(id, trader_id)` and `(account_id, trader_id)` → `accounts(id, trader_id)` make the database refuse a fill whose upload or account belongs to another trader. |
| `upload_id`, `account_id` | As above.                                                        |
| `payload_enc` | Envelope of the engine `Fill` JSON (`fill.model_dump_json()`), context `fills:<trader_id>`. **One fresh data key per fill**: never seal several records under one DEK. |
| `fingerprint` | Lowercase hex of `HMAC-SHA256(key = base64decode(FINGERPRINT_KEY), msg = coach_engine.ingest.fill_fingerprint(fill).encode("utf-8"))`. 64 hex chars, enforced by a CHECK. Not unique: repeated identical fills are legal. |
| `fill_id`     | The platform's fill id, or NULL.                                             |

Fingerprint known answer (also in `web/lib/fingerprint.test.ts`): key =
bytes 0x00..0x1f, message =
`9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08` →
`899b80d4f5dd4f7e0febf0715dc7716176c274cf655704989002030cd3ea01cb`.

Python:

```python
hmac.new(fingerprint_key, fill_fingerprint(f).encode(), hashlib.sha256).hexdigest()
```

### `orders` (W, R)

The optional orders export (an order history) uploaded beside the fills. The web sends it as
the multipart part `orders` (one file, counted toward the fills' file cap, same size cap) to
`/preview` (answer key `orders`: `{file, n_orders, n_stop_orders, accounts, unreadable_rows,
source_tz, warnings}`, or null without one) and `/analyze` (answer key `n_orders`: rows stored). `/analyze` parses it
(`worker/parsing.py` `parse_orders_upload`: a **Tradovate Orders export** only, the platform's own
layout, recognised by its header: `orderId`, `Order ID`, `Account`, `B/S`, `Contract`, `Type`,
`Status`, `Timestamp`, `Fill Time`, `Stop Price`; engine `coach_engine.parsers.orders`
`parse_tradovate_orders`). One row per order in its final state: placed = `Timestamp`, filled =
`Fill Time`, stop / limit price from `decimalStop` / `decimalLimit` (else `Stop Price` / `Limit
Price`); the export has **no cancel time** (a cancelled order's end is unknown: see engine
`true_r`). Its times are on Tradovate's local display clock, not UTC. Each filled order joined to
its fills by order id gives an offset (`Fill Time` minus the fill's UTC `_timestamp`, to the minute;
any fill of the order); if at least 90% agree, that fixed offset is the zone (`Etc/GMT+N`, any whole
hour; fixed UTC-5 in the real export checked, all year), else a named zone whose DST pattern fits 90%
of them. If the fills join but fit no zone, the orders are left out of the upload (`n_orders` 0,
`source_tz` null) with a warning, never read in a zone the data contradicts. If no fill joins (or
no fills), fixed UTC-5 with an upload warning. `source_tz` in the preview says which zone was used. A file that isn't such an export, or
holds no readable order, is a 422 (`[orders] <file>: not a Tradovate orders export` / `[orders] <file>:
no readable orders`) and nothing is stored. Every 422 detail about the orders file (these, `not UTF-8
text`, `larger than N MB`, ...) starts with `[orders] `, so a fills file of the same name is never
blamed for it. Rows are stored in the transaction that stores the fills (after
the needs_accounts check), **only for accounts the trader already has**; the rest are skipped
with an upload warning (a count, no account names in it). Unknown accounts in the orders file
never trigger needs_accounts and are never created: an order-only account has no fills to
coach, and a typo must not become an account. Unreadable order rows are skipped with an upload
warning too (`<n> order row(s) in the orders export couldn't be read and were skipped.`, a count
only).

| Column        | Value                                                                        |
|---------------|------------------------------------------------------------------------------|
| `trader_id`   | The upload's trader. Composite foreign keys `(upload_id, trader_id)` → `uploads` and `(account_id, trader_id)` → `accounts`, as for `fills` (deleting the upload or the account deletes its orders). |
| `upload_id`, `account_id` | As above.                                                        |
| `payload_enc` | Envelope of the engine `Order` JSON (`order.model_dump_json()`), context `orders:<trader_id>`. One fresh data key per order. |

Report and cycle review jobs load every order the trader has uploaded, in upload order, and
merge them upload by upload (`parsing.merge_orders`). Rows with a Tradovate `Order ID` are
deduped by (account, order id): only the rows of the upload showing that order's latest state
are kept (terminal over working, then the latest time shown, then the longer modify chain; a
tie goes to the later upload), so a working order exported again once filled or cancelled is
superseded, whichever upload came first. Rows without an order id: a row equal to one an
earlier upload holds is the same order exported again and is dropped; copies within one
upload are kept (as `ingest.dedupe` treats fills). A trader who never uploaded orders gets `orders=None`, so the
engine runs exactly as without an order history.

### `reports` (W)

`/analyze` creates the upload's report (`kind` as the web asked, normally `initial`); a `report`
job creates a `cycle` report when a plan's cycle completes (see `plans`).


| Column              | Value                                                                    |
|---------------------|--------------------------------------------------------------------------|
| `kind`              | `initial` \| `cycle` (Postgres enum; pass the plain string).              |
| `status`            | `pending` (created by `/analyze`) → `ready` \| `held` \| `failed` (job).  |
| `engine_result_enc` | Envelope of the `EngineResult` JSON, context `reports:<trader_id>`.       |
| `report_enc`        | Envelope of the report JSON, context `reports:<trader_id>`. `ready`: the ResolvedReport. `held`: outcome codes only, no numbers, no draft text. NULL while `pending` and on `failed`. |

There is no plaintext report column. The web decrypts `report_enc` to render, and
only `report_enc`: it never opens `engine_result_enc` for display.

The ResolvedReport (`coach_engine.coach.resolve`) carries every string the page
shows, formatted by the engine (never written by the model):

| Path | Value |
|---|---|
| `headline`, `findings[].title` / `.evidence`, `playbook[].why`, `next_100[].why`, `not_sure_yet[].note` | prose with every `{field.id}` ref resolved |
| `where_you_stand[]`, `findings[].cost` | `{field_id, display}` |
| `findings[].confidence` | label code: `strong` \| `worth_testing` \| `too_early` \| `none` (for styling) |
| `findings[].confidence_label` | its name: `Strong`, `Worth testing`, `Too early to tell`, `Not clear` |
| `playbook[].rule` | the RuleSpec (`kind`, its parameters, computed `id`). Kinds: `cap_per_day`, `daily_stop`, `skip_window`, `no_size_up_after_loss`, `cooldown`, `max_size`, and the process rule `exit_at_plan` (no parameters, `id` `exit_at_plan`; see below) |
| `playbook[].rule_text` | the rule as a sentence, e.g. `At most 2 trades a day` |
| `next_100[].baseline_display` | the target's baseline (field `<target_id>.baseline`, formatted by its kind); `null` when there is none (the new-trader starter goal) |
| `next_100[].target_display` | the target for the next 100 decisions (field `<target_id>.target`) |
| `footer` | fixed footer text |

`exit_at_plan` ("Exit only at your stop or your target") is a process rule: the
engine offers it (EngineResult `process`, ref `process.exit_at_plan`, cited in the
rule's `based_on`) only when an order history was analyzed and shows exits made by
hand; it is measured by adherence (tracking: `decisions_kept` of `decisions_total`,
per trading day), never simulated, and claims no money. The worker passes the
trader's uploaded orders (see `orders`) to `analyze`, `cycle.progress` and
`cycle.cycle_review_result`, so it appears once the trader uploads an orders export
with manual exits in it, and the EngineResult then carries `exits.*` and R source
`order_stop` where at least 80% of a root's trades matched a protective stop and the
trader set no risk of their own (`risk_per_trade` and `stated` come first). A
decision whose exit links to no uploaded order (e.g. a trader who stopped uploading
orders) is unmeasured (`days_unmeasured`). Its sentence comes from the engine's
`rule_text`; the web's fallback sentence covers it too.

`risk` (optional) is the trader's own risk plan against their record, engine strings
only (`ResolvedRisk`); absent when they set no risk or target.

`confidence`, `confidence_label`, `rule_text`, `baseline_display` and
`target_display` are absent from reports stored before they existed; the web falls
back (a "confidence not available" chip, a sentence built from the rule spec, no
target columns) and never reads the EngineResult to fill them in.

### `jobs` (W)

| Column      | Value                                                                        |
|-------------|------------------------------------------------------------------------------|
| `id`        | bigint identity: increases with insertion, so `ORDER BY id` is FIFO.          |
| `trader_id` | The job's trader; deleting the trader deletes the job (cascade).              |
| `kind`      | `report` \| `cycle_review`.                                                    |
| `payload`   | jsonb, **ids and the report kind only**. `report`: `{"upload_id", "report_id", "report_kind"}`. `cycle_review`: `{"report_id", "plan_id"}`. Never account names, fills or numbers. |
| `status`    | `queued` → `running` → `done` \| `failed`; `running` → `queued` on a lost lease (below). |
| `attempts`  | Incremented at each claim.                                                    |
| `locked_at` | The lease's start: set at claim and on each heartbeat, NULL in every other status. A CHECK enforces `(status = 'running') = (locked_at IS NOT NULL)`. |
| `error`     | A short code and the exception type (e.g. `engine_error:ValueError`). Never a message: engine messages can name accounts. |

Indexes: `jobs_queued_idx` (partial, `id WHERE status = 'queued'`) serves the
claim; `jobs_running_locked_idx` (`locked_at WHERE status = 'running'`) serves
the stale-lease sweep.

### `plans` (R, W progress and cycle review)

The web writes plans when the trader adopts rules on a report (`web/lib/plans.ts`). Migration
`0001_plan_storage` adds `plan_enc NOT NULL` without a default and drops the old `rules`/`targets`
columns without moving them: it assumes no environment holds `plans` rows yet (true pre-launch). One row per
cycle; the current plan is the trader's highest `cycle_no`. Re-adopting inserts the next cycle,
and only after the trader confirms. The worker reads the current plan in every `report` job and
writes the three columns at the end of the table below.

| Column             | Value                                                                       |
|--------------------|-----------------------------------------------------------------------------|
| `cycle_no`         | 1, 2, …; unique per trader.                                                 |
| `plan_enc`         | Envelope of `{"rules": [RuleSpec…], "targets": [{"metric_id", "target"}…], "rule_texts": [string\|null…], "risk": {"risk_per_trade_usd", "stated_stop_pts", "reward_r"}}`, context `plans:<trader_id>`. `rule_texts` (optional) is the engine's sentence for each rule (the report's playbook `rule_text`), same order, for the dashboard only; the worker drops it before validating. `risk` (optional) is the trader's risk plan at adoption, decimal strings or null: tracking and the cycle review use it for the whole cycle, so changing the settings never re-judges past days. Without it the current settings apply. Rules are engine RuleSpec JSON exactly as the report's playbook wrote them (computed `id` included); `target` is a decimal string copied from the report's EngineResult (`target.<metric_id>.target`). Together with `adopted_at` this is `coach_engine.tracking.Plan`. |
| `source_report_id` | The report the rules were adopted from; NULL once it is deleted.            |
| `adopted_at`       | The cycle starts at the first decision entered at or after it.              |
| `progress_enc`     | W. Envelope of the current cycle's progress, `coach_engine.cycle.ProgressView` JSON (display strings only: the web formats nothing), context `plans:<trader_id>`. Rewritten by every `report` job of a trader with a plan, in the job's finishing transaction, which locks the trader's current plan row (`FOR UPDATE`) and re-reads it: a plan replaced by a confirmed re-adopt while the job ran gets nothing. NULL until then. |
| `progress_at`      | W. When the fills behind `progress_enc` were read (not when it was written). A job only overwrites progress read earlier than its own snapshot, so two report jobs finishing out of order keep the newer one. |
| `cycle_report_id`  | W. The plan's cycle review report (unique). Set once, by the `report` job that finds the cycle at 100 decisions, in the same transaction that creates the `cycle` report (status `pending`) and queues its `cycle_review` job: the guarded `UPDATE … WHERE cycle_report_id IS NULL` makes the review run once per plan. If that report is `failed` (its job out of attempts), the next `report` job that finds the cycle complete sets it back to `pending` (clearing `report_enc`, `engine_result_enc`) and queues a new `cycle_review` job for the same report, under a guarded `UPDATE … WHERE status = 'failed'`: one retry per failure, and the dashboard link stays the same. |

### `share_links`, `column_maps` (—)

Web-only. `column_maps.map` is a saved `ColumnMap` JSON (header names only); the web sends it to
`/preview` and `/analyze` as `column_map`. `share_links.token_hash` is the SHA-256 of the share token; the token
is shown once and never stored.

## The cycle review job

(spec §5 item 6, §9.5; plan Task 26.) A `cycle_review` job, queued by a `report` job as above:

1. Loads every fill of the trader (decrypt, dedupe/merge as for `report`), every order (see
   `orders`), and the plan named by
   `plan_id`, which must belong to the job's trader (else `plan_not_found`, permanent).
2. Runs `coach_engine.cycle.cycle_review_result`: `analyze()` over the whole history plus the
   cycle's tracking (`track.*` fields) and the before-vs-after comparisons (`cycle.cmp.*`: the
   cycle against the 100 decisions just before `adopted_at`, a bootstrap CI that resamples whole
   trading days, with Task 9's alpha rule split across the comparisons). The result's JSON has a `cycle` section.
3. Calls the writer with `previous` = the plan's `source_report_id` report if ready (else the
   trader's latest ready report). A cycle result is written as a cycle review: the reply schema
   adds `cycle_review` (summary, one note per comparison, keep or drop per plan rule) and the
   checker requires it; every number is a `{field.id}` ref resolved by the engine.
4. Stores like `report`: `reports.engine_result_enc` and `report_enc` (a `ResolvedReport` with a
   `cycle_review` key when ready; outcome codes only when held), `status` `ready` | `held`.
   A final failure sets the report `failed`.

The worker never calls the model in tests: they inject a fake or the stub
(`worker/tests/stub_writer.py`); `worker/tests/run_jobs.py` drains the queue with the stub for
the web e2e replay.

## Accounts: the needs_accounts flow

(progress.md "Ruling (accounts flow)".) Accounts are never guessed.

1. `/preview` returns `accounts`, the account names found in the files. The web
   may compare them with the trader's accounts and ask about new ones up front.
2. `/analyze` (`upload_id`, files, …) looks up every account name in the parsed
   fills by `(trader_id, external_name)` **before storing anything**. If any
   is missing, it stores nothing (no fills, no status change, no report, no
   job) and answers HTTP 200:

   ```json
   {"status": "needs_accounts", "upload_id": "<uuid>", "accounts": ["APEX-123456-07", "TV-SIM-2"]}
   ```

   `accounts` lists the unknown names, sorted, each exactly as in the export.
3. The web shows a form for each name: kind (live / prop evaluation / prop
   funded / sim), commission per side (prefilled from the trader's
   `default_commission_per_side`), and an optional drawdown limit and type. It
   inserts the `accounts` rows.
4. The web calls `/analyze` again with the same `upload_id` and files. The
   upload is still `pending`, so this is not a 409.

   The parsers emit any non-empty, trimmed account cell with no length cap,
   so the web accepts these names up to 1,000 characters (more than a name
   typed in settings) and keys the form's errors by row, not by name.

The `needs_accounts` body contains account names; the web shows it only to
the trader who owns the upload and never logs it.

## Job lease

- **Claim** (one statement, its own transaction):

  ```sql
  UPDATE jobs SET status = 'running', attempts = attempts + 1, locked_at = now()
   WHERE id = (SELECT id FROM jobs WHERE status = 'queued'
                ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED)
  RETURNING id, trader_id, kind, payload, attempts, locked_at;
  ```

  The worker keeps the returned `attempts` as its **lease token**: every claim
  increments it, so it identifies this claim exactly. (Don't use `locked_at`
  as the token: drivers that round timestamps to milliseconds would never
  match it.)
- **Heartbeat.** During long steps (model calls) the worker refreshes the lease
  every `LEASE / 3` or so:
  `UPDATE jobs SET locked_at = now() WHERE id = $1 AND status = 'running' AND attempts = $2 RETURNING id`.
  No row back means the lease was lost: stop work and roll back.
- **Finish.** Storing the report and marking the job `done` commit in one
  transaction, guarded by the lease:
  `UPDATE jobs SET status = 'done', locked_at = NULL, error = NULL WHERE id = $1 AND status = 'running' AND attempts = $2`.
  Zero rows → another worker owns the job now; roll back the whole
  transaction. Failures set `status = 'failed'` (or `queued` for a retry),
  `locked_at = NULL`, `error = '<code>:<ExceptionType>'` under the same guard,
  and a final failure sets the report `failed` if it is still `pending`.
- **Stale jobs.** A worker that dies (crash, OOM, SIGKILL on deploy) leaves its
  job `running`. Every poll first runs:

  ```sql
  UPDATE jobs SET status = CASE WHEN attempts >= $max_attempts THEN 'failed'::job_status
                                ELSE 'queued'::job_status END,
                  locked_at = NULL,
                  error = CASE WHEN attempts >= $max_attempts THEN 'lease_expired' ELSE error END
   WHERE status = 'running' AND locked_at < now() - $lease::interval;
  ```

  and marks the reports of jobs it failed as `failed` (if still `pending`).
  Requeued jobs keep their attempt count, so a job that always crashes the
  worker stops after `max_attempts`. `LEASE` must exceed the longest gap
  between heartbeats; 10 minutes with heartbeats is a safe default.
- **Idempotency.** A claimed job whose report is already `ready` or `held` is
  marked `done` without calling the model.
- Deterministic failures (bad input, engine `ValueError`) go straight to
  `failed`; only transient errors (database, network, model overload) are
  requeued.

## Encryption contexts used

| Column                      | Context                |
|-----------------------------|------------------------|
| `fills.payload_enc`         | `fills:<trader_id>`    |
| `orders.payload_enc`        | `orders:<trader_id>`   |
| `reports.engine_result_enc` | `reports:<trader_id>`  |
| `reports.report_enc`        | `reports:<trader_id>`  |
| `plans.plan_enc`            | `plans:<trader_id>`    |

`<trader_id>` is `str(uuid)` of the row's own `trader_id`, read from the row
(for `fills` and `orders`, the `trader_id` column), not from the job payload.
