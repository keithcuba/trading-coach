import type { Db } from "@/db";
import { fills, type Fill } from "@/db/schema";
import { decryptJson, encryptJson, type KeyWrapper } from "./crypto";

export interface NewFill {
  /** The owning trader. The upload and the account must be theirs (composite foreign keys). */
  traderId: string;
  uploadId: string;
  accountId: string;
  /** The parsed fill. Stored only as an envelope with context "fills:<trader_id>". */
  payload: unknown;
  /** Keyed fingerprint, see lib/fingerprint.ts. */
  fingerprint: string;
  fillId?: string | null;
}

export async function insertFill(db: Db, wrapper: KeyWrapper, fill: NewFill): Promise<Fill> {
  const [row] = await db
    .insert(fills)
    .values({
      traderId: fill.traderId,
      uploadId: fill.uploadId,
      accountId: fill.accountId,
      payloadEnc: await encryptJson(fill.payload, wrapper, { table: "fills", traderId: fill.traderId }),
      fingerprint: fill.fingerprint,
      fillId: fill.fillId ?? null,
    })
    .returning();
  return row;
}

export async function readFillPayload<T = unknown>(
  fill: Pick<Fill, "payloadEnc" | "traderId">,
  wrapper: KeyWrapper,
): Promise<T> {
  return decryptJson<T>(fill.payloadEnc, wrapper, { table: "fills", traderId: fill.traderId });
}
