"""Korean morphological analysis for the SBS news analytics pipeline.

Kiwi is loaded lazily so importing this module (and the API-facing tooling)
does not require the optional kiwipiepy dependency.
"""
from __future__ import annotations

import sqlite3
import threading
import unicodedata
from typing import Iterator

from analytics import config

_kiwi = None
_kiwi_lock = threading.Lock()

# term -> canonical term, built once from config.SYNONYMS.
_synonyms: dict[str, str] = {}
for _canonical, _variants in config.SYNONYMS.items():
    _canonical_key = unicodedata.normalize("NFC", _canonical).lower()
    _synonyms[_canonical_key] = _canonical_key
    for _variant in _variants:
        _synonyms[unicodedata.normalize("NFC", _variant).lower()] = _canonical_key


def _get_kiwi():
    """Return the process-wide Kiwi instance, creating it on first use."""
    global _kiwi
    if _kiwi is None:
        with _kiwi_lock:
            if _kiwi is None:
                from kiwipiepy import Kiwi

                kiwi = Kiwi()
                for word in config.USER_WORDS:
                    kiwi.add_user_word(word, "NNP")
                _kiwi = kiwi
    return _kiwi


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").lower()


def _iter_terms(text: str) -> Iterator[tuple[str, str]]:
    """Yield (term, pos) for noun-like tokens in an already normalized text."""
    if not text:
        return
    for token in _get_kiwi().tokenize(text):
        if token.tag not in config.NOUN_TAGS:
            continue
        term = _synonyms.get(token.form, token.form)
        # Canonicalize before the length check so one-character variants
        # (e.g. "미" -> "미국") still map to their canonical term.
        if len(term) < config.MIN_TERM_LENGTH:
            continue
        if term in config.STOPWORDS or term.isdigit():
            continue
        yield term, token.tag


def analyze_text(title: str, description: str = "") -> dict[str, dict]:
    """Extract noun terms with separate title/description counts.

    Returns {term: {"pos": str, "tf_title": int, "tf_desc": int}}.
    Counts are raw; the title weight is applied by the TF-IDF stage.
    """
    buckets: dict[str, dict] = {}
    for text, count_key in ((_normalize(title), "tf_title"), (_normalize(description), "tf_desc")):
        for term, pos in _iter_terms(text):
            entry = buckets.get(term)
            if entry is None:
                entry = buckets[term] = {"pos": pos, "pos_counts": {}, "tf_title": 0, "tf_desc": 0}
            entry[count_key] += 1
            entry["pos_counts"][pos] = entry["pos_counts"].get(pos, 0) + 1

    result: dict[str, dict] = {}
    for term in sorted(buckets):
        entry = buckets[term]
        pos = max(entry["pos_counts"], key=entry["pos_counts"].get)
        result[term] = {"pos": pos, "tf_title": entry["tf_title"], "tf_desc": entry["tf_desc"]}
    return result


_CANDIDATE_SQL = """
    SELECT a.news_id, a.title, a.description
    FROM articles a
    WHERE a.duplicate_of IS NULL
      AND NOT EXISTS (SELECT 1 FROM article_terms t WHERE t.news_id = a.news_id)
    ORDER BY a.published_at ASC, a.news_id ASC
    LIMIT ?
"""

_INSERT_TERM_SQL = """
    INSERT OR IGNORE INTO article_terms(news_id, term, pos, tf_title, tf_desc)
    VALUES (?, ?, ?, ?, ?)
"""


def ensure_article_terms(con: sqlite3.Connection, limit: int = 500) -> int:
    """Analyze articles that have no article_terms rows yet.

    Returns the number of articles analyzed. Each article is committed in its
    own short transaction; a term-less article is analyzed again on a later
    call because article_terms cannot store an empty sentinel.
    """
    limit = int(limit)
    if limit <= 0:
        return 0

    rows = con.execute(_CANDIDATE_SQL, (limit,)).fetchall()
    processed = 0
    for news_id, title, description in rows:
        terms = analyze_text(title or "", description or "")
        if terms:
            values = [
                (news_id, term, data["pos"], data["tf_title"], data["tf_desc"])
                for term, data in terms.items()
            ]
            try:
                con.executemany(_INSERT_TERM_SQL, values)
                con.commit()
            except Exception:
                con.rollback()
                raise
        processed += 1
    return processed
