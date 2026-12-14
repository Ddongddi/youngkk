import { openDb } from "./db.mjs";
import { refreshNews } from "./collector.mjs";

const db = openDb();
try {
  const result = await refreshNews(db);
  console.log(JSON.stringify(result, null, 2));
} catch (error) {
  console.error(error);
  process.exitCode = 1;
} finally {
  db.close();
}
