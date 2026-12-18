/**
 * Deleting the auth user behind a trader (delete-all, spec §8). Clerk in
 * production; in test mode the user exists only as a cookie, so "deleting" it
 * signs it out and records the id.
 */
import { authMode } from "./guard";

export interface AuthUserDirectory {
  /** Delete the auth provider's user. Must succeed (or throw) for an id that no longer exists too. */
  deleteUser(userId: string): Promise<void>;
}

export class ClerkUserDirectory implements AuthUserDirectory {
  async deleteUser(userId: string): Promise<void> {
    const { clerkClient } = await import("@clerk/nextjs/server");
    try {
      await (await clerkClient()).users.deleteUser(userId);
    } catch (e) {
      // Already gone counts as deleted.
      if ((e as { status?: number })?.status === 404) return;
      throw e;
    }
  }
}

/** Test provider: records deleted ids; the caller's own cookie is cleared by the server action. */
export class TestUserDirectory implements AuthUserDirectory {
  readonly deleted: string[] = [];
  async deleteUser(userId: string): Promise<void> {
    this.deleted.push(userId);
  }
}

export function authUserDirectory(): AuthUserDirectory {
  switch (authMode()) {
    case "clerk":
      return new ClerkUserDirectory();
    case "test":
      return new TestUserDirectory();
    case "none":
      throw new Error("no auth provider is configured");
  }
}
