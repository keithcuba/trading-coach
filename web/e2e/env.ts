// A separate throwaway cluster from vitest's, so both can run at once.
/** The throwaway e2e database serve.ts creates (tests seed it directly). */
export const e2eDatabaseUrl = () => process.env.E2E_DATABASE_URL ?? "postgres://postgres@127.0.0.1:54330/tc_e2e";

export const E2E_WORKER_PORT = process.env.E2E_WORKER_PORT ?? "8130";
export const E2E_ENV = {
  TEST_PG_DIR: "/tmp/tc-web-pg-e2e",
  TEST_PG_PORT: "54330",
  // Test-only keys (32 bytes of 0x11 / 0x22). Never use for real data.
  ENCRYPTION_MASTER_KEY: Buffer.alloc(32, 0x11).toString("base64"),
  FINGERPRINT_KEY: Buffer.alloc(32, 0x22).toString("base64"),
  // The real Python worker (../worker), started by serve.ts unless E2E_WORKER_URL points at one.
  WORKER_URL: process.env.E2E_WORKER_URL ?? `http://127.0.0.1:${E2E_WORKER_PORT}`,
  WORKER_TOKEN: "e2e-worker-token-not-secret",
};
