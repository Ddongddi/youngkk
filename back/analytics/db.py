"""SQLite helpers shared by the analytics worker."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

BACK_DIR = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("SBS_DB_PATH", BACK_DIR / "data" / "sbs-trend.db"))
KST = timezone(timedelta(hours=9))


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA synchronous = NORMAL")
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA busy_timeout = 5000")
    return con


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def today_kst() -> str:
    return datetime.now(KST).date().isoformat()


def add_days(date_key: str, days: int) -> str:
    return (datetime.strptime(date_key, "%Y-%m-%d").date() + timedelta(days=days)).isoformat()


def date_range(start: str, end: str) -> list[str]:
    current = datetime.strptime(start, "%Y-%m-%d").date()
    last = datetime.strptime(end, "%Y-%m-%d").date()
    values: list[str] = []
    while current <= last:
        values.append(current.isoformat())
        current += timedelta(days=1)
    return values


def start_run(con: sqlite3.Connection, kind: str, params: dict[str, Any] | None = None) -> int | None:
    """Insert a running job row. Returns None when the same job is already running."""
    try:
        cursor = con.execute(
            "INSERT INTO pipeline_runs(kind, started_at, status, params_json) VALUES (?, ?, 'running', ?)",
            (kind, now_iso(), json.dumps(params or {}, ensure_ascii=False)),
        )
        con.commit()
        return int(cursor.lastrowid)
    except sqlite3.IntegrityError:
        con.rollback()
        return None


def finish_run(
    con: sqlite3.Connection,
    run_id: int,
    status: str = "ok",
    stats: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    con.execute(
        """
        UPDATE pipeline_runs
        SET finished_at = ?, status = ?, stats_json = ?, error = ?
        WHERE run_id = ?
        """,
        (now_iso(), status, json.dumps(stats or {}, ensure_ascii=False), error, run_id),
    )
    con.commit()


def cleanup_stale_runs(con: sqlite3.Connection, older_than_hours: int = 2) -> int:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=older_than_hours)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    cursor = con.execute(
        """
        UPDATE pipeline_runs
        SET status = 'error', finished_at = ?, error = 'stale running job'
        WHERE status = 'running' AND started_at < ?
        """,
        (now_iso(), cutoff),
    )
    con.commit()
    return cursor.rowcount


@contextmanager
def job(con: sqlite3.Connection, kind: str, params: dict[str, Any] | None = None) -> Iterator[int | None]:
    run_id = start_run(con, kind, params)
    try:
        yield run_id
    except Exception as exc:
        if run_id is not None:
            finish_run(con, run_id, "error", error=str(exc))
        raise


def row_value(con: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> Any:
    row = con.execute(sql, params).fetchone()
    return None if row is None else row[0]


def table_exists(con: sqlite3.Connection, name: str) -> bool:
    return row_value(con, "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)) is not None


def latest_published_date(con: sqlite3.Connection) -> str | None:
    return row_value(con, "SELECT MAX(published_date_kst) FROM articles")


def article_count(con: sqlite3.Connection) -> int:
    return int(row_value(con, "SELECT COUNT(*) FROM articles") or 0)
