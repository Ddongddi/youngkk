
"""Retention and backup helpers for the SQLite store."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from analytics import db

KST = timezone(timedelta(hours=9))
ARTICLE_RETENTION_DAYS = 180
FEED_RETENTION_DAYS = 90
PIPELINE_RETENTION_DAYS = 90


def run_retention(
    con: sqlite3.Connection,
    article_days: int = ARTICLE_RETENTION_DAYS,
    feed_days: int = FEED_RETENTION_DAYS,
    pipeline_days: int = PIPELINE_RETENTION_DAYS,
) -> dict:
    """Delete old rows; foreign keys cascade to article_terms/sections/tags/members."""
    today = datetime.now(KST).date()
    article_cutoff = (today - timedelta(days=article_days)).isoformat()
    feed_cutoff = (today - timedelta(days=feed_days)).isoformat()
    pipeline_cutoff = (datetime.now(timezone.utc) - timedelta(days=pipeline_days)).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    with con:
        article_cursor = con.execute(
            "DELETE FROM articles WHERE published_date_kst < ?",
            (article_cutoff,),
        )
        feed_cursor = con.execute(
            "DELETE FROM feed_fetches WHERE date(fetched_at, '+9 hours') < ?",
            (feed_cutoff,),
        )
        pipeline_cursor = con.execute(
            """
            DELETE FROM pipeline_runs
            WHERE status != 'running'
              AND COALESCE(finished_at, started_at) < ?
            """,
            (pipeline_cutoff,),
        )
        # Keep clusters only while they have at least one surviving member.
        con.execute(
            """
            DELETE FROM clusters
            WHERE NOT EXISTS (
              SELECT 1 FROM cluster_members cm WHERE cm.cluster_id = clusters.cluster_id
            )
            """
        )
    con.execute("PRAGMA optimize")
    return {
        "articles_deleted": article_cursor.rowcount,
        "feed_fetches_deleted": feed_cursor.rowcount,
        "pipeline_runs_deleted": pipeline_cursor.rowcount,
        "article_cutoff": article_cutoff,
        "feed_cutoff": feed_cutoff,
    }


def backup(con: sqlite3.Connection, destination: str | Path) -> Path:
    """Create a consistent standalone copy using SQLite's VACUUM INTO."""
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    con.execute("VACUUM INTO ?", (str(path),))
    return path
