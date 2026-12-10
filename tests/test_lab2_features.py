from __future__ import annotations

import pytest
from lab2_helpers import TEMPLATE, make_assignment, make_record

from school_lab.features import (
    InvalidSource,
    features,
    ngram_occurrences,
    occurrences,
    source_tokens,
    template_line_set,
)
from school_lab.similarity import evidence_for, jaccard


def test_comments_and_spacing_do_not_change_token_features() -> None:
    plain = "x = 1\n"
    commented = "x = 1  # комментарий\n"

    assert [token.value for token in source_tokens(plain)] == [
        token.value for token in source_tokens(commented)
    ]
    assert features(plain, TEMPLATE) == features(commented, TEMPLATE)


def test_exact_copy_has_score_one() -> None:
    source = TEMPLATE + "\n\ndef solve(values):\n    return sum(values)\n"
    assert jaccard(features(source, TEMPLATE), features(source, TEMPLATE)) == 1


def test_empty_features_have_no_jaccard() -> None:
    assert features("", "") == frozenset()
    assert features("# только комментарий\n", "") == frozenset()
    assert jaccard(features("", ""), features("# comment", "")) is None


def test_one_empty_side_has_formal_zero() -> None:
    nonempty = features("x = 1\n", "")
    assert jaccard(frozenset(), nonempty) == 0


def test_invalid_python_is_rejected() -> None:
    with pytest.raises(InvalidSource):
        source_tokens("def broken(:\n")
    with pytest.raises(InvalidSource):
        features("def broken(:\n", "")


def test_ngram_count_and_empty_short_source() -> None:
    tokens = source_tokens("a = b + c\n")
    assert len(ngram_occurrences(tokens, 3)) == len(tokens) - 2
    assert ngram_occurrences(tokens[:2], 3) == []
    with pytest.raises(ValueError):
        ngram_occurrences(tokens, 0)


def test_template_windows_are_not_bridged() -> None:
    source = "left = 1\n" + TEMPLATE + "\nright = 2\n"
    kept = occurrences(source, TEMPLATE, 3)

    assert kept
    assert all(not (item.start_line < 2 < item.end_line) for item in kept)
    assert any(item.start_line == 3 for item in kept)
    assert template_line_set(source, TEMPLATE) == frozenset({2})


def test_evidence_lines_exist_and_avoid_template() -> None:
    left = make_record(TEMPLATE + "\n\ndef solve(values):\n    return sum(values)\n")
    right = make_record(
        TEMPLATE + "\n\ndef solve(items):\n    return sum(items)\n",
        submission_id="sub-2",
        student_id="student-2",
    )
    assignment = make_assignment()
    evidence = evidence_for(left, right, assignment.allowed_template, assignment.allowed_template)

    assert evidence
    for item in evidence:
        assert not (item.left_start_line <= 1 <= item.left_end_line)
        assert not (item.right_start_line <= 1 <= item.right_end_line)
        assert 1 <= item.left_start_line <= item.left_end_line <= len(left.source.splitlines())
        assert 1 <= item.right_start_line <= item.right_end_line <= len(right.source.splitlines())
