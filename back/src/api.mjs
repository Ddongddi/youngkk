
import express from "express";
import cors from "cors";
import { MIN_BURST_SCORE, REFRESH_TOKEN, RSS_SOURCES } from "./config.mjs";
import { isRefreshing, refreshNews } from "./collector.mjs";
import { createTodayQuestionHandler } from "./today-question.mjs";

const SOURCE_BY_ID = new Map(RSS_SOURCES.map((source) => [source.id, source]));
const VALID_CATEGORIES = new Set(["all", ...RSS_SOURCES.map((source) => source.id)]);
const ANALYTIC_SECTIONS = new Set(["all", ...RSS_SOURCES.filter((source) => source.kind === "section").map((source) => source.id)]);

function parseIntInRange(value, fallback, min, max) {
  if (value === undefined || value === "") return fallback;
  const parsed = Number(value);
  if (!Number.isInteger(parsed) || parsed < min || parsed > max) return null;
  return parsed;
}

function latestDataDate(db) {
  const row = db.prepare(`
    SELECT MAX(date_kst) AS date FROM term_daily
  `).get();
  if (row?.date) return row.date;
  const article = db.prepare(`
    SELECT MAX(published_date_kst) AS date FROM articles WHERE duplicate_of IS NULL
  `).get();
  return article?.date || new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10);
}

function kstDateKeys(endDate, days) {
  const end = new Date(`${endDate}T00:00:00Z`);
  const keys = [];
  for (let offset = days - 1; offset >= 0; offset--) {
    keys.push(new Date(end.getTime() - offset * 86400000).toISOString().slice(0, 10));
  }
  return keys;
}

function numberOrNull(value) {
  return value === null || value === undefined ? null : Number(value);
}

function checkSection(value) {
  const section = String(value || "all");
  return VALID_CATEGORIES.has(section) ? section : null;
}

function checkAnalyticSection(value) {
  const section = String(value || "all");
  return ANALYTIC_SECTIONS.has(section) ? section : null;
}

function refreshAuthorized(req) {
  if (!REFRESH_TOKEN) return true;
  const header = req.get("authorization") || "";
  const token = header.startsWith("Bearer ") ? header.slice(7) : req.get("x-refresh-token");
  return token === REFRESH_TOKEN;
}

export function createApp(db, rankingProviders) {
  const app = express();
  app.disable("x-powered-by");
  app.use(cors());
  app.use(express.json({ limit: "64kb" }));
  app.get("/todayQuestion", createTodayQuestionHandler(rankingProviders));

  app.get("/api/health", (_req, res) => {
    try {
      const articleCount = db.prepare("SELECT COUNT(*) AS count FROM articles WHERE duplicate_of IS NULL").get().count;
      const duplicateCount = db.prepare("SELECT COUNT(*) AS count FROM articles WHERE duplicate_of IS NOT NULL").get().count;
      const termCount = db.prepare("SELECT COUNT(*) AS count FROM article_terms").get().count;
      const lastFetch = db.prepare("SELECT MAX(fetched_at) AS fetched_at FROM feed_fetches").get()?.fetched_at || null;
      const latestRun = db.prepare(`
        SELECT kind, status, started_at, finished_at, stats_json, error
        FROM pipeline_runs
        WHERE run_id IN (SELECT MAX(run_id) FROM pipeline_runs GROUP BY kind)
        ORDER BY kind
      `).all().map((run) => ({
        kind: run.kind,
        status: run.status,
        startedAt: run.started_at,
        finishedAt: run.finished_at,
        stats: run.stats_json ? JSON.parse(run.stats_json) : null,
        error: run.error
      }));
      const coverage = db.prepare(`
        SELECT * FROM coverage_daily ORDER BY date_kst DESC LIMIT 1
      `).get() || null;
      res.json({
        status: "ok",
        service: "SBS News Trend API",
        database: "sqlite",
        articles: articleCount,
        duplicates: duplicateCount,
        terms: termCount,
        lastFetch,
        refreshing: isRefreshing(),
        latestRun,
        coverage
      });
    } catch (error) {
      res.status(500).json({ error: error.message });
    }
  });

  app.get("/api/categories", (_req, res) => {
    const counts = new Map(
      db.prepare(`
        SELECT s.section_id, COUNT(DISTINCT a.news_id) AS count
        FROM article_sections s
        JOIN articles a ON a.news_id = s.news_id
        WHERE a.duplicate_of IS NULL
        GROUP BY s.section_id
      `).all().map((row) => [row.section_id, row.count])
    );
    res.json({
      categories: [
        { id: "all", name: "전체", count: db.prepare("SELECT COUNT(*) AS count FROM articles WHERE duplicate_of IS NULL").get().count },
        ...RSS_SOURCES.map((source) => ({
          id: source.id,
          name: source.name,
          kind: source.kind,
          count: counts.get(source.id) || 0
        }))
      ]
    });
  });

  app.get("/api/news", (req, res) => {
    try {
      const category = checkSection(req.query.category);
      if (!category) return res.status(400).json({ error: "지원하지 않는 카테고리입니다." });
      const limit = parseIntInRange(req.query.limit, 50, 1, 200);
      const offset = parseIntInRange(req.query.offset, 0, 0, 100000);
      if (limit === null) return res.status(400).json({ error: "limit은 1~200 사이의 정수여야 합니다." });
      if (offset === null) return res.status(400).json({ error: "offset은 0 이상의 정수여야 합니다." });
      const query = String(req.query.q || "").trim();
      const params = [];
      const where = ["a.duplicate_of IS NULL"];
      if (category !== "all") {
        where.push("EXISTS (SELECT 1 FROM article_sections s WHERE s.news_id = a.news_id AND s.section_id = ?)");
        params.push(category);
      }
      if (query) {
        where.push("a.title LIKE ?");
        params.push(`%${query}%`);
      }
      const whereSql = where.join(" AND ");
      const total = db.prepare(`SELECT COUNT(*) AS count FROM articles a WHERE ${whereSql}`).get(...params).count;
      const rows = db.prepare(`
        SELECT a.news_id, a.title, a.link, a.published_at, a.published_date_kst,
               a.source_id, a.first_seen_at,
               (SELECT group_concat(s.section_id, ',')
                FROM article_sections s WHERE s.news_id = a.news_id) AS sections
        FROM articles a
        WHERE ${whereSql}
        ORDER BY a.published_at DESC
        LIMIT ? OFFSET ?
      `).all(...params, limit, offset);
      res.json({
        category,
        total,
        count: rows.length,
        news: rows.map((row) => ({
          newsId: row.news_id,
          title: row.title,
          link: row.link,
          publishedAt: row.published_at,
          publishedDateKst: row.published_date_kst,
          source: row.source_id,
          sections: row.sections ? row.sections.split(",") : [],
          firstSeenAt: row.first_seen_at
        }))
      });
    } catch (error) {
      console.error("뉴스 조회 오류:", error);
      res.status(500).json({ error: "뉴스 조회에 실패했습니다." });
    }
  });


  app.get("/api/coverage", (req, res) => {
    try {
      const days = parseIntInRange(req.query.days, 14, 7, 90);
      if (days === null) return res.status(400).json({ error: "days는 7~90 사이의 정수여야 합니다." });
      const endDate = latestDataDate(db);
      const dateKeys = kstDateKeys(endDate, days);
      const rows = db.prepare(`
        SELECT * FROM coverage_daily WHERE date_kst BETWEEN ? AND ?
      `).all(dateKeys[0], endDate);
      const byDate = new Map(rows.map((row) => [row.date_kst, row]));
      res.json({
        period: { days, from: dateKeys[0], to: endDate },
        days: dateKeys.map((date) => {
          const row = byDate.get(date);
          return {
            date,
            complete: Boolean(row?.is_complete),
            fetchCount: row?.fetch_count || 0,
            expectedFetches: row?.expected_fetches ?? 96,
            feedErrors: row?.feed_errors || 0,
            articleCount: row?.article_count || 0
          };
        })
      });
    } catch (error) {
      console.error("커버리지 조회 오류:", error);
      res.status(500).json({ error: "커버리지 조회에 실패했습니다." });
    }
  });

  app.get("/api/news/:newsId", (req, res) => {
    try {
      const newsId = String(req.params.newsId);
      const article = db.prepare(`
        SELECT news_id, title, description, link, published_at, published_date_kst,
               first_seen_at, last_seen_at, source_id, duplicate_of, dedupe_reason
        FROM articles WHERE news_id = ?
      `).get(newsId);
      if (!article) return res.status(404).json({ error: "기사를 찾을 수 없습니다." });
      const sections = db.prepare(`
        SELECT s.section_id, src.name, src.kind
        FROM article_sections s JOIN sources src ON src.id = s.section_id
        WHERE s.news_id = ? ORDER BY src.kind, s.section_id
      `).all(newsId);
      const tags = db.prepare("SELECT tag FROM article_tags WHERE news_id = ? ORDER BY tag").all(newsId);
      const keywords = db.prepare(`
        SELECT term, score, rank_no FROM article_keywords
        WHERE news_id = ? ORDER BY rank_no
      `).all(newsId);
      const cluster = db.prepare(`
        SELECT c.cluster_id, c.topic_id, c.label, c.size, t.label AS topic_label,
               cm.score, cm.is_representative
        FROM cluster_members cm
        JOIN clusters c ON c.cluster_id = cm.cluster_id
        LEFT JOIN topics t ON t.topic_id = c.topic_id
        WHERE cm.news_id = ? AND c.run_id = (SELECT MAX(run_id) FROM cluster_runs)
        LIMIT 1
      `).get(newsId);
      res.json({
        newsId: article.news_id,
        title: article.title,
        link: article.link,
        publishedAt: article.published_at,
        publishedDateKst: article.published_date_kst,
        firstSeenAt: article.first_seen_at,
        lastSeenAt: article.last_seen_at,
        source: article.source_id,
        duplicateOf: article.duplicate_of,
        dedupeReason: article.dedupe_reason,
        sections,
        tags: tags.map((row) => row.tag),
        keywords: keywords.map((row) => ({
          term: row.term,
          score: row.score,
          rank: row.rank_no
        })),
        topic: cluster ? {
          clusterId: cluster.cluster_id,
          topicId: cluster.topic_id,
          label: cluster.topic_label || cluster.label,
          size: cluster.size,
          membershipScore: cluster.score,
          representative: Boolean(cluster.is_representative)
        } : null
      });
    } catch (error) {
      console.error("기사 상세 조회 오류:", error);
      res.status(500).json({ error: "기사 상세 조회에 실패했습니다." });
    }
  });

  app.get("/api/keywords", (req, res) => {
    try {
      const date = String(req.query.date || latestDataDate(db));
      const section = checkAnalyticSection(req.query.section);
      if (!section) return res.status(400).json({ error: "지원하지 않는 섹션입니다." });
      const limit = parseIntInRange(req.query.limit, 30, 1, 100);
      if (limit === null) return res.status(400).json({ error: "limit은 1~100 사이의 정수여야 합니다." });
      const rows = db.prepare(`
        SELECT term, doc_count, total_docs, share, baseline_share, baseline_days,
               lift, burst_score, is_new, persistent, partial, computed_at
        FROM term_daily
        WHERE date_kst = ? AND section_id = ?
        ORDER BY CASE WHEN burst_score IS NULL THEN 1 ELSE 0 END,
                 burst_score DESC, doc_count DESC
        LIMIT ?
      `).all(date, section, limit);
      res.json({
        date,
        section,
        method: "share_median_mad",
        count: rows.length,
        keywords: rows.map((row) => ({
          term: row.term,
          docCount: row.doc_count,
          totalDocs: row.total_docs,
          share: row.share,
          baselineShare: numberOrNull(row.baseline_share),
          baselineDays: row.baseline_days,
          lift: numberOrNull(row.lift),
          burstScore: numberOrNull(row.burst_score),
          isNew: Boolean(row.is_new),
          persistent: Boolean(row.persistent),
          partial: Boolean(row.partial),
          computedAt: row.computed_at
        }))
      });
    } catch (error) {
      console.error("키워드 조회 오류:", error);
      res.status(500).json({ error: "키워드 조회에 실패했습니다." });
    }
  });

  app.get("/api/bursts", (req, res) => {
    try {
      const date = String(req.query.date || latestDataDate(db));
      const section = checkAnalyticSection(req.query.section);
      if (!section) return res.status(400).json({ error: "지원하지 않는 섹션입니다." });
      const limit = parseIntInRange(req.query.limit, 20, 1, 100);
      if (limit === null) return res.status(400).json({ error: "limit은 1~100 사이의 정수여야 합니다." });
      const rows = db.prepare(`
        SELECT term, doc_count, total_docs, share, baseline_share, baseline_days,
               lift, burst_score, is_new, persistent, partial, computed_at
        FROM term_daily
        WHERE date_kst = ? AND section_id = ? AND burst_score >= ?
        ORDER BY burst_score DESC, doc_count DESC
        LIMIT ?
      `).all(date, section, MIN_BURST_SCORE, limit);
      res.json({
        date,
        section,
        method: "share_median_mad",
        minBurstScore: MIN_BURST_SCORE,
        count: rows.length,
        bursts: rows.map((row) => ({
          term: row.term,
          docCount: row.doc_count,
          totalDocs: row.total_docs,
          share: row.share,
          baselineShare: numberOrNull(row.baseline_share),
          baselineDays: row.baseline_days,
          lift: numberOrNull(row.lift),
          burstScore: numberOrNull(row.burst_score),
          isNew: Boolean(row.is_new),
          persistent: Boolean(row.persistent),
          partial: Boolean(row.partial),
          computedAt: row.computed_at
        }))
      });
    } catch (error) {
      console.error("급상승 조회 오류:", error);
      res.status(500).json({ error: "급상승 조회에 실패했습니다." });
    }
  });

  app.get("/api/trends", (req, res) => {
    try {
      const days = parseIntInRange(req.query.days, 7, 7, 30);
      const section = checkAnalyticSection(req.query.section);
      if (days === null) return res.status(400).json({ error: "days는 7~30 사이의 정수여야 합니다." });
      if (!section) return res.status(400).json({ error: "지원하지 않는 섹션입니다." });
      const endDate = latestDataDate(db);
      const dateKeys = kstDateKeys(endDate, days);
      const countRows = db.prepare(`
        SELECT date_kst, article_count FROM article_daily
        WHERE section_id = ? AND date_kst BETWEEN ? AND ?
      `).all(section, dateKeys[0], endDate);
      const counts = new Map(countRows.map((row) => [row.date_kst, row.article_count]));
      const coverageRows = db.prepare(`
        SELECT c.date_kst, c.is_complete, c.fetch_count, c.expected_fetches, c.feed_errors,
               f.is_comparable
        FROM coverage_daily c LEFT JOIN latest_feed_coverage f ON f.date_kst = c.date_kst
        WHERE c.date_kst BETWEEN ? AND ?
      `).all(dateKeys[0], endDate);
      const coverageMap = new Map(coverageRows.map((row) => [row.date_kst, row]));
      const dailyTrend = dateKeys.map((date) => ({
        date,
        count: counts.get(date) || 0,
        coverage: coverageMap.get(date) ? {
          complete: Boolean(coverageMap.get(date).is_complete),
          comparable: Boolean(section === "all" ? coverageMap.get(date).is_comparable : coverageMap.get(date).is_complete),
          fetches: coverageMap.get(date).fetch_count,
          expectedFetches: coverageMap.get(date).expected_fetches,
          errors: coverageMap.get(date).feed_errors
        } : null
      }));
      const totalArticles = dailyTrend.reduce((sum, day) => sum + day.count, 0);
      const completeDays = dailyTrend.filter((day) => day.coverage?.complete);
      const comparisonDays = dailyTrend.filter((day) => day.coverage?.comparable);
      let growth = {
        recentDays: 3,
        recentCount: null,
        previousDays: null,
        previousCount: null,
        growthRate: null,
        reason: completeDays.length >= 5 ? "publisher_coverage_incomplete" : "coverage_incomplete"
      };
      if (comparisonDays.length >= 5) {
        const recent = comparisonDays.slice(-3);
        const previous = comparisonDays.slice(0, -3);
        const recentCount = recent.reduce((sum, day) => sum + day.count, 0);
        const previousCount = previous.reduce((sum, day) => sum + day.count, 0);
        const recentAvg = recentCount / recent.length;
        const previousAvg = previousCount / previous.length;
        growth = {
          recentDays: recent.length,
          recentCount,
          previousDays: previous.length,
          previousCount,
          growthRate: previousAvg === 0 ? null : Number((((recentAvg - previousAvg) / previousAvg) * 100).toFixed(2)),
          reason: previousAvg === 0 ? "no_baseline" : null
        };
      }
      const keywordRows = db.prepare(`
        SELECT term, SUM(doc_count) AS doc_count, MAX(burst_score) AS burst_score,
               MAX(share) AS max_share, COUNT(*) AS days
        FROM term_daily
        WHERE section_id = ? AND date_kst BETWEEN ? AND ?
        GROUP BY term
        ORDER BY CASE WHEN MAX(burst_score) IS NULL THEN 1 ELSE 0 END,
                 MAX(burst_score) DESC, SUM(doc_count) DESC
        LIMIT 30
      `).all(section, dateKeys[0], endDate);
      const latestRun = db.prepare(`
        SELECT * FROM cluster_runs ORDER BY run_id DESC LIMIT 1
      `).get();
      let topTopics = [];
      if (latestRun) {
        topTopics = db.prepare(`
          SELECT c.cluster_id, c.topic_id, c.label, c.size, c.top_terms_json,
                 c.representative_news_ids_json, t.label AS topic_label
          FROM clusters c LEFT JOIN topics t ON t.topic_id = c.topic_id
          WHERE c.run_id = ?
          ORDER BY c.size DESC LIMIT 10
        `).all(latestRun.run_id).map((row) => ({
          clusterId: row.cluster_id,
          topicId: row.topic_id,
          label: row.topic_label || row.label,
          size: row.size,
          topTerms: JSON.parse(row.top_terms_json || "[]"),
          representativeNewsIds: JSON.parse(row.representative_news_ids_json || "[]")
        }));
      }
      const categoryRows = db.prepare(`
        SELECT s.section_id, COUNT(DISTINCT a.news_id) AS count
        FROM articles a
        JOIN article_sections s ON s.news_id = a.news_id
        JOIN sources src ON src.id = s.section_id
        WHERE a.duplicate_of IS NULL AND a.published_date_kst BETWEEN ? AND ?
          AND src.kind = 'section'
        GROUP BY s.section_id ORDER BY count DESC
      `).all(dateKeys[0], endDate);
      res.json({
        period: { days, from: dateKeys[0], to: endDate },
        section,
        coverage: {
          completeDays: completeDays.length,
          comparableDays: comparisonDays.length,
          days: days,
          firstCompleteDate: completeDays[0]?.date || null,
          lastCompleteDate: completeDays.at(-1)?.date || null,
          daily: dailyTrend.map((day) => ({ date: day.date, coverage: day.coverage }))
        },
        totalArticles,
        growth,
        dailyTrend,
        topKeywords: keywordRows.map((row) => ({
          term: row.term,
          docCount: row.doc_count,
          burstScore: numberOrNull(row.burst_score),
          maxShare: numberOrNull(row.max_share),
          days: row.days
        })),
        topTopics,
        categoryBreakdown: categoryRows.map((row) => ({
          category: row.section_id,
          name: SOURCE_BY_ID.get(row.section_id)?.name || row.section_id,
          count: row.count
        })),
        method: "share_median_mad_tfidf"
      });
    } catch (error) {
      console.error("트렌드 조회 오류:", error);
      res.status(500).json({ error: "트렌드 조회에 실패했습니다." });
    }
  });

  app.get("/api/topics", (req, res) => {
    try {
      const run = db.prepare(`
        SELECT * FROM cluster_runs ORDER BY run_id DESC LIMIT 1
      `).get();
      if (!run) return res.json({ run: null, topics: [] });
      const clusters = db.prepare(`
        SELECT c.*, t.label AS topic_label
        FROM clusters c LEFT JOIN topics t ON t.topic_id = c.topic_id
        WHERE c.run_id = ? ORDER BY c.size DESC
      `).all(run.run_id);
      const getArticles = db.prepare(`
        SELECT news_id, title, link, published_at FROM articles WHERE news_id = ?
      `);
      res.json({
        run: {
          runId: run.run_id,
          windowStart: run.window_start,
          windowEnd: run.window_end,
          algorithm: run.algorithm,
          articleCount: run.article_count,
          clusterCount: run.cluster_count,
          noiseCount: run.noise_count,
          metrics: run.metrics_json ? JSON.parse(run.metrics_json) : null,
          createdAt: run.created_at
        },
        topics: clusters.map((cluster) => ({
          clusterId: cluster.cluster_id,
          topicId: cluster.topic_id,
          label: cluster.topic_label || cluster.label,
          size: cluster.size,
          topTerms: JSON.parse(cluster.top_terms_json || "[]"),
          representatives: JSON.parse(cluster.representative_news_ids_json || "[]")
            .map((id) => getArticles.get(id))
            .filter(Boolean)
        }))
      });
    } catch (error) {
      console.error("토픽 조회 오류:", error);
      res.status(500).json({ error: "토픽 조회에 실패했습니다." });
    }
  });

  app.post("/api/refresh", async (req, res) => {
    if (!refreshAuthorized(req)) return res.status(401).json({ error: "unauthorized" });
    try {
      const result = await refreshNews(db);
      res.json({ success: true, ...result });
    } catch (error) {
      console.error("RSS 수집 오류:", error);
      res.status(502).json({ success: false, error: error.message });
    }
  });

  app.use("/api", (_req, res) => res.status(404).json({ error: "not_found" }));
  app.use((error, _req, res, _next) => {
    console.error("API 오류:", error);
    res.status(500).json({ error: "internal_error" });
  });
  return app;
}
