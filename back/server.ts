import { openDb } from "./src/db.mjs";
import { createApp } from "./src/api.mjs";
import { refreshNews } from "./src/collector.mjs";
import { PORT, REFRESH_INTERVAL_MS, REFRESH_INTERVAL_MINUTES } from "./src/config.mjs";

const db = openDb();
const app = createApp(db);
const server = app.listen(PORT, () => {
  console.log(`SBS News Trend API: http://localhost:${PORT}`);
  console.log(`SQLite: ${db.prepare("PRAGMA database_list").get()?.file || "unknown"}`);
  console.log(`Collector interval: ${REFRESH_INTERVAL_MINUTES} minutes`);
});

let stopped = false;
async function collect() {
  if (stopped) return;
  try {
    const result = await refreshNews(db);
    console.log("RSS 수집 완료:", {
      checks: result.feedsChecked,
      fetched: result.fetchedItems,
      stored: result.storedItems,
      duplicates: result.duplicatesMarked,
      errors: result.errors.length
    });
  } catch (error) {
    console.error("RSS 수집 실패:", error instanceof Error ? error.message : error);
  }
}

collect();
const timer = setInterval(collect, REFRESH_INTERVAL_MS);
timer.unref();

function shutdown(signal: NodeJS.Signals) {
  if (stopped) return;
  stopped = true;
  clearInterval(timer);
  console.log(`${signal} 수신, 서버 종료`);
  server.close(() => {
    try { db.close(); } catch { /* ignore */ }
    process.exit(0);
  });
}

process.on("SIGINT", () => shutdown("SIGINT"));
process.on("SIGTERM", () => shutdown("SIGTERM"));
