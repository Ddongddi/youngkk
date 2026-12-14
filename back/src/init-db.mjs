import { openDb, DB_PATH } from "./db.mjs";

const db = openDb();
const sources = db.prepare("SELECT COUNT(*) AS count FROM sources").get().count;
console.log(`DB ready: ${DB_PATH}`);
console.log(`sources: ${sources}`);
console.log(`articles: ${db.prepare("SELECT COUNT(*) AS count FROM articles").get().count}`);
db.close();
