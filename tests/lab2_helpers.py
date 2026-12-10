from __future__ import annotations

from school_lab.lab2_models import CorpusRecord
from school_lab.models import AIDeclaration, Assignment, Submission

TEMPLATE = "from typing import Iterable"
SUM_SQUARES = (
    TEMPLATE
    + "\n\ndef solve(values):\n    total = 0\n    for value in values:\n"
    + "        if value >= 0:\n            total += value * value\n    return total\n"
)
SUM_SQUARES_RENAMED = (
    TEMPLATE
    + "\n\ndef solve(items):\n    result = 0\n    for item in items:\n"
    + "        if item >= 0:\n            result += item * item\n    return result\n"
)


def make_assignment(
    assignment_id: str = "assignment-test",
    allowed_template: str = TEMPLATE,
) -> Assignment:
    return Assignment(
        assignment_id=assignment_id, allowed_template=allowed_template, requirements=()
    )


def make_record(
    code: str,
    *,
    submission_id: str = "sub-1",
    student_id: str = "student-1",
    assignment_id: str = "assignment-test",
    family_id: str = "family-1",
    parent_id: str | None = None,
    transformation: str = "base",
) -> CorpusRecord:
    submission = Submission(
        schema_version=1,
        submission_id=submission_id,
        student_id=student_id,
        assignment_id=assignment_id,
        submitted_at="2026-12-01T10:00:00+00:00",
        text="Учебный текст.",
        code=code,
        template_id=None,
        ai_declaration=AIDeclaration(False, None, None, True),
    )
    return CorpusRecord(
        submission=submission,
        family_id=family_id,
        parent_id=parent_id,
        transformation=transformation,
    )
