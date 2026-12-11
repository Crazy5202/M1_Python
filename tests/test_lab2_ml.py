from __future__ import annotations

import pytest
from lab2_helpers import TEMPLATE, make_assignment, make_record

from school_lab.corpus import load_corpus, load_pairs, load_split
from school_lab.evaluation import choose_threshold, metrics
from school_lab.importer import load_assignments
from school_lab.lab2_ml import (
    FEATURE_NAMES,
    build_pair_feature_rows,
    ml_rows,
    train_ml_model,
)
from school_lab.lab2_models import PairLabel
from school_lab.retrieval import build_feature_index
from school_lab.tfidf import TinyTfidf, build_vectors

pytest.importorskip("sklearn")


def _fixed_corpus(lab2_dir):
    records = load_corpus(lab2_dir / "corpus.jsonl")
    assignments = load_assignments(lab2_dir / "assignments.json")
    split = load_split(lab2_dir / "split.json")
    pairs = load_pairs(lab2_dir / "pairs.jsonl")
    records_by_id = {record.submission_id: record for record in records}
    train_records = [
        record for record in records if split.submissions.get(record.submission_id) == "train"
    ]
    feature_index = build_feature_index(records, assignments)
    tfidf = TinyTfidf().fit(train_records, assignments)
    vectors = build_vectors(tfidf, records, assignments)
    feature_rows = build_pair_feature_rows(
        pairs,
        records_by_id,
        assignments,
        feature_index,
        vectors,
    )
    return records, assignments, split, pairs, feature_rows


def test_pair_features_are_code_derived_and_complete(lab2_dir) -> None:
    _, _, _, pairs, rows = _fixed_corpus(lab2_dir)

    assert len(rows) == len(pairs)
    assert all(len(row.values) == len(FEATURE_NAMES) for row in rows.values())
    assert "derivation_relation" not in FEATURE_NAMES
    assert "family_id" not in FEATURE_NAMES
    assert "template_only" not in FEATURE_NAMES
    assert all(0 <= row.values[0] <= 1 for row in rows.values())
    assert all(0 <= row.values[1] <= 1 for row in rows.values())


def test_ml_training_uses_only_train_pairs(lab2_dir) -> None:
    _, _, split, pairs, rows = _fixed_corpus(lab2_dir)
    train_pairs = [pair for pair in pairs if pair.split == "train"]
    validation_pairs = [pair for pair in pairs if pair.split == "validation"]
    test_pairs = [pair for pair in pairs if pair.split == "test"]

    model = train_ml_model(train_pairs, rows, seed=split.seed)
    assert model.train_pairs == len(train_pairs)
    assert model.to_dict()["feature_names"] == list(FEATURE_NAMES)

    validation_rows = ml_rows(validation_pairs, rows, model)
    test_rows = ml_rows(test_pairs, rows, model)
    threshold, validation_metrics = choose_threshold(validation_rows)
    test_metrics = metrics(test_rows, threshold)

    assert len(validation_rows) == len(validation_pairs)
    assert len(test_rows) == len(test_pairs)
    assert all(score is not None and 0 <= score <= 1 for _, score in test_rows)
    assert validation_metrics["f1_defined"] is not None
    assert set(test_metrics) >= {"tp", "fp", "fn", "tn", "precision", "recall_defined"}


def test_missing_scores_are_zero_with_flags() -> None:
    assignment = make_assignment()
    left = make_record(
        "def broken(:\n",
        submission_id="bad",
        student_id="student-bad",
        family_id="family-bad",
        transformation="independent",
    )
    right = make_record(
        TEMPLATE + "\n\ndef solve(x):\n    return x\n",
        submission_id="good",
        student_id="student-good",
        family_id="family-good",
        transformation="independent",
    )
    assignments = {assignment.assignment_id: assignment}
    feature_index = build_feature_index([left, right], assignments)
    tfidf = TinyTfidf().fit([right], assignments)
    vectors = build_vectors(tfidf, [left, right], assignments)
    # Пара строится вручную, чтобы не зависеть от split.
    labelled = PairLabel(
        "bad::good",
        "bad",
        "good",
        False,
        False,
        "independent",
        "train",
    )
    rows = build_pair_feature_rows(
        [labelled],
        {"bad": left, "good": right},
        assignments,
        feature_index,
        vectors,
    )
    values = rows[labelled.pair_id].values
    assert values[FEATURE_NAMES.index("token_missing")] == 1
    assert values[FEATURE_NAMES.index("tfidf_missing")] == 1


def test_ml_requires_both_classes() -> None:
    assignment = make_assignment()
    records = [
        make_record(
            TEMPLATE + "\n\ndef solve(x):\n    return x\n",
            submission_id=f"doc-{index}",
            student_id=f"student-{index}",
            family_id=f"family-{index}",
        )
        for index in range(2)
    ]
    assignments = {assignment.assignment_id: assignment}
    pairs = [
        PairLabel(
            "doc-0::doc-1",
            "doc-0",
            "doc-1",
            True,
            False,
            "derived",
            "train",
        )
    ]
    feature_index = build_feature_index(records, assignments)
    tfidf = TinyTfidf().fit(records, assignments)
    vectors = build_vectors(tfidf, records, assignments)
    rows = build_pair_feature_rows(
        pairs,
        {record.submission_id: record for record in records},
        assignments,
        feature_index,
        vectors,
    )
    with pytest.raises(ValueError, match="оба класса"):
        train_ml_model(pairs, rows)
