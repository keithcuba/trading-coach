/**
 * Fake auth for vitest and Playwright: the user id is a plain cookie anyone
 * can set. That is only acceptable in tests, so this module refuses to load
 * anywhere else (see guard.ts and guard.test.ts).
 */
import { cookies } from "next/headers";
import { TEST_AUTH_COOKIE, assertTestAuthAllowed } from "./guard";

assertTestAuthAllowed();

const ID_PATTERN = /^[A-Za-z0-9_.@-]{1,64}$/;

export async function getTestUserId(): Promise<string | null> {
  assertTestAuthAllowed();
  const value = (await cookies()).get(TEST_AUTH_COOKIE)?.value;
  return value && ID_PATTERN.test(value) ? `test_${value}` : null;
}

export async function signInTestUser(userId: string): Promise<void> {
  assertTestAuthAllowed();
  if (!ID_PATTERN.test(userId)) throw new Error("test user id must be 1-64 of [A-Za-z0-9_.@-]");
  (await cookies()).set(TEST_AUTH_COOKIE, userId, { httpOnly: true, sameSite: "lax", path: "/" });
}

export async function signOutTestUser(): Promise<void> {
  assertTestAuthAllowed();
  (await cookies()).delete(TEST_AUTH_COOKIE);
}
