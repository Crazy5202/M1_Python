from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .errors import SubmissionError
from .models import Assignment, Submission
from .parser import parse_assignment, parse_submission
from .service import SubmissionService
from .sources import JSONLSource, SourceRecord, SubmissionSource


@dataclass(frozen=True, slots=True)
class ImportIssue:
    line_number: int
    code: str
    field: str
    message: str

    def to_dict(self) -> dict[str, object]:
        return {
            "line_number": self.line_number,
            "code": self.code,
            "field": self.field,
            "message": self.message,
        }


@dataclass(frozen=True, slots=True)
class ImportedSubmission:
    source_line: int
    submission: Submission


@dataclass(frozen=True, slots=True)
class ImportResult:
    accepted: tuple[ImportedSubmission, ...]
    duplicates: tuple[str, ...]
    issues: tuple[ImportIssue, ...]

    @property
    def accepted_count(self) -> int:
        return len(self.accepted)

    @property
    def duplicate_count(self) -> int:
        return len(self.duplicates)

    @property
    def issue_count(self) -> int:
        return len(self.issues)


def import_source(
    source: SubmissionSource,
    service: SubmissionService,
) -> ImportResult:
    accepted: list[ImportedSubmission] = []
    duplicates: list[str] = []
    issues: list[ImportIssue] = []

    with source.open() as records:
        for record in records:
            issue = _record_issue(record)
            if issue is not None:
                issues.append(issue)
                continue
            try:
                submission = parse_submission(record.raw)
                acceptance = service.accept_submission(submission)
            except SubmissionError as exc:
                issues.append(
                    ImportIssue(
                        line_number=record.line_no,
                        code=exc.code,
                        field=exc.field,
                        message=exc.message,
                    )
                )
                continue
            if acceptance.status == "accepted":
                accepted.append(
                    ImportedSubmission(
                        source_line=record.line_no,
                        submission=submission,
                    )
                )
            else:
                duplicates.append(acceptance.submission_id)

    return ImportResult(
        accepted=tuple(accepted),
        duplicates=tuple(duplicates),
        issues=tuple(issues),
    )


def _record_issue(record: SourceRecord) -> ImportIssue | None:
    if record.error is None:
        return None
    return ImportIssue(
        line_number=record.line_no,
        code=record.error.code,
        field=record.error.field,
        message=record.error.message,
    )


def import_submissions(
    path: Path,
    service: SubmissionService,
) -> ImportResult:
    return import_source(JSONLSource(path), service)


def load_assignments(path: Path) -> dict[str, Assignment]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise SubmissionError(
            "schema_error",
            "assignments",
            "Ожидается JSON-массив заданий",
        )

    assignments: dict[str, Assignment] = {}
    for index, item in enumerate(data):
        assignment = parse_assignment(item)
        if assignment.assignment_id in assignments:
            raise SubmissionError(
                "schema_error",
                f"assignments[{index}].assignment_id",
                "Идентификатор задания повторяется",
            )
        assignments[assignment.assignment_id] = assignment
    return assignments
