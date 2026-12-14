
import Parser from "rss-parser";
import { RSS_SOURCES, REQUEST_TIMEOUT_MS, USER_AGENT, EXPECTED_FETCHES_PER_DAY } from "./config.mjs";
import { withTransaction } from "./db.mjs";
import {
  cleanText,
  extractNewsId,
  extractYonhapNewsId,
  isUsefulTag,
  kstDateKey,
  normalizeTitle,
  nowIso,
  parseDate,
  safeUrl
} from "./util.mjs";

const parser = new Parser();
const publisherBySource = new Map(RSS_SOURCES.map((source) => [source.id, source.publisher || "sbs"]));
let refreshPromise = null;

function parseRssItem(item, source) {
  const title = cleanText(item.title);
  const rawLink = item.link || item.guid;
  const link = rawLink ? safeUrl(rawLink, new URL(source.url).origin) : null;
  const published = parseDate(item.isoDate || item.pubDate);
  if (!title || !link || !published) return null;

  const guid = item.guid || rawLink;
  const description = cleanText(
    item.contentSnippet || item.summary || item.description || ""
  ).slice(0, 1000);

  return {
    newsId: source.publisher === "yna" ? extractYonhapNewsId(link) : extractNewsId(guid, link),
    title,
    description: description || null,
    link,
    publishedAt: published.toISOString(),
    publishedDateKst: kstDateKey(published),
    titleNorm: normalizeTitle(title),
    sourceId: source.id,
    tags: Array.isArray(item.categories)
      ? [...new Set(item.categories
          .map((tag) => typeof tag === "string" ? tag : tag?._ || "")
          .map(cleanText)
          .filter(isUsefulTag))]
      : []
  };
}

async function downloadFeed(source) {
  const startedAt = Date.now();
  try {
    const response = await fetch(source.url, {
      headers: {
        "User-Agent": USER_AGENT,
        Accept: "application/rss+xml, application/xml, text/xml, */*"
      },
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS)
    });
    const durationMs = Date.now() - startedAt;
    if (!response.ok) {
      return { source, error: `HTTP ${response.status}`, httpStatus: response.status, durationMs, items: [] };
    }
    const xml = await response.text();
    if (!xml.trim()) {
      return { source, error: "RSS 응답이 비어 있습니다.", httpStatus: response.status, durationMs, items: [] };
    }
    if (xml.length > 5_000_000) {
      return { source, error: "RSS 응답이 5MB를 초과했습니다.", httpStatus: response.status, durationMs, items: [] };
    }
    const feed = await parser.parseString(xml);
    const items = (feed.items || []).map((item) => parseRssItem(item, source)).filter(Boolean);
    return {
      source,
      error: null,
      httpStatus: response.status,
      durationMs,
      items,
      oldestPublishedAt: items.length
        ? items.reduce((oldest, item) => item.publishedAt < oldest ? item.publishedAt : oldest, items[0].publishedAt)
        : null,
      newestPublishedAt: items.length
        ? items.reduce((newest, item) => item.publishedAt > newest ? item.publishedAt : newest, items[0].publishedAt)
        : null
    };
  } catch (error) {
    return {
      source,
      error: error.name === "TimeoutError" ? "요청 시간 초과" : error.message,
      httpStatus: null,
      durationMs: Date.now() - startedAt,
      items: []
    };
  }
}

function persistFeed(db, result, fetchedAt) {
  const { source, items } = result;
  const insertArticle = db.prepare(`
    INSERT INTO articles(
      news_id, title, description, link, published_at, published_date_kst,
      first_seen_at, last_seen_at, source_id, title_norm
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(news_id) DO UPDATE SET
      title = excluded.title,
      description = COALESCE(excluded.description, articles.description),
      link = excluded.link,
      last_seen_at = excluded.last_seen_at
  `);
  const insertSection = db.prepare(`
    INSERT INTO article_sections(news_id, section_id) VALUES (?, ?)
    ON CONFLICT(news_id, section_id) DO NOTHING
  `);
  const insertTag = db.prepare(`
    INSERT INTO article_tags(news_id, tag) VALUES (?, ?)
    ON CONFLICT(news_id, tag) DO NOTHING
  `);

  return withTransaction(db, () => {
    for (const item of items) {
      insertArticle.run(
        item.newsId, item.title, item.description, item.link,
        item.publishedAt, item.publishedDateKst, fetchedAt, fetchedAt,
        item.sourceId, item.titleNorm
      );
      insertSection.run(item.newsId, source.id);
      for (const tag of item.tags) insertTag.run(item.newsId, tag);
    }

    db.prepare(`
      INSERT INTO feed_fetches(
        source_id, fetched_at, http_status, item_count,
        oldest_published_at, newest_published_at, duration_ms, error
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    `).run(
      source.id,
      fetchedAt,
      result.httpStatus,
      items.length,
      result.oldestPublishedAt || null,
      result.newestPublishedAt || null,
      result.durationMs,
      result.error
    );
    return items.length;
  });
}

function markSameTitleDuplicates(db) {
  const rows = db.prepare(`
    SELECT news_id, source_id, title_norm, published_at
    FROM articles
    WHERE duplicate_of IS NULL AND title_norm IS NOT NULL AND title_norm <> ''
    ORDER BY title_norm, published_at
  `).all();
  const groups = new Map();
  for (const row of rows) {
    const publisher = publisherBySource.get(row.source_id) || "sbs";
    const key = `${publisher}:${row.title_norm}`;
    const group = groups.get(key) || [];
    group.push(row);
    groups.set(key, group);
  }
  const mark = db.prepare(`
    UPDATE articles
    SET duplicate_of = ?, dedupe_reason = 'same_title_48h'
    WHERE news_id = ?
  `);
  let marked = 0;
  withTransaction(db, () => {
    for (const group of groups.values()) {
      if (group.length < 2) continue;
      const first = group[0];
      const firstTime = new Date(first.published_at).getTime();
      for (const row of group.slice(1)) {
        const delta = new Date(row.published_at).getTime() - firstTime;
        if (delta >= 0 && delta <= 48 * 60 * 60 * 1000) {
          mark.run(first.news_id, row.news_id);
          marked += 1;
        }
      }
    }
  });
  return marked;
}

function updateCoverage(db, dateKst) {
  const stats = db.prepare(`
    SELECT
      COUNT(DISTINCT fetched_at) AS fetch_count,
      SUM(CASE WHEN error IS NOT NULL THEN 1 ELSE 0 END) AS feed_errors,
      MIN(fetched_at) AS first_fetch_at,
      MAX(fetched_at) AS last_fetch_at
    FROM feed_fetches
    WHERE date(fetched_at, '+9 hours') = ?
  `).get(dateKst);
  const articleCount = db.prepare(`
    SELECT COUNT(*) AS count FROM articles
    WHERE published_date_kst = ? AND duplicate_of IS NULL
  `).get(dateKst).count;
  const today = kstDateKey(new Date());
  const isComplete = dateKst < today && (stats.fetch_count || 0) >= Math.floor(EXPECTED_FETCHES_PER_DAY * 0.85);

  db.prepare(`
    INSERT INTO coverage_daily(
      date_kst, first_fetch_at, last_fetch_at, fetch_count,
      expected_fetches, feed_errors, article_count, is_complete, computed_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(date_kst) DO UPDATE SET
      first_fetch_at = excluded.first_fetch_at,
      last_fetch_at = excluded.last_fetch_at,
      fetch_count = excluded.fetch_count,
      expected_fetches = excluded.expected_fetches,
      feed_errors = excluded.feed_errors,
      article_count = excluded.article_count,
      is_complete = excluded.is_complete,
      computed_at = excluded.computed_at
  `).run(
    dateKst,
    stats.first_fetch_at || null,
    stats.last_fetch_at || null,
    stats.fetch_count || 0,
    EXPECTED_FETCHES_PER_DAY,
    stats.feed_errors || 0,
    articleCount,
    isComplete ? 1 : 0,
    nowIso()
  );
}

export async function refreshNews(db, { sources = RSS_SOURCES } = {}) {
  if (refreshPromise) return refreshPromise;
  refreshPromise = (async () => {
    const fetchedAt = nowIso();
    const results = [];
    const errors = [];
    let fetchedItems = 0;

    // Sequential fetch keeps the load on publishers predictable.
    for (const source of sources) {
      const result = await downloadFeed(source);
      fetchedItems += result.items.length;
      if (result.error) errors.push({ category: source.name, message: result.error });
      persistFeed(db, result, fetchedAt);
      results.push({
        source: source.id,
        items: result.items.length,
        error: result.error
      });
    }

    const markedDuplicates = markSameTitleDuplicates(db);
    updateCoverage(db, kstDateKey(fetchedAt));

    return {
      checkedAt: fetchedAt,
      feedsChecked: sources.length,
      fetchedItems,
      storedItems: db.prepare("SELECT COUNT(*) AS count FROM articles WHERE duplicate_of IS NULL").get().count,
      duplicatesMarked: markedDuplicates,
      errors,
      feeds: results
    };
  })();

  try {
    return await refreshPromise;
  } finally {
    refreshPromise = null;
  }
}

export function isRefreshing() {
  return Boolean(refreshPromise);
}
