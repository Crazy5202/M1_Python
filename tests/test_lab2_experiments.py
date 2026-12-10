from __future__ import annotations

from lab2_helpers import TEMPLATE, make_record

from school_lab.corpus import load_corpus
from school_lab.lab2_experiments import SimilarityConfig, corpus_hash, pair_cache_key

SOURCE = TEMPLATE + "\n\ndef solve(values):\n    return sum(values)\n"


def test_config_hash_is_stable_and_sensitive() -> None:
    first = SimilarityConfig()
    second = SimilarityConfig()
    changed = SimilarityConfig(n=4)

    assert first.config_hash() == second.config_hash()
    assert first.config_hash() != changed.config_hash()


def test_corpus_hash_changes_with_provenance() -> None:
    first = make_record(SOURCE, submission_id="a", family_id="family-a")
    second = make_record(SOURCE, submission_id="a", family_id="family-a")
    moved = make_record(SOURCE, submission_id="a", family_id="family-b")

    assert corpus_hash([first]) == corpus_hash([second])
    assert corpus_hash([first]) != corpus_hash([moved])


def test_pair_cache_key_is_symmetric_and_config_sensitive() -> None:
    left = make_record(SOURCE, submission_id="a")
    right = make_record(SOURCE, submission_id="b")
    config = SimilarityConfig()

    assert pair_cache_key(left, right, config) == pair_cache_key(right, left, config)
    assert pair_cache_key(left, right, config) != pair_cache_key(
        left,
        right,
        SimilarityConfig(n=4),
    )


def test_corpus_hash_is_reproducible_for_lab2_data(lab2_dir) -> None:
    records = load_corpus(lab2_dir / "corpus.jsonl")
    assert corpus_hash(records) == corpus_hash(load_corpus(lab2_dir / "corpus.jsonl"))
