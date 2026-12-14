"""Daily aggregates: fetch coverage, article counts, and term bursts.

All writes are idempotent: a date range can be recomputed at any time.
Transactions are kept short by reading first and deleting/inserting second.
"""
from __future__ import annotations

import math
import os
from collections import Counter, defaultdict
from contextlib import contextmanager
from typing import Iterator

from analytics import burst, config, db

# Must match SBS_REFRESH_MINUTES in the Node collector (default 15 minutes).
FEED_INTERVAL_MINUTES = int(os.environ.get("SBS_REFRESH_MINUTES", "15"))
EXPECTED_FETCHES_PER_DAY = math.floor((24 * 60) / FEED_INTERVAL_MINUTES)  # 96 by default
COMPLETE_FETCH_FRACTION = 0.85
IS_NEW_WINDOW_DAYS = 30


@contextmanager
def _transaction(con) -> Iterator[None]:
    try:
        yield
    except Exception:
        con.rollback()
        raise
    else:
        con.commit()


def _bounds(con, sql: str) -> tuple[str | None, str | None]:
    row = con.execute(sql).fetchone()
    if row is None:
        return None, None
    return row[0], row[1]


def _resolve_range(
    date_from: str | None,
    date_to: str | None,
    default_from: str | None,
    default_to: str | None,
) -> tuple[str | None, str | None]:
    """Fill in missing bounds; return (None, None) when there is nothing to do."""
    if date_from is None and date_to is None:
        date_from, date_to = default_from, default_to
    elif date_from is None:
        date_from = default_from if default_from is not None and default_from <= date_to else date_to
    elif date_to is None:
        date_to = default_to if default_to is not None and default_to >= date_from else date_from
    if date_from is None or date_to is None or date_from > date_to:
        return None, None
    return date_from, date_to


def compute_coverage(con, date_from: str | None = None, date_to: str | None = None) -> dict:
    """Rebuild coverage_daily rows for a KST date range.

    A day is complete only when it is in the past and the number of feed
    fetches reaches 85% of the 15-minute schedule (81 of 96).
    """
    default_from, default_to = _bounds(
        con,
        """
        SELECT MIN(date(fetched_at, '+9 hours')), MAX(date(fetched_at, '+9 hours'))
        FROM feed_fetches WHERE fetched_at IS NOT NULL
        """,
    )
    date_from, date_to = _resolve_range(date_from, date_to, default_from, default_to)
    if date_from is None:
        return {"dates": 0, "complete": 0, "fetch_count": 0, "feed_errors": 0,
                "from": None, "to": None}

    fetch_rows = con.execute(
        """
        SELECT date(fetched_at, '+9 hours') AS date_kst,
               COUNT(DISTINCT fetched_at) AS fetch_count,
               SUM(CASE WHEN error IS NOT NULL THEN 1 ELSE 0 END) AS feed_errors,
               MIN(fetched_at) AS first_fetch_at,
               MAX(fetched_at) AS last_fetch_at
        FROM feed_fetches
        WHERE date(fetched_at, '+9 hours') BETWEEN ? AND ?
        GROUP BY date_kst
        """,
        (date_from, date_to),
    ).fetchall()
    by_date = {row[0]: row for row in fetch_rows}

    article_rows = con.execute(
        """
        SELECT published_date_kst, COUNT(*)
        FROM articles
        WHERE duplicate_of IS NULL AND published_date_kst BETWEEN ? AND ?
        GROUP BY published_date_kst
        """,
        (date_from, date_to),
    ).fetchall()
    article_counts = {row[0]: int(row[1]) for row in article_rows}

    today = db.today_kst()
    computed_at = db.now_iso()
    complete_threshold = math.floor(EXPECTED_FETCHES_PER_DAY * COMPLETE_FETCH_FRACTION)
    payload = []
    complete_days = 0
    total_fetches = 0
    total_errors = 0

    for date_key in db.date_range(date_from, date_to):
        row = by_date.get(date_key)
        fetch_count = int(row[1]) if row else 0
        feed_errors = int(row[2] or 0) if row else 0
        first_fetch_at = row[3] if row else None
        last_fetch_at = row[4] if row else None
        article_count = article_counts.get(date_key, 0)
        is_complete = 1 if (date_key < today and fetch_count >= complete_threshold) else 0
        complete_days += is_complete
        total_fetches += fetch_count
        total_errors += feed_errors
        payload.append((
            date_key, first_fetch_at, last_fetch_at, fetch_count,
            EXPECTED_FETCHES_PER_DAY, feed_errors, article_count,
            is_complete, computed_at,
        ))

    with _transaction(con):
        con.executemany(
            """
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
            """,
            payload,
        )

    return {
        "dates": len(payload),
        "complete": complete_days,
        "fetch_count": total_fetches,
        "feed_errors": total_errors,
        "from": date_from,
        "to": date_to,
    }


def compute_article_daily(con, date_from: str | None = None, date_to: str | None = None) -> dict:
    """Rebuild article_daily for ``all`` and every real section."""
    default_from, default_to = _bounds(
        con,
        """
        SELECT MIN(published_date_kst), MAX(published_date_kst)
        FROM articles
        WHERE duplicate_of IS NULL AND published_date_kst IS NOT NULL
        """,
    )
    date_from, date_to = _resolve_range(date_from, date_to, default_from, default_to)
    if date_from is None:
        return {"dates": 0, "rows": 0, "from": None, "to": None}

    dates = db.date_range(date_from, date_to)

    all_rows = con.execute(
        """
        SELECT published_date_kst, COUNT(*)
        FROM articles
        WHERE duplicate_of IS NULL AND published_date_kst BETWEEN ? AND ?
        GROUP BY published_date_kst
        """,
        (date_from, date_to),
    ).fetchall()

    section_rows = con.execute(
        """
        SELECT a.published_date_kst, s.section_id, COUNT(*)
        FROM article_sections s
        JOIN articles a ON a.news_id = s.news_id
        JOIN sources src ON src.id = s.section_id AND src.kind = 'section'
        WHERE a.duplicate_of IS NULL AND a.published_date_kst BETWEEN ? AND ?
        GROUP BY a.published_date_kst, s.section_id
        """,
        (date_from, date_to),
    ).fetchall()

    payload: list[tuple[str, str, int]] = [
        (row[0], "all", int(row[1])) for row in all_rows
    ]
    payload.extend(
        (row[0], row[1], int(row[2])) for row in section_rows
    )

    with _transaction(con):
        con.execute(
            "DELETE FROM article_daily WHERE date_kst BETWEEN ? AND ?",
            (date_from, date_to),
        )
        if payload:
            con.executemany(
                "INSERT INTO article_daily(date_kst, section_id, article_count) VALUES (?, ?, ?)",
                payload,
            )

    return {"dates": len(dates), "rows": len(payload), "from": date_from, "to": date_to}


def compute_term_daily(con, date_from: str | None = None, date_to: str | None = None) -> dict:
    """Rebuild term_daily and score bursts for a KST date range.

    Baseline shares come from the previous ``config.BASELINE_DAYS`` calendar
    days for the same section and term.  Only days whose coverage_daily row is
    marked complete contribute a baseline value; a complete day without a
    term_daily row contributes a zero share (the term was below the storage
    threshold, i.e. effectively absent).
    """
    default_from, default_to = _bounds(
        con, "SELECT MIN(date_kst), MAX(date_kst) FROM article_daily"
    )
    date_from, date_to = _resolve_range(date_from, date_to, default_from, default_to)
    if date_from is None:
        return {"dates": 0, "rows": 0, "scored": 0, "from": None, "to": None}

    dates = db.date_range(date_from, date_to)
    today = db.today_kst()
    computed_at = db.now_iso()

    section_ids = ["all"] + [
        str(row[0])
        for row in con.execute("SELECT id FROM sources WHERE kind = 'section' ORDER BY id")
    ]
    known_sections = set(section_ids)

    baseline_start = db.add_days(date_from, -config.BASELINE_DAYS)
    lookback_end = db.add_days(date_from, -1)

    # article_daily totals are needed for the target range and for baselines.
    totals: dict[str, dict[str, int]] = {section_id: {} for section_id in section_ids}
    for section_id, date_key, count in con.execute(
        """
        SELECT section_id, date_kst, article_count
        FROM article_daily
        WHERE date_kst BETWEEN ? AND ?
        """,
        (baseline_start, date_to),
    ):
        if section_id in known_sections:
            totals[section_id][date_key] = int(count)

    complete_dates = {
        row[0]
        for row in con.execute(
            """
            SELECT date_kst FROM coverage_daily
            WHERE is_complete = 1 AND date_kst BETWEEN ? AND ?
            """,
            (baseline_start, date_to),
        )
    }
    latest_feed_coverage = {
        row[0]: (bool(row[1]), bool(row[2]))
        for row in con.execute(
            """
            SELECT date_kst, all_latest_feeds_present, is_comparable
            FROM latest_feed_coverage WHERE date_kst BETWEEN ? AND ?
            """,
            (baseline_start, date_to),
        )
    }
    comparable_dates = {date_key for date_key, (_, comparable) in latest_feed_coverage.items() if comparable}

    # Term document counts by date: drives both the 'all' aggregate and the
    # rolling 30-day "new term" window.  Counts below MIN_TERM_DOC_COUNT are
    # kept here because they still matter for novelty detection.
    is_new_start = db.add_days(date_from, -IS_NEW_WINDOW_DAYS)
    term_counts_by_date: dict[str, dict[str, int]] = defaultdict(dict)
    for date_key, term, count in con.execute(
        """
        SELECT a.published_date_kst, t.term, COUNT(*)
        FROM article_terms t
        JOIN articles a ON a.news_id = t.news_id
        WHERE a.duplicate_of IS NULL
          AND a.published_date_kst BETWEEN ? AND ?
        GROUP BY a.published_date_kst, t.term
        """,
        (is_new_start, date_to),
    ):
        term_counts_by_date[date_key][term] = int(count)

    window_counts: Counter[str] = Counter()
    for date_key, counts in term_counts_by_date.items():
        if is_new_start <= date_key < date_from:
            window_counts.update(counts)

    # Sliding cache of term_daily shares for baseline days.
    baseline_cache: dict[str, dict[str, dict[str, float]]] = {
        section_id: {} for section_id in section_ids
    }
    for section_id, date_key, term, share in con.execute(
        """
        SELECT section_id, date_kst, term, share
        FROM term_daily
        WHERE date_kst BETWEEN ? AND ?
        """,
        (baseline_start, lookback_end),
    ):
        if section_id in known_sections:
            baseline_cache[section_id].setdefault(date_key, {})[term] = float(share)

    prev_scores: dict[str, dict[str, float]] = {
        section_id: {} for section_id in section_ids
    }
    for section_id, term, score in con.execute(
        """
        SELECT section_id, term, burst_score
        FROM term_daily
        WHERE date_kst = ? AND burst_score IS NOT NULL
        """,
        (db.add_days(date_from, -1),),
    ):
        if section_id in known_sections:
            prev_scores[section_id][term] = float(score)

    total_rows = 0
    scored_rows = 0

    for date_key in dates:
        section_terms: dict[str, dict[str, int]] = defaultdict(dict)
        for section_id, term, count in con.execute(
            """
            SELECT s.section_id, t.term, COUNT(*)
            FROM article_terms t
            JOIN articles a ON a.news_id = t.news_id
            JOIN article_sections s ON s.news_id = a.news_id
            JOIN sources src ON src.id = s.section_id AND src.kind = 'section'
            WHERE a.duplicate_of IS NULL AND a.published_date_kst = ?
            GROUP BY s.section_id, t.term
            """,
            (date_key,),
        ):
            if section_id in known_sections:
                section_terms[section_id][term] = int(count)

        all_terms = term_counts_by_date.get(date_key, {})
        baseline_dates = [
            db.add_days(date_key, -offset)
            for offset in range(1, config.BASELINE_DAYS + 1)
        ]
        partial = 1 if date_key == today else 0

        payload = []
        new_shares_by_section: dict[str, dict[str, float]] = {}
        new_scores_by_section: dict[str, dict[str, float]] = {}
        target_present, target_comparable = latest_feed_coverage.get(date_key, (False, False))
        previous_date = db.add_days(date_key, -1)

        for section_id in section_ids:
            total_docs = totals[section_id].get(date_key, 0)
            if total_docs <= 0:
                new_shares_by_section[section_id] = {}
                new_scores_by_section[section_id] = {}
                continue

            history_dates = comparable_dates if section_id == "all" else complete_dates
            can_score = section_id != "all" or (target_present if partial else target_comparable)
            valid_baseline_dates = [
                baseline_date
                for baseline_date in baseline_dates
                if can_score and baseline_date in history_dates
                and totals[section_id].get(baseline_date, 0) > 0
                and baseline_date in baseline_cache[section_id]
            ]

            terms = all_terms if section_id == "all" else section_terms.get(section_id, {})
            new_shares: dict[str, float] = {}
            new_scores: dict[str, float] = {}
            history_ready = can_score and sum(
                1 for history_date in history_dates if history_date < date_key
            ) >= config.MIN_BASELINE_DAYS

            for term, doc_count in terms.items():
                if doc_count < config.MIN_TERM_DOC_COUNT:
                    continue

                baseline_shares = [
                    baseline_cache[section_id].get(baseline_date, {}).get(term, 0.0)
                    for baseline_date in valid_baseline_dates
                ]
                stats = burst.compute_burst(doc_count, total_docs, baseline_shares)

                # Do not call every term "new" on the first days after a
                # fresh install; require at least the baseline history first.
                is_new = 1 if (
                    history_ready
                    and doc_count >= config.MIN_BURST_DOC_COUNT
                    and window_counts.get(term, 0) == 0
                ) else 0
                previous_score = prev_scores[section_id].get(term)
                persistent = 1 if (
                    can_score
                    and (section_id != "all" or previous_date in comparable_dates)
                    and previous_score is not None
                    and previous_score >= config.PERSISTENCE_THRESHOLD
                ) else 0

                payload.append((
                    date_key, section_id, term, int(doc_count), int(total_docs),
                    stats["share"], stats["baseline_share"], stats["baseline_days"],
                    stats["lift"], stats["burst_score"],
                    is_new, persistent, partial, computed_at,
                ))
                new_shares[term] = stats["share"]
                if stats["burst_score"] is not None:
                    new_scores[term] = stats["burst_score"]
                    scored_rows += 1

            new_shares_by_section[section_id] = new_shares
            new_scores_by_section[section_id] = new_scores

        with _transaction(con):
            con.execute("DELETE FROM term_daily WHERE date_kst = ?", (date_key,))
            if payload:
                con.executemany(
                    """
                    INSERT INTO term_daily(
                        date_kst, section_id, term, doc_count, total_docs, share,
                        baseline_share, baseline_days, lift, burst_score,
                        is_new, persistent, partial, computed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    payload,
                )
        total_rows += len(payload)

        for section_id in section_ids:
            baseline_cache[section_id][date_key] = new_shares_by_section.get(section_id, {})
            prev_scores[section_id] = new_scores_by_section.get(section_id, {})

        # Advance the rolling novelty window: previous 30 days only.
        window_counts.update(all_terms)
        expired_date = db.add_days(date_key, -IS_NEW_WINDOW_DAYS)
        expired_counts = term_counts_by_date.get(expired_date)
        if expired_counts:
            for term, count in expired_counts.items():
                remaining = window_counts.get(term, 0) - count
                if remaining > 0:
                    window_counts[term] = remaining
                else:
                    window_counts.pop(term, None)

        # Keep only the baseline days that later dates can still use.
        evict_before = db.add_days(date_key, -(config.BASELINE_DAYS - 1))
        for section_id in section_ids:
            cache = baseline_cache[section_id]
            for old_date in [key for key in cache if key < evict_before]:
                del cache[old_date]

    # A past day can no longer be partial.  This repairs rows left behind by
    # an earlier incremental run that only computed its own "today".
    with _transaction(con):
        con.execute(
            "UPDATE term_daily SET partial = 0 WHERE date_kst < ? AND partial = 1",
            (today,),
        )

    return {
        "dates": len(dates),
        "rows": total_rows,
        "scored": scored_rows,
        "from": date_from,
        "to": date_to,
    }


def compute_daily(con, date_from: str | None = None, date_to: str | None = None) -> dict:
    """Run coverage, article_daily, and term_daily in order.

    With no arguments, recompute the last ``config.DAILY_LOOKBACK_DAYS`` days
    ending at the latest published article date (capped at today), or today
    when the database has no articles yet.
    """
    today = db.today_kst()
    latest = db.row_value(
        con,
        """
        SELECT MAX(published_date_kst) FROM articles
        WHERE duplicate_of IS NULL AND published_date_kst IS NOT NULL
        """,
    )

    if date_from is None and date_to is None:
        date_to = latest or today
        if date_to > today:
            date_to = today
        date_from = db.add_days(date_to, -(config.DAILY_LOOKBACK_DAYS - 1))
    elif date_from is None:
        date_from = db.add_days(date_to, -(config.DAILY_LOOKBACK_DAYS - 1))
    elif date_to is None:
        date_to = today if today >= date_from else date_from

    coverage_stats = compute_coverage(con, date_from, date_to)
    article_stats = compute_article_daily(con, date_from, date_to)
    term_stats = compute_term_daily(con, date_from, date_to)

    return {
        "date_from": date_from,
        "date_to": date_to,
        "coverage": coverage_stats,
        "article_daily": article_stats,
        "term_daily": term_stats,
    }
