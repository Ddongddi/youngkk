import test from "node:test";
import assert from "node:assert/strict";
import { openDb } from "../src/db.mjs";
import { createApp } from "../src/api.mjs";

function sampleDb() {
  const db = openDb({ dbPath: ":memory:" });
  db.prepare(`
    INSERT INTO articles(news_id, title, link, published_at, published_date_kst, first_seen_at, last_seen_at, source_id, title_norm)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
  `).run(
    "N1", "테스트 기사", "https://news.sbs.co.kr/news/endPage.do?news_id=N1",
    "2026-12-14T05:00:00.000Z", "2026-12-14",
    "2026-12-14T05:01:00.000Z", "2026-12-14T05:01:00.000Z", "latest", "테스트 기사"
  );
  db.prepare("INSERT INTO article_sections(news_id, section_id) VALUES (?, ?)").run("N1", "latest");
  db.prepare("INSERT INTO article_sections(news_id, section_id) VALUES (?, ?)").run("N1", "society");
  return db;
}

async function withServer(db, fn) {
  const app = createApp(db);
  const server = app.listen(0);
  await new Promise((resolve) => server.once("listening", resolve));
  const port = server.address().port;
  try {
    return await fn(`http://127.0.0.1:${port}`);
  } finally {
    await new Promise((resolve) => server.close(resolve));
    db.close();
  }
}

test("GET /api/news returns articles and sections", async () => {
  const db = sampleDb();
  await withServer(db, async (base) => {
    const response = await fetch(`${base}/api/news?limit=10`);
    assert.equal(response.status, 200);
    const body = await response.json();
    assert.equal(body.total, 1);
    assert.deepEqual(body.news[0].sections.sort(), ["latest", "society"]);
  });
});

test("GET /api/news rejects invalid limits", async () => {
  const db = sampleDb();
  await withServer(db, async (base) => {
    const response = await fetch(`${base}/api/news?limit=0`);
    assert.equal(response.status, 400);
  });
});

test("GET /api/keywords returns an empty list before analytics", async () => {
  const db = sampleDb();
  await withServer(db, async (base) => {
    const response = await fetch(`${base}/api/keywords`);
    assert.equal(response.status, 200);
    const body = await response.json();
    assert.equal(body.count, 0);
  });
});
