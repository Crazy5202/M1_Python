from __future__ import annotations

from lab2_helpers import (
    SUM_SQUARES,
    SUM_SQUARES_RENAMED,
    make_assignment,
    make_record,
)

from school_lab.retrieval import (
    build_feature_index,
    build_postings,
    candidate_ids,
    candidate_recall,
    eligible,
    top_k,
    version_pairs,
)
from school_lab.similarity import compare_pair, jaccard

BASE = SUM_SQUARES
RENAMED = SUM_SQUARES_RENAMED


def test_compare_pair_exact_and_renamed() -> None:
    left = make_record(BASE)
    right = make_record(BASE, submission_id="sub-2", student_id="student-2")
    assignment = make_assignment()

    exact = compare_pair(left, right, {assignment.assignment_id: assignment})
    assert exact.score == 1
    assert exact.status == "scored"
    assert exact.evidence

    renamed_right = make_record(RENAMED, submission_id="sub-3", student_id="student-3")
    renamed = compare_pair(left, renamed_right, {assignment.assignment_id: assignment})
    assert renamed.score is not None
    assert renamed.score < 0.5


def test_compare_pair_handles_empty_and_invalid_sources() -> None:
    assignment = make_assignment(allowed_template="")
    empty = make_record("# comment\n", submission_id="sub-empty", student_id="student-empty")
    other_empty = make_record("", submission_id="sub-empty-2", student_id="student-empty-2")
    nonempty = make_record("x = 1\n", submission_id="sub-nonempty", student_id="student-nonempty")
    invalid = make_record(
        "def broken(:\n",
        submission_id="sub-invalid",
        student_id="student-invalid",
    )
    mapping = {assignment.assignment_id: assignment}

    assert compare_pair(empty, other_empty, mapping).status == "insufficient_data"
    assert compare_pair(empty, nonempty, mapping).score == 0
    assert compare_pair(nonempty, invalid, mapping).status == "invalid_source"


def test_jaccard_properties() -> None:
    assert jaccard(frozenset(), frozenset()) is None
    assert jaccard(frozenset(), frozenset({1})) == 0
    assert jaccard(frozenset({1, 2}), frozenset({1, 2})) == 1
    assert jaccard(frozenset({1, 2}), frozenset({2, 3})) == 1 / 3


def test_eligibility_excludes_self_assignment_and_student() -> None:
    assignment = make_assignment()
    left = make_record(BASE, assignment_id=assignment.assignment_id)
    same_student = make_record(
        BASE,
        submission_id="sub-2",
        student_id=left.student_id,
    )
    other_assignment = make_record(
        BASE,
        submission_id="sub-3",
        student_id="student-3",
        assignment_id="other",
    )
    eligible_record = make_record(
        BASE,
        submission_id="sub-4",
        student_id="student-4",
    )

    assert not eligible(left, left)
    assert not eligible(left, same_student)
    assert not eligible(left, other_assignment)
    assert eligible(left, eligible_record)


def test_top_k_is_deterministic_and_filtered() -> None:
    assignment = make_assignment()
    records = [
        make_record(BASE, submission_id="q", student_id="student-q"),
        make_record(BASE, submission_id="a", student_id="student-a"),
        make_record(RENAMED, submission_id="b", student_id="student-b"),
        make_record(BASE, submission_id="same", student_id="student-q"),
        make_record(
            BASE,
            submission_id="other",
            student_id="student-other",
            assignment_id="other",
        ),
    ]
    assignments = {assignment.assignment_id: assignment, "other": make_assignment("other")}
    index = build_feature_index(records, assignments)

    hits = top_k(records[0], records, index, assignments, k=3)
    ids = [hit.submission_id for hit in hits]
    assert ids[:2] == ["a", "b"]
    assert "q" not in ids
    assert "same" not in ids
    assert "other" not in ids
    assert hits[0].evidence


def test_postings_and_candidate_recall() -> None:
    assignment = make_assignment()
    records = [
        make_record(BASE, submission_id="q", student_id="student-q"),
        make_record(BASE, submission_id="a", student_id="student-a"),
        make_record(RENAMED, submission_id="b", student_id="student-b"),
    ]
    assignments = {assignment.assignment_id: assignment}
    index = build_feature_index(records, assignments)
    postings = build_postings(index)
    candidates = candidate_ids("q", index, postings)

    assert {"a", "b"} <= candidates
    reference = {("q", "a"), ("q", "b")}
    found = {("q", value) for value in candidates}
    assert candidate_recall(reference, found) == 1


def test_version_pairs_are_reported_separately() -> None:
    left = make_record(BASE, submission_id="v1", student_id="s1")
    right = make_record(
        BASE + "\n# v2\n",
        submission_id="v2",
        student_id="s1",
        parent_id="v1",
        transformation="repeat",
    )
    other = make_record(BASE, submission_id="v3", student_id="s2")

    pairs = version_pairs([left, right, other])
    assert [(a.submission_id, b.submission_id) for a, b in pairs] == [("v1", "v2")]
