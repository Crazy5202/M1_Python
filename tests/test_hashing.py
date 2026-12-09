from __future__ import annotations

import copy

import pytest

from school_lab.hashing import (
    canonical_json,
    code_hash,
    stable_hash,
    submission_hash,
)
from school_lab.parser import parse_submission


SAMPLE_HASH = "7608f657e205978dccc55617a6dacfb06295412a294506646f7608e45e720ec0"


def test_canonical_json_is_sorted_and_compact() -> None:
    assert canonical_json({"b": 2, "a": "тест"}) == '{"a":"тест","b":2}'


def test_canonical_json_rejects_nan() -> None:
    with pytest.raises(ValueError):
        canonical_json(float("nan"))


def test_submission_hash_matches_notebook(
    submission,
) -> None:
    assert submission_hash(submission) == SAMPLE_HASH


def test_key_order_does_not_change_hash(
    raw_submission: dict[str, object],
) -> None:
    reordered = dict(reversed(list(raw_submission.items())))

    assert submission_hash(parse_submission(reordered)) == submission_hash(
        parse_submission(raw_submission)
    )


def test_code_change_changes_submission_hash(
    raw_submission: dict[str, object],
) -> None:
    submission = parse_submission(raw_submission)
    changed = copy.deepcopy(raw_submission)
    changed["code"] = submission.code + "\n"

    assert submission_hash(parse_submission(changed)) != submission_hash(submission)


def test_student_change_changes_submission_hash(
    raw_submission: dict[str, object],
) -> None:
    submission = parse_submission(raw_submission)
    changed = copy.deepcopy(raw_submission)
    changed["student_id"] = "student-other"

    assert submission_hash(parse_submission(changed)) != submission_hash(submission)


def test_code_hash_depends_only_on_code() -> None:
    assert code_hash("print(1)\n") == stable_hash("print(1)\n")
    assert code_hash("print(1)\n") != code_hash("print(1)\n\n")


def test_reordered_json_matches_data_manifest_hash(
    raw_submission: dict[str, object],
    data_dir,
) -> None:
    import json

    manifest = json.loads((data_dir / "manifest.json").read_text(encoding="utf-8"))
    first = manifest["submissions"][0]

    reordered = dict(reversed(list(raw_submission.items())))
    submission = parse_submission(reordered)

    assert submission_hash(submission) == first["content_hash"]
    assert code_hash(submission.code) == first["code_hash"]
