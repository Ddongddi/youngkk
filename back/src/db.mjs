import fs from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { DATA_DIR, DB_PATH, RSS_SOURCES } from "./config.mjs";

function schemaSql() {
  const local = new URL("./schema.sql", import.meta.url);
  return fs.readFileSync(local, "utf8");
}

export function openDb(options = {}) {
  const dbPath = options.dbPath || DB_PATH;
  if (dbPath !== ":memory:") {
    fs.mkdirSync(path.dirname(dbPath), { recursive: true });
  }
  const db = new DatabaseSync(dbPath);
  db.exec("PRAGMA journal_mode = WAL");
  db.exec("PRAGMA synchronous = NORMAL");
  db.exec("PRAGMA foreign_keys = ON");
  db.exec("PRAGMA busy_timeout = 5000");
  db.exec(schemaSql());
  const version = db.prepare("SELECT MAX(version) AS version FROM schema_migrations").get();
  if (!version?.version) {
    db.prepare("INSERT INTO schema_migrations(version, applied_at) VALUES (1, ?)").run(new Date().toISOString());
  }
  seedSources(db);
  return db;
}

export function seedSources(db, sources = RSS_SOURCES) {
  const statement = db.prepare(`
    INSERT INTO sources(id, name, url, kind)
    VALUES (?, ?, ?, ?)
    ON CONFLICT(id) DO UPDATE SET
      name = excluded.name,
      url = excluded.url,
      kind = excluded.kind
  `);
  for (const source of sources) {
    statement.run(source.id, source.name, source.url, source.kind);
  }
}

export function withTransaction(db, fn) {
  db.exec("BEGIN IMMEDIATE");
  try {
    const result = fn();
    db.exec("COMMIT");
    return result;
  } catch (error) {
    try {
      db.exec("ROLLBACK");
    } catch {
      // ignore rollback error
    }
    throw error;
  }
}

export function tableCount(db, table) {
  return db.prepare(`SELECT COUNT(*) AS count FROM ${table}`).get().count;
}

export { DB_PATH, DATA_DIR };
