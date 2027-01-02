import { readFile } from "node:fs/promises";
import { PGlite } from "@electric-sql/pglite";
import { applyMigrations } from "./schema.mjs";

// This engine is in memory. The check has no network client or production credentials.
const fixtures = [
  "free_budget.sql", "round_activation.sql", "quality_round.sql", "queue_retention.sql",
  "rollback_draft.sql", "rollback_publish.sql",
  "operational_readiness.sql",
];
const db = new PGlite();
try {
  await applyMigrations(db, file => console.log(`${file} passed`));
  for (const file of fixtures) {
    const sql = await readFile(new URL("../" + file, import.meta.url), "utf8");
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
