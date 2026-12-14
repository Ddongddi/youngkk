"""Tests for analytics.morphology (stdlib unittest only)."""
from __future__ import annotations

import sqlite3
import sys
import unicodedata
import unittest
from pathlib import Path

BACK_DIR = Path(__file__).resolve().parents[1]
if str(BACK_DIR) not in sys.path:
    sys.path.insert(0, str(BACK_DIR))

from analytics import morphology  # noqa: E402

try:
    import kiwipiepy  # noqa: F401
except ImportError:  # pragma: no cover - depends on the environment
    kiwipiepy = None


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
    title: str,
    description: str = "",
    published_at: str = "2026-12-01T00:00:00Z",
    date_kst: str = "2026-12-01",
    duplicate_of: str | None = None,
) -> None:
    con.execute(
        """
        INSERT INTO articles(
            news_id, title, description, link, published_at, published_date_kst,
            first_seen_at, last_seen_at, source_id, duplicate_of
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'latest', ?)
        """,
        (
            news_id,
            title,
            description,
            f"https://example.test/{news_id}",
            published_at,
            date_kst,
            published_at,
            published_at,
            duplicate_of,
        ),
    )


@unittest.skipIf(kiwipiepy is None, "kiwipiepy is not installed")
class AnalyzeTextTest(unittest.TestCase):
    def test_extracts_nouns_and_applies_synonyms(self) -> None:
        result = morphology.analyze_text(
            "국민의힘과 더불어민주당, 인공지능 예산 논의",
            "AI 반도체 지원 확대",
        )
        self.assertEqual(result["국민의힘"]["tf_title"], 1)
        self.assertEqual(result["국민의힘"]["tf_desc"], 0)
        self.assertEqual(result["국민의힘"]["pos"], "NNP")
        self.assertEqual(result["민주당"]["tf_title"], 1)  # 더불어민주당 -> 민주당
        self.assertNotIn("더불어민주당", result)
        self.assertEqual(result["인공지능"]["tf_title"], 1)
        self.assertEqual(result["인공지능"]["tf_desc"], 1)  # AI -> 인공지능
        self.assertNotIn("ai", result)
        self.assertEqual(result["반도체"]["tf_desc"], 1)
        for term in ("예산", "논의", "지원", "확대"):
            self.assertIn(term, result)
        for particle in ("과", "이", "을"):
            self.assertNotIn(particle, result)

    def test_one_character_synonym_variant_maps_to_canonical(self) -> None:
        result = morphology.analyze_text("미 대통령이 방한했다")
        self.assertIn("미국", result)
        self.assertEqual(result["미국"]["tf_title"], 1)
        self.assertNotIn("미", result)

    def test_lowercases_latin_and_drops_punctuation(self) -> None:
        result = morphology.analyze_text("BTS 공연, 2NE1 컴백")
        self.assertIn("bts", result)
        self.assertNotIn("BTS", result)
        self.assertIn("공연", result)
        self.assertIn("컴백", result)

    def test_nfd_input_is_normalized(self) -> None:
        title = unicodedata.normalize("NFD", "국민의힘 인공지능")
        result = morphology.analyze_text(title)
        self.assertIn("국민의힘", result)
        self.assertIn("인공지능", result)

    def test_empty_text_returns_empty_dict(self) -> None:
        self.assertEqual(morphology.analyze_text(""), {})
        self.assertEqual(morphology.analyze_text("   ", ""), {})
        self.assertEqual(morphology.analyze_text("", "  "), {})

    def test_stopwords_and_digits_are_dropped(self) -> None:
        result = morphology.analyze_text("기자 뉴스 속보 2026")
        self.assertNotIn("기자", result)
        self.assertNotIn("뉴스", result)
        self.assertNotIn("속보", result)
        for term in result:
            self.assertFalse(term.isdigit())


@unittest.skipIf(kiwipiepy is None, "kiwipiepy is not installed")
class EnsureArticleTermsTest(unittest.TestCase):
    def test_analyzes_new_non_duplicate_articles(self) -> None:
        con = _new_db()
        self.addCleanup(con.close)
        _insert_article(con, "a1", "국민의힘 인공지능 예산", "AI 반도체")
        _insert_article(con, "a2", "국민의힘 인공지능 예산", "AI 반도체", duplicate_of="a1")
        con.commit()

        processed = morphology.ensure_article_terms(con)
        self.assertEqual(processed, 1)
        rows = {
            row["term"]: row
            for row in con.execute("SELECT * FROM article_terms WHERE news_id = 'a1'")
        }
        self.assertIn("국민의힘", rows)
        self.assertIn("인공지능", rows)
        self.assertNotIn("더불어민주당", rows)
        self.assertEqual(
            con.execute("SELECT COUNT(*) FROM article_terms WHERE news_id = 'a2'").fetchone()[0],
            0,
        )

    def test_is_idempotent_and_handles_empty_articles(self) -> None:
        con = _new_db()
        self.addCleanup(con.close)
        _insert_article(con, "a1", "국민의힘 인공지능 예산")
        _insert_article(con, "empty", "")
        con.commit()

        first = morphology.ensure_article_terms(con)
        self.assertEqual(first, 2)
        count_after_first = con.execute("SELECT COUNT(*) FROM article_terms WHERE news_id = 'a1'").fetchone()[0]
        self.assertGreater(count_after_first, 0)
        self.assertEqual(
            con.execute("SELECT COUNT(*) FROM article_terms WHERE news_id = 'empty'").fetchone()[0],
            0,
        )

        # The term-less article remains a candidate; term rows are never duplicated.
        second = morphology.ensure_article_terms(con)
        self.assertEqual(second, 1)
        self.assertEqual(
            con.execute("SELECT COUNT(*) FROM article_terms WHERE news_id = 'a1'").fetchone()[0],
            count_after_first,
        )

    def test_limit_processes_oldest_first(self) -> None:
        con = _new_db()
        self.addCleanup(con.close)
        _insert_article(con, "a1", "국민의힘 예산", published_at="2026-12-01T00:00:00Z", date_kst="2026-12-01")
        _insert_article(con, "a2", "민주당 예산", published_at="2026-12-02T00:00:00Z", date_kst="2026-12-02")
        _insert_article(con, "a3", "인공지능 예산", published_at="2026-12-03T00:00:00Z", date_kst="2026-12-03")
        con.commit()

        self.assertEqual(morphology.ensure_article_terms(con, limit=2), 2)
        done = {
            row[0]
            for row in con.execute("SELECT DISTINCT news_id FROM article_terms")
        }
        self.assertEqual(done, {"a1", "a2"})
        self.assertEqual(morphology.ensure_article_terms(con, limit=2), 1)
        self.assertEqual(morphology.ensure_article_terms(con, limit=2), 0)


if __name__ == "__main__":
    unittest.main()
