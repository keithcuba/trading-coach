import { describe, expect, it } from "vitest";
import { DEFAULT_AFTER_SIGN_IN, safeRedirectPath } from "./redirect";

describe("safeRedirectPath", () => {
  it("keeps same-site paths", () => {
    expect(safeRedirectPath("/settings/profile")).toBe("/settings/profile");
    expect(safeRedirectPath("/settings/accounts?x=1#a")).toBe("/settings/accounts?x=1#a");
  });

  it("falls back for anything that could leave the site", () => {
    for (const bad of [
      undefined,
      null,
      "",
      "settings",
      "https://evil.example/",
      "//evil.example/",
      "/\\evil.example",
      "/\t/evil.example",
      "javascript:alert(1)",
      "/sign-in",
      "/sign-in/factor-one",
      "/" + "a".repeat(600),
    ]) {
      expect(safeRedirectPath(bad), String(bad)).toBe(DEFAULT_AFTER_SIGN_IN);
    }
  });
});
