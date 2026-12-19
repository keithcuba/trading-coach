/**
 * Share links (spec §8.7): a private, revocable link to one report.
 *
 * The token is 32 random bytes, base64url (43 characters), shown to the trader
 * once. Only its SHA-256 is stored (share_links.token_hash), so a database
 * leak doesn't hand out working links. Unknown and revoked tokens look the
 * same to the visitor: not found.
 */
import { createHash, randomBytes } from "node:crypto";
import { and, desc, eq, isNull } from "drizzle-orm";
import type { Db } from "@/db";
import { reports, shareLinks, type Report } from "@/db/schema";
import { findOwnReport, isUuid } from "@/lib/reports";

const TOKEN_RE = /^[A-Za-z0-9_-]{43}$/;

export function newShareToken(): string {
  return randomBytes(32).toString("base64url");
}

export function isShareToken(token: string): boolean {
  return TOKEN_RE.test(token);
}

/** SHA-256 of the token's UTF-8 text (32 bytes), as stored in share_links.token_hash. */
export function hashShareToken(token: string): Buffer {
  return createHash("sha256").update(token, "utf8").digest();
}

export type ShareLinkInfo = { id: string; createdAt: Date };

/** Create a link to one of the trader's own ready reports. Returns the token (shown once) or null. */
export async function createShareLink(
  db: Db,
  traderId: string,
  reportId: string,
): Promise<{ id: string; token: string } | null> {
  const report = await findOwnReport(db, traderId, reportId);
  if (!report || report.status !== "ready") return null;
  const token = newShareToken();
  const [row] = await db
    .insert(shareLinks)
    .values({ reportId: report.id, tokenHash: hashShareToken(token) })
    .returning({ id: shareLinks.id });
  return { id: row.id, token };
}

/** Revoke one of the trader's links. True when a live link of theirs was revoked. */
export async function revokeShareLink(db: Db, traderId: string, linkId: string): Promise<boolean> {
  if (!isUuid(linkId)) return false;
  const { rowCount } = await db.$client.query(
    `UPDATE share_links s SET revoked_at = now()
       FROM reports r
      WHERE s.id = $1 AND s.report_id = r.id AND r.trader_id = $2 AND s.revoked_at IS NULL`,
    [linkId.toLowerCase(), traderId],
  );
  return (rowCount ?? 0) > 0;
}

/** The trader's live links for one of their reports, newest first. */
export async function listShareLinks(db: Db, traderId: string, reportId: string): Promise<ShareLinkInfo[]> {
  if (!isUuid(reportId)) return [];
  return db
    .select({ id: shareLinks.id, createdAt: shareLinks.createdAt })
    .from(shareLinks)
    .innerJoin(reports, eq(reports.id, shareLinks.reportId))
    .where(and(eq(shareLinks.reportId, reportId.toLowerCase()), eq(reports.traderId, traderId), isNull(shareLinks.revokedAt)))
    .orderBy(desc(shareLinks.createdAt));
}

/** The report behind a live token, or null for a malformed, unknown or revoked one. */
export async function findSharedReport(db: Db, token: string): Promise<Report | null> {
  if (!isShareToken(token)) return null;
  const [row] = await db
    .select({ report: reports })
    .from(shareLinks)
    .innerJoin(reports, eq(reports.id, shareLinks.reportId))
    .where(and(eq(shareLinks.tokenHash, hashShareToken(token)), isNull(shareLinks.revokedAt)));
  return row?.report ?? null;
}
