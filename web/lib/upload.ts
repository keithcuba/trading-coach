/**
 * Upload validation shared by the upload page (client) and its server actions.
 * Messages never name a file or quote its contents: file names can hold account
 * numbers, so files are referred to by position.
 */
import { z } from "zod";
import { MAX_FILE_BYTES, MAX_FILE_MB, MAX_FILES } from "./upload-limits";

export { MAX_FILE_BYTES, MAX_FILE_MB, MAX_FILES };

/** Parser names the worker registers (coach_engine.parsers). The upload page offers these plus auto-detect. */
export const WORKER_PARSERS = ["tradovate"] as const;
export type WorkerParser = (typeof WORKER_PARSERS)[number];
export const PARSER_LABELS: Record<WorkerParser, string> = { tradovate: "Tradovate" };

// Browsers disagree on a CSV's type: Windows often says application/vnd.ms-excel, some say nothing.
const CSV_TYPES = new Set([
  "",
  "text/csv",
  "application/csv",
  "text/x-csv",
  "text/comma-separated-values",
  "text/plain",
  "application/vnd.ms-excel",
]);

export type FileLike = { name: string; size: number; type: string };

/** Null when the files can be sent to the worker, else a message for the trader. */
export function checkFiles(files: FileLike[]): string | null {
  if (files.length === 0) return "Choose at least one CSV file.";
  if (files.length > MAX_FILES) return `Upload at most ${MAX_FILES} files at a time.`;
  for (const [i, f] of files.entries()) {
    const n = i + 1;
    if (!/\.csv$/i.test(f.name) || !CSV_TYPES.has(f.type.toLowerCase())) {
      return `File ${n} isn't a .csv file. Export your fills as CSV.`;
    }
    if (f.size === 0) return `File ${n} is empty.`;
    if (f.size > MAX_FILE_BYTES) return `File ${n} is larger than ${MAX_FILE_MB} MB.`;
  }
  return null;
}

/**
 * Null when the optional orders export (one CSV, beside `nFills` fills files) can
 * be sent, else a message. It counts toward MAX_FILES, so the request stays under
 * the worker's body cap.
 */
export function checkOrdersFile(file: FileLike | null, nFills: number): string | null {
  if (!file) return null;
  if (!/\.csv$/i.test(file.name) || !CSV_TYPES.has(file.type.toLowerCase())) {
    return "The orders export isn't a .csv file. Export your orders as CSV.";
  }
  if (file.size === 0) return "The orders export is empty.";
  if (file.size > MAX_FILE_BYTES) return `The orders export is larger than ${MAX_FILE_MB} MB.`;
  if (nFills + 1 > MAX_FILES) return `Upload at most ${MAX_FILES} files at a time, counting the orders export.`;
  return null;
}

/** What the platform select on the upload page chose. */
export type Selection = { kind: "auto" } | { kind: "parser"; name: WorkerParser } | { kind: "map"; id: string };

export function parseSelection(value: string): Selection | null {
  if (value === "auto") return { kind: "auto" };
  if ((WORKER_PARSERS as readonly string[]).includes(value)) return { kind: "parser", name: value as WorkerParser };
  if (value.startsWith("map:")) {
    const id = value.slice(4);
    if (z.uuid().safeParse(id).success) return { kind: "map", id };
  }
  return null;
}

/**
 * The value for uploads.platform: "mapped" for a saved column map, the chosen
 * parser, or for auto-detect the platform the preview found ("auto" when the
 * files differ). Anything unexpected falls back to "auto", which the worker
 * detects again.
 */
export function uploadPlatform(sel: Selection, previewPlatform: string): string {
  if (sel.kind === "map") return "mapped";
  if (sel.kind === "parser") return sel.name;
  return (WORKER_PARSERS as readonly string[]).includes(previewPlatform) ? previewPlatform : "auto";
}

// ---- Column maps (coach_engine.parsers.base.ColumnMap) ----

export const REQUIRED_COLUMNS = ["account", "symbol", "side", "qty", "price", "timestamp"] as const;
export const OPTIONAL_COLUMNS = ["commission", "fill_id", "order_id"] as const;
export type ColumnField = (typeof REQUIRED_COLUMNS)[number] | (typeof OPTIONAL_COLUMNS)[number];
export const COLUMN_LABELS: Record<ColumnField, string> = {
  account: "Account",
  symbol: "Symbol / contract",
  side: "Side (buy or sell)",
  qty: "Quantity",
  price: "Fill price",
  timestamp: "Time",
  commission: "Commission",
  fill_id: "Fill id",
  order_id: "Order id",
};

/** strptime formats offered in the mapper; the trader can also type their own. */
export const TIMESTAMP_FORMATS = [
  "%m/%d/%Y %H:%M:%S",
  "%Y-%m-%d %H:%M:%S",
  "%m/%d/%Y %I:%M:%S %p",
  "%d/%m/%Y %H:%M:%S",
  "%Y-%m-%dT%H:%M:%S",
] as const;

const columnName = z.string().min(1).max(200);
/** The engine's ColumnMap, as stored in column_maps.map and sent to the worker. */
export const columnMapSchema = z.object({
  account: columnName,
  symbol: columnName,
  side: columnName,
  qty: columnName,
  price: columnName,
  timestamp: columnName,
  commission: columnName.optional(),
  fill_id: columnName.optional(),
  order_id: columnName.optional(),
  timestamp_format: z.string().min(2).max(64),
  side_values: z.record(z.string().min(1).max(50), z.enum(["B", "S"])),
});
export type ColumnMap = z.infer<typeof columnMapSchema>;

/** A map read back from the database, or null if it doesn't validate. */
export function storedColumnMap(raw: unknown): ColumnMap | null {
  const r = columnMapSchema.safeParse(raw);
  return r.success ? r.data : null;
}

export function mapColumns(map: ColumnMap): string[] {
  return [...REQUIRED_COLUMNS, ...OPTIONAL_COLUMNS].map((k) => map[k]).filter((c): c is string => !!c);
}

/** True when every column the map names is in the file's header. */
export function columnMapFits(map: ColumnMap, header: string[]): boolean {
  const have = new Set(header);
  return mapColumns(map).every((c) => have.has(c));
}

export type ColumnMapErrors = Partial<Record<ColumnField | "name" | "timestamp_format" | "buy_values" | "sell_values" | "form", string>>;

const words = (v: FormDataEntryValue | null) =>
  String(v ?? "")
    .split(",")
    .map((w) => w.trim())
    .filter(Boolean);

/** The mapper form -> a name and a ColumnMap, checked against the file's header. */
export function parseColumnMapForm(
  fd: FormData,
): { ok: true; name: string; map: ColumnMap } | { ok: false; errors: ColumnMapErrors } {
  const errors: ColumnMapErrors = {};
  let header: string[] = [];
  try {
    const parsed = z.array(z.string()).max(500).safeParse(JSON.parse(String(fd.get("header") ?? "")));
    if (parsed.success) header = parsed.data;
    else errors.form = "The file's columns were lost. Start the upload again.";
  } catch {
    errors.form = "The file's columns were lost. Start the upload again.";
  }
  const inHeader = new Set(header);

  const name = String(fd.get("name") ?? "").trim();
  if (!name) errors.name = "Give this mapping a name, e.g. your broker's.";
  else if (name.length > 60) errors.name = "Keep the name under 60 characters.";

  const map: Record<string, unknown> = {};
  const used = new Map<string, ColumnField>();
  for (const field of [...REQUIRED_COLUMNS, ...OPTIONAL_COLUMNS]) {
    const col = String(fd.get(field) ?? "");
    const required = (REQUIRED_COLUMNS as readonly string[]).includes(field);
    if (!col) {
      if (required) errors[field] = `Choose the column for ${COLUMN_LABELS[field].toLowerCase()}.`;
      continue;
    }
    if (!errors.form && !inHeader.has(col)) {
      errors[field] = `Choose a column from the file for ${COLUMN_LABELS[field].toLowerCase()}.`;
      continue;
    }
    if (used.has(col)) {
      errors[field] = `That column is already used for ${COLUMN_LABELS[used.get(col)!].toLowerCase()}.`;
      continue;
    }
    used.set(col, field);
    map[field] = col;
  }

  const format = String(fd.get("timestamp_format") ?? "").trim();
  if (!/%[a-zA-Z]/.test(format) || format.length > 64) {
    errors.timestamp_format = "Enter the time format with % codes, e.g. %m/%d/%Y %H:%M:%S.";
  }

  const buys = words(fd.get("buy_values"));
  const sells = words(fd.get("sell_values"));
  if (buys.length === 0) errors.buy_values = "Enter the word(s) the file uses for a buy, e.g. Buy or BOT.";
  if (sells.length === 0) errors.sell_values = "Enter the word(s) the file uses for a sell, e.g. Sell or SLD.";
  else if (sells.some((w) => buys.includes(w))) errors.sell_values = "A word can't mean both buy and sell.";

  if (Object.keys(errors).length > 0) return { ok: false, errors };
  const sideValues: Record<string, "B" | "S"> = {};
  for (const w of buys) sideValues[w] = "B";
  for (const w of sells) sideValues[w] = "S";
  const checked = columnMapSchema.safeParse({ ...map, timestamp_format: format, side_values: sideValues });
  if (!checked.success) return { ok: false, errors: { form: "Check the mapping: some values are too long." } };
  return { ok: true, name, map: checked.data };
}

/** Parsers whose files state their own time zone, so the worker ignores source_tz (engine parsers/tradovate.py). */
export const ZONE_IN_FILE_PARSERS: readonly string[] = ["tradovate"];

/** True when every previewed file carries its own time zone: a source zone choice would change nothing. */
export function zoneFromFile(preview: { files: { platform: string }[] }): boolean {
  return preview.files.length > 0 && preview.files.every((f) => ZONE_IN_FILE_PARSERS.includes(f.platform));
}
