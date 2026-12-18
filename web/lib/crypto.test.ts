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
  type EnvelopeContext,
} from "./crypto";

const hex = (s: string) => Buffer.from(s, "hex");
const kek = Buffer.alloc(32, 7);
const ctxOf = (v: { table: string; trader_id: string }): EnvelopeContext => ({ table: v.table, traderId: v.trader_id });
const ctx: EnvelopeContext = { table: "fills", traderId: "0b7e4c2a-1f3d-4e5a-8b6c-9d0e1f2a3b4c" };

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
        context: ctxOf(v),
      });
      expect(envelope.toString("hex")).toBe(v.envelope);
    });

    it(`decrypts: ${v.name}`, async () => {
      const wrapper = LocalKeyWrapper.fromBase64(v.kek_b64);
      const plaintext = await decrypt(hex(v.envelope), wrapper, ctxOf(v));
      expect(plaintext.toString("hex")).toBe(v.plaintext);
    });
  }

  for (const v of vectors.invalid) {
    it(`rejects: ${v.reason}`, async () => {
      const wrapper = LocalKeyWrapper.fromBase64(v.kek_b64);
      await expect(decrypt(hex(v.envelope), wrapper, ctxOf(v))).rejects.toThrow();
    });
  }
});

describe("encrypt / decrypt", () => {
  const wrapper = new LocalKeyWrapper(kek);

  it("round-trips bytes and JSON", async () => {
    const bytes = Buffer.from("plain bytes \u00e9");
    expect(await decrypt(await encrypt(bytes, wrapper, ctx), wrapper, ctx)).toEqual(bytes);

    const obj = { price: "5012.25", qty: 2, nested: { ok: true } };
    expect(await decryptJson(await encryptJson(obj, wrapper, ctx), wrapper, ctx)).toEqual(obj);
  });

  it("writes the documented header", async () => {
    const env = await encrypt(Buffer.from("x"), wrapper, ctx);
    expect(env[0]).toBe(ENVELOPE_VERSION);
    expect(env[1]).toBe(0x01);
    expect(env.readUInt16BE(2)).toBe(60);
    expect(env.length).toBe(4 + 60 + 12 + 1 + 16);
  });

  it("uses a fresh data key and nonce per record", async () => {
    const a = await encrypt(Buffer.from("same"), wrapper, ctx);
    const b = await encrypt(Buffer.from("same"), wrapper, ctx);
    expect(a.equals(b)).toBe(false);
    expect(a.subarray(4, 64).equals(b.subarray(4, 64))).toBe(false);
  });

  it("detects tampering anywhere in the envelope", async () => {
    const env = await encrypt(Buffer.from("tamper me please"), wrapper, ctx);
    for (let i = 0; i < env.length; i++) {
      const bad = Buffer.from(env);
      bad[i] ^= 0x80;
      await expect(decrypt(bad, wrapper, ctx), `byte ${i}`).rejects.toThrow();
    }
  });

  it("binds the envelope to its table and trader", async () => {
    const env = await encrypt(Buffer.from("mine"), wrapper, ctx);
    const otherTrader = { ...ctx, traderId: "1b7e4c2a-1f3d-4e5a-8b6c-9d0e1f2a3b4c" };
    await expect(decrypt(env, wrapper, otherTrader)).rejects.toThrow();
    await expect(decrypt(env, wrapper, { ...ctx, table: "reports" })).rejects.toThrow();
    expect((await decrypt(env, wrapper, ctx)).toString()).toBe("mine");
  });

  it("refuses a context that could be spelled two ways", async () => {
    for (const bad of [
      { ...ctx, traderId: ctx.traderId.toUpperCase() },
      { ...ctx, traderId: ctx.traderId.replaceAll("-", "") },
      { ...ctx, table: "fills:x" },
      { ...ctx, table: "" },
    ]) {
      await expect(encrypt(Buffer.from("x"), wrapper, bad)).rejects.toThrow(/context/);
    }
  });

  it("fails with the wrong master key", async () => {
    const env = await encrypt(Buffer.from("secret"), wrapper, ctx);
    await expect(decrypt(env, new LocalKeyWrapper(Buffer.alloc(32, 8)), ctx)).rejects.toThrow();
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
    await expect(decrypt(env, new LocalKeyWrapper(kek), ctx)).rejects.toThrow(/wrapper/);
  });
});
