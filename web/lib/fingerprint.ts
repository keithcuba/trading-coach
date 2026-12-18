/**
 * Keyed fill fingerprints for fills.fingerprint (docs/worker-contract.md).
 *
 * fingerprint = lowercase hex HMAC-SHA256(key = FINGERPRINT_KEY, message =
 * UTF-8 of coach_engine.ingest.fill_fingerprint(fill)). The engine's value is
 * an unkeyed sha256 of low-entropy fields (account, symbol, side, qty, price,
 * time), which anyone with the database could brute-force; the key stops that.
 * The worker computes these; the web app needs this only if it ever writes fills.
 */
import { createHmac } from "node:crypto";

const KEY_LEN = 32;

export function fingerprintKeyFromEnv(env: Record<string, string | undefined> = process.env): Buffer {
  const b64 = env.FINGERPRINT_KEY;
  if (!b64) throw new Error("FINGERPRINT_KEY is not set (base64 of 32 random bytes)");
  const key = Buffer.from(b64, "base64");
  if (key.length !== KEY_LEN) throw new Error("FINGERPRINT_KEY must be 32 bytes");
  return key;
}

/** HMAC the engine's fill_fingerprint (a 64-char hex sha256) with the server key. */
export function keyedFingerprint(engineFingerprint: string, key: Buffer): string {
  if (key.length !== KEY_LEN) throw new Error("fingerprint key must be 32 bytes");
  return createHmac("sha256", key).update(engineFingerprint, "utf8").digest("hex");
}
