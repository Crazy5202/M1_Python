from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .hashing import code_hash, submission_hash
from .models import Submission


@dataclass(frozen=True, slots=True)
class ManifestEntry:
    submission_id: str
    student_id: str
    assignment_id: str
    source_line: int
    content_hash: str
    code_hash: str


@dataclass(frozen=True, slots=True)
class Manifest:
    manifest_version: int
    processing_version: str
    source: str
    submission_count: int
    submissions: tuple[ManifestEntry, ...]


def build_manifest(
    imported_submissions: Iterable[tuple[int, Submission]],
    *,
    processing_version: str,
    source: str,
    manifest_version: int = 1,
) -> Manifest:
    if not processing_version.strip():
        raise ValueError("Версия обработки не должна быть пустой")

    entries = tuple(
        ManifestEntry(
            submission_id=submission.submission_id,
            student_id=submission.student_id,
            assignment_id=submission.assignment_id,
            source_line=source_line,
            content_hash=submission_hash(submission),
            code_hash=code_hash(submission.code),
        )
        for source_line, submission in imported_submissions
    )
    return Manifest(
        manifest_version=manifest_version,
        processing_version=processing_version,
        source=source,
        submission_count=len(entries),
        submissions=entries,
    )


def manifest_to_dict(manifest: Manifest) -> dict[str, object]:
    return {
        "manifest_version": manifest.manifest_version,
        "processing_version": manifest.processing_version,
        "source": manifest.source,
        "submission_count": manifest.submission_count,
        "submissions": [
            {
                "submission_id": entry.submission_id,
                "student_id": entry.student_id,
                "assignment_id": entry.assignment_id,
                "source_line": entry.source_line,
                "content_hash": entry.content_hash,
                "code_hash": entry.code_hash,
            }
            for entry in manifest.submissions
        ],
    }


def write_manifest(path: Path, manifest: Manifest) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            manifest_to_dict(manifest),
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def read_manifest(path: Path) -> Manifest:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Manifest должен быть JSON-объектом")

    try:
        raw_entries = data["submissions"]
    except KeyError as exc:
        raise ValueError("В manifest отсутствует submissions") from exc
    if not isinstance(raw_entries, list):
        raise ValueError("Поле submissions должно быть списком")

    entries = tuple(
        ManifestEntry(
            submission_id=str(item["submission_id"]),
            student_id=str(item["student_id"]),
            assignment_id=str(item["assignment_id"]),
            source_line=int(item["source_line"]),
            content_hash=str(item["content_hash"]),
            code_hash=str(item["code_hash"]),
        )
        for item in raw_entries
    )
    manifest = Manifest(
        manifest_version=int(data["manifest_version"]),
        processing_version=str(data["processing_version"]),
        source=str(data["source"]),
        submission_count=int(data["submission_count"]),
        submissions=entries,
    )
    if manifest.submission_count != len(manifest.submissions):
        raise ValueError("submission_count не совпадает с числом записей")
    return manifest
