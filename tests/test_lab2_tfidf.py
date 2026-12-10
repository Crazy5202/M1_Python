from __future__ import annotations

from lab2_helpers import (
    SUM_SQUARES,
    SUM_SQUARES_RENAMED,
    TEMPLATE,
    make_assignment,
    make_record,
)

from school_lab.retrieval import build_feature_index, build_postings, candidate_ids, top_k
from school_lab.tfidf import TinyTfidf, build_vectors, compare_tfidf, cosine_sparse

BASE = SUM_SQUARES
RENAMED = SUM_SQUARES_RENAMED


def _corpus():
    assignment = make_assignment()
    records = [
        make_record(BASE, submission_id="train-1", student_id="student-1"),
        make_record(RENAMED, submission_id="train-2", student_id="student-2"),
        make_record(
            TEMPLATE + "\n\ndef solve(data):\n    return sum(data)\n",
            submission_id="validation-1",
            student_id="student-3",
        ),
        make_record(
            "def other(value):\n    return value\n",
            submission_id="validation-2",
            student_id="student-4",
        ),
    ]
    return assignment, records


def test_fit_changes_only_train_parameters() -> None:
    assignment, records = _corpus()
    assignments = {assignment.assignment_id: assignment}
    model = TinyTfidf().fit(records[:2], assignments)
    frozen = dict(model.idf)

    vectors = build_vectors(model, records, assignments)
    assert model.idf == frozen
    assert "train-1" in vectors
    assert "validation-2" in vectors
    assert vectors["validation-2"] == {}


def test_cosine_is_none_for_empty_vector_and_bounded() -> None:
    assert cosine_sparse({}, {}) is None
    assert cosine_sparse({("NAME", "x"): 1.0}, {}) is None
    value = cosine_sparse({("NAME", "x"): 1.0}, {("NAME", "x"): 1.0})
    assert value == 1
    assert 0 <= value <= 1


def test_compare_tfidf_exact_copy_and_empty() -> None:
    assignment, records = _corpus()
    assignments = {assignment.assignment_id: assignment}
    model = TinyTfidf().fit(records, assignments)
    vectors = build_vectors(model, records, assignments)

    exact = compare_tfidf(records[0], records[0], vectors, assignments)
    assert exact.score == 1
    assert exact.evidence
    renamed = compare_tfidf(records[0], records[1], vectors, assignments)
    assert renamed.score is not None
    assert 0 <= renamed.score <= 1

    empty = make_record("", submission_id="empty", student_id="student-empty")
    invalid = make_record(
        "def broken(:\n",
        submission_id="invalid",
        student_id="student-invalid",
    )
    all_records = [*records, empty, invalid]
    vectors = build_vectors(model, all_records, assignments)
    assert compare_tfidf(empty, records[0], vectors, assignments).score is None
    assert compare_tfidf(records[0], invalid, vectors, assignments).status == "invalid_source"


def test_top_k_uses_precomputed_features() -> None:
    assignment, records = _corpus()
    assignments = {assignment.assignment_id: assignment}
    index = build_feature_index(records, assignments)
    postings = build_postings(index)
    candidates = candidate_ids("train-1", index, postings)

    assert "train-2" in candidates
    hits = top_k(records[0], records, index, assignments, k=2)
    assert hits
    assert all(hit.submission_id != "train-1" for hit in hits)
