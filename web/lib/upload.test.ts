import { describe, expect, it } from "vitest";
import {
  checkFiles,
  checkOrdersFile,
  columnMapFits,
  parseColumnMapForm,
  parseSelection,
  storedColumnMap,
  uploadPlatform,
  zoneFromFile,
} from "./upload";
import { MAX_FILE_BYTES, MAX_FILES, MAX_REQUEST_BYTES } from "./upload-limits";

const csv = (name = "fills.csv", size = 100, type = "text/csv") => ({ name, size, type });

describe("upload limits", () => {
  it("match the worker's caps (worker/app.py)", () => {
    expect(MAX_FILES).toBe(20);
    expect(MAX_FILE_BYTES).toBe(20 * 1024 * 1024);
    expect(MAX_REQUEST_BYTES).toBe(20 * 20 * 1024 * 1024 + 1024 * 1024);
  });
});

describe("checkFiles", () => {
  it("accepts one or more CSVs, whatever the browser calls their type", () => {
    expect(checkFiles([csv()])).toBeNull();
    expect(
      checkFiles([
        csv("a.CSV", 1, ""),
        csv("b.csv", 1, "application/vnd.ms-excel"),
        csv("c.csv", 1, "text/plain"),
        csv("d.csv", MAX_FILE_BYTES, "application/csv"),
      ]),
    ).toBeNull();
  });

  it("refuses no files, too many, empty, oversize, non-CSV names and non-text types", () => {
    expect(checkFiles([])).toMatch(/choose at least one/i);
    expect(checkFiles(Array.from({ length: MAX_FILES + 1 }, () => csv()))).toMatch(/at most 20 files/);
    expect(checkFiles([csv("a.csv"), csv("b.csv", 0)])).toBe("File 2 is empty.");
    expect(checkFiles([csv("a.csv", MAX_FILE_BYTES + 1)])).toBe("File 1 is larger than 20 MB.");
    expect(checkFiles([csv("fills.xlsx")])).toBe("File 1 isn't a .csv file. Export your fills as CSV.");
    expect(checkFiles([csv("fills.csv", 10, "image/png")])).toBe("File 1 isn't a .csv file. Export your fills as CSV.");
  });

  it("never puts a file name in the message (names can hold account numbers)", () => {
    const msg = checkFiles([csv("APEX-123456-07 fills.pdf")]);
    expect(msg).not.toContain("APEX");
  });
});

describe("checkOrdersFile", () => {
  it("accepts no orders export, or one CSV within the fills' caps", () => {
    expect(checkOrdersFile(null, 1)).toBeNull();
    expect(checkOrdersFile(csv("Orders.CSV", MAX_FILE_BYTES, ""), MAX_FILES - 1)).toBeNull();
  });

  it("refuses a non-CSV, empty or oversize file, and one past the file cap", () => {
    expect(checkOrdersFile(csv("orders.xlsx"), 1)).toMatch(/isn't a \.csv file/);
    expect(checkOrdersFile(csv("orders.csv", 0), 1)).toBe("The orders export is empty.");
    expect(checkOrdersFile(csv("orders.csv", MAX_FILE_BYTES + 1), 1)).toBe("The orders export is larger than 20 MB.");
    expect(checkOrdersFile(csv(), MAX_FILES)).toMatch(/at most 20 files at a time, counting the orders export/);
  });

  it("never puts the file name in the message", () => {
    expect(checkOrdersFile(csv("APEX-123456 orders.pdf"), 1)).not.toContain("APEX");
  });
});

describe("parseSelection / uploadPlatform", () => {
  const id = "5b1f5c1e-3c35-4c5e-9d55-4d6b1c0f2a11";
  it("reads auto, a parser name and a saved map", () => {
    expect(parseSelection("auto")).toEqual({ kind: "auto" });
    expect(parseSelection("tradovate")).toEqual({ kind: "parser", name: "tradovate" });
    expect(parseSelection(`map:${id}`)).toEqual({ kind: "map", id });
  });
  it("refuses anything else", () => {
    for (const bad of ["", "ninjatrader", "mapped", "map:", "map:not-a-uuid", "auto "]) {
      expect(parseSelection(bad), bad).toBeNull();
    }
  });
  it("gives the value stored in uploads.platform", () => {
    expect(uploadPlatform({ kind: "map", id }, "mapped")).toBe("mapped");
    expect(uploadPlatform({ kind: "parser", name: "tradovate" }, "auto")).toBe("tradovate");
    expect(uploadPlatform({ kind: "auto" }, "tradovate")).toBe("tradovate");
    expect(uploadPlatform({ kind: "auto" }, "auto")).toBe("auto");
    // a tampered preview platform falls back to auto-detect
    expect(uploadPlatform({ kind: "auto" }, "mapped")).toBe("auto");
    expect(uploadPlatform({ kind: "auto" }, "'; drop table")).toBe("auto");
  });
});

function form(fields: Record<string, string>): FormData {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) fd.set(k, v);
  return fd;
}

const header = ["Acct", "Instrument", "Action", "Qty", "Px", "When", "Fee", "Ref"];
const good = {
  name: "My broker",
  header: JSON.stringify(header),
  account: "Acct",
  symbol: "Instrument",
  side: "Action",
  qty: "Qty",
  price: "Px",
  timestamp: "When",
  commission: "Fee",
  fill_id: "",
  order_id: "",
  timestamp_format: "%m/%d/%Y %H:%M:%S",
  buy_values: "BOT, Buy",
  sell_values: "SLD",
};

describe("parseColumnMapForm", () => {
  it("builds the engine's ColumnMap (snake_case, side words to B/S, blank optionals left out)", () => {
    expect(parseColumnMapForm(form(good))).toEqual({
      ok: true,
      name: "My broker",
      map: {
        account: "Acct",
        symbol: "Instrument",
        side: "Action",
        qty: "Qty",
        price: "Px",
        timestamp: "When",
        commission: "Fee",
        timestamp_format: "%m/%d/%Y %H:%M:%S",
        side_values: { BOT: "B", Buy: "B", SLD: "S" },
      },
    });
  });

  const bad: [string, Record<string, string>, string][] = [
    ["blank name", { name: " " }, "name"],
    ["long name", { name: "x".repeat(61) }, "name"],
    ["missing required column", { qty: "" }, "qty"],
    ["column not in the file", { price: "Price" }, "price"],
    ["one column used twice", { symbol: "Acct" }, "symbol"],
    ["optional column not in the file", { order_id: "Order" }, "order_id"],
    ["format with no directive", { timestamp_format: "MM/DD/YYYY" }, "timestamp_format"],
    ["no buy word", { buy_values: " , " }, "buy_values"],
    ["no sell word", { sell_values: "" }, "sell_values"],
    ["a word on both sides", { sell_values: "SLD, BOT" }, "sell_values"],
    ["bad header", { header: "not json" }, "form"],
  ];
  for (const [label, change, field] of bad) {
    it(`refuses ${label}`, () => {
      const r = parseColumnMapForm(form({ ...good, ...change }));
      expect(r.ok).toBe(false);
      if (!r.ok) expect(Object.keys(r.errors)).toContain(field);
    });
  }
});

describe("stored column maps", () => {
  const map = {
    account: "Acct",
    symbol: "Instrument",
    side: "Action",
    qty: "Qty",
    price: "Px",
    timestamp: "When",
    timestamp_format: "%Y-%m-%d %H:%M:%S",
    side_values: { B: "B", S: "S" } as Record<string, "B" | "S">,
  };
  it("validates what comes back from the database", () => {
    expect(storedColumnMap(map)).toEqual(map);
    expect(storedColumnMap({ ...map, side_values: { B: "X" } })).toBeNull();
    expect(storedColumnMap({ account: "A" })).toBeNull();
  });
  it("fits a header only when every column it names is there", () => {
    expect(columnMapFits(map, header)).toBe(true);
    expect(columnMapFits({ ...map, commission: "Fee" }, header)).toBe(true);
    expect(columnMapFits({ ...map, fill_id: "ExecId" }, header)).toBe(false);
  });
});

describe("zoneFromFile", () => {
  const files = (...platforms: string[]) => ({ files: platforms.map((platform, i) => ({ file: `f${i}.csv`, platform })) });
  it("is true only when every file is from a parser that reads its own zone", () => {
    expect(zoneFromFile(files("tradovate"))).toBe(true);
    expect(zoneFromFile(files("tradovate", "tradovate"))).toBe(true);
    expect(zoneFromFile(files("tradovate", "mapped"))).toBe(false);
    expect(zoneFromFile(files("mapped"))).toBe(false);
    expect(zoneFromFile(files())).toBe(false);
  });
});
