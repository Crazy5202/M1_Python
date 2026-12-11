from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from lab2_helpers import (
    SUM_SQUARES,
    SUM_SQUARES_RENAMED,
    TEMPLATE,
    make_assignment,
    make_record,
)

from school_lab.corpus import load_corpus, load_pairs, load_split
from school_lab.evaluation import build_pairs
from school_lab.features import features
from school_lab.importer import load_assignments
from school_lab.lab2_cli import _evaluate
from school_lab.retrieval import build_feature_index, eligible, top_k, version_pairs
from school_lab.similarity import compare_pair, jaccard

pytest.importorskip("sklearn")


def _assignments(assignment):
    return {assignment.assignment_id: assignment}


def test_mandatory_similarity_checks() -> None:
    assignment = make_assignment()
    assignments = _assignments(assignment)
    base = make_record(SUM_SQUARES, submission_id="base", student_id="alice")
    copy = make_record(SUM_SQUARES, submission_id="copy", student_id="bob")
    formatted = make_record(
        SUM_SQUARES.replace("total = 0", "total=0  # comment"),
        submission_id="formatted",
        student_id="carol",
    )
    renamed = make_record(SUM_SQUARES_RENAMED, submission_id="renamed", student_id="dave")

    assert compare_pair(base, copy, assignments).score == 1
    assert jaccard(features(SUM_SQUARES, TEMPLATE), features(formatted.source, TEMPLATE)) == 1
    assert compare_pair(base, renamed, assignments).score is not None
    assert compare_pair(base, renamed, assignments).score < 0.5


def test_empty_and_invalid_sources() -> None:
    assignment = make_assignment(allowed_template="")
    assignments = _assignments(assignment)
    empty = make_record("", submission_id="empty", student_id="alice")
    comment = make_record("# comment\n", submission_id="comment", student_id="bob")
    invalid = make_record("def broken(:\n", submission_id="invalid", student_id="carol")

    assert compare_pair(empty, comment, assignments).score is None
    assert compare_pair(empty, comment, assignments).status == "insufficient_data"
    assert compare_pair(empty, invalid, assignments).status == "invalid_source"


def test_top_k_excludes_self_other_assignment_and_same_student_version() -> None:
    assignment = make_assignment()
    other = make_assignment("other")
    assignments = _assignments(assignment) | _assignments(other)
    query = make_record(SUM_SQUARES, submission_id="query", student_id="alice")
    candidate = make_record(SUM_SQUARES, submission_id="candidate", student_id="bob")
    same_student = make_record(SUM_SQUARES, submission_id="same", student_id="alice")
    other_assignment = make_record(
        SUM_SQUARES,
        submission_id="other",
        student_id="carol",
        assignment_id="other",
    )
    records = [query, candidate, same_student, other_assignment]
    index = build_feature_index(records, assignments)
    hits = top_k(query, records, index, assignments, k=5)
    ids = [hit.submission_id for hit in hits]

    assert ids == ["candidate"]
    assert not eligible(query, query)
    assert not eligible(query, same_student)
    assert not eligible(query, other_assignment)


def test_repeat_version_is_reported_separately() -> None:
    first = make_record(SUM_SQUARES, submission_id="v1", student_id="alice")
    second = make_record(
        SUM_SQUARES + "\n# v2\n",
        submission_id="v2",
        student_id="alice",
        parent_id="v1",
        transformation="repeat",
    )
    pairs = version_pairs([first, second])
    assert [(left.submission_id, right.submission_id) for left, right in pairs] == [("v1", "v2")]


def test_template_windows_do_not_create_bridge() -> None:
    source = "left = 1\n" + TEMPLATE + "\nright = 2\n"
    from school_lab.features import occurrences

    kept = occurrences(source, TEMPLATE)
    assert kept
    assert all(not (item.start_line < 2 < item.end_line) for item in kept)


def test_real_split_has_no_family_leakage(lab2_dir: Path) -> None:
    records = load_corpus(lab2_dir / "corpus.jsonl")
    split = load_split(lab2_dir / "split.json")
    parts = [set(values) for values in split.parts.values()]

    assert all(parts)
    assert not (parts[0] & parts[1])
    assert not (parts[0] & parts[2])
    assert not (parts[1] & parts[2])
    assert set().union(*parts) == {record.family_id for record in records}


def test_saved_experiment_is_reproducible(lab2_dir: Path, tmp_path: Path) -> None:
    assignments = load_assignments(lab2_dir / "assignments.json")
    records = load_corpus(lab2_dir / "corpus.jsonl")
    pairs = load_pairs(lab2_dir / "pairs.jsonl")
    assert len(assignments) >= 2
    assert len(records) >= 30
    assert len(pairs) >= 40
    assert all(pair.derivation_relation in {True, False} for pair in pairs)

    def run(output: Path) -> dict[str, object]:
        args = SimpleNamespace(
            corpus=str(lab2_dir / "corpus.jsonl"),
            assignments=str(lab2_dir / "assignments.json"),
            pairs=str(lab2_dir / "pairs.jsonl"),
            split=str(lab2_dir / "split.json"),
            output=str(output),
            n=3,
            include_template=False,
            without_ml=False,
            mlflow=False,
            mlflow_tracking_uri=str(tmp_path / "mlruns"),
            mlflow_experiment="test",
        )
        assert _evaluate(args) == 0
        return json.loads(output.read_text(encoding="utf-8"))

    first = run(tmp_path / "first.json")
    second = run(tmp_path / "second.json")

    assert first["config_hash"] == second["config_hash"]
    assert first["corpus_hash"] == second["corpus_hash"]
    assert first["pairs_hash"] == second["pairs_hash"]
    assert first["split_hash"] == second["split_hash"]
    assert first["thresholds"] == second["thresholds"]
    assert first["test"] == second["test"]
    assert first["validation"] == second["validation"]
    assert first["errors"] == second["errors"]
    assert first["by_family"] == second["by_family"]


def test_rebuilt_pairs_match_saved_labels(lab2_dir: Path) -> None:
    records = load_corpus(lab2_dir / "corpus.jsonl")
    assignments = load_assignments(lab2_dir / "assignments.json")
    split = load_split(lab2_dir / "split.json")
    expected = [pair.to_dict() for pair in build_pairs(records, assignments, split)]
    actual = [pair.to_dict() for pair in load_pairs(lab2_dir / "pairs.jsonl")]
    assert actual == expected
