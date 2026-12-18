/**
 * Which auth provider runs. Pure and side-effect free, so the proxy can use it.
 *
 * - "clerk": production auth, used when both Clerk keys are set.
 * - "test":  a cookie-based fake for vitest and Playwright. Only when
 *            NODE_ENV=test or E2E_AUTH=1, and never on anything that looks
 *            like production: NODE_ENV=production, VERCEL_ENV=production, or
 *            Clerk keys set (except under vitest, which never serves requests).
 * - "none":  nothing configured; protected pages refuse to render.
 */
type Env = Record<string, string | undefined>;
export type AuthMode = "clerk" | "test" | "none";

export const TEST_AUTH_COOKIE = "tc_test_user";

export function clerkKeysPresent(env: Env = process.env): boolean {
  return Boolean(env.NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY || env.CLERK_SECRET_KEY);
}

/** Why the forgeable test provider must not run here, or null when it may. */
function productionLike(env: Env): string | null {
  if (env.NODE_ENV === "production") return "NODE_ENV=production";
  if (env.VERCEL_ENV === "production") return "VERCEL_ENV=production";
  if (clerkKeysPresent(env) && !env.VITEST) return "Clerk keys are set";
  return null;
}

export function testAuthAllowed(env: Env = process.env): boolean {
  if (productionLike(env)) return false;
  return env.NODE_ENV === "test" || env.E2E_AUTH === "1";
}

function clerkReady(env: Env): boolean {
  return Boolean(env.NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY && env.CLERK_SECRET_KEY);
}

export function authMode(env: Env = process.env): AuthMode {
  const why = productionLike(env);
  if (why && env.E2E_AUTH === "1") {
    // Someone shipped the e2e flag to a real deployment. Refuse to serve
    // rather than quietly ignoring it.
    throw new Error(`E2E_AUTH=1 is set but ${why}; remove E2E_AUTH`);
  }
  if (testAuthAllowed(env)) return "test";
  if (clerkReady(env)) return "clerk";
  return "none";
}

export function assertTestAuthAllowed(env: Env = process.env): void {
  if (!testAuthAllowed(env)) {
    throw new Error(
      `test auth provider refused: ${productionLike(env) ?? `NODE_ENV=${env.NODE_ENV ?? "(unset)"} without E2E_AUTH=1`}; it needs NODE_ENV=test or E2E_AUTH=1 and never runs in production or with Clerk keys`,
    );
  }
}
