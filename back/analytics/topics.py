"""Topic matching and labeling helpers.

A topic is represented by its top TF-IDF terms. Two topics are treated as the
same when the Jaccard overlap of their term sets reaches
``config.TOPIC_MATCH_JACCARD``. This module is deliberately stdlib-only so the
label/match layer can be tested without scikit-learn.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Iterable, Mapping

from analytics import config


def _clean_terms(terms: Iterable[str]) -> list[str]:
    """Strip terms, drop empties, and preserve first-seen order."""
    seen: set[str] = set()
    result: list[str] = []
    for term in terms:
        text = str(term).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def top_terms_from_weights(
    weights: Mapping[str, float],
    limit: int = config.TOPIC_TOP_TERMS,
) -> list[str]:
    """Return the highest weighted terms, ties broken alphabetically."""
    if limit <= 0:
        return []
    ranked = sorted(
        weights.items(),
        key=lambda item: (-float(item[1]), str(item[0])),
    )
    return [str(term).strip() for term, _ in ranked[:limit] if str(term).strip()]


def jaccard(a: Iterable[str], b: Iterable[str]) -> float:
    """Jaccard similarity of two term collections (0.0 for two empty sets)."""
    left = {str(term).strip() for term in a if str(term).strip()}
    right = {str(term).strip() for term in b if str(term).strip()}
    union = left | right
    if not union:
        return 0.0
    return len(left & right) / len(union)


def _parse_top_terms(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        return _clean_terms(str(term) for term in raw)
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return _clean_terms(str(term) for term in data)


def match_topic(
    con: sqlite3.Connection | None,
    top_terms: Iterable[str],
    top_terms_json_by_topic: Mapping[int, str] | None = None,
) -> int | None:
    """Return the id of the best matching existing topic, or ``None``.

    ``top_terms_json_by_topic`` maps topic_id -> top_terms_json. When it is
    omitted the mapping is read from the ``topics`` table with ``con``. The
    highest Jaccard score at or above ``config.TOPIC_MATCH_JACCARD`` wins;
    equal scores prefer the older (lower-id) topic.
    """
    if top_terms_json_by_topic is None:
        if con is None:
            raise ValueError("con is required when top_terms_json_by_topic is omitted")
        rows = con.execute("SELECT topic_id, top_terms_json FROM topics").fetchall()
        top_terms_json_by_topic = {int(row[0]): row[1] for row in rows}

    target = _clean_terms(top_terms)
    if not target:
        return None

    best_id: int | None = None
    best_score = -1.0
    for raw_id, raw_terms in top_terms_json_by_topic.items():
        try:
            topic_id = int(raw_id)
        except (TypeError, ValueError):
            continue
        score = jaccard(target, _parse_top_terms(raw_terms))
        if score < config.TOPIC_MATCH_JACCARD:
            continue
        if score > best_score or (
            score == best_score and (best_id is None or topic_id < best_id)
        ):
            best_id = topic_id
            best_score = score
    return best_id


def make_label(top_terms: Iterable[str], fallback: str = "", limit: int = 3) -> str:
    """Join the leading terms into a readable label.

    >>> make_label(["정치", "대통령", "국회", "예산"])
    '정치 · 대통령 · 국회'
    """
    terms = _clean_terms(top_terms)[: max(0, limit)]
    return " · ".join(terms) if terms else fallback
