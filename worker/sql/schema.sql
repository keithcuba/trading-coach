-- Worker-side mirror of the app's Postgres schema, for the worker's tests.
--
-- SOURCE OF TRUTH: web/db/schema.ts (Drizzle) owns the schema and its migrations.
-- This file only mirrors the tables and columns the worker reads and writes, so the
-- worker's tests can run against a real Postgres. When schema.ts changes a column
-- listed here, change this file and tests/test_schema.py with it.
--
-- Ids are opaque to the worker (passed back as text) except jobs.id: the poller
-- takes queued jobs in id order, so it must increase with insertion.

CREATE TABLE traders (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    clerk_user_id   text NOT NULL UNIQUE,
    tz              text NOT NULL DEFAULT 'America/New_York',
    stated_stop_pts numeric,                      -- points; 1R on every traded root
    level           text CHECK (level IN ('new', 'experienced'))
);

CREATE TABLE accounts (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    trader_id           uuid NOT NULL REFERENCES traders(id) ON DELETE CASCADE,
    external_name       text NOT NULL,            -- the platform's account name
    kind                text NOT NULL DEFAULT 'live'
                        CHECK (kind IN ('sim', 'eval', 'funded', 'live')),
    commission_per_side numeric,                  -- USD per contract per side
    drawdown_limit      numeric,                  -- USD
    drawdown_type       text CHECK (drawdown_type IN ('eod', 'intraday_trailing', 'static')),
    UNIQUE (trader_id, external_name)
);

CREATE TABLE uploads (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    trader_id  uuid NOT NULL REFERENCES traders(id) ON DELETE CASCADE,
    platform   text NOT NULL,                     -- 'auto', 'mapped' or a parser name
    source_tz  text NOT NULL,                     -- IANA, confirmed at preview
    status     text NOT NULL DEFAULT 'pending',   -- pending -> parsed (worker /analyze)
    warnings   jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE fills (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    upload_id   uuid NOT NULL REFERENCES uploads(id) ON DELETE CASCADE,
    account_id  uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    payload_enc bytea NOT NULL,                   -- AES-256-GCM envelope of the Fill JSON
    fingerprint text NOT NULL,                    -- coach_engine.ingest.fill_fingerprint
    fill_id     text                              -- the platform's fill id, if any
);
CREATE INDEX fills_upload_idx ON fills (upload_id);

CREATE TABLE reports (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    trader_id         uuid NOT NULL REFERENCES traders(id) ON DELETE CASCADE,
    kind              text NOT NULL CHECK (kind IN ('initial', 'cycle')),
    engine_result_enc bytea,                      -- AES-256-GCM envelope of EngineResult JSON
    report_json       jsonb,                      -- ResolvedReport; held: codes only, no numbers
    status            text NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'ready', 'held', 'failed')),
    created_at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE plans (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid()
);

CREATE TABLE jobs (
    id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind     text NOT NULL,                       -- 'report'
    payload  jsonb NOT NULL DEFAULT '{}'::jsonb,
    status   text NOT NULL DEFAULT 'queued'
             CHECK (status IN ('queued', 'running', 'done', 'failed')),
    attempts integer NOT NULL DEFAULT 0,
    error    text
);
CREATE INDEX jobs_queued_idx ON jobs (id) WHERE status = 'queued';

CREATE TABLE share_links (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid()
);
