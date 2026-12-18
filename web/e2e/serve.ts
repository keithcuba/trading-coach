/**
 * Playwright webServer: a fresh, migrated throwaway database, then `next dev`
 * with the test auth provider on (E2E_AUTH=1). Dev mode, because the test
 * provider refuses to run under NODE_ENV=production.
 */
import { spawn } from "node:child_process";
import { migrateDatabase } from "../db/migrate";
import { startTestDb, stopTestDb } from "../test/db-cluster";
import { E2E_ENV } from "./env";

Object.assign(process.env, E2E_ENV);
const url = process.env.E2E_DATABASE_URL ?? startTestDb("tc_e2e");
await migrateDatabase(url);

const next = spawn("pnpm", ["exec", "next", "dev", "--port", process.env.E2E_PORT ?? "3100"], {
  stdio: "inherit",
  // Clerk keys blanked (not just unset) so next dev doesn't load them from a
  // local .env file: the test provider refuses to run beside Clerk keys.
  env: {
    ...process.env,
    DATABASE_URL: url,
    E2E_AUTH: "1",
    NEXT_TELEMETRY_DISABLED: "1",
    NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY: "",
    CLERK_SECRET_KEY: "",
  },
});

let stopping = false;
const stop = () => {
  if (stopping) return;
  stopping = true;
  next.kill("SIGTERM");
};
process.on("SIGTERM", stop);
process.on("SIGINT", stop);
next.on("exit", (code) => {
  if (!process.env.E2E_DATABASE_URL) stopTestDb();
  process.exit(code ?? 0);
});
