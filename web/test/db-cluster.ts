import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";

const script = path.join(import.meta.dirname, "..", "scripts", "test-db.sh");
const dataDir = () => path.join(process.env.TEST_PG_DIR ?? "/tmp/tc-web-pg", "data");

/** True when the throwaway cluster is already running (someone else owns it). */
export function clusterRunning(): boolean {
  return existsSync(path.join(dataDir(), "postmaster.pid"));
}

/** Start the throwaway cluster if needed, recreate `db`, return its URL. */
export function startTestDb(db: string): string {
  return execFileSync(script, ["start", db], { encoding: "utf8" }).trim();
}

export function stopTestDb(): void {
  execFileSync(script, ["stop"], { stdio: "inherit" });
}
