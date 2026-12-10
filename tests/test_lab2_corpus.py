from __future__ import annotations

import json

from school_lab.corpus import load_corpus, load_pairs, load_split
from school_lab.evaluation import build_pairs, make_split
from school_lab.importer import load_assignments

SEED = 42


def test_corpus_has_required_volume_and_provenance(lab2_dir) -> None:
    records = load_corpus(lab2_dir / "corpus.jsonl")
    pairs = load_pairs(lab2_dir / "pairs.jsonl")

    assert len(records) >= 30
    assert len(pairs) >= 40
    assert len({record.submission_id for record in records}) == len(records)
    assert len({record.student_id for record in records}) >= 20
    assert len({record.family_id for record in records}) >= 10
    assert sum(pair.template_only for pair in pairs) >= 5
    assert all(record.transformation for record in records)
    assert all(record.family_id for record in records)
    assert sum(record.parent_id is not None for record in records) >= 8

    assignment_ids = {record.assignment_id for record in records}
    assert len(assignment_ids) >= 2


def test_pairs_reference_existing_records_and_are_labeled(lab2_dir) -> None:
    records = load_corpus(lab2_dir / "corpus.jsonl")
    pairs = load_pairs(lab2_dir / "pairs.jsonl")
    ids = {record.submission_id for record in records}

    assert all(pair.left_id in ids and pair.right_id in ids for pair in pairs)
    assert all(pair.left_id != pair.right_id for pair in pairs)
    assert all(pair.split in {"train", "validation", "test"} for pair in pairs)
    by_id = {record.submission_id: record for record in records}
    assert all(by_id[pair.left_id].student_id != by_id[pair.right_id].student_id for pair in pairs)
    assert all(
        by_id[pair.left_id].assignment_id == by_id[pair.right_id].assignment_id for pair in pairs
    )


def test_split_is_by_family_and_has_no_leakage(lab2_dir) -> None:
    records = load_corpus(lab2_dir / "corpus.jsonl")
    split = load_split(lab2_dir / "split.json")
    families_by_part = [set(values) for values in split.parts.values()]

    assert all(families_by_part)
    assert not (families_by_part[0] & families_by_part[1])
    assert not (families_by_part[0] & families_by_part[2])
    assert not (families_by_part[1] & families_by_part[2])
    assert set().union(*families_by_part) == {record.family_id for record in records}

    record_split = {
        record.submission_id: next(
            name for name, families in split.parts.items() if record.family_id in families
        )
        for record in records
    }
    assert record_split == split.submissions


def test_split_has_both_classes_in_every_part(lab2_dir) -> None:
    records = load_corpus(lab2_dir / "corpus.jsonl")
    assignments = load_assignments(lab2_dir / "assignments.json")
    split = load_split(lab2_dir / "split.json")
    pairs = build_pairs(records, assignments, split)

    for name in ("train", "validation", "test"):
        part = [pair for pair in pairs if pair.split == name]
        assert any(pair.derivation_relation for pair in part)
        assert any(not pair.derivation_relation for pair in part)


def test_generated_split_is_deterministic(lab2_dir) -> None:
    records = load_corpus(lab2_dir / "corpus.jsonl")
    split = load_split(lab2_dir / "split.json")

    assert make_split(records, seed=SEED).to_dict() == split.to_dict()


def test_assignments_file_is_valid(lab2_dir) -> None:
    assignments = load_assignments(lab2_dir / "assignments.json")
    records = load_corpus(lab2_dir / "corpus.jsonl")

    assert set(record.assignment_id for record in records) <= set(assignments)
    assert all(value.allowed_template for value in assignments.values())


def test_pairs_file_matches_rebuilt_labels(lab2_dir) -> None:
    records = load_corpus(lab2_dir / "corpus.jsonl")
    assignments = load_assignments(lab2_dir / "assignments.json")
    split = load_split(lab2_dir / "split.json")
    expected = [pair.to_dict() for pair in build_pairs(records, assignments, split)]
    actual = [pair.to_dict() for pair in load_pairs(lab2_dir / "pairs.jsonl")]

    assert actual == expected
    payload = [json.loads(line) for line in (lab2_dir / "pairs.jsonl").read_text().splitlines()]
    assert payload == actual
