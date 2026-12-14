
"""Incremental analytics worker.

Run from the back directory:
  python analytics/worker.py --once
  python analytics/worker.py --loop

The Node collector owns articles/feeds. This worker owns derived tables:
article_terms, term_stats, article_keywords, article_daily, term_daily,
coverage_daily, cluster_runs, topics, clusters, cluster_members, topic_daily.
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

BACK_DIR = Path(__file__).resolve().parent.parent
if str(BACK_DIR) not in sys.path:
    sys.path.insert(0, str(BACK_DIR))

from analytics import db  # noqa: E402

LOG = logging.getLogger("sbs.analytics")


def ensure_schema(con) -> None:
    schema_path = BACK_DIR / "src" / "schema.sql"
    if schema_path.exists():
        con.executescript(schema_path.read_text(encoding="utf-8"))
        con.commit()


def run_job(con, kind: str, fn) -> dict:
    """Run one analytics job under the pipeline_runs lock."""
    run_id = db.start_run(con, kind)
    if run_id is None:
        LOG.info("%s: already running, skipped", kind)
        return {"skipped": True}
    try:
        stats = fn()
        db.finish_run(con, run_id, "ok", stats if isinstance(stats, dict) else {"result": stats})
        LOG.info("%s: ok %s", kind, stats)
        return stats if isinstance(stats, dict) else {}
    except Exception as exc:  # noqa: BLE001 - job failures must not kill the loop
        LOG.exception("%s failed", kind)
        db.finish_run(con, run_id, "error", error=str(exc))
        return {"error": str(exc)}


def full_run(con, clusters: bool = True) -> dict:
    from analytics import morphology, keywords, daily

    result = {}
    result["terms"] = run_job(con, "terms", lambda: morphology.ensure_article_terms(con, limit=100_000))
    result["tfidf"] = run_job(con, "tfidf", lambda: keywords.compute_keywords(con))
    result["daily"] = run_job(con, "daily", lambda: daily.compute_daily(con))
    if clusters:
        from analytics import cluster
        result["clusters"] = run_job(con, "cluster", lambda: cluster.compute_clusters(con))
    return result


def incremental_run(con) -> dict:
    from analytics import morphology, daily

    result = {}
    result["terms"] = run_job(con, "terms", lambda: morphology.ensure_article_terms(con, limit=100_000))
    # Recompute yesterday and today: yesterday may have been partial at
    # 23:59 and needs its final coverage/partial flags after midnight.
    today = db.today_kst()
    yesterday = db.add_days(today, -1)
    result["daily"] = run_job(
        con, "daily",
        lambda: daily.compute_daily(con, date_from=yesterday, date_to=today),
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="SBS news analytics worker")
    parser.add_argument("--once", action="store_true", help="run terms, tf-idf, daily stats, and clustering once")
    parser.add_argument("--loop", action="store_true", help="run incrementally forever")
    parser.add_argument("--interval", type=int, default=300, help="loop interval seconds (default 300)")
    parser.add_argument("--cluster-interval", type=int, default=3 * 3600, help="cluster interval seconds")
    parser.add_argument("--skip-cluster", action="store_true")
    parser.add_argument(
        "--reanalyze",
        action="store_true",
        help="drop token/keyword tables first and re-run morphology over every article",
    )
    args = parser.parse_args()
    if not args.once and not args.loop:
        parser.error("choose --once or --loop")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    con = db.connect()
    ensure_schema(con)
    db.cleanup_stale_runs(con)
    if args.reanalyze:
        for table in ("article_keywords", "article_terms", "term_stats", "term_daily", "article_daily"):
            con.execute(f"DELETE FROM {table}")
        con.commit()
        LOG.info("reanalyze: cleared token/keyword/daily tables")

    if args.once:
        result = full_run(con, clusters=not args.skip_cluster)
        LOG.info("once: %s", result)
        con.close()
        return 0 if not any(isinstance(v, dict) and v.get("error") for v in result.values()) else 1

    last_cluster = 0.0
    last_keywords = 0.0
    last_maintenance = 0.0
    # Initial full pass fills historical dates and keywords.
    full_run(con, clusters=not args.skip_cluster)
    last_cluster = time.time()
    last_keywords = time.time()
    last_maintenance = time.time()
    while True:
        try:
            incremental_run(con)
            now = time.time()
            if not args.skip_cluster and now - last_cluster >= args.cluster_interval:
                from analytics import cluster
                run_job(con, "cluster", lambda: cluster.compute_clusters(con))
                last_cluster = now
            if now - last_keywords >= 6 * 3600:
                from analytics import keywords
                run_job(con, "tfidf", lambda: keywords.compute_keywords(con))
                last_keywords = now
            if now - last_maintenance >= 24 * 3600:
                from analytics import maintenance
                run_job(con, "retention", lambda: maintenance.run_retention(con))
                last_maintenance = now
        except Exception:  # noqa: BLE001
            LOG.exception("incremental loop failed")
        time.sleep(max(10, args.interval))


if __name__ == "__main__":
    raise SystemExit(main())
