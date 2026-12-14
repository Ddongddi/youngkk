"""Article clustering and topic tracking.

Pipeline
--------
1. The window ends at the latest published article in the database (database
   time, not wall clock) and covers the preceding ``window_hours``.
2. Non-duplicate articles in that window are turned into token lists from
   ``article_terms``. A term is repeated ``2 * tf_title + tf_desc`` times, so
   title terms carry more weight than description terms.
3. Tokens go through TF-IDF (identity analyzer, because they are pre-tokenized),
   TruncatedSVD, row L2-normalization, and average-linkage agglomerative
   clustering with a cosine distance threshold.
4. Clusters smaller than ``config.CLUSTER_MIN_SIZE`` are noise and are not
   written. Kept clusters get top terms from mean TF-IDF weights, a centroid,
   and up to three representative articles closest to the centroid.
5. Each cluster is matched to an existing topic by top-term Jaccard overlap or
   creates a new topic. Cluster rows and per-topic daily counts are written in
   one transaction.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from analytics import config, db, topics

try:
    import numpy as np
    from sklearn.cluster import AgglomerativeClustering
    from sklearn.decomposition import TruncatedSVD
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.preprocessing import normalize

    SKLEARN_AVAILABLE = True
    SKLEARN_IMPORT_ERROR: str | None = None
except ImportError as exc:  # pragma: no cover - only runs without sklearn
    np = None  # type: ignore[assignment]
    AgglomerativeClustering = None  # type: ignore[assignment]
    TruncatedSVD = None  # type: ignore[assignment]
    TfidfVectorizer = None  # type: ignore[assignment]
    normalize = None  # type: ignore[assignment]
    SKLEARN_AVAILABLE = False
    SKLEARN_IMPORT_ERROR = str(exc)


ALGORITHM = "tfidf-svd-agglomerative"
CENTROID_TERM_LIMIT = 20
REPRESENTATIVE_COUNT = 3


def _parse_iso(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso_z(moment: datetime) -> str:
    return (
        moment.astimezone(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _kst_date(moment: datetime) -> str:
    return moment.astimezone(db.KST).date().isoformat()


def _chunks(values: list[str], size: int = 500) -> Iterable[list[str]]:
    for start in range(0, len(values), size):
        yield values[start:start + size]


def _skipped(reason: str, articles: int = 0, **extra: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "run_id": None,
        "articles": articles,
        "clusters": 0,
        "noise": 0,
        "topics_created": 0,
        "topics_matched": 0,
        "skipped": reason,
    }
    result.update(extra)
    return result


def _load_documents(
    con: sqlite3.Connection,
    start_dt: datetime,
    end_dt: datetime,
) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Return (news_id -> published_date_kst, news_id -> weighted tokens)."""
    start_date = _kst_date(start_dt)
    end_date = _kst_date(end_dt)
    rows = con.execute(
        """
        SELECT news_id, published_at, published_date_kst
        FROM articles
        WHERE duplicate_of IS NULL
          AND published_date_kst BETWEEN ? AND ?
        ORDER BY news_id
        """,
        (start_date, end_date),
    ).fetchall()

    included: dict[str, str] = {}
    for row in rows:
        news_id = str(row[0])
        try:
            published = _parse_iso(str(row[1]))
        except (TypeError, ValueError):
            continue
        if start_dt <= published <= end_dt:
            included[news_id] = str(row[2])

    docs: dict[str, list[str]] = {}
    for chunk in _chunks(sorted(included)):
        placeholders = ",".join("?" for _ in chunk)
        term_rows = con.execute(
            f"""
            SELECT news_id, term, tf_title, tf_desc
            FROM article_terms
            WHERE news_id IN ({placeholders})
            ORDER BY news_id, term
            """,
            chunk,
        ).fetchall()
        for term_row in term_rows:
            news_id = str(term_row[0])
            term = str(term_row[1]).strip()
            if not term:
                continue
            tf_title = max(0, int(term_row[2] or 0))
            tf_desc = max(0, int(term_row[3] or 0))
            repeats = tf_title * 2 + tf_desc
            if repeats > 0:
                docs.setdefault(news_id, []).extend([term] * repeats)

    docs = {news_id: tokens for news_id, tokens in docs.items() if tokens}
    return included, docs


def _vectorize(docs: dict[str, list[str]]):
    """Build TF-IDF and SVD matrices. Returns None for an empty vocabulary."""
    news_ids = sorted(docs)
    corpus = [docs[news_id] for news_id in news_ids]
    vectorizer = TfidfVectorizer(
        analyzer=lambda tokens: tokens,
        min_df=config.TFIDF_MIN_DF,
        max_df=config.TFIDF_MAX_DF,
        sublinear_tf=True,
    )
    try:
        matrix = vectorizer.fit_transform(corpus)
    except ValueError as exc:
        if "empty vocabulary" in str(exc).lower():
            return None
        raise

    feature_terms = [str(term) for term in vectorizer.get_feature_names_out()]
    n_docs, n_features = matrix.shape
    n_components = min(
        config.CLUSTER_SVD_COMPONENTS,
        n_docs - 1,
        n_features - 1,
    )
    if n_components < 1:
        return None

    svd = TruncatedSVD(n_components=n_components, random_state=0)
    reduced = normalize(svd.fit_transform(matrix))
    return news_ids, matrix, feature_terms, reduced, n_components


def _drop_zero_rows(news_ids, matrix, reduced):
    """Remove rows without a usable TF-IDF signal and count them as noise."""
    if len(news_ids) == 0:
        return news_ids, matrix, reduced, 0
    norms = np.asarray(np.linalg.norm(reduced, axis=1)).ravel()
    keep = norms > 0
    removed = int((~keep).sum())
    if removed:
        news_ids = [news_id for news_id, keep_row in zip(news_ids, keep) if keep_row]
        matrix = matrix[keep]
        reduced = reduced[keep]
    return news_ids, matrix, reduced, removed


def _cluster_labels(reduced):
    model = AgglomerativeClustering(
        n_clusters=None,
        distance_threshold=config.CLUSTER_DISTANCE_THRESHOLD,
        metric="cosine",
        linkage="average",
    )
    return [int(label) for label in model.fit_predict(reduced)]


def _build_cluster_info(
    labels: list[int],
    news_ids: list[str],
    matrix,
    feature_terms: list[str],
    reduced,
    base_noise: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """Split clusters into kept clusters and noise; return info and noise size."""
    groups: dict[int, list[int]] = {}
    unassigned = base_noise
    for index, label in enumerate(labels):
        if label < 0:
            unassigned += 1
            continue
        groups.setdefault(label, []).append(index)

    kept: list[dict[str, Any]] = []
    noise = unassigned
    for label in sorted(groups):
        member_indexes = groups[label]
        if len(member_indexes) < config.CLUSTER_MIN_SIZE:
            noise += len(member_indexes)
            continue

        mean_tfidf = np.asarray(matrix[member_indexes].mean(axis=0)).ravel()
        terminal = np.argsort(-mean_tfidf)
        top_terms = [
            feature_terms[int(index)]
            for index in terminal[: config.TOPIC_TOP_TERMS]
            if mean_tfidf[int(index)] > 0
        ]
        centroid_weights = {
            feature_terms[int(index)]: round(float(mean_tfidf[int(index)]), 6)
            for index in terminal[:CENTROID_TERM_LIMIT]
            if mean_tfidf[int(index)] > 0
        }

        centroid = np.asarray(reduced[member_indexes].mean(axis=0)).ravel()
        norm = float(np.linalg.norm(centroid))
        if norm > 0:
            similarities = reduced[member_indexes] @ (centroid / norm)
        else:
            similarities = np.zeros(len(member_indexes))
        order = np.argsort(-similarities)
        representative_indexes = [
            member_indexes[int(position)]
            for position in order[:REPRESENTATIVE_COUNT]
        ]
        representative_set = set(representative_indexes)

        members = [
            (
                news_ids[member_index],
                round(float(similarities[position]), 6),
                member_index in representative_set,
            )
            for position, member_index in enumerate(member_indexes)
        ]
        kept.append(
            {
                "label": topics.make_label(top_terms, fallback="토픽"),
                "size": len(member_indexes),
                "top_terms": top_terms,
                "centroid": centroid_weights,
                "representative_news_ids": [
                    news_ids[index] for index in representative_indexes
                ],
                "members": members,
            }
        )
    return kept, noise


def _write_run(
    con: sqlite3.Connection,
    window_start: str,
    window_end: str,
    article_count: int,
    kept: list[dict[str, Any]],
    noise: int,
    date_by_news: dict[str, str],
    params: dict[str, Any],
    metrics: dict[str, Any],
) -> dict[str, Any]:
    created_at = db.now_iso()
    computed_at = created_at

    topic_rows = con.execute("SELECT topic_id, top_terms_json FROM topics").fetchall()
    topic_terms = {int(row[0]): row[1] for row in topic_rows}
    topics_created = 0
    topics_matched = 0

    try:
        cursor = con.execute(
            """
            INSERT INTO cluster_runs(
              window_start, window_end, algorithm, params_json,
              article_count, cluster_count, noise_count, metrics_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                window_start,
                window_end,
                ALGORITHM,
                json.dumps(params, ensure_ascii=False),
                article_count,
                len(kept),
                noise,
                json.dumps(metrics, ensure_ascii=False),
                created_at,
            ),
        )
        run_id = int(cursor.lastrowid)

        for info in kept:
            topic_id = topics.match_topic(con, info["top_terms"], topic_terms)
            top_terms_json = json.dumps(info["top_terms"], ensure_ascii=False)
            centroid_json = json.dumps(info["centroid"], ensure_ascii=False)
            if topic_id is None:
                topic_cursor = con.execute(
                    """
                    INSERT INTO topics(
                      label, top_terms_json, centroid_json, first_seen_at, last_seen_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        info["label"],
                        top_terms_json,
                        centroid_json,
                        window_end,
                        window_end,
                    ),
                )
                topic_id = int(topic_cursor.lastrowid)
                topics_created += 1
            else:
                con.execute(
                    """
                    UPDATE topics
                    SET label = ?, top_terms_json = ?, centroid_json = ?, last_seen_at = ?
                    WHERE topic_id = ?
                    """,
                    (
                        info["label"],
                        top_terms_json,
                        centroid_json,
                        window_end,
                        topic_id,
                    ),
                )
                topics_matched += 1

            # Keep the live mapping current so two clusters in this run do not
            # create duplicate topics for the same story.
            topic_terms[topic_id] = top_terms_json

            cluster_cursor = con.execute(
                """
                INSERT INTO clusters(
                  run_id, topic_id, label, size, centroid_json,
                  top_terms_json, representative_news_ids_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    topic_id,
                    info["label"],
                    info["size"],
                    centroid_json,
                    top_terms_json,
                    json.dumps(info["representative_news_ids"], ensure_ascii=False),
                    created_at,
                ),
            )
            cluster_id = int(cluster_cursor.lastrowid)
            info["cluster_id"] = cluster_id
            info["topic_id"] = topic_id

            con.executemany(
                """
                INSERT INTO cluster_members(cluster_id, news_id, score, is_representative)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (cluster_id, news_id, score, 1 if is_representative else 0)
                    for news_id, score, is_representative in info["members"]
                ],
            )

        # Distinct article count per topic and KST date, using only the members
        # written by this run.
        counts: dict[tuple[int, str], set[str]] = {}
        for info in kept:
            for news_id, _score, _is_representative in info["members"]:
                key = (int(info["topic_id"]), date_by_news[news_id])
                counts.setdefault(key, set()).add(news_id)

        for (topic_id, date_kst), news_ids in sorted(counts.items()):
            con.execute(
                """
                INSERT INTO topic_daily(
                  date_kst, topic_id, article_count, baseline_count,
                  burst_score, partial, computed_at
                ) VALUES (?, ?, ?, NULL, NULL, 0, ?)
                ON CONFLICT(date_kst, topic_id) DO UPDATE SET
                  article_count = excluded.article_count,
                  computed_at = excluded.computed_at
                """,
                (date_kst, topic_id, len(news_ids), computed_at),
            )

        con.commit()
    except Exception:
        con.rollback()
        raise

    return {
        "run_id": run_id,
        "articles": article_count,
        "clusters": len(kept),
        "noise": noise,
        "topics_created": topics_created,
        "topics_matched": topics_matched,
        "window_start": window_start,
        "window_end": window_end,
    }


def compute_clusters(
    con: sqlite3.Connection,
    window_hours: int = config.CLUSTER_WINDOW_HOURS,
    min_articles: int = config.CLUSTER_MIN_ARTICLES,
) -> dict[str, Any]:
    """Cluster recent articles and persist clusters/topics.

    Returns stats with ``run_id``, ``articles``, ``clusters``, ``noise``,
    ``topics_created``, and ``topics_matched``. When the window has too few
    articles or terms, returns the same keys plus ``skipped`` and writes
    nothing.
    """
    if window_hours <= 0:
        raise ValueError("window_hours must be positive")
    if min_articles < 1:
        raise ValueError("min_articles must be positive")

    latest_row = con.execute("SELECT MAX(published_at) FROM articles").fetchone()
    latest = None if latest_row is None else latest_row[0]
    if not latest:
        return _skipped("no_articles")

    try:
        end_dt = _parse_iso(str(latest))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid latest published_at: {latest!r}") from exc

    start_dt = end_dt - timedelta(hours=window_hours)
    window_start = _iso_z(start_dt)
    window_end = _iso_z(end_dt)
    date_by_news, docs = _load_documents(con, start_dt, end_dt)
    article_count = len(docs)

    if article_count < min_articles or article_count < 2:
        return _skipped(
            "not_enough_articles",
            article_count,
            window_start=window_start,
            window_end=window_end,
        )

    vocabulary = {term for tokens in docs.values() for term in tokens}
    if len(vocabulary) < 2:
        return _skipped(
            "not_enough_vocabulary",
            article_count,
            window_start=window_start,
            window_end=window_end,
        )

    if not SKLEARN_AVAILABLE:
        raise RuntimeError(
            "scikit-learn is required for clustering; "
            f"install it with `pip install scikit-learn` ({SKLEARN_IMPORT_ERROR})"
        )

    vectorized = _vectorize(docs)
    if vectorized is None:
        return _skipped(
            "empty_vocabulary",
            article_count,
            window_start=window_start,
            window_end=window_end,
        )
    news_ids, matrix, feature_terms, reduced, n_components = vectorized
    n_docs, n_features = matrix.shape

    news_ids, matrix, reduced, zero_rows = _drop_zero_rows(
        news_ids, matrix, reduced
    )
    if len(news_ids) < 2:
        return _skipped(
            "empty_vocabulary",
            article_count,
            window_start=window_start,
            window_end=window_end,
        )

    labels = _cluster_labels(reduced)
    kept, noise = _build_cluster_info(
        labels,
        news_ids,
        matrix,
        feature_terms,
        reduced,
        base_noise=zero_rows,
    )

    params = {
        "window_hours": window_hours,
        "min_articles": min_articles,
        "tfidf_min_df": config.TFIDF_MIN_DF,
        "tfidf_max_df": config.TFIDF_MAX_DF,
        "svd_components": int(n_components),
        "cluster_distance_threshold": config.CLUSTER_DISTANCE_THRESHOLD,
        "cluster_min_size": config.CLUSTER_MIN_SIZE,
        "topic_match_jaccard": config.TOPIC_MATCH_JACCARD,
        "topic_top_terms": config.TOPIC_TOP_TERMS,
    }
    metrics = {
        "documents": int(n_docs),
        "features": int(n_features),
        "svd_components": int(n_components),
        "cluster_sizes": [info["size"] for info in kept],
    }
    return _write_run(
        con,
        window_start,
        window_end,
        article_count,
        kept,
        noise,
        date_by_news,
        params,
        metrics,
    )
