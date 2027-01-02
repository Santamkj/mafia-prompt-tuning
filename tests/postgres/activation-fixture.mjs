import { createInterface } from "node:readline";
import { PGlite } from "@electric-sql/pglite";
import { applyMigrations } from "./schema.mjs";

// Synthetic in-memory data only. SQL never leaves this test process.
const db = new PGlite();
const announce = result => console.log(JSON.stringify(result));
try {
  await applyMigrations(db);
  await db.exec(`
    CREATE ROLE fixture_session_activation;
    GRANT USAGE ON SCHEMA mafia_queue TO fixture_session_activation;
    GRANT EXECUTE ON FUNCTION mafia_queue.read_bound_publication(uuid),
        mafia_queue.confirm_bound_publication(uuid,text,text,text,text) TO fixture_session_activation;
  `);
  announce({ status: "ready" });
  for await (const line of createInterface({ input: process.stdin })) {
    const request = JSON.parse(line);
    try {
      switch (request.operation) {
        case "begin":
          await db.exec("BEGIN; SET LOCAL ROLE fixture_session_activation");
          announce({ status: "ok" });
          break;
        case "commit":
          await db.exec("COMMIT");
          announce({ status: "ok" });
          break;
        case "rollback":
          await db.exec("ROLLBACK");
          announce({ status: "ok" });
          break;
        case "query": {
          const result = await db.query(request.sql, request.params);
          announce({ rows: result.rows.map(row => result.fields.map(field => row[field.name])) });
          break;
        }
        default:
          throw new Error("Unknown fixture command.");
      }
    } catch (error) {
      announce({ error: error.message });
    }
  }
} finally {
  await db.close();
}
