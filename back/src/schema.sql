
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  url TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('latest', 'section'))
);

CREATE TABLE IF NOT EXISTS feed_fetches (
  fetch_id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id TEXT NOT NULL REFERENCES sources(id),
  fetched_at TEXT NOT NULL,
  http_status INTEGER,
  item_count INTEGER NOT NULL DEFAULT 0,
  oldest_published_at TEXT,
  newest_published_at TEXT,
  duration_ms INTEGER,
  error TEXT
);
CREATE INDEX IF NOT EXISTS idx_feed_fetches_source_time
  ON feed_fetches(source_id, fetched_at);

CREATE TABLE IF NOT EXISTS articles (
  news_id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  description TEXT,
  link TEXT NOT NULL,
  published_at TEXT NOT NULL,
  published_date_kst TEXT NOT NULL,
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  source_id TEXT NOT NULL REFERENCES sources(id),
  title_norm TEXT,
  duplicate_of TEXT REFERENCES articles(news_id),
  dedupe_reason TEXT,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_articles_published
  ON articles(published_date_kst, published_at DESC);
CREATE INDEX IF NOT EXISTS idx_articles_title_norm
  ON articles(title_norm);

CREATE TABLE IF NOT EXISTS article_sections (
  news_id TEXT NOT NULL REFERENCES articles(news_id) ON DELETE CASCADE,
  section_id TEXT NOT NULL REFERENCES sources(id),
  PRIMARY KEY (news_id, section_id)
);
CREATE INDEX IF NOT EXISTS idx_article_sections_section
  ON article_sections(section_id, news_id);

CREATE TABLE IF NOT EXISTS article_tags (
  news_id TEXT NOT NULL REFERENCES articles(news_id) ON DELETE CASCADE,
  tag TEXT NOT NULL,
  PRIMARY KEY (news_id, tag)
);

CREATE TABLE IF NOT EXISTS article_terms (
  news_id TEXT NOT NULL REFERENCES articles(news_id) ON DELETE CASCADE,
  term TEXT NOT NULL,
  pos TEXT NOT NULL,
  tf_title INTEGER NOT NULL DEFAULT 0,
  tf_desc INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (news_id, term)
);
CREATE INDEX IF NOT EXISTS idx_article_terms_term ON article_terms(term);

CREATE TABLE IF NOT EXISTS term_stats (
  term TEXT PRIMARY KEY,
  df INTEGER NOT NULL,
  total_docs INTEGER NOT NULL,
  idf REAL NOT NULL,
  first_seen_at TEXT,
  last_seen_at TEXT,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS article_keywords (
  news_id TEXT NOT NULL REFERENCES articles(news_id) ON DELETE CASCADE,
  term TEXT NOT NULL,
  score REAL NOT NULL,
  rank_no INTEGER NOT NULL,
  PRIMARY KEY (news_id, term)
);
CREATE INDEX IF NOT EXISTS idx_article_keywords_rank
  ON article_keywords(news_id, rank_no);

CREATE TABLE IF NOT EXISTS article_daily (
  date_kst TEXT NOT NULL,
  section_id TEXT NOT NULL,
  article_count INTEGER NOT NULL,
  PRIMARY KEY (date_kst, section_id)
);

CREATE TABLE IF NOT EXISTS term_daily (
  date_kst TEXT NOT NULL,
  section_id TEXT NOT NULL,
  term TEXT NOT NULL,
  doc_count INTEGER NOT NULL,
  total_docs INTEGER NOT NULL,
  share REAL NOT NULL,
  baseline_share REAL,
  baseline_days INTEGER,
  lift REAL,
  burst_score REAL,
  is_new INTEGER NOT NULL DEFAULT 0,
  persistent INTEGER NOT NULL DEFAULT 0,
  partial INTEGER NOT NULL DEFAULT 0,
  computed_at TEXT NOT NULL,
  PRIMARY KEY (date_kst, section_id, term)
);
CREATE INDEX IF NOT EXISTS idx_term_daily_score
  ON term_daily(date_kst, section_id, burst_score DESC);

CREATE TABLE IF NOT EXISTS coverage_daily (
  date_kst TEXT PRIMARY KEY,
  first_fetch_at TEXT,
  last_fetch_at TEXT,
  fetch_count INTEGER NOT NULL DEFAULT 0,
  expected_fetches INTEGER NOT NULL,
  feed_errors INTEGER NOT NULL DEFAULT 0,
  article_count INTEGER NOT NULL DEFAULT 0,
  is_complete INTEGER NOT NULL DEFAULT 0,
  computed_at TEXT NOT NULL
);

-- The combined trend uses days with successful collection from every publisher's latest feed.
CREATE VIEW IF NOT EXISTS latest_feed_coverage AS
WITH successful_fetches AS (
  SELECT source_id, date(fetched_at, '+9 hours') AS date_kst,
         COUNT(DISTINCT fetched_at) AS fetch_count
  FROM feed_fetches
  WHERE error IS NULL AND item_count > 0
  GROUP BY source_id, date_kst
)
SELECT c.date_kst,
       MIN(COALESCE(f.fetch_count, 0)) > 0 AS all_latest_feeds_present,
       c.is_complete = 1 AND MIN(COALESCE(f.fetch_count, 0)) >=
         MAX(1, CAST(c.expected_fetches * 0.85 AS INTEGER)) AS is_comparable
FROM coverage_daily c
CROSS JOIN sources s
LEFT JOIN successful_fetches f ON f.date_kst = c.date_kst AND f.source_id = s.id
WHERE s.kind = 'latest'
GROUP BY c.date_kst;

CREATE TABLE IF NOT EXISTS cluster_runs (
  run_id INTEGER PRIMARY KEY AUTOINCREMENT,
  window_start TEXT NOT NULL,
  window_end TEXT NOT NULL,
  algorithm TEXT NOT NULL,
  params_json TEXT NOT NULL,
  article_count INTEGER NOT NULL,
  cluster_count INTEGER NOT NULL,
  noise_count INTEGER NOT NULL,
  metrics_json TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS topics (
  topic_id INTEGER PRIMARY KEY AUTOINCREMENT,
  label TEXT NOT NULL,
  top_terms_json TEXT NOT NULL,
  centroid_json TEXT,
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS clusters (
  cluster_id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER NOT NULL REFERENCES cluster_runs(run_id) ON DELETE CASCADE,
  topic_id INTEGER REFERENCES topics(topic_id),
  label TEXT NOT NULL,
  size INTEGER NOT NULL,
  centroid_json TEXT,
  top_terms_json TEXT NOT NULL,
  representative_news_ids_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_clusters_run ON clusters(run_id);
CREATE INDEX IF NOT EXISTS idx_clusters_topic ON clusters(topic_id);

CREATE TABLE IF NOT EXISTS cluster_members (
  cluster_id INTEGER NOT NULL REFERENCES clusters(cluster_id) ON DELETE CASCADE,
  news_id TEXT NOT NULL REFERENCES articles(news_id) ON DELETE CASCADE,
  score REAL,
  is_representative INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (cluster_id, news_id)
);
CREATE INDEX IF NOT EXISTS idx_cluster_members_news
  ON cluster_members(news_id);

CREATE TABLE IF NOT EXISTS topic_daily (
  date_kst TEXT NOT NULL,
  topic_id INTEGER NOT NULL REFERENCES topics(topic_id) ON DELETE CASCADE,
  article_count INTEGER NOT NULL,
  baseline_count REAL,
  burst_score REAL,
  partial INTEGER NOT NULL DEFAULT 0,
  computed_at TEXT NOT NULL,
  PRIMARY KEY (date_kst, topic_id)
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
  run_id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  status TEXT NOT NULL CHECK (status IN ('running', 'ok', 'error')),
  params_json TEXT,
  stats_json TEXT,
  error TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_pipeline_running
  ON pipeline_runs(kind) WHERE status = 'running';
