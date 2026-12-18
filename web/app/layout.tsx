import type { Metadata } from "next";
import { connection } from "next/server";
import type { ReactNode } from "react";
import { authMode } from "@/lib/auth/guard";
import "./globals.css";

export const metadata: Metadata = {
  title: "Trading Coach",
  description: "Numbers-backed coaching from your fills.",
};

export default async function RootLayout({ children }: { children: ReactNode }) {
  // The auth provider is chosen from runtime env, not build-time env.
  await connection();
  const body = (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
  if (authMode() !== "clerk") return body;
  const { ClerkProvider } = await import("@clerk/nextjs");
  return <ClerkProvider>{body}</ClerkProvider>;
}
