import Link from "next/link";
import type { ReactNode } from "react";
import { requireTrader } from "@/lib/auth";

// Everything in (app) needs a signed-in trader. The proxy redirects first;
// this check is the backstop in case a route slips past its matcher.
export default async function AppLayout({ children }: { children: ReactNode }) {
  await requireTrader();
  return (
    <>
      <nav aria-label="Main">
        <Link href="/">Trading Coach</Link>
        <Link href="/dashboard">Dashboard</Link>
        <Link href="/upload">Upload</Link>
        <Link href="/settings/profile">Profile</Link>
        <Link href="/settings/risk">Risk plan</Link>
        <Link href="/settings/accounts">Accounts</Link>
        <Link href="/settings/billing">Billing</Link>
        <Link href="/settings/delete">Delete data</Link>
      </nav>
      {children}
    </>
  );
}
