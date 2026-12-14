"""Unit tests for analytics.burst (no database, no network)."""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

BACK_DIR = Path(__file__).resolve().parents[1]
if str(BACK_DIR) not in sys.path:
    sys.path.insert(0, str(BACK_DIR))

from analytics import burst, config  # noqa: E402


class MedianMadTest(unittest.TestCase):
    def test_median(self):
        self.assertIsNone(burst.median([]))
        self.assertEqual(burst.median([3]), 3.0)
        self.assertEqual(burst.median([1, 3, 2]), 2.0)
        self.assertEqual(burst.median([1, 2, 3, 4]), 2.5)

    def test_mad(self):
        self.assertIsNone(burst.mad([]))
        values = [1.0, 2.0, 3.0, 4.0, 5.0]
        # deviations from median 3: [2, 1, 0, 1, 2] -> median 1
        self.assertEqual(burst.mad(values), 1.0)
        self.assertEqual(burst.mad(values, 3.0), 1.0)
        self.assertEqual(burst.mad([5.0, 5.0, 5.0]), 0.0)

    def test_accepts_tuple(self):
        self.assertEqual(burst.median((4, 1, 3)), 3.0)


class ComputeBurstTest(unittest.TestCase):
    def test_poisson_fallback_when_mad_is_zero(self):
        baseline = [0.1] * 5
        result = burst.compute_burst(20, 100, baseline)
        self.assertAlmostEqual(result["share"], 0.2)
        self.assertAlmostEqual(result["baseline_share"], 0.1)
        self.assertEqual(result["baseline_days"], 5)
        expected = (20 - 0.1 * 100) / math.sqrt(0.1 * 100 + 1.0)
        self.assertAlmostEqual(result["burst_score"], expected)
        self.assertAlmostEqual(result["lift"], 2.0)
        self.assertTrue(result["is_new_supported"])

    def test_robust_score_uses_mad(self):
        baseline = [0.01, 0.02, 0.03, 0.02, 0.01]
        result = burst.compute_burst(10, 100, baseline)
        self.assertAlmostEqual(result["baseline_share"], 0.02)
        expected = (0.10 - 0.02) / (1.4826 * 0.01 + config.BURST_SMOOTHING)
        self.assertAlmostEqual(result["burst_score"], expected)
        self.assertAlmostEqual(result["lift"], 5.0)

    def test_zero_baseline_new_term(self):
        result = burst.compute_burst(5, 10, [0.0] * config.BASELINE_DAYS)
        self.assertEqual(result["baseline_share"], 0.0)
        self.assertEqual(result["baseline_days"], config.BASELINE_DAYS)
        self.assertAlmostEqual(result["burst_score"], 5.0)
        self.assertIsNone(result["lift"])
        self.assertTrue(result["is_new_supported"])

    def test_low_doc_count_has_no_score(self):
        result = burst.compute_burst(
            config.MIN_BURST_DOC_COUNT - 1, 100, [0.1] * config.BASELINE_DAYS
        )
        self.assertEqual(result["baseline_days"], config.BASELINE_DAYS)
        self.assertIsNone(result["burst_score"])
        self.assertIsNone(result["lift"])

    def test_short_baseline_has_no_score(self):
        result = burst.compute_burst(10, 100, [0.1] * (config.MIN_BASELINE_DAYS - 1))
        self.assertEqual(result["baseline_days"], config.MIN_BASELINE_DAYS - 1)
        self.assertAlmostEqual(result["baseline_share"], 0.1)
        self.assertIsNone(result["burst_score"])
        self.assertIsNone(result["lift"])
        self.assertFalse(result["is_new_supported"])

    def test_empty_baseline(self):
        result = burst.compute_burst(10, 100, [])
        self.assertIsNone(result["baseline_share"])
        self.assertEqual(result["baseline_days"], 0)
        self.assertIsNone(result["burst_score"])
        self.assertIsNone(result["lift"])
        self.assertFalse(result["is_new_supported"])

    def test_zero_total_docs_does_not_divide_by_zero(self):
        result = burst.compute_burst(0, 0, [0.1] * config.BASELINE_DAYS)
        self.assertEqual(result["share"], 0.0)


if __name__ == "__main__":
    unittest.main()
