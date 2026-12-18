/**
 * AES-256-GCM envelope encryption for fills and engine results.
 *
 * The byte format is a contract with the Python worker and is defined in
 * docs/encryption-format.md. Known-answer vectors: lib/crypto.vectors.json.
 */
import { createCipheriv, createDecipheriv, randomBytes } from "node:crypto";

export const ENVELOPE_VERSION = 0x01;
export const WRAPPER_LOCAL = 0x01;
export const WRAPPER_KMS = 0x02;

const KEY_LEN = 32;
const NONCE_LEN = 12;
const TAG_LEN = 16;
const HEADER_FIXED = 4; // version, wrapper id, uint16 wrapped-key length
const DEK_WRAP_AAD = Buffer.from("tc-dek-v1", "ascii");

/** Wraps and unwraps per-record data keys with a master key that never leaves it. */
export interface KeyWrapper {
  /** The envelope's wrapper_id byte. */
  readonly id: number;
  wrap(dataKey: Buffer): Promise<Buffer>;
  unwrap(wrappedKey: Buffer): Promise<Buffer>;
}

function gcmEncrypt(key: Buffer, nonce: Buffer, plaintext: Uint8Array, aad: Buffer): Buffer {
  const cipher = createCipheriv("aes-256-gcm", key, nonce, { authTagLength: TAG_LEN });
  cipher.setAAD(aad);
  return Buffer.concat([cipher.update(plaintext), cipher.final(), cipher.getAuthTag()]);
}

function gcmDecrypt(key: Buffer, nonce: Buffer, sealed: Buffer, aad: Buffer): Buffer {
  if (sealed.length < TAG_LEN) throw new Error("ciphertext too short");
  const decipher = createDecipheriv("aes-256-gcm", key, nonce, { authTagLength: TAG_LEN });
  decipher.setAAD(aad);
  decipher.setAuthTag(sealed.subarray(sealed.length - TAG_LEN));
  return Buffer.concat([decipher.update(sealed.subarray(0, sealed.length - TAG_LEN)), decipher.final()]);
}

/** Dev/test wrapper: the master key comes from ENCRYPTION_MASTER_KEY (base64, 32 bytes). */
export class LocalKeyWrapper implements KeyWrapper {
  readonly id = WRAPPER_LOCAL;
  readonly #kek: Buffer;

  constructor(masterKey: Buffer) {
    if (masterKey.length !== KEY_LEN) throw new Error("master key must be 32 bytes");
    this.#kek = Buffer.from(masterKey);
  }

  static fromBase64(b64: string): LocalKeyWrapper {
    return new LocalKeyWrapper(Buffer.from(b64, "base64"));
  }

  /** Deterministic wrap for known-answer tests. Production code uses wrap(). */
  wrapWithNonce(dataKey: Buffer, nonce: Buffer): Buffer {
    if (dataKey.length !== KEY_LEN) throw new Error("data key must be 32 bytes");
    if (nonce.length !== NONCE_LEN) throw new Error("nonce must be 12 bytes");
    return Buffer.concat([nonce, gcmEncrypt(this.#kek, nonce, dataKey, DEK_WRAP_AAD)]);
  }

  async wrap(dataKey: Buffer): Promise<Buffer> {
    return this.wrapWithNonce(dataKey, randomBytes(NONCE_LEN));
  }

  async unwrap(wrappedKey: Buffer): Promise<Buffer> {
    if (wrappedKey.length !== NONCE_LEN + KEY_LEN + TAG_LEN) throw new Error("bad wrapped key length");
    return gcmDecrypt(this.#kek, wrappedKey.subarray(0, NONCE_LEN), wrappedKey.subarray(NONCE_LEN), DEK_WRAP_AAD);
  }
}

/**
 * Production wrapper backed by a KMS key (wrapper id 0x02). Not implemented
 * yet: it fails closed so nothing is ever stored under a fake KMS wrap.
 */
export class KmsKeyWrapper implements KeyWrapper {
  readonly id = WRAPPER_KMS;
  constructor(readonly keyId: string) {}

  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  async wrap(_dataKey: Buffer): Promise<Buffer> {
    throw new Error(`KMS key wrapping is not implemented (key ${this.keyId})`);
  }

  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  async unwrap(_wrappedKey: Buffer): Promise<Buffer> {
    throw new Error(`KMS key unwrapping is not implemented (key ${this.keyId})`);
  }
}

/** The configured key wrapper. Today only the env master key is supported. */
export function keyWrapperFromEnv(env: Record<string, string | undefined> = process.env): KeyWrapper {
  const b64 = env.ENCRYPTION_MASTER_KEY;
  if (!b64) throw new Error("ENCRYPTION_MASTER_KEY is not set (base64 of 32 random bytes)");
  return LocalKeyWrapper.fromBase64(b64);
}

/** Assemble an envelope from explicit parts. Exposed for known-answer tests. */
export function sealEnvelope(parts: {
  wrapperId: number;
  wrappedKey: Buffer;
  dataKey: Buffer;
  nonce: Buffer;
  plaintext: Uint8Array;
}): Buffer {
  const { wrapperId, wrappedKey, dataKey, nonce, plaintext } = parts;
  if (dataKey.length !== KEY_LEN) throw new Error("data key must be 32 bytes");
  if (nonce.length !== NONCE_LEN) throw new Error("nonce must be 12 bytes");
  if (wrappedKey.length > 0xffff) throw new Error("wrapped key too long");
  const header = Buffer.alloc(HEADER_FIXED);
  header[0] = ENVELOPE_VERSION;
  header[1] = wrapperId;
  header.writeUInt16BE(wrappedKey.length, 2);
  const aad = Buffer.concat([header, wrappedKey]);
  return Buffer.concat([aad, nonce, gcmEncrypt(dataKey, nonce, plaintext, aad)]);
}

export async function encrypt(plaintext: Uint8Array, wrapper: KeyWrapper): Promise<Buffer> {
  const dataKey = randomBytes(KEY_LEN);
  try {
    const wrappedKey = await wrapper.wrap(dataKey);
    return sealEnvelope({ wrapperId: wrapper.id, wrappedKey, dataKey, nonce: randomBytes(NONCE_LEN), plaintext });
  } finally {
    dataKey.fill(0);
  }
}

export async function decrypt(envelope: Buffer, wrapper: KeyWrapper): Promise<Buffer> {
  if (envelope.length < HEADER_FIXED) throw new Error("envelope too short");
  if (envelope[0] !== ENVELOPE_VERSION) throw new Error(`unsupported envelope version ${envelope[0]}`);
  if (envelope[1] !== wrapper.id) throw new Error(`envelope wrapper ${envelope[1]} does not match key wrapper ${wrapper.id}`);
  const wrappedLen = envelope.readUInt16BE(2);
  const headerEnd = HEADER_FIXED + wrappedLen;
  if (envelope.length < headerEnd + NONCE_LEN + TAG_LEN) throw new Error("envelope too short");

  const dataKey = await wrapper.unwrap(envelope.subarray(HEADER_FIXED, headerEnd));
  try {
    if (dataKey.length !== KEY_LEN) throw new Error("bad data key");
    const aad = envelope.subarray(0, headerEnd);
    const nonce = envelope.subarray(headerEnd, headerEnd + NONCE_LEN);
    return gcmDecrypt(dataKey, nonce, envelope.subarray(headerEnd + NONCE_LEN), aad);
  } finally {
    dataKey.fill(0);
  }
}

export async function encryptJson(value: unknown, wrapper: KeyWrapper): Promise<Buffer> {
  return encrypt(Buffer.from(JSON.stringify(value), "utf8"), wrapper);
}

export async function decryptJson<T = unknown>(envelope: Buffer, wrapper: KeyWrapper): Promise<T> {
  return JSON.parse((await decrypt(envelope, wrapper)).toString("utf8")) as T;
}
