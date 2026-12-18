import { describe, expect, it } from "vitest";
import { isTimeZone, parseProfileForm, timeZoneOptions } from "./profile";

function form(fields: Record<string, string>): FormData {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) fd.set(k, v);
  return fd;
}

describe("parseProfileForm", () => {
  it("accepts a time zone, platform and default commission", () => {
    expect(parseProfileForm(form({ tz: "America/Chicago", platform: "tradovate", defaultCommissionPerSide: "$0.395" }))).toEqual({
      ok: true,
      data: { tz: "America/Chicago", platform: "tradovate", defaultCommissionPerSide: "0.395" },
    });
  });

  it("treats a blank platform and commission as not set", () => {
    expect(parseProfileForm(form({ tz: "America/New_York", platform: "", defaultCommissionPerSide: " " }))).toEqual({
      ok: true,
      data: { tz: "America/New_York", platform: null, defaultCommissionPerSide: null },
    });
  });

  for (const [name, fields, field] of [
    ["unknown time zone", { tz: "Mars/Olympus" }, "tz"],
    ["missing time zone", { tz: "" }, "tz"],
    ["unknown platform", { platform: "metatrader" }, "platform"],
    ["negative commission", { defaultCommissionPerSide: "-1" }, "defaultCommissionPerSide"],
    ["exponent commission", { defaultCommissionPerSide: "1e2" }, "defaultCommissionPerSide"],
  ] as const) {
    it(`rejects ${name}`, () => {
      const r = parseProfileForm(form({ tz: "America/New_York", platform: "", defaultCommissionPerSide: "", ...fields }));
      expect(r.ok).toBe(false);
      if (!r.ok) expect(Object.keys(r.errors)).toContain(field);
    });
  }
});

describe("time zones", () => {
  it("knows IANA names and lists US zones first", () => {
    expect(isTimeZone("America/New_York")).toBe(true);
    expect(isTimeZone("Europe/London")).toBe(true);
    expect(isTimeZone("EST; DROP")).toBe(false);
    const opts = timeZoneOptions();
    expect(opts[0]).toBe("America/New_York");
    expect(new Set(opts).size).toBe(opts.length);
    expect(opts).toContain("Asia/Tokyo");
  });
});
