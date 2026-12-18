/**
 * The one door to authentication. Pages and actions call getCurrentTrader /
 * requireTrader and never touch a provider directly.
 */
import { redirect } from "next/navigation";
import { connection } from "next/server";
import { getDb } from "@/db";
import { traders, type Trader } from "@/db/schema";
import { authMode } from "./auth/guard";

export { authMode } from "./auth/guard";

/** The signed-in user's id from the active provider, or null. */
export async function getCurrentUserId(): Promise<string | null> {
  // Auth is per request: never let a signed-out render be prerendered at build.
  await connection();
  switch (authMode()) {
    case "test": {
      const { getTestUserId } = await import("./auth/test-provider");
      return getTestUserId();
    }
    case "clerk": {
      const { auth } = await import("@clerk/nextjs/server");
      return (await auth()).userId;
    }
    case "none":
      return null;
  }
}

/** The signed-in trader, created on first sight. Null when signed out. */
export async function getCurrentTrader(): Promise<Trader | null> {
  const userId = await getCurrentUserId();
  if (!userId) return null;
  const db = getDb();
  await db.insert(traders).values({ clerkUserId: userId }).onConflictDoNothing({ target: traders.clerkUserId });
  const trader = await db.query.traders.findFirst({ where: (t, { eq }) => eq(t.clerkUserId, userId) });
  if (!trader) throw new Error("trader row missing after upsert");
  return trader;
}

/** Like getCurrentTrader, but sends signed-out visitors to the sign-in page. */
export async function requireTrader(): Promise<Trader> {
  const trader = await getCurrentTrader();
  if (!trader) redirect("/sign-in");
  return trader;
}
