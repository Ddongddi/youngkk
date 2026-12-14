import test from "node:test";
import assert from "node:assert/strict";
import { openDb } from "../src/db.mjs";
import { createApp } from "../src/api.mjs";
import { refreshNews } from "../src/collector.mjs";
import { RSS_SOURCES } from "../src/config.mjs";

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

async function withServer(db, fn, rankingProviders) {
  const app = createApp(db, rankingProviders);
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

test("GET /todayQuestion combines ranking providers alongside the news API", async () => {
  const providers = {
    getYoutubeRankings: async () => ["youtube-tag"],
    getNamuRankings: async () => ["namu-keyword"]
  };
  await withServer(sampleDb(), async (base) => {
    const rankingResponse = await fetch(`${base}/todayQuestion`);
    assert.equal(rankingResponse.status, 200);
    assert.deepEqual(await rankingResponse.json(), {
      youtubeTags: ["youtube-tag"], namuTags: ["namu-keyword"]
    });
    assert.equal((await fetch(`${base}/api/news`)).status, 200);
  }, providers);
});

test("GET /todayQuestion responds with 502 when a ranking provider fails", async () => {
  const providers = {
    getYoutubeRankings: async () => { throw new Error("YouTube request failed"); },
    getNamuRankings: async () => []
  };
  await withServer(sampleDb(), async (base) => {
    const response = await fetch(`${base}/todayQuestion`);
    assert.equal(response.status, 502);
    assert.deepEqual(await response.json(), { error: "YouTube request failed" });
  }, providers);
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

test("GET /api/bursts returns only terms that meet the surge threshold", async () => {
  const db = sampleDb();
  const insertTerm = db.prepare(`
    INSERT INTO term_daily(date_kst, section_id, term, doc_count, total_docs, share, burst_score, computed_at)
    VALUES ('2026-12-14', 'all', ?, 5, 10, 0.5, ?, '2026-12-14T06:00:00.000Z')
  `);
  insertTerm.run("rising", 2.5);
  insertTerm.run("slight", 1);
  insertTerm.run("unchanged", 0);
  insertTerm.run("falling", -2);
  await withServer(db, async (base) => {
    const response = await fetch(`${base}/api/bursts`);
    assert.equal(response.status, 200);
    const body = await response.json();
    assert.deepEqual(body.bursts.map(({ term }) => term), ["rising"]);
  });
});

test("combined growth excludes dates without successful collection from both publishers", async () => {
  const db = sampleDb();
  const insertCoverage = db.prepare(`
    INSERT INTO coverage_daily(date_kst, fetch_count, expected_fetches, is_complete, computed_at)
    VALUES (?, 2, 2, 1, ?)
  `);
  const insertDaily = db.prepare("INSERT INTO article_daily VALUES (?, 'all', ?)");
  const insertFetch = db.prepare(`
    INSERT INTO feed_fetches(source_id, fetched_at, item_count, error) VALUES (?, ?, ?, ?)
  `);
  for (let day = 8; day <= 13; day += 1) {
    const date = `2026-12-${String(day).padStart(2, "0")}`;
    const time = `${date}T01:00:00.000Z`;
    insertCoverage.run(date, time);
    insertDaily.run(date, day < 11 ? 10 : 20);
    insertFetch.run("latest", time, 10, null);
    if (day >= 11) insertFetch.run("yna", time, 10, null);
    if (day === 10) insertFetch.run("yna", time, 0, "timeout");
  }
  await withServer(db, async (base) => {
    const response = await fetch(`${base}/api/trends`);
    assert.equal(response.status, 200);
    const body = await response.json();
    assert.equal(body.totalArticles, 90);
    assert.equal(body.coverage.completeDays, 6);
    assert.equal(body.coverage.comparableDays, 3);
    assert.equal(body.growth.growthRate, null);
    assert.equal(body.growth.reason, "publisher_coverage_incomplete");
  });
});

test("collects Yonhap articles once and keeps same-title SBS articles visible", async (t) => {
  const db = sampleDb();
  const source = RSS_SOURCES.find((source) => source.id === "yna");
  const link = "https://www.yna.co.kr/view/AKR20261214000000001";
  const networkFetch = globalThis.fetch;
  const feed = t.mock.method(globalThis, "fetch", (url, options) => {
    if (url !== source.url) return networkFetch(url, options);
    const trackedLink = `${link}?ref=${feed.mock.callCount()}`;
    return Promise.resolve(new Response(`
      <rss version="2.0"><channel><title>연합뉴스 최신기사</title><item>
        <title>테스트 기사</title>
        <link>${trackedLink}</link><guid>${trackedLink}</guid>
        <pubDate>Mon, 14 Dec 2026 15:00:00 +0900</pubDate>
      </item></channel></rss>
    `));
  });
  await withServer(db, async (base) => {
    for (let index = 0; index < 2; index += 1) {
      const result = await refreshNews(db, { sources: [source] });
      assert.deepEqual(result.errors, []);
      assert.equal(result.fetchedItems, 1);
      assert.equal(result.storedItems, 2);
    }

    const categories = await (await fetch(`${base}/api/categories`)).json();
    assert.equal(categories.categories.find((category) => category.id === "yna").count, 1);

    const response = await fetch(`${base}/api/news?category=yna`);
    assert.equal(response.status, 200);
    const body = await response.json();
    assert.equal(body.total, 1);
    const [article] = body.news;
    assert.equal(article.newsId, "yna:AKR20261214000000001");
    assert.equal(article.source, "yna");
    assert.equal(article.publishedDateKst, "2026-12-14");
    const detail = await fetch(`${base}/api/news/${encodeURIComponent(article.newsId)}`);
    assert.equal(detail.status, 200);
  });
});
