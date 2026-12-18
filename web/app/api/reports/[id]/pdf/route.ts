import type { NextRequest } from "next/server";
import { getDb } from "@/db";
import { getCurrentTrader } from "@/lib/auth";
import { printToPdf } from "@/lib/pdf";
import { findOwnReport } from "@/lib/reports";

// Playwright needs Node, and a PDF is per request.
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const notFound = () => new Response("Not found", { status: 404 });

/** The trader's own ready report as a PDF, printed from the report page itself. */
export async function GET(req: NextRequest, ctx: { params: Promise<{ id: string }> }) {
  const { id } = await ctx.params;
  const trader = await getCurrentTrader();
  if (!trader) return new Response("Sign in required", { status: 401 });
  const row = await findOwnReport(getDb(), trader.id, id);
  if (!row || row.status !== "ready") return notFound();

  let pdf: Buffer;
  try {
    pdf = await printToPdf(`/reports/${row.id}`, req.cookies.getAll());
  } catch (e) {
    console.error(`pdf for report ${row.id} failed:`, (e as Error).name);
    return new Response("Could not make the PDF. Please try again.", { status: 503 });
  }
  return new Response(new Uint8Array(pdf), {
    headers: {
      "Content-Type": "application/pdf",
      "Content-Disposition": `attachment; filename="trading-report-${row.id.slice(0, 8)}.pdf"`,
      "Cache-Control": "private, no-store",
    },
  });
}
