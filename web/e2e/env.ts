// A separate throwaway cluster from vitest's, so both can run at once.
export const E2E_ENV = {
  TEST_PG_DIR: "/tmp/tc-web-pg-e2e",
  TEST_PG_PORT: "54330",
  // Test-only master key (32 bytes of 0x11). Never use for real data.
  ENCRYPTION_MASTER_KEY: Buffer.alloc(32, 0x11).toString("base64"),
};
