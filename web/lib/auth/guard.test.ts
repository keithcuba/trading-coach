import { afterEach, describe, expect, it, vi } from "vitest";
import { authMode, testAuthAllowed } from "./guard";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.resetModules();
});

describe("testAuthAllowed", () => {
  it("allows the test provider only under NODE_ENV=test or E2E_AUTH=1", () => {
    expect(testAuthAllowed({ NODE_ENV: "test" })).toBe(true);
    expect(testAuthAllowed({ NODE_ENV: "development", E2E_AUTH: "1" })).toBe(true);
    expect(testAuthAllowed({ NODE_ENV: "development" })).toBe(false);
    expect(testAuthAllowed({ NODE_ENV: "development", E2E_AUTH: "true" })).toBe(false);
  });

  it("never allows it in production, whatever the flags say", () => {
    expect(testAuthAllowed({ NODE_ENV: "production" })).toBe(false);
    expect(testAuthAllowed({ NODE_ENV: "production", E2E_AUTH: "1" })).toBe(false);
  });
});

describe("authMode", () => {
  const clerk = { NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY: "pk_test_x", CLERK_SECRET_KEY: "sk_test_x" };

  it("uses Clerk in production when its keys are set", () => {
    expect(authMode({ NODE_ENV: "production", ...clerk })).toBe("clerk");
  });

  it("uses the test provider when allowed, even if Clerk keys are set", () => {
    expect(authMode({ NODE_ENV: "test", ...clerk })).toBe("test");
    expect(authMode({ NODE_ENV: "development", E2E_AUTH: "1" })).toBe("test");
  });

  it("is unconfigured without Clerk keys outside tests", () => {
    expect(authMode({ NODE_ENV: "development" })).toBe("none");
    expect(authMode({ NODE_ENV: "production", CLERK_SECRET_KEY: "sk" })).toBe("none");
  });

  it("fails loudly when E2E_AUTH=1 reaches a production server", () => {
    expect(() => authMode({ NODE_ENV: "production", E2E_AUTH: "1", ...clerk })).toThrow(/E2E_AUTH/);
  });
});

describe("test provider module", () => {
  it("refuses to load in production", async () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("E2E_AUTH", "1");
    await expect(import("./test-provider")).rejects.toThrow(/test auth provider refused/);
  });

  it("refuses to load in development without E2E_AUTH=1", async () => {
    vi.stubEnv("NODE_ENV", "development");
    vi.stubEnv("E2E_AUTH", "");
    await expect(import("./test-provider")).rejects.toThrow(/test auth provider refused/);
  });

  it("loads under NODE_ENV=test", async () => {
    vi.stubEnv("NODE_ENV", "test");
    await expect(import("./test-provider")).resolves.toHaveProperty("getTestUserId");
  });
});
