/**
 * Which auth provider runs. Pure and side-effect free, so the proxy can use it.
 *
 * - "clerk": production auth, used when both Clerk keys are set.
 * - "test":  a cookie-based fake for vitest and Playwright. Only when
 *            NODE_ENV=test or E2E_AUTH=1, and never when NODE_ENV=production.
 * - "none":  nothing configured; protected pages refuse to render.
 */
type Env = Record<string, string | undefined>;
export type AuthMode = "clerk" | "test" | "none";

export const TEST_AUTH_COOKIE = "tc_test_user";

export function testAuthAllowed(env: Env = process.env): boolean {
  if (env.NODE_ENV === "production") return false;
  return env.NODE_ENV === "test" || env.E2E_AUTH === "1";
}

export function clerkConfigured(env: Env = process.env): boolean {
  return Boolean(env.NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY && env.CLERK_SECRET_KEY);
}

export function authMode(env: Env = process.env): AuthMode {
  if (env.NODE_ENV === "production" && env.E2E_AUTH === "1") {
    // Someone shipped the e2e flag to a production server. Refuse to serve
    // rather than quietly ignoring it.
    throw new Error("E2E_AUTH=1 is set in a production build; remove it");
  }
  if (testAuthAllowed(env)) return "test";
  if (clerkConfigured(env)) return "clerk";
  return "none";
}

export function assertTestAuthAllowed(env: Env = process.env): void {
  if (!testAuthAllowed(env)) {
    throw new Error(
      `test auth provider refused: NODE_ENV=${env.NODE_ENV ?? "(unset)"}; it needs NODE_ENV=test or E2E_AUTH=1, and never runs in production`,
    );
  }
}
