import { afterEach, describe, expect, it, vi } from "vitest";
import { WorkerError, analyzeFiles, previewFiles, workerErrorMessage, type WorkerConfig } from "./worker";

const okPreview = {
  status: "ok",
  platform: "tradovate",
  files: [{ file: "a.csv", platform: "tradovate" }],
  default_tz: "UTC",
  source_tz: "UTC",
  n_fills: 9,
  n_trades: 4,
  date_range: { from: "2026-03-02", to: "2026-03-06" },
  first_fill_at: "2026-03-02T09:35:10-05:00",
  last_fill_at: "2026-03-06T09:31:00-05:00",
  roots: ["MES", "MNQ"],
  accounts: ["SYN-EVAL-2", "SYN-SIM-1"],
  unreadable_rows: [{ file: "a.csv", rows: [5] }],
  open_positions: [
    { account: "SYN-SIM-1", root: "MES", expiry: "2026-03", direction: "long", qty: 1, since: "2026-03-06T09:31:00-05:00" },
  ],
  tz_warning: null,
  warnings: ["1 row(s) could not be read and were skipped."],
};

function fakeFetch(status: number, body: unknown) {
  return vi.fn(async (...args: [string | URL | Request, RequestInit?]) => {
    void args;
    return new Response(typeof body === "string" ? body : JSON.stringify(body), {
      status,
      headers: { "content-type": "application/json" },
    });
  });
}

const file = (name = "a.csv", text = "x,y\n1,2\n") => new File([text], name, { type: "text/csv" });
const cfg = (f: ReturnType<typeof fakeFetch>): WorkerConfig => ({ url: "http://worker.test/", token: "tok-123", fetch: f as unknown as typeof fetch });

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("previewFiles", () => {
  it("posts the files and fields as multipart with the token header, and returns the preview", async () => {
    const f = fakeFetch(200, okPreview);
    const res = await previewFiles([file("a.csv"), file("b.csv")], { platform: "auto", sourceTz: "America/Chicago" }, cfg(f));
    expect(res).toEqual(okPreview);
    const [url, init] = f.mock.calls[0];
    expect(String(url)).toBe("http://worker.test/preview");
    expect(init?.method).toBe("POST");
    expect(new Headers(init?.headers).get("x-worker-token")).toBe("tok-123");
    const body = init?.body as FormData;
    expect(body.getAll("files")).toHaveLength(2);
    expect(body.get("platform")).toBe("auto");
    expect(body.get("source_tz")).toBe("America/Chicago");
    expect(body.get("column_map")).toBeNull();
  });

  it("leaves source_tz out when not chosen (the worker uses the parser default) and sends a column map as JSON", async () => {
    const f = fakeFetch(200, { ...okPreview, platform: "mapped" });
    const map = {
      account: "A", symbol: "S", side: "D", qty: "Q", price: "P", timestamp: "T",
      timestamp_format: "%Y", side_values: { B: "B" as const, S: "S" as const },
    };
    await previewFiles([file()], { platform: "mapped", columnMap: map }, cfg(f));
    const body = f.mock.calls[0][1]?.body as FormData;
    expect(body.get("source_tz")).toBeNull();
    expect(body.get("platform")).toBe("mapped");
    expect(JSON.parse(String(body.get("column_map")))).toEqual(map);
  });

  it("returns needs_mapping with the header", async () => {
    const nm = { status: "needs_mapping", file: "a.csv", header: ["X", "Y"], map_fields: { required: ["account"], optional: [] } };
    expect(await previewFiles([file()], { platform: "auto" }, cfg(fakeFetch(200, nm)))).toEqual(nm);
  });

  it("maps HTTP errors to codes and keeps the worker's detail out of the message", async () => {
    const cases: [number, string][] = [
      [401, "unauthorized"],
      [413, "too_large"],
      [422, "bad_input"],
      [404, "not_found"],
      [409, "conflict"],
      [500, "unavailable"],
      [502, "unavailable"],
    ];
    for (const [status, code] of cases) {
      const err = await previewFiles([file()], { platform: "auto" }, cfg(fakeFetch(status, { detail: "APEX-123456: secret" }))).catch(
        (e) => e,
      );
      expect(err, String(status)).toBeInstanceOf(WorkerError);
      expect(err.code).toBe(code);
      expect(err.message).not.toContain("APEX");
      expect(String(err)).not.toContain("APEX");
    }
  });

  it("treats a network failure, a timeout and a malformed answer as worker errors", async () => {
    const down = vi.fn(async () => {
      throw new TypeError("fetch failed");
    });
    const e1 = await previewFiles([file()], { platform: "auto" }, { ...cfg(fakeFetch(200, {})), fetch: down as unknown as typeof fetch }).catch((e) => e);
    expect(e1.code).toBe("unavailable");

    const slow = vi.fn(
      (_u: unknown, init?: RequestInit) =>
        new Promise<Response>((_, reject) => init?.signal?.addEventListener("abort", () => reject(init.signal!.reason))),
    );
    const e2 = await previewFiles([file()], { platform: "auto" }, { ...cfg(fakeFetch(200, {})), fetch: slow as unknown as typeof fetch, timeoutMs: 20 }).catch((e) => e);
    expect(e2.code).toBe("timeout");

    const e3 = await previewFiles([file()], { platform: "auto" }, cfg(fakeFetch(200, { status: "ok", n_fills: "lots" }))).catch((e) => e);
    expect(e3.code).toBe("bad_response");
    const e4 = await previewFiles([file()], { platform: "auto" }, cfg(fakeFetch(200, "<html>"))).catch((e) => e);
    expect(e4.code).toBe("bad_response");
  });

  it("reads WORKER_URL and WORKER_TOKEN from the environment, and refuses to run without them", async () => {
    vi.stubEnv("WORKER_URL", "");
    vi.stubEnv("WORKER_TOKEN", "");
    const err = await previewFiles([file()], { platform: "auto" }).catch((e) => e);
    expect(err.code).toBe("not_configured");

    const f = fakeFetch(200, okPreview);
    vi.stubGlobal("fetch", f);
    vi.stubEnv("WORKER_URL", "http://env-worker:9000");
    vi.stubEnv("WORKER_TOKEN", "env-token");
    await previewFiles([file()], { platform: "auto" });
    expect(String(f.mock.calls[0][0])).toBe("http://env-worker:9000/preview");
    expect(new Headers(f.mock.calls[0][1]?.headers).get("x-worker-token")).toBe("env-token");
    vi.unstubAllGlobals();
  });
});

describe("analyzeFiles", () => {
  const uploadId = "5b1f5c1e-3c35-4c5e-9d55-4d6b1c0f2a11";

  it("posts upload_id, files and report_kind and returns queued", async () => {
    const queued = {
      status: "queued", upload_id: uploadId, report_id: "7c9e6679-7425-40de-944b-e07fc1f90ae7", job_id: 3,
      platform: "tradovate", files: [], n_fills: 9, warnings: [],
    };
    const f = fakeFetch(200, queued);
    expect(await analyzeFiles(uploadId, [file()], {}, cfg(f))).toEqual(queued);
    const [url, init] = f.mock.calls[0];
    expect(String(url)).toBe("http://worker.test/analyze");
    const body = init?.body as FormData;
    expect(body.get("upload_id")).toBe(uploadId);
    expect(body.get("report_kind")).toBe("initial");
    expect(body.getAll("files")).toHaveLength(1);
  });

  it("sends the orders export as its own part, and reads n_orders", async () => {
    const queued = {
      status: "queued", upload_id: uploadId, report_id: "7c9e6679-7425-40de-944b-e07fc1f90ae7", job_id: 3,
      platform: "tradovate", files: [], n_fills: 9, n_orders: 12, warnings: [],
    };
    const f = fakeFetch(200, queued);
    const orders = new File(["orderId,Order ID\n"], "orders.csv", { type: "text/csv" });
    expect(await analyzeFiles(uploadId, [file()], { orders }, cfg(f))).toEqual(queued);
    const body = f.mock.calls[0][1]?.body as FormData;
    expect(body.getAll("files")).toHaveLength(1);
    expect((body.get("orders") as File).name).toBe("orders.csv");
  });

  it("returns needs_accounts with the sorted names", async () => {
    const na = { status: "needs_accounts", upload_id: uploadId, accounts: ["A-1", "B-2"] };
    expect(await analyzeFiles(uploadId, [file()], {}, cfg(fakeFetch(200, na)))).toEqual(na);
  });
});

describe("workerErrorMessage", () => {
  const names = ["APEX-123456 fills.csv", "b.csv"];
  const msg = (status: number, detail: string) =>
    workerErrorMessage(new WorkerError(status === 422 ? "bad_input" : "unavailable", status, detail), names);

  it("turns known worker details into fixed messages that name files by position only", () => {
    expect(msg(422, "APEX-123456 fills.csv: not UTF-8 text")).toBe("File 1 isn't UTF-8 text. Export it again as CSV.");
    expect(msg(422, "b.csv: not a readable CSV")).toBe("File 2 isn't a readable CSV file.");
    expect(msg(422, "b.csv: Columns not found in file: Acct, Px")).toBe(
      "File 2 doesn't have the columns this format needs. Check the platform or the column mapping.",
    );
    expect(msg(422, "no readable fills in the upload")).toMatch(/No readable fills/);
    expect(msg(422, "b.csv: larger than 20 MB")).toBe("File 2 is larger than 20 MB.");
    expect(msg(422, "unknown time zone 'X'")).toMatch(/time zone/);
  });

  it("names the orders export as such, never by its name", () => {
    const err = (detail: string) => new WorkerError("bad_input", 422, detail);
    const o = "APEX-123456 orders.csv";
    expect(workerErrorMessage(err(`[orders] ${o}: not a Tradovate orders export`), names, o)).toMatch(
      /^The orders export isn't a Tradovate orders export/,
    );
    expect(workerErrorMessage(err(`[orders] ${o}: no readable orders`), names, o)).toBe(
      "No readable orders were found in the orders export.",
    );
    expect(workerErrorMessage(err(`[orders] ${o}: not UTF-8 text`), names, o)).toBe(
      "The orders export isn't UTF-8 text. Export it again as CSV.",
    );
  });

  it("blames the orders export, not a fills file of the same name, for an orders error", () => {
    const err = (detail: string) => new WorkerError("bad_input", 422, detail);
    const same = ["same.csv"];
    expect(workerErrorMessage(err("[orders] same.csv: not UTF-8 text"), same, "same.csv")).toBe(
      "The orders export isn't UTF-8 text. Export it again as CSV.",
    );
    expect(workerErrorMessage(err("[orders] same.csv: larger than 20 MB"), same, "same.csv")).toBe(
      "The orders export is larger than 20 MB.",
    );
    // the same detail without the mark is the fills file's
    expect(workerErrorMessage(err("same.csv: not UTF-8 text"), same, "same.csv")).toBe(
      "File 1 isn't UTF-8 text. Export it again as CSV.",
    );
  });

  it("never echoes an unknown detail", () => {
    const m = msg(422, "APEX-123456 fills.csv: row 7 SYN-SIM-1 5012.25 could not be parsed");
    expect(m).not.toMatch(/APEX|SYN|5012/);
    expect(m).toMatch(/couldn't be read/);
    expect(msg(500, "boom APEX")).not.toContain("APEX");
    expect(workerErrorMessage(new Error("APEX secret"), names)).not.toContain("APEX");
  });
});
