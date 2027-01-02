import { readFile } from "node:fs/promises";
import { PGlite } from "@electric-sql/pglite";

// This engine is in memory. The check has no network client or production credentials.
const migrations = [
  "001-evaluation-queue.sql",
  "002-consent-receipts.sql",
  "003-free-budget.sql",
  "004-benchmark-leases.sql",
  "005-bind-release-activation.sql",
  "006-lease-scored-round.sql",
  "007-approve-quality-candidate.sql",
  "008-read-quality-release.sql",
  "009-sweep-queue-retention.sql",
  "010-read-rollback-publication.sql",
  "011-fence-bound-rollback.sql",
  "012-operational-readiness.sql",
];
const fixtures = [
  "free_budget.sql", "round_activation.sql", "quality_round.sql", "queue_retention.sql",
  "rollback_draft.sql", "rollback_publish.sql",
  "operational_readiness.sql",
];
const db = new PGlite();
try {
  for (const file of [
    ...migrations.map(name => "../../sql/" + name),
    ...fixtures.map(name => "../" + name),
  ]) {
    const sql = await readFile(new URL(file, import.meta.url), "utf8");
    try {
      await db.exec(sql);
    } catch (error) {
      throw new Error(`${file}: ${error.message}`);
    }
    console.log(`${file} passed`);
  }
} finally {
  await db.close();
}
