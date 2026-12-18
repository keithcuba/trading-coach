import type { TestProject } from "vitest/node";
import { migrateDatabase } from "../db/migrate";
import { clusterRunning, startTestDb, stopTestDb } from "./db-cluster";

declare module "vitest" {
  export interface ProvidedContext {
    databaseUrl: string;
  }
}

// Vitest global setup: a fresh, migrated database in a throwaway cluster.
// Set TEST_DATABASE_URL to use an existing (disposable!) database instead.
export default async function setup(project: TestProject) {
  let url = process.env.TEST_DATABASE_URL;
  let ownsCluster = false;
  if (!url) {
    ownsCluster = !clusterRunning();
    url = startTestDb("tc_vitest");
  }
  await migrateDatabase(url);
  project.provide("databaseUrl", url);

  return () => {
    if (ownsCluster) stopTestDb();
  };
}
