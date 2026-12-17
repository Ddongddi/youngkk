"""Merge repeated and near-duplicate ranking tags from two sources."""
from __future__ import annotations

from collections import Counter, defaultdict
from difflib import SequenceMatcher
import json
import re
import sys
import unicodedata
from pathlib import Path

BACK_DIR = Path(__file__).resolve().parents[1]
if str(BACK_DIR) not in sys.path:
    sys.path.insert(0, str(BACK_DIR))

from analytics.config import SYNONYMS  # noqa: E402

FUZZY_THRESHOLD = 0.90
FUZZY_MIN_LENGTH = 4


def _text_key(value: str) -> str:
    text = unicodedata.normalize("NFC", value).strip().casefold()
    return re.sub(r"[\W_]+", "", text, flags=re.UNICODE)


def _alias_map() -> dict[str, str]:
    aliases: dict[str, str] = {}
    for canonical, variants in SYNONYMS.items():
        canonical_key = _text_key(canonical)
        aliases[canonical_key] = canonical_key
        for variant in variants:
            variant_key = _text_key(variant)
            # Very short aliases such as "미" are too ambiguous for automatic merging.
            if len(variant_key) >= 2:
                aliases[variant_key] = canonical_key
    return aliases


def _canonical_labels() -> dict[str, str]:
    return {_text_key(canonical): canonical for canonical in SYNONYMS}


def merge_keyword_lists(payload: dict) -> list[dict]:
    aliases = _alias_map()
    canonical_labels = _canonical_labels()
    occurrences: dict[str, dict[str, Counter]] = defaultdict(
        lambda: {"namu": Counter(), "youtube": Counter()}
    )

    for source in ("namu", "youtube"):
        field = "namuTags" if source == "namu" else "youtubeTags"
        values = payload.get(field, [])
        if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
            raise ValueError(f"{field} must be an array of strings")
        for raw in values:
            display = unicodedata.normalize("NFC", raw).strip()
            key = _text_key(display)
            if not key:
                continue
            key = aliases.get(key, key)
            occurrences[key][source][display] += 1

    keys = sorted(
        occurrences,
        key=lambda key: (-sum(sum(c.values()) for c in occurrences[key].values()), key),
    )
    groups: list[dict] = []
    for key in keys:
        best_group = None
        best_score = 0.0
        if len(key) >= FUZZY_MIN_LENGTH:
            for group in groups:
                representative_key = group["_key"]
                if len(representative_key) < FUZZY_MIN_LENGTH:
                    continue
                score = SequenceMatcher(None, key, representative_key).ratio()
                if score > best_score:
                    best_group, best_score = group, score
        if best_group is None or best_score < FUZZY_THRESHOLD:
            best_group = {"_key": key, "_variants": Counter(), "_sources": {"namu": 0, "youtube": 0}}
            groups.append(best_group)

        for source in ("namu", "youtube"):
            source_counts = occurrences[key][source]
            best_group["_sources"][source] += sum(source_counts.values())
            best_group["_variants"].update(source_counts)

    result = []
    for group in groups:
        variants = group["_variants"]
        representative = min(variants, key=lambda value: (-variants[value], len(value), value))
        result.append({
            "term": canonical_labels.get(group["_key"], representative),
            "variants": sorted(variants, key=lambda value: (-variants[value], value)),
            "count": sum(group["_sources"].values()),
            "sources": group["_sources"],
        })
    result.sort(key=lambda item: (-item["count"], item["term"].casefold()))
    return result


if __name__ == "__main__":
    try:
        request = json.load(sys.stdin)
        print(json.dumps(merge_keyword_lists(request), ensure_ascii=False))
    except Exception as error:  # Return a useful message to the Node caller.
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
