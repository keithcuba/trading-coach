import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { CONTRACT_SPECS } from "./contract-specs";
import { parseRiskForm, previewRows, trimNumeric } from "./risk";

function form(fields: Record<string, string>): FormData {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) fd.set(k, v);
  return fd;
}

describe("parseRiskForm", () => {
  it("stores dollars and clears points, and the other way round", () => {
    expect(parseRiskForm(form({ basis: "usd", riskPerTradeUsd: "$1,200", statedStopPts: "junk", rewardR: "3R" }))).toEqual({
      ok: true,
      data: { riskPerTradeUsd: "1200", statedStopPts: null, rewardR: "3" },
    });
    expect(parseRiskForm(form({ basis: "points", riskPerTradeUsd: "200", statedStopPts: "4.25", rewardR: "1.5" }))).toEqual({
      ok: true,
      data: { riskPerTradeUsd: null, statedStopPts: "4.25", rewardR: "1.5" },
    });
  });

  it("reads .5 points", () => {
    expect(parseRiskForm(form({ basis: "points", statedStopPts: ".5" }))).toMatchObject({ ok: true, data: { statedStopPts: ".5" } });
  });

  it("takes blanks as not set", () => {
    expect(parseRiskForm(form({ basis: "usd", riskPerTradeUsd: " ", rewardR: "" }))).toEqual({
      ok: true,
      data: { riskPerTradeUsd: null, statedStopPts: null, rewardR: null },
    });
  });

  for (const [fields, field] of [
    [{ basis: "usd", riskPerTradeUsd: "0" }, "riskPerTradeUsd"],
    [{ basis: "usd", riskPerTradeUsd: "-200" }, "riskPerTradeUsd"],
    [{ basis: "points", statedStopPts: "0.00" }, "statedStopPts"],
    [{ basis: "points", statedStopPts: "1e2" }, "statedStopPts"],
    [{ basis: "usd", rewardR: "0" }, "rewardR"],
    [{ basis: "usd", rewardR: "two" }, "rewardR"],
    [{ basis: "usd", riskPerTradeUsd: "200", rewardR: "0.1" }, "rewardR"],
    [{ basis: "points", riskPerTradeUsd: "200", rewardR: "3" }, "statedStopPts"],
    [{ basis: "usd", riskPerTradeUsd: "." }, "riskPerTradeUsd"],
    [{ basis: "euros" }, "basis"],
  ] as const) {
    it(`rejects ${JSON.stringify(fields)}`, () => {
      const r = parseRiskForm(form(fields));
      expect(r.ok).toBe(false);
      if (!r.ok) expect(Object.keys(r.errors)).toEqual([field]);
    });
  }
});

describe("previewRows", () => {
  it("$200 is 4 points on 1 ES and 2 points on 2", () => {
    const rows = previewRows({ basis: "usd", amount: "200", rewardR: "2" }, "ES")!;
    expect(rows.map((r) => [r.contracts, r.stopPts, r.riskUsd, r.targetPts])).toEqual([
      [1, "4", "$200", "8"],
      [2, "2", "$200", "4"],
      [3, "1.25", "$187.50", "2.75"],
      [4, "1", "$200", "2"],
      [5, "0.75", "$187.50", "1.75"],
    ]);
  });

  it("a stop in points stays put while the dollars grow", () => {
    expect(previewRows({ basis: "points", amount: "4", rewardR: "3" }, "MES", [1, 2])).toEqual([
      { contracts: 1, stopPts: "4", riskUsd: "$20", targetPts: "12", targetUsd: "$60" },
      { contracts: 2, stopPts: "4", riskUsd: "$40", targetPts: "12", targetUsd: "$120" },
    ]);
  });

  it("needs an amount, not a target", () => {
    expect(previewRows({ basis: "usd", amount: "", rewardR: "2" }, "ES")).toBeNull();
    expect(previewRows({ basis: "usd", amount: "200", rewardR: "" }, "ES", [1])![0].targetPts).toBeNull();
  });
});

it("contract specs match the engine's", () => {
  const py = readFileSync(path.join(import.meta.dirname, "../../engine/src/coach_engine/contracts.py"), "utf8");
  const engine = Object.fromEntries(
    [...py.matchAll(/_spec\("(\w+)", "([\d.]+)", "([\d.]+)", "[\d.]+"\)/g)].map(([, root, size, value]) => [
      root,
      { tickSize: Math.round(Number(size) * 100), tickValue: Math.round(Number(value) * 100) },
    ]),
  );
  expect(Object.keys(engine).length).toBeGreaterThan(0);
  expect(CONTRACT_SPECS).toEqual(engine);
});

it("shows stored numerics without trailing zeros", () => {
  expect(["200.00", "2.50", "100", null].map(trimNumeric)).toEqual(["200", "2.5", "100", ""]);
});
