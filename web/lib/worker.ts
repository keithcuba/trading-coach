/**
 * Client for the Python worker's HTTP API (worker/app.py, docs/worker-contract.md).
 * Server side only: it sends WORKER_TOKEN, which must never reach the browser.
 * Only server actions import this module.
 *
 * Errors carry a code and the HTTP status. The worker's `detail` text is kept
 * on the error for classification only (workerErrorMessage) and is never put
 * in the message, logged or shown: it can quote file names and rows.
 */
// A client component importing a value from here fails the build instead of
// shipping the env reads (and WORKER_TOKEN's name) to the browser.
import "server-only";
import { z } from "zod";
import type { ColumnMap } from "./upload";
import { MAX_FILE_MB, MAX_FILES } from "./upload-limits";

export type WorkerErrorCode =
  | "not_configured"
  | "unauthorized"
  | "too_large"
  | "bad_input"
  | "not_found"
  | "conflict"
  | "unavailable"
  | "timeout"
  | "bad_response";

export class WorkerError extends Error {
  readonly code: WorkerErrorCode;
  readonly status?: number;
  /** The worker's detail. Never shown or logged; see workerErrorMessage. */
  readonly detail?: string;
  constructor(code: WorkerErrorCode, status?: number, detail?: string) {
    super(`worker error: ${code}${status ? ` (HTTP ${status})` : ""}`);
    this.name = "WorkerError";
    this.code = code;
    this.status = status;
    Object.defineProperty(this, "detail", { value: detail, enumerable: false });
  }
}

export type WorkerConfig = { url: string; token: string; fetch?: typeof fetch; timeoutMs?: number };

function envConfig(): WorkerConfig {
  const url = process.env.WORKER_URL;
  const token = process.env.WORKER_TOKEN;
  if (!url || !token) throw new WorkerError("not_configured");
  return { url, token };
}

const PREVIEW_TIMEOUT_MS = 60_000;
const ANALYZE_TIMEOUT_MS = 120_000;

const previewOk = z.object({
  status: z.literal("ok"),
  platform: z.string(),
  files: z.array(z.object({ file: z.string(), platform: z.string() })),
  default_tz: z.string(),
  source_tz: z.string(),
  n_fills: z.number().int(),
  n_trades: z.number().int(),
  date_range: z.object({ from: z.string(), to: z.string() }).nullable(),
  first_fill_at: z.string(),
  last_fill_at: z.string(),
  roots: z.array(z.string()),
  accounts: z.array(z.string()),
  unreadable_rows: z.array(z.object({ file: z.string(), rows: z.array(z.number().int()) })),
  open_positions: z.array(
    z.object({
      account: z.string(),
      root: z.string(),
      expiry: z.string(),
      direction: z.enum(["long", "short"]),
      qty: z.number().int(),
      since: z.string(),
    }),
  ),
  tz_warning: z.string().nullable(),
  warnings: z.array(z.string()),
  /** The optional orders export, as read (null without one; absent from older workers). */
  orders: z
    .object({
      file: z.string(),
      n_orders: z.number().int(),
      n_stop_orders: z.number().int(),
      accounts: z.array(z.string()),
      unreadable_rows: z.array(z.number().int()),
      /** The zone the order times were read in (found from the fills, else fixed UTC-5). */
      source_tz: z.string().nullish(),
      warnings: z.array(z.string()),
    })
    .nullish(),
});
const needsMapping = z.object({
  status: z.literal("needs_mapping"),
  file: z.string(),
  header: z.array(z.string()),
  map_fields: z.object({ required: z.array(z.string()), optional: z.array(z.string()) }),
});
const queued = z.object({
  status: z.literal("queued"),
  upload_id: z.string(),
  report_id: z.uuid(),
  job_id: z.number().int(),
  platform: z.string(),
  files: z.array(z.object({ file: z.string(), platform: z.string() })),
  n_fills: z.number().int(),
  n_orders: z.number().int().optional(),
  warnings: z.array(z.string()),
});
const needsAccounts = z.object({
  status: z.literal("needs_accounts"),
  upload_id: z.string(),
  accounts: z.array(z.string()),
});

export type Preview = z.infer<typeof previewOk>;
export type NeedsMapping = z.infer<typeof needsMapping>;
export type Queued = z.infer<typeof queued>;
export type NeedsAccounts = z.infer<typeof needsAccounts>;

const previewAnswer = z.discriminatedUnion("status", [previewOk, needsMapping]);
const analyzeAnswer = z.discriminatedUnion("status", [queued, needsAccounts, needsMapping]);

function codeFor(status: number): WorkerErrorCode {
  if (status === 401 || status === 403) return "unauthorized";
  if (status === 413) return "too_large";
  if (status === 422 || status === 400) return "bad_input";
  if (status === 404) return "not_found";
  if (status === 409) return "conflict";
  return "unavailable";
}

async function post<T>(path: string, body: FormData, schema: z.ZodType<T>, cfg: WorkerConfig, timeoutMs: number): Promise<T> {
  const doFetch = cfg.fetch ?? fetch;
  const url = `${cfg.url.replace(/\/+$/, "")}${path}`;
  let res: Response;
  try {
    res = await doFetch(url, {
      method: "POST",
      headers: { "X-Worker-Token": cfg.token },
      body,
      signal: AbortSignal.timeout(cfg.timeoutMs ?? timeoutMs),
      cache: "no-store",
    });
  } catch (e) {
    const name = (e as { name?: string })?.name;
    throw new WorkerError(name === "TimeoutError" || name === "AbortError" ? "timeout" : "unavailable");
  }
  let json: unknown;
  try {
    json = await res.json();
  } catch {
    json = undefined;
  }
  if (!res.ok) {
    const detail = typeof (json as { detail?: unknown })?.detail === "string" ? (json as { detail: string }).detail : undefined;
    throw new WorkerError(codeFor(res.status), res.status, detail);
  }
  const parsed = schema.safeParse(json);
  if (!parsed.success) throw new WorkerError("bad_response", res.status);
  return parsed.data;
}

function filesForm(files: File[], orders?: File | null): FormData {
  const fd = new FormData();
  for (const f of files) fd.append("files", f, f.name);
  if (orders) fd.append("orders", orders, orders.name);
  return fd;
}

/** POST /preview: nothing is stored. Leave sourceTz out to get the parser's default zone. */
export async function previewFiles(
  files: File[],
  opts: { platform: string; sourceTz?: string | null; columnMap?: ColumnMap | null; orders?: File | null },
  cfg: WorkerConfig = envConfig(),
): Promise<Preview | NeedsMapping> {
  const fd = filesForm(files, opts.orders);
  fd.set("platform", opts.platform);
  if (opts.sourceTz) fd.set("source_tz", opts.sourceTz);
  if (opts.columnMap) fd.set("column_map", JSON.stringify(opts.columnMap));
  return post("/preview", fd, previewAnswer, cfg, PREVIEW_TIMEOUT_MS);
}

/** POST /analyze for an uploads row the web created (status pending). */
export async function analyzeFiles(
  uploadId: string,
  files: File[],
  opts: { columnMap?: ColumnMap | null; reportKind?: "initial" | "cycle"; orders?: File | null },
  cfg: WorkerConfig = envConfig(),
): Promise<Queued | NeedsAccounts | NeedsMapping> {
  const fd = filesForm(files, opts.orders);
  fd.set("upload_id", uploadId);
  fd.set("report_kind", opts.reportKind ?? "initial");
  if (opts.columnMap) fd.set("column_map", JSON.stringify(opts.columnMap));
  return post("/analyze", fd, analyzeAnswer, cfg, ANALYZE_TIMEOUT_MS);
}

const GENERIC_BAD = "These files couldn't be read. Check that each one is a fills export saved as CSV.";
const UNAVAILABLE = "The analysis service isn't reachable right now. Please try again in a minute.";

/** The worker starts every 422 detail about the orders file with this (worker app.py ORDERS_PREFIX). */
const ORDERS_PREFIX = "[orders] ";

/**
 * A message for the trader that never repeats the worker's text: known details
 * become fixed sentences, and a file is named by its position in `fileNames`,
 * or as "The orders export" when the worker marked the detail as the orders
 * file's (ORDERS_PREFIX), checked first, so a fills file with the orders file's
 * name is never blamed for it.
 */
export function workerErrorMessage(err: unknown, fileNames: string[], ordersName?: string | null): string {
  if (!(err instanceof WorkerError)) return UNAVAILABLE;
  switch (err.code) {
    case "too_large":
      return "These files are too large to upload together. Upload fewer at a time.";
    case "timeout":
      return "The analysis service took too long to answer. Please try again.";
    case "bad_input":
      break;
    default:
      return UNAVAILABLE;
  }
  let detail = err.detail ?? "";
  let which = "";
  if (detail.startsWith(ORDERS_PREFIX)) {
    which = "The orders export";
    detail = detail.slice(ORDERS_PREFIX.length);
    if (ordersName && detail.startsWith(`${ordersName}: `)) detail = detail.slice(ordersName.length + 2);
  } else {
    const idx = fileNames.findIndex((n) => detail.startsWith(`${n}: `));
    if (idx >= 0) {
      which = `File ${idx + 1}`;
      detail = detail.slice(fileNames[idx].length + 2);
    }
  }
  if (/^not a Tradovate orders export$/.test(detail)) {
    return "The orders export isn't a Tradovate orders export. Export it from Tradovate's Orders tab as CSV, or leave it out.";
  }
  if (/^no readable orders$/.test(detail)) return "No readable orders were found in the orders export.";
  const subject = which || "A file";
  if (/^not UTF-8 text$/.test(detail)) return `${subject} isn't UTF-8 text. Export it again as CSV.`;
  if (/^not a readable CSV$/.test(detail)) return `${subject} isn't a readable CSV file.`;
  if (/^Columns not found in file/.test(detail)) {
    return `${subject} doesn't have the columns this format needs. Check the platform or the column mapping.`;
  }
  if (/^larger than \d+ MB$/.test(detail)) return `${subject} is larger than ${MAX_FILE_MB} MB.`;
  if (/^too many files/.test(detail)) return `Upload at most ${MAX_FILES} files at a time.`;
  if (/^no readable fills/.test(detail)) {
    return "No readable fills were found. If you used a column mapping, check its time format and buy/sell words.";
  }
  if (/^unknown time zone/.test(detail)) return "Choose a time zone from the list.";
  return GENERIC_BAD;
}
