import type { Db } from "@/db";
import { fills, type Fill } from "@/db/schema";
import { decryptJson, encryptJson, type KeyWrapper } from "./crypto";

export interface NewFill {
  uploadId: string;
  accountId: string;
  /** The parsed fill. Stored only as an encrypted envelope. */
  payload: unknown;
  fingerprint: string;
  fillId?: string | null;
}

export async function insertFill(db: Db, wrapper: KeyWrapper, fill: NewFill): Promise<Fill> {
  const [row] = await db
    .insert(fills)
    .values({
      uploadId: fill.uploadId,
      accountId: fill.accountId,
      payloadEnc: await encryptJson(fill.payload, wrapper),
      fingerprint: fill.fingerprint,
      fillId: fill.fillId ?? null,
    })
    .returning();
  return row;
}

export async function readFillPayload<T = unknown>(fill: Pick<Fill, "payloadEnc">, wrapper: KeyWrapper): Promise<T> {
  return decryptJson<T>(fill.payloadEnc, wrapper);
}
