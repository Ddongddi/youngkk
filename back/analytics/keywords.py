"""TF-IDF keyword extraction for the SBS news analytics pipeline."""
from __future__ import annotations

import math
import sqlite3
from collections import Counter
from typing import Mapping

from analytics import config, db


def _document_frequency(docs: Mapping[str, Mapping[str, float]]) -> Counter[str]:
    freq: Counter[str] = Counter()
    for terms in docs.values():
        freq.update(terms.keys())
    return freq


def _idf(freq: Mapping[str, int], documents: int) -> dict[str, float]:
    return {
        term: math.log((documents - df + 0.5) / (df + 0.5) + 1.0)
        for term, df in freq.items()
    }


def tfidf_scores(docs: dict[str, dict[str, float]]) -> dict[str, dict[str, float]]:
    """Score pre-weighted documents with corpus IDF.

    ``docs`` maps a document id to {term: weight}. N is the number of
    documents, df is the number of documents containing the term, and
    idf = log((N - df + 0.5) / (df + 0.5) + 1). The result maps each document
    to {term: weight * idf}; no df filtering is applied here.
    """
    documents = len(docs)
    if documents == 0:
        return {}
    freq = _document_frequency(docs)
    idf = _idf(freq, documents)
    return {
        news_id: {term: float(weight) * idf[term] for term, weight in terms.items()}
        for news_id, terms in docs.items()
    }


_CORPUS_SQL = """
    SELECT a.news_id, a.published_date_kst, t.term, t.tf_title, t.tf_desc
    FROM articles a
    JOIN article_terms t ON t.news_id = a.news_id
    WHERE a.duplicate_of IS NULL
      AND a.published_date_kst BETWEEN ? AND ?
"""


def compute_keywords(con: sqlite3.Connection, window_days: int = config.TFIDF_WINDOW_DAYS) -> dict:
    """Recompute corpus TF-IDF keywords and per-document top keywords.

    The corpus ends at the latest published_date_kst in the database (not the
    wall clock) and spans ``window_days`` calendar dates. Returns
    {"documents": int, "terms": int, "keywords": int}.
    """
    try:
        days = max(1, int(window_days))
    except (TypeError, ValueError):
        days = config.TFIDF_WINDOW_DAYS

    end_date = db.latest_published_date(con)
    if not end_date:
        return {"documents": 0, "terms": 0, "keywords": 0}
    start_date = db.add_days(end_date, -days + 1)

    rows = con.execute(_CORPUS_SQL, (start_date, end_date)).fetchall()

    doc_weights: dict[str, dict[str, float]] = {}
    first_seen: dict[str, str] = {}
    last_seen: dict[str, str] = {}
    for news_id, date_kst, term, tf_title, tf_desc in rows:
        tf = int(tf_title or 0) * 2 + int(tf_desc or 0)
        if tf <= 0:
            continue
        doc_weights.setdefault(news_id, {})[term] = 1.0 + math.log(tf)
        if term not in first_seen or date_kst < first_seen[term]:
            first_seen[term] = date_kst
        if term not in last_seen or date_kst > last_seen[term]:
            last_seen[term] = date_kst

    documents = len(doc_weights)
    if documents == 0:
        return {"documents": 0, "terms": 0, "keywords": 0}

    freq = _document_frequency(doc_weights)
    idf = _idf(freq, documents)
    scores = tfidf_scores(doc_weights)

    # Per-article keywords keep singleton terms (a unique name or event can be
    # the most useful keyword). Only terms that appear in most documents are
    # dropped, because they cannot distinguish one article from another.
    eligible = {
        term
        for term, df in freq.items()
        if df >= config.ARTICLE_KEYWORD_MIN_DF and df / documents <= config.TFIDF_MAX_DF
    }

    keyword_rows: list[tuple[str, str, float, int]] = []
    for news_id, term_scores in scores.items():
        ranked = sorted(
            ((score, term) for term, score in term_scores.items() if term in eligible),
            key=lambda item: (-item[0], item[1]),
        )[: config.ARTICLE_KEYWORD_LIMIT]
        for rank_no, (score, term) in enumerate(ranked, start=1):
            keyword_rows.append((news_id, term, float(score), rank_no))

    updated_at = db.now_iso()
    term_rows = [
        (
            term,
            int(freq[term]),
            documents,
            float(idf[term]),
            first_seen.get(term),
            last_seen.get(term),
            updated_at,
        )
        for term in sorted(eligible)
    ]

    try:
        con.execute("DELETE FROM term_stats")
        if term_rows:
            con.executemany(
                """
                INSERT INTO term_stats(term, df, total_docs, idf, first_seen_at, last_seen_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                term_rows,
            )
        con.executemany(
            "DELETE FROM article_keywords WHERE news_id = ?",
            [(news_id,) for news_id in doc_weights],
        )
        if keyword_rows:
            con.executemany(
                "INSERT INTO article_keywords(news_id, term, score, rank_no) VALUES (?, ?, ?, ?)",
                keyword_rows,
            )
        con.commit()
    except Exception:
        con.rollback()
        raise

    return {"documents": documents, "terms": len(term_rows), "keywords": len(keyword_rows)}
