import { authMode } from "@/lib/auth/guard";

export default async function SignInPage() {
  const mode = authMode();
  if (mode === "test") {
    // Loaded only in test mode; the module refuses to load in production.
    const { TestSignIn } = await import("./test-sign-in");
    return <TestSignIn />;
  }
  if (mode === "clerk") {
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
