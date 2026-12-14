"""Tests for analytics.topics (no scikit-learn required)."""
from __future__ import annotations

import json
import sqlite3
import unittest

from analytics import config, topics


class TopTermsTest(unittest.TestCase):
    def test_orders_by_weight_descending(self):
        weights = {"가": 0.1, "나": 0.9, "다": 0.5, "라": 0.9}
        self.assertEqual(
            topics.top_terms_from_weights(weights, limit=3),
            ["나", "라", "다"],
        )

    def test_respects_limit_and_empty_mapping(self):
        self.assertEqual(topics.top_terms_from_weights({"a": 1.0}), ["a"])
        self.assertEqual(topics.top_terms_from_weights({"a": 1.0}, limit=0), [])
        self.assertEqual(topics.top_terms_from_weights({}), [])

    def test_default_limit_comes_from_config(self):
        weights = {f"term{i}": float(i) for i in range(20)}
        terms = topics.top_terms_from_weights(weights)
        self.assertEqual(len(terms), config.TOPIC_TOP_TERMS)


class JaccardTest(unittest.TestCase):
    def test_basic_overlap(self):
        self.assertAlmostEqual(topics.jaccard(["a", "b"], ["b", "c"]), 1 / 3)
        self.assertEqual(topics.jaccard(["a", "b"], ["a", "b"]), 1.0)
        self.assertEqual(topics.jaccard(["a"], ["b"]), 0.0)

    def test_duplicates_do_not_matter(self):
        self.assertEqual(topics.jaccard(["a", "a", "b"], ["a", "b"]), 1.0)

    def test_empty_sets(self):
        self.assertEqual(topics.jaccard([], []), 0.0)
        self.assertEqual(topics.jaccard([], ["a"]), 0.0)


class MakeLabelTest(unittest.TestCase):
    def test_joins_first_three_terms(self):
        self.assertEqual(
            topics.make_label(["정치", "대통령", "국회", "예산"]),
            "정치 · 대통령 · 국회",
        )

    def test_fallback_for_empty_terms(self):
        self.assertEqual(topics.make_label([], fallback="기타"), "기타")
        self.assertEqual(topics.make_label(["", "  "], fallback="기타"), "기타")

    def test_deduplicates_and_strips(self):
        self.assertEqual(
            topics.make_label([" 정치 ", "정치", "대통령"]),
            "정치 · 대통령",
        )


class MatchTopicTest(unittest.TestCase):
    def test_picks_highest_jaccard_above_threshold(self):
        mapping = {
            1: json.dumps(["정치", "대통령", "국회"]),
            2: json.dumps(["경제", "금리"]),
        }
        self.assertEqual(
            topics.match_topic(None, ["정치", "대통령", "국회", "예산"], mapping),
            1,
        )

    def test_returns_none_below_threshold(self):
        mapping = {1: json.dumps(["정치", "대통령", "국회", "예산"])}
        self.assertIsNone(topics.match_topic(None, ["정치", "야구"], mapping))

    def test_returns_none_for_empty_terms(self):
        mapping = {1: json.dumps(["정치"])}
        self.assertIsNone(topics.match_topic(None, [], mapping))

    def test_full_overlap_beats_partial_overlap(self):
        mapping = {
            1: json.dumps(["a", "b", "c", "d"]),
            2: json.dumps(["a", "b", "c"]),
        }
        self.assertEqual(topics.match_topic(None, ["a", "b", "c"], mapping), 2)

    def test_tie_prefers_lower_topic_id(self):
        mapping = {
            5: json.dumps(["a", "b"]),
            2: json.dumps(["a", "b"]),
        }
        self.assertEqual(topics.match_topic(None, ["a", "b"], mapping), 2)

    def test_malformed_json_is_ignored(self):
        mapping = {1: "{not json", 2: json.dumps(["a", "b"])}
        self.assertEqual(topics.match_topic(None, ["a", "b"], mapping), 2)

    def test_loads_mapping_from_connection(self):
        con = sqlite3.connect(":memory:")
        con.execute(
            "CREATE TABLE topics(topic_id INTEGER PRIMARY KEY, top_terms_json TEXT)"
        )
        con.execute(
            "INSERT INTO topics(topic_id, top_terms_json) VALUES (7, ?)",
            (json.dumps(["금리", "한국은행", "물가"]),),
        )
        self.assertEqual(
            topics.match_topic(con, ["금리", "한국은행", "물가", "환율"]),
            7,
        )
        con.close()

    def test_requires_con_without_mapping(self):
        with self.assertRaises(ValueError):
            topics.match_topic(None, ["a"])


if __name__ == "__main__":
    unittest.main()
