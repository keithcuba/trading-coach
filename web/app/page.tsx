import Link from "next/link";

export default function Home() {
  return (
    <main>
      <h1>Trading Coach</h1>
      <p>Upload your fills export and get a checked, numbers-backed coaching report.</p>
      <p>
        <Link href="/settings/accounts">Go to your account settings</Link>
      </p>
    </main>
  );
}
