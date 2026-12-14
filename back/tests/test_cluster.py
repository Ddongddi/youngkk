"""Tests for analytics.cluster using a synthetic in-memory database."""
from __future__ import annotations

import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from analytics import cluster, db

try:
    import sklearn  # noqa: F401

    HAS_SKLEARN = True
except ImportError:  # pragma: no cover
    HAS_SKLEARN = False

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "src" / "schema.sql"
END = datetime(2026, 12, 14, 3, 0, tzinfo=timezone.utc)
GROUPS = {
    "politics": ["대통령", "국회", "예산"],
    "tech": ["반도체", "수출", "삼성"],
    "sports": ["야구", "경기", "선수"],
}


def iso(moment: datetime) -> str:
    return (
        moment.astimezone(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def kst_date(moment: datetime) -> str:
    return moment.astimezone(db.KST).date().isoformat()


def make_con() -> sqlite3.Connection:
    con = db.connect(":memory:")
    con.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    con.execute(
        "INSERT INTO sources(id, name, url, kind) VALUES (?, ?, ?, ?)",
        ("sbs-latest", "SBS", "https://example.test/rss", "latest"),
    )
    con.commit()
    return con


def add_article(
    con: sqlite3.Connection,
    news_id: str,
    published: datetime,
    terms: list[tuple[str, int, int]],
    duplicate_of: str | None = None,
) -> None:
    con.execute(
        """
        INSERT INTO articles(
          news_id, title, description, link, published_at, published_date_kst,
          first_seen_at, last_seen_at, source_id, duplicate_of
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            news_id,
            f"제목 {news_id}",
            None,
            f"https://example.test/{news_id}",
            iso(published),
            kst_date(published),
            iso(published),
            iso(published),
            "sbs-latest",
            duplicate_of,
        ),
    )
    for term, tf_title, tf_desc in terms:
        con.execute(
            """
            INSERT INTO article_terms(news_id, term, pos, tf_title, tf_desc)
            VALUES (?, ?, ?, ?, ?)
            """,
            (news_id, term, "NNG", tf_title, tf_desc),
        )


def seed(con: sqlite3.Connection, include_outlier: bool = True) -> None:
    for group_index, terms in enumerate(GROUPS.values()):
        for member in range(4):
            news_id = f"{list(GROUPS)[group_index]}-{member}"
            published = END - timedelta(hours=member * 5 + group_index)
            add_article(
                con,
                news_id,
                published,
                [(term, 1, 1) for term in terms],
            )
    if include_outlier:
        # These terms occur in one document only and are dropped by min_df,
        # leaving a zero vector that becomes singleton noise.
        add_article(
            con,
            "weather-outlier",
            END - timedelta(hours=5),
            [("태풍", 1, 1), ("예보", 1, 1)],
        )
    con.commit()


@unittest.skipUnless(HAS_SKLEARN, "scikit-learn is not installed")
class ComputeClustersTest(unittest.TestCase):
    def test_shared_generic_headline_terms_do_not_merge_unrelated_articles(self):
        con = make_con()
        self.addCleanup(con.close)
        seed(con, include_outlier=False)
        for index, subject in enumerate(("여객", "교부세", "국가예산")):
            add_article(con, f"unrelated-{index}", END, [("역대", 2, 2), ("최대", 2, 2), (subject, 1, 0)])
        con.commit()

        stats = cluster.compute_clusters(con, min_articles=3)
        self.assertEqual(stats["clusters"], 3)
        self.assertEqual(stats["noise"], 3)
        self.assertEqual(con.execute("SELECT count(*) FROM cluster_members WHERE news_id LIKE 'unrelated-%'").fetchone()[0], 0)

    def test_writes_clusters_topics_members_and_daily_counts(self):
        con = make_con()
        seed(con)

        stats = cluster.compute_clusters(con, window_hours=72, min_articles=3)

        self.assertNotIn("skipped", stats)
        self.assertIsNotNone(stats["run_id"])
        self.assertEqual(stats["articles"], 13)
        self.assertEqual(stats["clusters"], 3)
        self.assertEqual(stats["noise"], 1)
        self.assertEqual(stats["topics_created"], 3)
        self.assertEqual(stats["topics_matched"], 0)

        run = con.execute(
            "SELECT window_start, window_end, article_count, cluster_count, noise_count "
            "FROM cluster_runs WHERE run_id = ?",
            (stats["run_id"],),
        ).fetchone()
        self.assertEqual(run["window_end"], iso(END))
        self.assertEqual(run["window_start"], iso(END - timedelta(hours=72)))
        self.assertEqual(run["article_count"], 13)
        self.assertEqual(run["cluster_count"], 3)
        self.assertEqual(run["noise_count"], 1)

        clusters = con.execute(
            "SELECT cluster_id, topic_id, size, top_terms_json, centroid_json, "
            "representative_news_ids_json FROM clusters WHERE run_id = ? "
            "ORDER BY cluster_id",
            (stats["run_id"],),
        ).fetchall()
        self.assertEqual(len(clusters), 3)
        seen_terms = set()
        for row in clusters:
            self.assertIsNotNone(row["topic_id"])
            self.assertGreaterEqual(row["size"], 3)
            top_terms = json.loads(row["top_terms_json"])
            centroid = json.loads(row["centroid_json"])
            representatives = json.loads(
                row["representative_news_ids_json"]
            )
            self.assertTrue(top_terms)
            self.assertTrue(centroid)
            self.assertEqual(len(representatives), 3)
            seen_terms.update(top_terms)
        self.assertEqual(len(con.execute("SELECT * FROM topics").fetchall()), 3)

        member_count = con.execute(
            """
            SELECT COUNT(*) FROM cluster_members cm
            JOIN clusters c ON c.cluster_id = cm.cluster_id
            WHERE c.run_id = ?
            """,
            (stats["run_id"],),
        ).fetchone()[0]
        self.assertEqual(member_count, 12)

        representative_count = con.execute(
            """
            SELECT COUNT(*) FROM cluster_members cm
            JOIN clusters c ON c.cluster_id = cm.cluster_id
            WHERE c.run_id = ? AND cm.is_representative = 1
            """,
            (stats["run_id"],),
        ).fetchone()[0]
        self.assertEqual(representative_count, 9)

        daily = con.execute(
            "SELECT topic_id, date_kst, article_count FROM topic_daily"
        ).fetchall()
        self.assertEqual(sum(row["article_count"] for row in daily), 12)
        self.assertTrue(all(row["date_kst"] for row in daily))
        con.close()

    def test_second_run_matches_existing_topics(self):
        con = make_con()
        seed(con)

        first = cluster.compute_clusters(con, window_hours=72, min_articles=3)
        daily_rows = con.execute("SELECT COUNT(*) FROM topic_daily").fetchone()[0]
        second = cluster.compute_clusters(con, window_hours=72, min_articles=3)

        self.assertEqual(second["clusters"], first["clusters"])
        self.assertEqual(second["topics_created"], 0)
        self.assertEqual(second["topics_matched"], first["topics_created"])
        self.assertEqual(
            con.execute("SELECT COUNT(*) FROM topics").fetchone()[0],
            first["topics_created"],
        )
        self.assertEqual(
            con.execute("SELECT COUNT(*) FROM cluster_runs").fetchone()[0], 2
        )
        self.assertEqual(
            con.execute("SELECT COUNT(*) FROM topic_daily").fetchone()[0],
            daily_rows,
        )
        con.close()

    def test_window_excludes_older_articles(self):
        con = make_con()
        seed(con, include_outlier=False)
        add_article(
            con,
            "old-politics",
            END - timedelta(hours=100),
            [("대통령", 1, 1), ("국회", 1, 1)],
        )
        con.commit()

        stats = cluster.compute_clusters(con, window_hours=72, min_articles=3)
        self.assertEqual(stats["articles"], 12)
        member_ids = {
            row[0]
            for row in con.execute(
                """
                SELECT cm.news_id FROM cluster_members cm
                JOIN clusters c ON c.cluster_id = cm.cluster_id
                WHERE c.run_id = ?
                """,
                (stats["run_id"],),
            ).fetchall()
        }
        self.assertNotIn("old-politics", member_ids)
        con.close()

    def test_duplicate_articles_are_excluded(self):
        con = make_con()
        seed(con, include_outlier=False)
        add_article(
            con,
            "duplicate-politics",
            END,
            [("대통령", 1, 1), ("국회", 1, 1)],
            duplicate_of="politics-0",
        )
        con.commit()

        stats = cluster.compute_clusters(con, window_hours=72, min_articles=3)
        self.assertEqual(stats["articles"], 12)
        con.close()

    def test_too_few_articles_skips_without_writing(self):
        con = make_con()
        seed(con, include_outlier=False)

        stats = cluster.compute_clusters(con, window_hours=72, min_articles=40)

        self.assertEqual(stats["skipped"], "not_enough_articles")
        self.assertIsNone(stats["run_id"])
        self.assertEqual(stats["clusters"], 0)
        self.assertEqual(
            con.execute("SELECT COUNT(*) FROM cluster_runs").fetchone()[0], 0
        )
        self.assertEqual(con.execute("SELECT COUNT(*) FROM topics").fetchone()[0], 0)
        con.close()

    def test_no_articles_skips(self):
        con = make_con()
        stats = cluster.compute_clusters(con)
        self.assertEqual(stats["skipped"], "no_articles")
        self.assertEqual(
            con.execute("SELECT COUNT(*) FROM cluster_runs").fetchone()[0], 0
        )
        con.close()


if __name__ == "__main__":
    unittest.main()
