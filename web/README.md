# web

Next.js (App Router) + Postgres (Drizzle) + Clerk. See `.env.example` for configuration.

```sh
pnpm install
pnpm lint && pnpm typecheck
pnpm test                       # vitest; starts a throwaway Postgres 16 cluster under /tmp
PW_CHROMIUM_PATH=/opt/pw-browsers/chromium pnpm test:e2e   # Playwright, test auth provider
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
