/**
 * Playwright webServer: a fresh, migrated throwaway database, the real Python
 * worker (../worker, `uv run uvicorn`) on that database, then `next dev` with
 * the test auth provider on (E2E_AUTH=1). Dev mode, because the test provider
 * refuses to run under NODE_ENV=production. The worker's job poller is not
 * started here: reports stay pending, which is all the upload tests need.
 * upload-to-report.spec.ts starts its own poller with a stub writer
 * (worker/tests/e2e_poller.py) for the timed upload-to-report test.
 * Set E2E_WORKER_URL to use a worker you started yourself.
 */
import { spawn, type ChildProcess } from "node:child_process";
import path from "node:path";
import { migrateDatabase } from "../db/migrate";
import { startTestDb, stopTestDb } from "../test/db-cluster";
import { E2E_ENV, E2E_WORKER_PORT } from "./env";

Object.assign(process.env, E2E_ENV);
const url = process.env.E2E_DATABASE_URL ?? startTestDb("tc_e2e");
await migrateDatabase(url);

let worker: ChildProcess | null = null;
if (!process.env.E2E_WORKER_URL) {
  worker = spawn("uv", ["run", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", E2E_WORKER_PORT], {
    cwd: path.join(import.meta.dirname, "..", "..", "worker"),
    stdio: "inherit",
    env: { ...process.env, DATABASE_URL: url },
  });
}

async function waitForWorker(timeoutMs = 120_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (worker?.exitCode != null) throw new Error(`worker exited with code ${worker.exitCode}`);
    try {
      if ((await fetch(`${E2E_ENV.WORKER_URL}/healthz`)).ok) return;
    } catch {
      // not up yet
    }
    await new Promise((r) => setTimeout(r, 300));
  }
  throw new Error("worker did not start");
}
await waitForWorker();

const port = process.env.E2E_PORT ?? "3100";
const next = spawn("pnpm", ["exec", "next", "dev", "--port", port], {
  stdio: "inherit",
  // Clerk keys blanked (not just unset) so next dev doesn't load them from a
  // local .env file: the test provider refuses to run beside Clerk keys.
  env: {
    ...process.env,
    DATABASE_URL: url,
    E2E_AUTH: "1",
    // The PDF route prints pages from this origin (lib/pdf.ts).
    APP_ORIGIN: `http://127.0.0.1:${port}`,
    NEXT_TELEMETRY_DISABLED: "1",
    NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY: "",
    CLERK_SECRET_KEY: "",
    // Blanked the same way: e2e runs billing in its "not configured" state.
    STRIPE_SECRET_KEY: "",
    STRIPE_WEBHOOK_SECRET: "",
    STRIPE_PRICE_ID: "",
  },
});

let stopping = false;
const stop = () => {
  if (stopping) return;
  stopping = true;
  worker?.kill("SIGTERM");
  next.kill("SIGTERM");
};
process.on("SIGTERM", stop);
process.on("SIGINT", stop);
next.on("exit", (code) => {
  worker?.kill("SIGTERM");
  if (!process.env.E2E_DATABASE_URL) stopTestDb();
  process.exit(code ?? 0);
});
