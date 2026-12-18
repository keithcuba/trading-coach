import { describe, expect, it } from "vitest";
import { fingerprintKeyFromEnv, keyedFingerprint } from "./fingerprint";

// Known answer, computed with Python: hmac.new(bytes(range(32)), fp.encode(), sha256).hexdigest().
// The same vector is in docs/worker-contract.md so the worker can test against it.
const KEY = Buffer.from(Array.from({ length: 32 }, (_, i) => i));
const ENGINE_FP = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08";
const EXPECTED = "899b80d4f5dd4f7e0febf0715dc7716176c274cf655704989002030cd3ea01cb";

describe("keyed fingerprints", () => {
  it("matches the documented HMAC-SHA256 vector", () => {
    expect(keyedFingerprint(ENGINE_FP, KEY)).toBe(EXPECTED);
  });

  it("depends on the key", () => {
    expect(keyedFingerprint(ENGINE_FP, Buffer.alloc(32, 1))).not.toBe(EXPECTED);
  });

  it("reads a 32-byte key from FINGERPRINT_KEY", () => {
    expect(fingerprintKeyFromEnv({ FINGERPRINT_KEY: KEY.toString("base64") })).toEqual(KEY);
    expect(() => fingerprintKeyFromEnv({})).toThrow(/FINGERPRINT_KEY/);
    expect(() => fingerprintKeyFromEnv({ FINGERPRINT_KEY: "c2hvcnQ=" })).toThrow(/32 bytes/);
  });
});
