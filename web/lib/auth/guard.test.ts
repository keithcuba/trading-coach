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

  it("refuses on a Vercel production deployment even if NODE_ENV says otherwise", () => {
    expect(testAuthAllowed({ NODE_ENV: "development", E2E_AUTH: "1", VERCEL_ENV: "production" })).toBe(false);
    expect(testAuthAllowed({ NODE_ENV: "test", VERCEL_ENV: "production" })).toBe(false);
    expect(testAuthAllowed({ NODE_ENV: "development", E2E_AUTH: "1", VERCEL_ENV: "preview" })).toBe(true);
  });

  it("refuses whenever a Clerk key is set, except under vitest", () => {
    expect(testAuthAllowed({ NODE_ENV: "development", E2E_AUTH: "1", CLERK_SECRET_KEY: "sk" })).toBe(false);
    expect(testAuthAllowed({ NODE_ENV: "test", NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY: "pk" })).toBe(false);
    expect(testAuthAllowed({ NODE_ENV: "test", CLERK_SECRET_KEY: "sk", VITEST: "true" })).toBe(true);
  });
});

describe("authMode", () => {
  const clerk = { NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY: "pk_test_x", CLERK_SECRET_KEY: "sk_test_x" };

  it("uses Clerk in production when its keys are set", () => {
    expect(authMode({ NODE_ENV: "production", ...clerk })).toBe("clerk");
  });

  it("uses the test provider when allowed", () => {
    expect(authMode({ NODE_ENV: "test" })).toBe("test");
    expect(authMode({ NODE_ENV: "test", VITEST: "true", ...clerk })).toBe("test");
    expect(authMode({ NODE_ENV: "development", E2E_AUTH: "1" })).toBe("test");
  });

  it("prefers Clerk over the test provider outside vitest", () => {
    expect(authMode({ NODE_ENV: "test", ...clerk })).toBe("clerk");
  });

  it("is unconfigured without Clerk keys outside tests", () => {
    expect(authMode({ NODE_ENV: "development" })).toBe("none");
    expect(authMode({ NODE_ENV: "production", CLERK_SECRET_KEY: "sk" })).toBe("none");
  });

  it("fails loudly when E2E_AUTH=1 reaches a production-like server", () => {
    expect(() => authMode({ NODE_ENV: "production", E2E_AUTH: "1", ...clerk })).toThrow(/E2E_AUTH/);
    expect(() => authMode({ NODE_ENV: "development", E2E_AUTH: "1", VERCEL_ENV: "production" })).toThrow(/VERCEL_ENV/);
    expect(() => authMode({ NODE_ENV: "development", E2E_AUTH: "1", ...clerk })).toThrow(/Clerk keys/);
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

  it("refuses to load on a Vercel production deployment", async () => {
    vi.stubEnv("NODE_ENV", "test");
    vi.stubEnv("VERCEL_ENV", "production");
    await expect(import("./test-provider")).rejects.toThrow(/VERCEL_ENV=production/);
  });

  it("loads under NODE_ENV=test", async () => {
    vi.stubEnv("NODE_ENV", "test");
    await expect(import("./test-provider")).resolves.toHaveProperty("getTestUserId");
  });
});
