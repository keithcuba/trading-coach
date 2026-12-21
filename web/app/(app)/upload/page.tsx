import { asc, eq } from "drizzle-orm";
import { getDb } from "@/db";
import { columnMaps } from "@/db/schema";
import Link from "next/link";
import { requireTrader } from "@/lib/auth";
import { canAnalyze } from "@/lib/billing/config";
import { timeZoneOptions } from "@/lib/profile";
import { WORKER_PARSERS, type WorkerParser } from "@/lib/upload";
import { UploadFlow } from "./upload-flow";

export const metadata = { title: "Upload · Trading Coach" };

export default async function UploadPage() {
  const trader = await requireTrader();
  const maps = await getDb()
    .select({ id: columnMaps.id, name: columnMaps.name })
    .from(columnMaps)
    .where(eq(columnMaps.traderId, trader.id))
    .orderBy(asc(columnMaps.name));
  const platform = (WORKER_PARSERS as readonly string[]).includes(trader.platform ?? "")
    ? (trader.platform as WorkerParser)
    : "auto";

  return (
    <main>
      <h1>Upload fills</h1>
      <p>
        Upload your platform&apos;s fills export as CSV. You&apos;ll see what we read before anything is saved.
      </p>
      {trader.riskPerTradeUsd === null && trader.statedStopPts === null && (
        <p>
          You haven&apos;t set your risk yet, so your report would estimate 1R from your record.{" "}
          <Link href="/settings/risk">Set your risk and target</Link> first to be measured against your own plan.
        </p>
      )}
      {!canAnalyze(trader) && (
        <p role="note">
          Previewing your files is free. Getting your report needs a subscription:{" "}
          <Link href="/settings/billing">see Billing</Link>.
        </p>
      )}
      <UploadFlow defaultPlatform={platform} savedMaps={maps} timeZones={[...new Set([...timeZoneOptions(), "UTC"])]} />
    </main>
  );
}
