import { drizzle, type NodePgDatabase } from "drizzle-orm/node-postgres";
import { Pool } from "pg";
import * as schema from "./schema";

export type Db = NodePgDatabase<typeof schema> & { $client: Pool };

export function createDb(url: string): { db: Db; close: () => Promise<void> } {
  const pool = new Pool({ connectionString: url, max: 5 });
  // An idle client dropped by the server (restart, failover) must not crash
  // the process; the pool replaces it on the next checkout.
  pool.on("error", (err) => console.error("postgres pool: idle client error:", err.message));
  const db = drizzle(pool, { schema }) as Db;
  return { db, close: () => pool.end() };
}

const globalForDb = globalThis as unknown as { __tcDb?: Db };

/** The app's shared connection pool, from DATABASE_URL. */
export function getDb(): Db {
  if (!globalForDb.__tcDb) {
    const url = process.env.DATABASE_URL;
    if (!url) throw new Error("DATABASE_URL is not set");
    globalForDb.__tcDb = createDb(url).db;
  }
  return globalForDb.__tcDb;
}
