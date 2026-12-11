from __future__ import annotations

from lab2_helpers import TEMPLATE, make_assignment, make_record

from school_lab.evaluation import (
    build_pairs,
    choose_threshold,
    error_examples,
    make_split,
    metrics,
)
from school_lab.lab2_models import PairLabel

BASE = TEMPLATE + "\n\ndef solve(values):\n    return sum(values)\n"


def test_metrics_and_abstentions() -> None:
    rows = [(True, 0.9), (True, None), (False, 0.1), (False, 0.8)]
    result = metrics(rows, 0.5)

    assert result["tp"] == 1
    assert result["fn"] == 0
    assert result["fp"] == 1
    assert result["tn"] == 1
    assert result["precision"] == 0.5
    assert result["recall_defined"] == 1
    assert result["abstention_rate"] == 0.25
    assert result["positive_abstentions"] == 1
    assert result["recall_all_positives"] == 0.5


def test_metrics_return_none_for_empty_denominators() -> None:
    result = metrics([], 0.5)
    assert result["precision"] is None
    assert result["recall_defined"] is None
    assert result["f1_defined"] is None


def test_threshold_uses_f1_and_tie_break() -> None:
    rows = [(True, 0.2), (False, 0.1), (True, 0.4)]
    threshold, result = choose_threshold(rows)
    assert threshold == 0.2
    assert result["f1_defined"] == 1


def test_error_examples_exclude_abstentions() -> None:
    pair = PairLabel("p", "a", "b", True, False, "derived", "test")
    assert error_examples([pair], [(True, None)], 0.5) == []
    errors = error_examples([pair], [(True, 0.1)], 0.5)
    assert len(errors) == 1
    assert errors[0]["kind"] == "FN"


def test_split_by_family_is_disjoint_and_balanced() -> None:
    assignment = make_assignment()
    records = []
    for family in range(6):
        for variant in range(2):
            records.append(
                make_record(
                    BASE,
                    submission_id=f"f{family}-{variant}",
                    student_id=f"s{family}-{variant}",
                    family_id=f"family-{family}",
                    transformation="base" if variant == 0 else "formatting",
                )
            )
    split = make_split(records, seed=42)
    parts = [set(values) for values in split.parts.values()]
    assert not (parts[0] & parts[1])
    assert not (parts[0] & parts[2])
    assert not (parts[1] & parts[2])
    assert all(parts)
    pairs = build_pairs(records, {assignment.assignment_id: assignment}, split)
    for name in ("train", "validation", "test"):
        assert any(pair.split == name for pair in pairs)


def test_build_pairs_marks_derived_and_template_only() -> None:
    assignment = make_assignment()
    records = [
        make_record(BASE, submission_id="a", student_id="s1", family_id="family-a"),
        make_record(
            BASE,
            submission_id="b",
            student_id="s2",
            family_id="family-a",
            parent_id="a",
            transformation="formatting",
        ),
        make_record(
            BASE,
            submission_id="c",
            student_id="s3",
            family_id="family-b",
            transformation="independent",
        ),
        make_record(
            BASE,
            submission_id="d",
            student_id="s4",
            family_id="family-c",
            transformation="independent",
        ),
    ]
    split = make_split(records, seed=42)
    pairs = build_pairs(records, {assignment.assignment_id: assignment}, split)

    by_ids = {(pair.left_id, pair.right_id): pair for pair in pairs}
    assert by_ids[("a", "b")].derivation_relation is True
    assert by_ids[("a", "b")].template_only is False
    independent = [
        pair for pair in pairs if pair.left_id in {"c", "d"} and pair.right_id in {"c", "d"}
    ]
    assert independent == [] or all(pair.template_only for pair in independent)
