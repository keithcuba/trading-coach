"use server";

import { and, asc, eq, lt, notExists, sql } from "drizzle-orm";
import { getDb } from "@/db";
import { accounts, columnMaps, fills, uploads } from "@/db/schema";
import { formatCommission, importedAccountInput, recordId, type AccountInput, type FieldErrors } from "@/lib/accounts";
import { requireTrader } from "@/lib/auth";
import { canAnalyze } from "@/lib/billing/config";
import { isTimeZone } from "@/lib/profile";
import {
  checkFiles,
  checkOrdersFile,
  columnMapFits,
  parseColumnMapForm,
  parseSelection,
  storedColumnMap,
  uploadPlatform,
  type ColumnMap,
  type ColumnMapErrors,
  type Selection,
} from "@/lib/upload";
import { analyzeFiles, previewFiles, workerErrorMessage, WorkerError, type Preview } from "@/lib/worker";

// Every action re-checks the files and the trader: the page's own checks are a convenience.
// Errors returned here never carry file contents or the worker's text (lib/worker.ts).

export type SavedMap = { id: string; name: string };

export type PreviewState =
  | { status: "ok"; preview: Preview; newAccounts: string[] }
  | { status: "needs_mapping"; header: string[]; savedMaps: SavedMap[] }
  | { status: "error"; message: string };

export type ColumnMapState =
  | { status: "saved"; map: SavedMap }
  | { status: "invalid"; errors: ColumnMapErrors };

export type AccountRow = { externalName: string; kind: string; commissionPerSide: string; drawdownLimit: string; drawdownType: string };

export type AnalyzeState =
  | { status: "queued"; reportId: string }
  | {
      status: "needs_accounts";
      uploadId: string;
      accounts: string[];
      defaultCommission: string;
      /** Keyed by the account's position in `accounts`, as are `values`. */
      errors?: Record<number, FieldErrors>;
      values?: AccountRow[];
    }
  | { status: "error"; message: string; uploadId?: string; needsSubscription?: true };

const SUBSCRIPTION_REQUIRED = "Previewing is free; getting your report needs an active subscription.";
const BAD_FORM = "Something on the page was out of date. Start the upload again.";
const ALREADY_PROCESSED = "This upload was already processed. Start a new upload.";
/** A pending upload this old with no fills was abandoned (at needs_mapping or needs_accounts). */
const STALE_PENDING_UPLOAD = "1 day";

const isFile = (f: FormDataEntryValue | null): f is File => typeof f === "object" && f !== null && "arrayBuffer" in f;

function filesFrom(fd: FormData): File[] | string {
  const files = fd.getAll("files").filter(isFile);
  return checkFiles(files) ?? files;
}

/** The optional orders export: null when none was sent (an empty file input sends a nameless, empty part). */
function ordersFrom(fd: FormData, nFills: number): File | null | { error: string } {
  const f = fd.get("orders");
  if (!isFile(f) || (f.size === 0 && !f.name)) return null;
  const problem = checkOrdersFile(f, nFills);
  return problem ? { error: problem } : f;
}

/** The trader's column map for a "map:<id>" selection; null for other selections, "missing" if it isn't theirs. */
async function mapFor(traderId: string, sel: Selection): Promise<ColumnMap | null | "missing"> {
  if (sel.kind !== "map") return null;
  const row = await getDb().query.columnMaps.findFirst({
    where: (m, { and, eq }) => and(eq(m.id, sel.id), eq(m.traderId, traderId)),
  });
  return (row && storedColumnMap(row.map)) ?? "missing";
}

function workerPlatform(sel: Selection): string {
  return sel.kind === "map" ? "mapped" : sel.kind === "parser" ? sel.name : "auto";
}

function failure(e: unknown, files: File[], orders: File | null): { status: "error"; message: string } {
  if (!(e instanceof WorkerError)) throw e;
  // The code and status only: details can quote the trader's files.
  console.warn(`upload: ${e.message}`);
  return { status: "error", message: workerErrorMessage(e, files.map((f) => f.name), orders?.name) };
}

/**
 * Preview the files with the worker (nothing stored). `source_tz` blank = the
 * parser's default zone, which the answer reports so the page can prefill it.
 */
export async function previewUpload(fd: FormData): Promise<PreviewState> {
  const trader = await requireTrader();
  const files = filesFrom(fd);
  if (typeof files === "string") return { status: "error", message: files };
  const orders = ordersFrom(fd, files.length);
  if (orders && "error" in orders) return { status: "error", message: orders.error };
  const sel = parseSelection(String(fd.get("platform") ?? ""));
  if (!sel) return { status: "error", message: "Choose a platform from the list." };
  const tz = String(fd.get("source_tz") ?? "").trim() || null;
  if (tz && !isTimeZone(tz)) return { status: "error", message: "Choose a time zone from the list." };
  const map = await mapFor(trader.id, sel);
  if (map === "missing") return { status: "error", message: "That saved column mapping no longer exists." };

  let res;
  try {
    res = await previewFiles(files, { platform: workerPlatform(sel), sourceTz: tz, columnMap: map, orders });
  } catch (e) {
    return failure(e, files, orders);
  }
  if (res.status === "needs_mapping") {
    const rows = await getDb()
      .select({ id: columnMaps.id, name: columnMaps.name, map: columnMaps.map })
      .from(columnMaps)
      .where(eq(columnMaps.traderId, trader.id))
      .orderBy(asc(columnMaps.name));
    const savedMaps = rows
      .filter((r) => {
        const m = storedColumnMap(r.map);
        return m !== null && columnMapFits(m, res.header);
      })
      .map(({ id, name }) => ({ id, name }));
    return { status: "needs_mapping", header: res.header, savedMaps };
  }
  const known = await getDb()
    .select({ name: accounts.externalName })
    .from(accounts)
    .where(eq(accounts.traderId, trader.id));
  const have = new Set(known.map((a) => a.name));
  return { status: "ok", preview: res, newAccounts: res.accounts.filter((a) => !have.has(a)) };
}

/** Save the column mapper's answer as one of the trader's column maps. */
export async function saveColumnMap(fd: FormData): Promise<ColumnMapState> {
  const trader = await requireTrader();
  const parsed = parseColumnMapForm(fd);
  if (!parsed.ok) return { status: "invalid", errors: parsed.errors };
  const [row] = await getDb()
    .insert(columnMaps)
    .values({ traderId: trader.id, name: parsed.name, map: parsed.map })
    .onConflictDoNothing({ target: [columnMaps.traderId, columnMaps.name] })
    .returning({ id: columnMaps.id, name: columnMaps.name });
  if (!row) return { status: "invalid", errors: { name: "You already have a mapping with this name." } };
  return { status: "saved", map: row };
}

function accountRows(fd: FormData): AccountRow[] {
  const n = Math.min(Number(fd.get("accounts.count") ?? 0) || 0, 200);
  return Array.from({ length: n }, (_, i) => {
    const get = (k: string) => String(fd.get(`accounts.${i}.${k}`) ?? "");
    return {
      externalName: get("externalName"),
      kind: get("kind"),
      commissionPerSide: get("commissionPerSide"),
      drawdownLimit: get("drawdownLimit"),
      drawdownType: get("drawdownType"),
    };
  });
}

function parseAccounts(rows: AccountRow[]): { ok: true; data: AccountInput[] } | { ok: false; errors: Record<number, FieldErrors> } {
  const data: AccountInput[] = [];
  const errors: Record<number, FieldErrors> = {};
  for (const [i, row] of rows.entries()) {
    const r = importedAccountInput.safeParse(row);
    if (r.success) {
      data.push(r.data);
      continue;
    }
    const e: FieldErrors = {};
    for (const issue of r.error.issues) e[issue.path[0] as keyof FieldErrors] ??= issue.message;
    errors[i] = e;
  }
  return Object.keys(errors).length ? { ok: false, errors } : { ok: true, data };
}

/**
 * Confirm the preview: create the uploads row (pending, with the confirmed
 * source time zone and platform) and call /analyze. With `upload_id` it
 * retries an upload still pending, first creating any accounts the form sent
 * (the needs_accounts answer). docs/worker-contract.md, "needs_accounts".
 */
export async function analyzeUpload(fd: FormData): Promise<AnalyzeState> {
  const trader = await requireTrader();
  // The subscription gate (lib/billing/config.ts), from the trader row this request read.
  if (!canAnalyze(trader)) return { status: "error", message: SUBSCRIPTION_REQUIRED, needsSubscription: true };
  const db = getDb();
  const files = filesFrom(fd);
  if (typeof files === "string") return { status: "error", message: files };
  const orders = ordersFrom(fd, files.length);
  if (orders && "error" in orders) return { status: "error", message: orders.error };
  const sel = parseSelection(String(fd.get("platform") ?? ""));
  if (!sel) return { status: "error", message: BAD_FORM };
  const map = await mapFor(trader.id, sel);
  if (map === "missing") return { status: "error", message: "That saved column mapping no longer exists." };
  const defaultCommission = trader.defaultCommissionPerSide ? formatCommission(trader.defaultCommissionPerSide) : "";

  let uploadId = String(fd.get("upload_id") ?? "");
  if (uploadId) {
    if (!recordId.safeParse(uploadId).success) return { status: "error", message: BAD_FORM };
    const upload = await db.query.uploads.findFirst({
      where: (u, { and, eq }) => and(eq(u.id, uploadId), eq(u.traderId, trader.id)),
    });
    if (!upload || upload.status !== "pending") return { status: "error", message: ALREADY_PROCESSED };
    const rows = accountRows(fd);
    if (rows.length) {
      const parsed = parseAccounts(rows);
      if (!parsed.ok) {
        return {
          status: "needs_accounts",
          uploadId,
          accounts: rows.map((r) => r.externalName),
          defaultCommission,
          errors: parsed.errors,
          values: rows,
        };
      }
      // An account added meanwhile (another tab, the settings page) is kept as it is.
      await db
        .insert(accounts)
        .values(parsed.data.map((a) => ({ ...a, traderId: trader.id })))
        .onConflictDoNothing({ target: [accounts.traderId, accounts.externalName] });
    }
  } else {
    const sourceTz = String(fd.get("source_tz") ?? "").trim();
    if (!isTimeZone(sourceTz)) return { status: "error", message: "Choose the time zone of your export." };
    const platform = uploadPlatform(sel, String(fd.get("preview_platform") ?? ""));
    await deleteStalePendingUploads(trader.id);
    const [row] = await db
      .insert(uploads)
      .values({ traderId: trader.id, platform, sourceTz, status: "pending" })
      .returning({ id: uploads.id });
    uploadId = row.id;
  }

  let res;
  try {
    res = await analyzeFiles(uploadId, files, { columnMap: map, orders });
  } catch (e) {
    if (e instanceof WorkerError && e.code === "bad_input") {
      // The worker refused the files: the upload can't succeed (contract: the web sets failed).
      await db
        .update(uploads)
        .set({ status: "failed" })
        .where(and(eq(uploads.id, uploadId), eq(uploads.traderId, trader.id), eq(uploads.status, "pending")));
      return failure(e, files, orders);
    }
    if (e instanceof WorkerError && (e.code === "conflict" || e.code === "not_found")) {
      // 409: no longer pending; 404: gone. A retry would fail the same way, so offer none.
      console.warn(`upload: ${e.message}`);
      return { status: "error", message: ALREADY_PROCESSED };
    }
    return { ...failure(e, files, orders), uploadId };
  }
  if (res.status === "queued") return { status: "queued", reportId: res.report_id };
  if (res.status === "needs_accounts") {
    return { status: "needs_accounts", uploadId, accounts: res.accounts, defaultCommission };
  }
  // needs_mapping after a good preview: the files changed under us.
  return { status: "error", message: "These files need a column mapping. Start the upload again.", uploadId };
}

/**
 * Delete the trader's uploads left pending for a day with no fills: flows
 * abandoned at needs_mapping or needs_accounts. The worker moves an upload off
 * pending in the same transaction that stores its fills, so none of these
 * holds data. Run when the trader starts a new upload.
 */
async function deleteStalePendingUploads(traderId: string): Promise<void> {
  await getDb()
    .delete(uploads)
    .where(
      and(
        eq(uploads.traderId, traderId),
        eq(uploads.status, "pending"),
        lt(uploads.createdAt, sql`now() - ${STALE_PENDING_UPLOAD}::interval`),
        notExists(getDb().select({ one: sql`1` }).from(fills).where(eq(fills.uploadId, uploads.id))),
      ),
    );
}
