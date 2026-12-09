from __future__ import annotations

import json

import pytest

from school_lab.hashing import code_hash, submission_hash
from school_lab.manifest import (
    build_manifest,
    manifest_to_dict,
    read_manifest,
    write_manifest,
)
from school_lab.parser import parse_submission


def load_imported(data_dir):
    imported = []
    for line_number, line in enumerate(
        (data_dir / "submissions.jsonl").read_text(encoding="utf-8").splitlines(),
        1,
    ):
        imported.append((line_number, parse_submission(json.loads(line))))
    return imported


def test_build_manifest_matches_existing_data(
    data_dir,
) -> None:
    imported = load_imported(data_dir)
    manifest = build_manifest(
        imported,
        processing_version="lab1-v1",
        source="data/submissions.jsonl",
    )

    expected = json.loads((data_dir / "manifest.json").read_text(encoding="utf-8"))

    assert manifest_to_dict(manifest) == expected


def test_manifest_entries_contain_expected_hashes(
    data_dir,
) -> None:
    imported = load_imported(data_dir)
    manifest = build_manifest(
        imported,
        processing_version="lab1-v1",
        source="data/submissions.jsonl",
    )

    for entry, (line_number, submission) in zip(
        manifest.submissions,
        imported,
        strict=True,
    ):
        assert entry.source_line == line_number
        assert entry.submission_id == submission.submission_id
        assert entry.student_id == submission.student_id
        assert entry.assignment_id == submission.assignment_id
        assert entry.content_hash == submission_hash(submission)
        assert entry.code_hash == code_hash(submission.code)


def test_manifest_does_not_include_ai_declaration(
    data_dir,
) -> None:
    manifest = build_manifest(
        load_imported(data_dir),
        processing_version="lab1-v1",
        source="data/submissions.jsonl",
    )

    payload = manifest_to_dict(manifest)

    assert "ai_declaration" not in payload
    for entry in payload["submissions"]:
        assert "ai_declaration" not in entry


def test_manifest_write_and_read_round_trip(
    data_dir,
    tmp_path,
) -> None:
    manifest = build_manifest(
        load_imported(data_dir),
        processing_version="lab1-v1",
        source="data/submissions.jsonl",
    )
    path = tmp_path / "manifest.json"

    write_manifest(path, manifest)
    restored = read_manifest(path)

    assert restored == manifest


def test_empty_manifest() -> None:
    manifest = build_manifest(
        [],
        processing_version="lab1-v1",
        source="empty.jsonl",
    )

    assert manifest.submission_count == 0
    assert manifest.submissions == ()


def test_rejects_blank_processing_version() -> None:
    with pytest.raises(ValueError, match="Версия обработки"):
        build_manifest(
            [],
            processing_version="  ",
            source="empty.jsonl",
        )


def test_read_manifest_rejects_bad_count(
    data_dir,
    tmp_path,
) -> None:
    payload = json.loads((data_dir / "manifest.json").read_text(encoding="utf-8"))
    payload["submission_count"] = 999
    path = tmp_path / "manifest.json"
    path.write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="submission_count"):
        read_manifest(path)
