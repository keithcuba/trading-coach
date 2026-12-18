import { describe, expect, it } from "vitest";
import vectors from "./crypto.vectors.json";
import {
  ENVELOPE_VERSION,
  KmsKeyWrapper,
  LocalKeyWrapper,
  decrypt,
  decryptJson,
  encrypt,
  encryptJson,
  keyWrapperFromEnv,
  sealEnvelope,
} from "./crypto";

const hex = (s: string) => Buffer.from(s, "hex");
const kek = Buffer.alloc(32, 7);

describe("envelope known-answer vectors", () => {
  for (const v of vectors.valid) {
    it(`reproduces: ${v.name}`, () => {
      const wrapper = LocalKeyWrapper.fromBase64(v.kek_b64);
      const wrappedKey = wrapper.wrapWithNonce(hex(v.dek), hex(v.wrap_nonce));
      const envelope = sealEnvelope({
        wrapperId: wrapper.id,
        wrappedKey,
        dataKey: hex(v.dek),
        nonce: hex(v.nonce),
        plaintext: hex(v.plaintext),
      });
      expect(envelope.toString("hex")).toBe(v.envelope);
    });

    it(`decrypts: ${v.name}`, async () => {
      const wrapper = LocalKeyWrapper.fromBase64(v.kek_b64);
      const plaintext = await decrypt(hex(v.envelope), wrapper);
      expect(plaintext.toString("hex")).toBe(v.plaintext);
    });
  }

  for (const v of vectors.invalid) {
    it(`rejects: ${v.reason}`, async () => {
      const wrapper = LocalKeyWrapper.fromBase64(v.kek_b64);
      await expect(decrypt(hex(v.envelope), wrapper)).rejects.toThrow();
    });
  }
});

describe("encrypt / decrypt", () => {
  const wrapper = new LocalKeyWrapper(kek);

  it("round-trips bytes and JSON", async () => {
    const bytes = Buffer.from("plain bytes \u00e9");
    expect(await decrypt(await encrypt(bytes, wrapper), wrapper)).toEqual(bytes);

    const obj = { price: "5012.25", qty: 2, nested: { ok: true } };
    expect(await decryptJson(await encryptJson(obj, wrapper), wrapper)).toEqual(obj);
  });

  it("writes the documented header", async () => {
    const env = await encrypt(Buffer.from("x"), wrapper);
    expect(env[0]).toBe(ENVELOPE_VERSION);
    expect(env[1]).toBe(0x01);
    expect(env.readUInt16BE(2)).toBe(60);
    expect(env.length).toBe(4 + 60 + 12 + 1 + 16);
  });

  it("uses a fresh data key and nonce per record", async () => {
    const a = await encrypt(Buffer.from("same"), wrapper);
    const b = await encrypt(Buffer.from("same"), wrapper);
    expect(a.equals(b)).toBe(false);
    expect(a.subarray(4, 64).equals(b.subarray(4, 64))).toBe(false);
  });

  it("detects tampering anywhere in the envelope", async () => {
    const env = await encrypt(Buffer.from("tamper me please"), wrapper);
    for (let i = 0; i < env.length; i++) {
      const bad = Buffer.from(env);
      bad[i] ^= 0x80;
      await expect(decrypt(bad, wrapper), `byte ${i}`).rejects.toThrow();
    }
  });

  it("fails with the wrong master key", async () => {
    const env = await encrypt(Buffer.from("secret"), wrapper);
    await expect(decrypt(env, new LocalKeyWrapper(Buffer.alloc(32, 8)))).rejects.toThrow();
  });
});

describe("key wrappers", () => {
  it("requires a 32-byte master key", () => {
    expect(() => new LocalKeyWrapper(Buffer.alloc(16))).toThrow(/32 bytes/);
    expect(() => LocalKeyWrapper.fromBase64("c2hvcnQ=")).toThrow(/32 bytes/);
  });

  it("reads the master key from the environment", () => {
    const b64 = kek.toString("base64");
    expect(keyWrapperFromEnv({ ENCRYPTION_MASTER_KEY: b64 })).toBeInstanceOf(LocalKeyWrapper);
    expect(() => keyWrapperFromEnv({})).toThrow(/ENCRYPTION_MASTER_KEY/);
  });

  it("KMS wrapper is a stub that fails closed", async () => {
    const kms = new KmsKeyWrapper("arn:example");
    expect(kms.id).toBe(0x02);
    await expect(kms.wrap(Buffer.alloc(32))).rejects.toThrow(/not implemented/);
    await expect(kms.unwrap(Buffer.alloc(60))).rejects.toThrow(/not implemented/);
  });

  it("refuses an envelope sealed by a different wrapper", async () => {
    const env = Buffer.from(vectors.valid[1].envelope, "hex");
    env[1] = 0x02;
    await expect(decrypt(env, new LocalKeyWrapper(kek))).rejects.toThrow(/wrapper/);
  });
});
