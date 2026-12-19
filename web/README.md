# web

Next.js (App Router) + Postgres (Drizzle) + Clerk. See `.env.example` for configuration.

```sh
pnpm install
pnpm lint && pnpm typecheck
pnpm test                       # vitest; starts a throwaway Postgres 16 cluster under /tmp
PW_CHROMIUM_PATH=/opt/pw-browsers/chromium pnpm test:e2e   # Playwright, test auth provider, real worker (needs uv)
pnpm db:generate                # after editing db/schema.ts; commit drizzle/
DATABASE_URL=... pnpm db:migrate
```

- **Auth** goes through `lib/auth.ts`. Clerk is used when both Clerk keys are set. A cookie-based
  test provider runs only under `NODE_ENV=test` or `E2E_AUTH=1`, and never in production
  (`lib/auth/guard.ts`).
- **Encryption**: fills and engine results are AES-256-GCM envelopes (`lib/crypto.ts`). The byte
  format, shared with the Python worker, is in `../docs/encryption-format.md`; known-answer vectors
  are in `lib/crypto.vectors.json`.
- **Test database**: `scripts/test-db.sh start <db>` / `stop` (Postgres binaries from
  `/usr/lib/postgresql/16/bin`, override with `PG_BIN`). Set `TEST_DATABASE_URL` to use an existing
  disposable database instead.
- **Migrations**: after editing `db/schema.ts`, add a migration with `pnpm db:generate --name <change>`
  and commit `drizzle/`. Never edit a committed migration (`0000_init.sql` included); the worker's tests
  build their database from these files.
- **Uploads** (`app/(app)/upload`): the CSVs stay in the browser and go to the worker through server
  actions (`lib/worker.ts`, server only: `WORKER_URL`, `WORKER_TOKEN`) for `/preview` and `/analyze`.
  Size caps match the worker's (`lib/upload-limits.ts`, also the server-action body limit). Errors shown to
  the trader never repeat the worker's text or a file name.
- **Billing** (`lib/billing`, `app/(app)/settings/billing`, `app/api/stripe/webhook`): Stripe Checkout for
  one configured price (`STRIPE_PRICE_ID`), and Stripe's billing portal to manage it. `traders.plan_status`
  changes only in the webhook, after `stripe.webhooks.constructEvent` checks the signature on the raw body;
  processed event ids are kept in `stripe_events`, so redeliveries are no-ops, and events older than the
  last one applied are ignored. Previewing an upload is free; `analyzeUpload` needs `plan_status = active`
  whenever Stripe is configured, and always in production. Without the Stripe env vars the billing page
  shows a "not configured" state. Delete-all ends billing first: it closes the trader's last Checkout
  session (expired if open) and deletes their Stripe customer (which cancels the subscription); it refuses
  if the trader has Stripe state but Stripe isn't configured. A Checkout that completes for a deleted
  trader anyway is canceled by the webhook. past_due blocks reports at once (`PAST_DUE_GRACE_MS` = 0,
  founder decision pending). Tests sign the Stripe CLI-shaped events in `test/fixtures/stripe` with a test secret.
- **e2e**: `e2e/serve.ts` starts the real Python worker (`uv run uvicorn` in `../worker`, no job poller) on
  the throwaway database before `next dev`. Set `E2E_WORKER_URL` to use one you started yourself.
