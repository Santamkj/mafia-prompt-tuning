import { readFile, readdir } from "node:fs/promises";

export async function applyMigrations(db, report = () => {}) {
  const directory = new URL("../../sql/", import.meta.url);
  const files = (await readdir(directory)).filter(file => /^\d{3}-.*\.sql$/.test(file)).sort();
  for (const [index, file] of files.entries()) {
    if (!file.startsWith(String(index + 1).padStart(3, "0") + "-")) {
      throw new Error("A sequential private queue migration is missing.");
    }
    const sql = await readFile(new URL(file, directory), "utf8");
    try {
      await db.exec(sql);
    } catch (error) {
      throw new Error(`${file}: ${error.message}`);
    }
    report(file);
  }
}
