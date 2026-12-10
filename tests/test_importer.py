from __future__ import annotations

import copy
import json

import pytest

from school_lab.errors import SubmissionError
from school_lab.importer import import_submissions, load_assignments


def read_lines(path):
    return path.read_text(encoding="utf-8").splitlines()


def test_import_valid_corpus(
    data_dir,
    service,
    repository,
) -> None:
    result = import_submissions(
        data_dir / "submissions.jsonl",
        service,
    )

    assert result.accepted_count == 18
    assert result.issue_count == 0
    assert result.accepted[0].source_line == 1
    assert result.accepted[-1].source_line == 18
    assert len(repository) == 18


def test_import_invalid_corpus_continues(
    data_dir,
    service,
    repository,
) -> None:
    result = import_submissions(
        data_dir / "invalid_submissions.jsonl",
        service,
    )

    assert result.accepted_count == 0
    assert result.issue_count == 21
    assert [issue.line_number for issue in result.issues] == list(range(1, 22))
    assert len(repository) == 0

    codes = [issue.code for issue in result.issues]
    assert codes[:3] == ["invalid_json"] * 3
    assert codes[3] == "schema_error"
    assert codes[4] == "unsupported_version"
    assert codes[5:] == ["schema_error"] * 16


def test_import_continues_after_malformed_line(
    data_dir,
    service,
    tmp_path,
) -> None:
    lines = read_lines(data_dir / "submissions.jsonl")
    path = tmp_path / "mixed.jsonl"
    path.write_text(
        lines[0] + "\n" + '{"broken":\n' + lines[1] + "\n",
        encoding="utf-8",
    )

    result = import_submissions(path, service)

    assert result.accepted_count == 2
    assert result.issue_count == 1
    assert result.issues[0].line_number == 2
    assert result.issues[0].code == "invalid_json"
    assert result.accepted[0].source_line == 1
    assert result.accepted[1].source_line == 3


def test_import_duplicate_is_not_an_issue(
    data_dir,
    service,
    tmp_path,
) -> None:
    line = read_lines(data_dir / "submissions.jsonl")[0]
    path = tmp_path / "duplicate.jsonl"
    path.write_text(line + "\n" + line + "\n", encoding="utf-8")

    result = import_submissions(path, service)

    assert result.accepted_count == 1
    assert result.duplicate_count == 1
    assert result.duplicates == ("sub-001",)
    assert result.issue_count == 0


def test_import_conflict_is_recorded_as_issue(
    service,
    raw_submission,
    tmp_path,
) -> None:
    service.accept(raw_submission)
    changed = copy.deepcopy(raw_submission)
    changed["code"] = "print('conflict')\n"

    path = tmp_path / "conflict.jsonl"
    path.write_text(
        json.dumps(changed, ensure_ascii=False),
        encoding="utf-8",
    )

    result = import_submissions(path, service)

    assert result.accepted_count == 0
    assert result.issue_count == 1
    assert result.issues[0].code == "conflict"
    assert result.issues[0].field == "submission_id"


def test_blank_lines_keep_physical_line_numbers(
    data_dir,
    service,
    tmp_path,
) -> None:
    line = read_lines(data_dir / "submissions.jsonl")[0]
    path = tmp_path / "blank.jsonl"
    path.write_text("\n" + line + "\n\n", encoding="utf-8")

    result = import_submissions(path, service)

    assert result.accepted_count == 1
    assert result.accepted[0].source_line == 2


def test_import_does_not_modify_source(
    data_dir,
    service,
) -> None:
    path = data_dir / "submissions.jsonl"
    before = path.read_bytes()

    import_submissions(path, service)

    assert path.read_bytes() == before


def test_load_assignments(data_dir) -> None:
    assignments = load_assignments(data_dir / "assignments.json")

    assert set(assignments) == {
        "assignment-01",
        "assignment-02",
        "assignment-03",
    }
    first = assignments["assignment-01"]
    assert first.allowed_template.startswith("from typing import")
    assert len(first.requirements) == 3

    second = assignments["assignment-02"]
    assert second.allowed_template.startswith("from typing import")
    assert len(second.requirements) == 3

    third = assignments["assignment-03"]
    assert third.allowed_template.startswith("def solve(")
    assert len(third.requirements) == 3


def test_load_assignments_rejects_duplicate_id(
    data_dir,
    tmp_path,
) -> None:
    raw = json.loads((data_dir / "assignments.json").read_text(encoding="utf-8"))
    path = tmp_path / "assignments.json"
    path.write_text(
        json.dumps(raw + raw, ensure_ascii=False),
        encoding="utf-8",
    )

    with pytest.raises(SubmissionError) as caught:
        load_assignments(path)

    assert caught.value.code == "schema_error"
    assert "assignment_id" in caught.value.field


def test_load_assignments_rejects_non_array(tmp_path) -> None:
    path = tmp_path / "assignments.json"
    path.write_text('{"assignment_id": "x"}', encoding="utf-8")

    with pytest.raises(SubmissionError) as caught:
        load_assignments(path)

    assert caught.value.code == "schema_error"
    assert caught.value.field == "assignments"
