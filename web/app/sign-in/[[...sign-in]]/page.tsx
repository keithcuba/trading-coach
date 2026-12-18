import { safeRedirectPath } from "@/lib/auth/redirect";
import { authMode } from "@/lib/auth/guard";

export default async function SignInPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const mode = authMode();
  if (mode === "test") {
    // Loaded only in test mode; the module refuses to load in production.
    const { TestSignIn } = await import("./test-sign-in");
    const { redirect_url } = await searchParams;
    return <TestSignIn redirectUrl={safeRedirectPath(redirect_url)} />;
  }
  if (mode === "clerk") {
    // Clerk's <SignIn/> reads the same redirect_url query parameter itself.
    const { SignIn } = await import("@clerk/nextjs");
    return (
      <main>
        <SignIn />
      </main>
    );
  }
  return (
    <main>
      <h1>Sign in</h1>
      <p role="alert">Sign-in is not configured. Set the Clerk keys described in .env.example.</p>
    </main>
  );
}
