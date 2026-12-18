import { assertTestAuthAllowed } from "@/lib/auth/guard";
import { signInAsTestUser } from "./test-actions";

assertTestAuthAllowed();

export function TestSignIn({ redirectUrl }: { redirectUrl: string }) {
  return (
    <main>
      <h1>Sign in (test mode)</h1>
      <p>Test auth is on. Any id signs in as that user. This page never exists in production.</p>
      <form action={signInAsTestUser}>
        <input type="hidden" name="redirectUrl" value={redirectUrl} />
        <div className="field">
          <label htmlFor="userId">Test user id</label>
          <input id="userId" name="userId" required pattern="[A-Za-z0-9_.@\-]{1,64}" />
        </div>
        <button type="submit">Sign in</button>
      </form>
    </main>
  );
}
