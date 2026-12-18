import { describe, expect, it } from "vitest";
import { formatCommission, parseAccountForm } from "./accounts";

function form(fields: Record<string, string>): FormData {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) fd.set(k, v);
  return fd;
}

const base = { externalName: "APEX-EVAL-1", kind: "eval", commissionPerSide: "0.35", drawdownLimit: "", drawdownType: "" };

describe("parseAccountForm", () => {
  it("accepts an eval account with a $2,000 EOD limit", () => {
    const r = parseAccountForm(form({ ...base, drawdownLimit: "$2,000", drawdownType: "eod" }));
    expect(r).toEqual({
      ok: true,
      data: { externalName: "APEX-EVAL-1", kind: "eval", commissionPerSide: "0.35", drawdownLimit: "2000", drawdownType: "eod" },
    });
  });

  it("treats blank drawdown fields as none and trims the name", () => {
    const r = parseAccountForm(form({ ...base, externalName: "  TV-SIM  ", kind: "sim" }));
    expect(r.ok && r.data).toEqual({
      externalName: "TV-SIM",
      kind: "sim",
      commissionPerSide: "0.35",
      drawdownLimit: null,
      drawdownType: null,
    });
  });

  it("accepts intraday trailing drawdown and four-decimal commissions", () => {
    const r = parseAccountForm(form({ ...base, commissionPerSide: "0.395", drawdownLimit: "2500.50", drawdownType: "intraday_trailing" }));
    expect(r.ok).toBe(true);
  });

  const bad: [string, Record<string, string>, string][] = [
    ["empty name", { externalName: "   " }, "externalName"],
    ["overlong name", { externalName: "x".repeat(101) }, "externalName"],
    ["unknown kind", { kind: "funded-ish" }, "kind"],
    ["missing commission", { commissionPerSide: "" }, "commissionPerSide"],
    ["negative commission", { commissionPerSide: "-0.35" }, "commissionPerSide"],
    ["too many commission decimals", { commissionPerSide: "0.12345" }, "commissionPerSide"],
    ["non-numeric commission", { commissionPerSide: "abc" }, "commissionPerSide"],
    ["exponent commission", { commissionPerSide: "1e3" }, "commissionPerSide"],
    ["zero drawdown limit", { drawdownLimit: "0", drawdownType: "eod" }, "drawdownLimit"],
    ["fractional cents", { drawdownLimit: "2000.005", drawdownType: "eod" }, "drawdownLimit"],
    ["unknown drawdown type", { drawdownLimit: "2000", drawdownType: "weekly" }, "drawdownType"],
    ["limit without type", { drawdownLimit: "2000" }, "drawdownType"],
    ["type without limit", { drawdownType: "eod" }, "drawdownLimit"],
  ];
  for (const [name, fields, field] of bad) {
    it(`rejects ${name}`, () => {
      const r = parseAccountForm(form({ ...base, ...fields }));
      expect(r.ok).toBe(false);
      if (!r.ok) expect(Object.keys(r.errors)).toContain(field);
    });
  }
});

describe("formatCommission", () => {
  it("drops numeric zero padding but keeps cents", () => {
    expect(formatCommission("0.3500")).toBe("0.35");
    expect(formatCommission("0.3950")).toBe("0.395");
    expect(formatCommission("1.0000")).toBe("1.00");
  });
});
