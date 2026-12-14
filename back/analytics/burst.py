"""Robust burst scoring for daily term shares.

The score compares today's share of documents containing a term with the
median share over the previous baseline days.  Median absolute deviation
(MAD) gives a robust scale; when MAD is zero (constant baseline) we fall
back to a Poisson-style count score.

This module is dependency-free: standard library only (plus the project
constants module).
"""
from __future__ import annotations

import math
from typing import Sequence

from analytics import config

# MAD -> standard deviation for normally distributed data.
MAD_TO_SIGMA = 1.4826


def median(values: Sequence[float]) -> float | None:
    """Return the median of *values*, or ``None`` for an empty sequence."""
    data = sorted(float(value) for value in values)
    if not data:
        return None
    middle = len(data) // 2
    if len(data) % 2:
        return data[middle]
    return (data[middle - 1] + data[middle]) / 2.0


def mad(values: Sequence[float], center: float | None = None) -> float | None:
    """Return the median absolute deviation around *center*.

    When *center* is omitted the median of *values* is used.
    """
    if not values:
        return None
    if center is None:
        center = median(values)
        if center is None:
            return None
    return median([abs(float(value) - float(center)) for value in values])


def _poisson_score(doc_count: int, baseline_share: float, total_docs: int) -> float:
    """Count-scale fallback used when the baseline has no spread (MAD == 0)."""
    expected = baseline_share * total_docs
    if expected < 0:
        expected = 0.0
    return (doc_count - expected) / math.sqrt(expected + 1.0)


def compute_burst(
    doc_count: int,
    total_docs: int,
    baseline_shares: Sequence[float],
) -> dict:
    """Score how unusual ``doc_count`` is against ``baseline_shares``.

    Parameters
    ----------
    doc_count:
        Number of documents on the target day containing the term.
    total_docs:
        Number of documents on the target day for the same section.
    baseline_shares:
        Term shares (doc_count / total_docs) for previous *complete* days.

    Returns
    -------
    dict with keys ``share``, ``baseline_share``, ``baseline_days``,
    ``lift``, ``burst_score`` and ``is_new_supported``.  ``burst_score`` and
    ``lift`` are ``None`` when the baseline is too short or the term is too
    rare to score.
    """
    doc_count = max(0, int(doc_count))
    total_docs = max(0, int(total_docs))
    shares = [float(value) for value in baseline_shares]
    baseline_days = len(shares)
    share = (doc_count / total_docs) if total_docs > 0 else 0.0
    baseline_share = median(shares)

    result: dict = {
        "share": share,
        "baseline_share": baseline_share,
        "baseline_days": baseline_days,
        "lift": None,
        "burst_score": None,
        "is_new_supported": baseline_days >= config.MIN_BASELINE_DAYS,
    }

    if (
        baseline_share is None
        or baseline_days < config.MIN_BASELINE_DAYS
        or doc_count < config.MIN_BURST_DOC_COUNT
    ):
        return result

    spread = mad(shares, baseline_share) or 0.0
    sigma = MAD_TO_SIGMA * spread
    if sigma <= 0:
        score = _poisson_score(doc_count, baseline_share, total_docs)
    else:
        score = (share - baseline_share) / (sigma + config.BURST_SMOOTHING)

    result["burst_score"] = score
    if baseline_share > 0:
        result["lift"] = share / baseline_share
    return result
