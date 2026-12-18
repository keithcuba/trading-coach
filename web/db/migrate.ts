import path from "node:path";
import { migrate } from "drizzle-orm/node-postgres/migrator";
import { createDb } from "./index";

export const migrationsFolder = path.join(import.meta.dirname, "..", "drizzle");

/** Apply the committed migrations in web/drizzle to the database at `url`. */
export async function migrateDatabase(url: string): Promise<void> {
  const { db, close } = createDb(url);
  try {
    await migrate(db, { migrationsFolder });
  } finally {
    await close();
  }
}
