"""Tests for analytics.keywords (stdlib unittest only)."""
from __future__ import annotations

import math
import sqlite3
import sys
import unittest
from pathlib import Path

BACK_DIR = Path(__file__).resolve().parents[1]
if str(BACK_DIR) not in sys.path:
    sys.path.insert(0, str(BACK_DIR))

from analytics import keywords  # noqa: E402


def _new_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript((BACK_DIR / "src" / "schema.sql").read_text(encoding="utf-8"))
    con.execute(
        "INSERT INTO sources(id, name, url, kind) VALUES ('latest', '최신', 'https://example.test/rss', 'latest')"
    )
    con.commit()
    return con


def _insert_article(
    con: sqlite3.Connection,
    news_id: str,
    date_kst: str,
    terms: list[tuple[str, int, int]],
    duplicate_of: str | None = None,
) -> None:
    published_at = f"{date_kst}T00:00:00Z"
    con.execute(
        """
        INSERT INTO articles(
            news_id, title, description, link, published_at, published_date_kst,
            first_seen_at, last_seen_at, source_id, duplicate_of
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'latest', ?)
        """,
        (
            news_id,
            f"title {news_id}",
            "",
            f"https://example.test/{news_id}",
            published_at,
            date_kst,
            published_at,
            published_at,
            duplicate_of,
        ),
    )
    con.executemany(
        "INSERT INTO article_terms(news_id, term, pos, tf_title, tf_desc) VALUES (?, ?, 'NNG', ?, ?)",
        [(news_id, term, tf_title, tf_desc) for term, tf_title, tf_desc in terms],
    )


def _seed_corpus(con: sqlite3.Connection) -> None:
    # 4 documents, 2 eligible terms (alpha/beta appear in 2 of 4 docs).
    _insert_article(con, "a", "2026-12-01", [("alpha", 2, 1), ("beta", 1, 0)])
    _insert_article(con, "b", "2026-12-02", [("alpha", 1, 0), ("common", 1, 0)])
    _insert_article(con, "c", "2026-12-03", [("beta", 1, 0), ("common", 1, 0)])
    _insert_article(con, "d", "2026-12-04", [("common", 1, 0), ("gamma", 1, 0)])
    con.commit()


class TfidfScoresTest(unittest.TestCase):
    def test_scores_match_the_idf_formula(self) -> None:
        docs = {
            "d1": {"a": 1.0, "b": 1.0},
            "d2": {"a": 1.0},
            "d3": {"b": 1.0, "c": 1.0},
        }
        scores = keywords.tfidf_scores(docs)
        n = 3
        idf_a = math.log((n - 2 + 0.5) / (2 + 0.5) + 1.0)
        idf_c = math.log((n - 1 + 0.5) / (1 + 0.5) + 1.0)
        self.assertAlmostEqual(scores["d1"]["a"], idf_a)
        self.assertAlmostEqual(scores["d2"]["a"], idf_a)
        self.assertAlmostEqual(scores["d3"]["c"], idf_c)
        self.assertAlmostEqual(scores["d1"]["b"], idf_a)

    def test_weight_multiplies_idf(self) -> None:
        scores = keywords.tfidf_scores({"d1": {"a": 3.0}, "d2": {"a": 1.0}})
        idf = math.log((2 - 2 + 0.5) / (2 + 0.5) + 1.0)
        self.assertAlmostEqual(scores["d1"]["a"], 3.0 * idf)
        self.assertAlmostEqual(scores["d2"]["a"], 1.0 * idf)

    def test_empty_corpus(self) -> None:
        self.assertEqual(keywords.tfidf_scores({}), {})


class ComputeKeywordsTest(unittest.TestCase):
    def test_top_terms_idf_and_term_stats(self) -> None:
        con = _new_db()
        self.addCleanup(con.close)
        _seed_corpus(con)

        stats = keywords.compute_keywords(con, window_days=30)
        self.assertEqual(stats, {"documents": 4, "terms": 3, "keywords": 5})

        # common has df=4 (> 50%); gamma is a singleton but stays in the
        # per-article keyword list because it can identify that article.
        terms = {row["term"] for row in con.execute("SELECT term FROM term_stats")}
        self.assertEqual(terms, {"alpha", "beta", "gamma"})

        idf = math.log(2.0)
        rows = {row["term"]: row for row in con.execute("SELECT * FROM term_stats")}
        self.assertEqual(rows["alpha"]["df"], 2)
        self.assertEqual(rows["alpha"]["total_docs"], 4)
        self.assertAlmostEqual(rows["alpha"]["idf"], idf)
        self.assertEqual(rows["alpha"]["first_seen_at"], "2026-12-01")
        self.assertEqual(rows["alpha"]["last_seen_at"], "2026-12-02")
        self.assertEqual(rows["beta"]["first_seen_at"], "2026-12-01")
        self.assertEqual(rows["beta"]["last_seen_at"], "2026-12-03")
        self.assertTrue(rows["alpha"]["updated_at"])

        per_doc = {}
        for row in con.execute("SELECT * FROM article_keywords ORDER BY news_id, rank_no"):
            per_doc.setdefault(row["news_id"], []).append(row)

        self.assertEqual([row["term"] for row in per_doc["a"]], ["alpha", "beta"])
        self.assertEqual([row["rank_no"] for row in per_doc["a"]], [1, 2])
        self.assertAlmostEqual(per_doc["a"][0]["score"], (1.0 + math.log(5.0)) * idf)
        self.assertAlmostEqual(per_doc["a"][1]["score"], (1.0 + math.log(2.0)) * idf)
        self.assertEqual([row["term"] for row in per_doc["b"]], ["alpha"])
        self.assertEqual([row["term"] for row in per_doc["c"]], ["beta"])
        self.assertEqual([row["term"] for row in per_doc["d"]], ["gamma"])

    def test_is_idempotent(self) -> None:
        con = _new_db()
        self.addCleanup(con.close)
        _seed_corpus(con)

        first = keywords.compute_keywords(con, window_days=30)
        second = keywords.compute_keywords(con, window_days=30)
        self.assertEqual(first, second)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM term_stats").fetchone()[0], 3)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM article_keywords").fetchone()[0], 5)

    def test_window_uses_latest_database_date(self) -> None:
        con = _new_db()
        self.addCleanup(con.close)
        _seed_corpus(con)

        # Wall clock is 2026-12-14; the corpus is in 2026-12, so a wall-clock
        # end date would still work here. The real check is the document count.
        stats = keywords.compute_keywords(con, window_days=2)
        self.assertEqual(stats["documents"], 2)  # only 12-03 and 12-04

        stats = keywords.compute_keywords(con, window_days=3)
        self.assertEqual(stats["documents"], 3)  # 12-02 .. 12-04

    def test_duplicates_are_excluded(self) -> None:
        con = _new_db()
        self.addCleanup(con.close)
        _seed_corpus(con)
        _insert_article(
            con,
            "dup",
            "2026-12-05",
            [("delta", 1, 0), ("common", 1, 0)],
            duplicate_of="a",
        )
        con.commit()

        stats = keywords.compute_keywords(con, window_days=30)
        self.assertEqual(stats["documents"], 4)
        terms = {row["term"] for row in con.execute("SELECT term FROM term_stats")}
        self.assertNotIn("delta", terms)

    def test_empty_database(self) -> None:
        con = _new_db()
        self.addCleanup(con.close)
        self.assertEqual(
            keywords.compute_keywords(con),
            {"documents": 0, "terms": 0, "keywords": 0},
        )

    def test_window_days_is_sanitized(self) -> None:
        con = _new_db()
        self.addCleanup(con.close)
        _seed_corpus(con)
        self.assertEqual(keywords.compute_keywords(con, window_days=0)["documents"], 1)
        self.assertEqual(keywords.compute_keywords(con, window_days=-5)["documents"], 1)


if __name__ == "__main__":
    unittest.main()
