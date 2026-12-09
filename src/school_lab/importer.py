from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .errors import SubmissionError
from .models import Assignment, Submission
from .parser import decode_json, parse_assignment, parse_submission
from .service import SubmissionService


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
    issues: tuple[ImportIssue, ...]

    @property
    def accepted_count(self) -> int:
        return len(self.accepted)

    @property
    def issue_count(self) -> int:
        return len(self.issues)


def iter_jsonl(path: Path) -> Iterator[tuple[int, str]]:
    with path.open("r", encoding="utf-8") as handle:
        for line_number, raw_line in enumerate(handle, 1):
            line = raw_line.rstrip("\r\n")
            if not line.strip():
                continue
            yield line_number, line


def import_submissions(
    path: Path,
    service: SubmissionService,
) -> ImportResult:
    accepted: list[ImportedSubmission] = []
    issues: list[ImportIssue] = []

    for line_number, line in iter_jsonl(path):
        try:
            raw = decode_json(line)
            submission = parse_submission(raw)
            acceptance = service.accept_submission(submission)
        except SubmissionError as exc:
            issues.append(
                ImportIssue(
                    line_number=line_number,
                    code=exc.code,
                    field=exc.field,
                    message=exc.message,
                )
            )
            continue

        if acceptance.status == "accepted":
            accepted.append(
                ImportedSubmission(
                    source_line=line_number,
                    submission=submission,
                )
            )

    return ImportResult(
        accepted=tuple(accepted),
        issues=tuple(issues),
    )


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
