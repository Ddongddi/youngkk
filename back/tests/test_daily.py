"""Unit tests for analytics.daily using an in-memory SQLite database."""
from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path

BACK_DIR = Path(__file__).resolve().parents[1]
if str(BACK_DIR) not in sys.path:
    sys.path.insert(0, str(BACK_DIR))

from analytics import config, daily, db  # noqa: E402

SCHEMA_PATH = BACK_DIR / "src" / "schema.sql"

SOURCES = [
    ("latest", "최신", "https://example.com/latest.xml", "latest"),
    ("politics", "정치", "https://example.com/politics.xml", "section"),
    ("economy", "경제", "https://example.com/economy.xml", "section"),
]


def make_con() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    con.executemany(
        "INSERT INTO sources(id, name, url, kind) VALUES (?, ?, ?, ?)",
        SOURCES,
    )
    con.commit()
    return con


def add_article(
    con: sqlite3.Connection,
    news_id: str,
    date_kst: str,
    *,
    sections: tuple[str, ...] = ("politics",),
    terms: tuple[str, ...] = (),
    duplicate_of: str | None = None,
    source_id: str = "latest",
) -> None:
    published_at = f"{date_kst}T01:00:00.000Z"
    con.execute(
        """
        INSERT INTO articles(
            news_id, title, description, link, published_at, published_date_kst,
            first_seen_at, last_seen_at, source_id, title_norm, duplicate_of
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            news_id, f"title {news_id}", None, f"https://example.com/{news_id}",
            published_at, date_kst, published_at, published_at, source_id,
            f"title{news_id}".lower(), duplicate_of,
        ),
    )
    for section_id in sections:
        con.execute(
            "INSERT INTO article_sections(news_id, section_id) VALUES (?, ?)",
            (news_id, section_id),
        )
    for term in terms:
        con.execute(
            """
            INSERT INTO article_terms(news_id, term, pos, tf_title, tf_desc)
            VALUES (?, ?, 'NNG', 1, 0)
            """,
            (news_id, term),
        )


def add_day(
    con: sqlite3.Connection,
    date_kst: str,
    term_counts: dict[str, int],
    *,
    total: int = 10,
) -> None:
    """Create *total* politics articles, assigning term counts to the first docs."""
    for index in range(total):
        terms = tuple(
            term for term, count in term_counts.items() if index < count
        )
        add_article(
            con,
            f"{date_kst}-{index}",
            date_kst,
            sections=("politics",),
            terms=terms,
        )


def add_fetches(
    con: sqlite3.Connection,
    date_kst: str,
    count: int,
    *,
    errors: int = 0,
    source_id: str = "latest",
) -> None:
    rows = []
    for index in range(count):
        hour = index // 60
        minute = index % 60
        fetched_at = f"{date_kst}T{hour:02d}:{minute:02d}:00.000Z"
        error = "timeout" if index < errors else None
        rows.append((source_id, fetched_at, 200, 1, None, None, 10, error))
    con.executemany(
        """
        INSERT INTO feed_fetches(
            source_id, fetched_at, http_status, item_count,
            oldest_published_at, newest_published_at, duration_ms, error
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )


def coverage_row(con: sqlite3.Connection, date_kst: str) -> sqlite3.Row:
    return con.execute(
        "SELECT * FROM coverage_daily WHERE date_kst = ?", (date_kst,)
    ).fetchone()


def term_row(
    con: sqlite3.Connection, date_kst: str, section_id: str, term: str
) -> sqlite3.Row:
    return con.execute(
        """
        SELECT * FROM term_daily
        WHERE date_kst = ? AND section_id = ? AND term = ?
        """,
        (date_kst, section_id, term),
    ).fetchone()


class CoverageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.con = make_con()

    def tearDown(self) -> None:
        self.con.close()

    def test_counts_and_completeness(self) -> None:
        add_fetches(self.con, "2020-01-01", 96, errors=1)
        add_fetches(self.con, "2020-01-01", 2, source_id="politics")
        add_fetches(self.con, "2020-01-02", 50)
        add_article(self.con, "a1", "2020-01-01")
        add_article(self.con, "a2", "2020-01-01")
        add_article(self.con, "a3", "2020-01-01", duplicate_of="a1")
        self.con.commit()

        stats = daily.compute_coverage(self.con, "2020-01-01", "2020-01-03")
        self.assertEqual(stats["dates"], 3)
        self.assertEqual(stats["complete"], 1)

        day1 = coverage_row(self.con, "2020-01-01")
        self.assertEqual(day1["fetch_count"], 96)
        self.assertEqual(day1["feed_errors"], 1)
        self.assertEqual(day1["expected_fetches"], 96)
        self.assertEqual(day1["article_count"], 2)
        self.assertEqual(day1["is_complete"], 1)
        self.assertIsNotNone(day1["first_fetch_at"])
        self.assertIsNotNone(day1["last_fetch_at"])

        day2 = coverage_row(self.con, "2020-01-02")
        self.assertEqual(day2["fetch_count"], 50)
        self.assertEqual(day2["is_complete"], 0)

        # An explicitly requested gap day gets a zero row.
        day3 = coverage_row(self.con, "2020-01-03")
        self.assertEqual(day3["fetch_count"], 0)
        self.assertEqual(day3["article_count"], 0)
        self.assertEqual(day3["is_complete"], 0)

    def test_today_is_never_complete(self) -> None:
        today = db.today_kst()
        add_fetches(self.con, today, 96)
        self.con.commit()

        daily.compute_coverage(self.con, today, today)
        row = coverage_row(self.con, today)
        self.assertEqual(row["fetch_count"], 96)
        self.assertEqual(row["is_complete"], 0)

    def test_empty_database_is_safe(self) -> None:
        stats = daily.compute_coverage(self.con)
        self.assertEqual(stats["dates"], 0)
        self.assertEqual(stats["fetch_count"], 0)


class ArticleDailyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.con = make_con()

    def tearDown(self) -> None:
        self.con.close()

    def test_all_and_section_counts_exclude_duplicates(self) -> None:
        add_article(self.con, "a1", "2020-01-01", sections=("politics",))
        add_article(
            self.con, "a2", "2020-01-01", sections=("politics", "economy")
        )
        add_article(
            self.con, "a3", "2020-01-01", sections=("economy",), duplicate_of="a1"
        )
        add_article(self.con, "a4", "2020-01-02", sections=("politics",))
        self.con.commit()

        daily.compute_article_daily(self.con, "2020-01-01", "2020-01-02")
        rows = {
            (row["date_kst"], row["section_id"]): row["article_count"]
            for row in self.con.execute(
                "SELECT date_kst, section_id, article_count FROM article_daily"
            )
        }
        self.assertEqual(rows[("2020-01-01", "all")], 2)
        self.assertEqual(rows[("2020-01-01", "politics")], 2)
        self.assertEqual(rows[("2020-01-01", "economy")], 1)
        self.assertEqual(rows[("2020-01-02", "all")], 1)
        self.assertEqual(rows[("2020-01-02", "politics")], 1)
        self.assertNotIn(("2020-01-01", "latest"), rows)

        # Recomputing must not double-count.
        daily.compute_article_daily(self.con, "2020-01-01", "2020-01-02")
        count = self.con.execute(
            "SELECT COUNT(*) FROM article_daily WHERE date_kst = '2020-01-01'"
        ).fetchone()[0]
        self.assertEqual(count, 3)


class TermDailyTest(unittest.TestCase):
    BASELINE_DATES = [f"2020-01-0{day}" for day in range(1, 8)]
    TARGET_DATE = "2020-01-08"

    def setUp(self) -> None:
        self.con = make_con()
        for date_key in self.BASELINE_DATES[:6]:
            add_day(self.con, date_key, {"정치": 3})
        add_day(self.con, self.BASELINE_DATES[6], {"정치": 3, "지속": 5})
        add_day(
            self.con,
            self.TARGET_DATE,
            {"정치": 3, "새이슈": 5, "지속": 3, "소수": 2, "희귀": 1},
        )
        for date_key in [*self.BASELINE_DATES, self.TARGET_DATE]:
            add_fetches(self.con, date_key, 96)
        self.con.commit()

        daily.compute_coverage(
            self.con, self.BASELINE_DATES[0], self.TARGET_DATE
        )
        daily.compute_article_daily(
            self.con, self.BASELINE_DATES[0], self.TARGET_DATE
        )
        daily.compute_term_daily(
            self.con, self.BASELINE_DATES[0], self.TARGET_DATE
        )

    def tearDown(self) -> None:
        self.con.close()

    def test_burst_values_for_new_term(self) -> None:
        row = term_row(self.con, self.TARGET_DATE, "politics", "새이슈")
        self.assertIsNotNone(row)
        self.assertEqual(row["doc_count"], 5)
        self.assertEqual(row["total_docs"], 10)
        self.assertAlmostEqual(row["share"], 0.5)
        self.assertEqual(row["baseline_share"], 0.0)
        self.assertEqual(row["baseline_days"], config.BASELINE_DAYS)
        self.assertIsNone(row["lift"])
        self.assertAlmostEqual(row["burst_score"], 5.0)
        self.assertEqual(row["is_new"], 1)
        self.assertEqual(row["persistent"], 0)
        self.assertEqual(row["partial"], 0)

    def test_stable_term_has_zero_score(self) -> None:
        row = term_row(self.con, self.TARGET_DATE, "politics", "정치")
        self.assertEqual(row["doc_count"], 3)
        self.assertAlmostEqual(row["baseline_share"], 0.3)
        self.assertEqual(row["baseline_days"], config.BASELINE_DAYS)
        self.assertAlmostEqual(row["lift"], 1.0)
        self.assertAlmostEqual(row["burst_score"], 0.0)
        self.assertEqual(row["is_new"], 0)

    def test_row_storage_thresholds(self) -> None:
        # Two documents is enough to store, but not enough to score a burst.
        row = term_row(self.con, self.TARGET_DATE, "politics", "소수")
        self.assertIsNotNone(row)
        self.assertEqual(row["doc_count"], 2)
        self.assertEqual(row["baseline_days"], config.BASELINE_DAYS)
        self.assertIsNone(row["burst_score"])
        self.assertIsNone(row["lift"])

        # Below MIN_TERM_DOC_COUNT no row is stored.
        self.assertIsNone(
            term_row(self.con, self.TARGET_DATE, "politics", "희귀")
        )

    def test_persistence_uses_previous_day_score(self) -> None:
        previous = term_row(
            self.con, self.BASELINE_DATES[6], "politics", "지속"
        )
        self.assertIsNotNone(previous)
        self.assertAlmostEqual(previous["burst_score"], 5.0)
        self.assertEqual(previous["is_new"], 1)

        current = term_row(self.con, self.TARGET_DATE, "politics", "지속")
        self.assertEqual(current["persistent"], 1)
        self.assertEqual(current["is_new"], 0)

    def test_all_section_is_independent(self) -> None:
        row = term_row(self.con, self.TARGET_DATE, "all", "새이슈")
        self.assertIsNotNone(row)
        self.assertEqual(row["doc_count"], 5)
        self.assertEqual(row["total_docs"], 10)
        self.assertAlmostEqual(row["burst_score"], 5.0)

    def test_combined_burst_requires_successful_history_for_both_publishers(self) -> None:
        self.con.execute("INSERT INTO sources VALUES ('yna', 'Yonhap', 'https://example.test/yna', 'latest')")
        for day in (*self.BASELINE_DATES[:4], self.TARGET_DATE):
            add_fetches(self.con, day, 96, source_id="yna")
        add_fetches(self.con, self.BASELINE_DATES[4], 96, errors=96, source_id="yna")
        self.con.commit()

        daily.compute_term_daily(self.con, self.TARGET_DATE, self.TARGET_DATE)
        result = term_row(self.con, self.TARGET_DATE, "all", "새이슈")
        self.assertEqual(result["baseline_days"], 4)
        self.assertIsNone(result["burst_score"])
        self.assertEqual(result["is_new"], 0)
        self.assertEqual(term_row(self.con, self.TARGET_DATE, "politics", "새이슈")["burst_score"], 5.0)

        add_fetches(self.con, self.BASELINE_DATES[5], 96, source_id="yna")
        self.con.commit()
        daily.compute_term_daily(self.con, self.TARGET_DATE, self.TARGET_DATE)
        result = term_row(self.con, self.TARGET_DATE, "all", "새이슈")
        self.assertEqual(result["baseline_days"], 5)
        self.assertEqual(result["burst_score"], 5.0)

    def test_recompute_is_idempotent(self) -> None:
        query = """
            SELECT date_kst, section_id, term, doc_count, total_docs, share,
                   baseline_share, baseline_days, lift, burst_score,
                   is_new, persistent, partial
            FROM term_daily
            ORDER BY date_kst, section_id, term
        """
        before = [tuple(row) for row in self.con.execute(query)]
        daily.compute_term_daily(
            self.con, self.BASELINE_DATES[0], self.TARGET_DATE
        )
        after = [tuple(row) for row in self.con.execute(query)]
        self.assertEqual(before, after)

    def test_incomplete_coverage_days_are_excluded(self) -> None:
        self.con.execute(
            "UPDATE coverage_daily SET is_complete = 0 WHERE date_kst = '2020-01-06'"
        )
        self.con.commit()
        daily.compute_term_daily(self.con, self.TARGET_DATE, self.TARGET_DATE)

        row = term_row(self.con, self.TARGET_DATE, "politics", "새이슈")
        self.assertEqual(row["baseline_days"], config.BASELINE_DAYS - 1)
        self.assertAlmostEqual(row["burst_score"], 5.0)

        self.con.execute(
            """
            UPDATE coverage_daily SET is_complete = 0
            WHERE date_kst IN ('2020-01-01', '2020-01-02', '2020-01-03', '2020-01-04')
            """
        )
        self.con.commit()
        daily.compute_term_daily(self.con, self.TARGET_DATE, self.TARGET_DATE)

        row = term_row(self.con, self.TARGET_DATE, "politics", "새이슈")
        self.assertEqual(row["baseline_days"], 2)
        self.assertIsNone(row["burst_score"])
        self.assertIsNone(row["lift"])


class DailyOrchestrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.con = make_con()

    def tearDown(self) -> None:
        self.con.close()

    def test_empty_database(self) -> None:
        stats = daily.compute_daily(self.con)
        self.assertEqual(stats["coverage"]["dates"], config.DAILY_LOOKBACK_DAYS)
        self.assertEqual(stats["article_daily"]["rows"], 0)
        self.assertEqual(stats["term_daily"]["rows"], 0)

        # Direct calls on an empty database must also be safe.
        self.assertEqual(daily.compute_article_daily(self.con)["dates"], 0)
        self.assertEqual(daily.compute_term_daily(self.con)["dates"], 0)

    def test_today_rows_are_partial(self) -> None:
        today = db.today_kst()
        add_day(self.con, today, {"정치": 3})
        add_fetches(self.con, today, 96)
        self.con.commit()

        daily.compute_coverage(self.con, today, today)
        daily.compute_article_daily(self.con, today, today)
        daily.compute_term_daily(self.con, today, today)

        row = term_row(self.con, today, "politics", "정치")
        self.assertIsNotNone(row)
        self.assertEqual(row["partial"], 1)
        self.assertEqual(row["baseline_days"], 0)
        self.assertIsNone(row["burst_score"])

        all_row = term_row(self.con, today, "all", "정치")
        self.assertEqual(all_row["partial"], 1)


if __name__ == "__main__":
    unittest.main()
