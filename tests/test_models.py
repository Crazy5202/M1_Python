from __future__ import annotations

from dataclasses import FrozenInstanceError, asdict

import pytest

from school_lab.models import Acceptance, AIDeclaration, Assignment, Submission


def make_submission() -> Submission:
    return Submission(
        schema_version=1,
        submission_id="sub-001",
        student_id="student-001",
        assignment_id="assignment-01",
        submitted_at="2026-09-01T10:01:00+03:00",
        text="Учебное решение.",
        code="def solve(values):\n    return 0\n",
        template_id="template-01",
        ai_declaration=AIDeclaration(
            used=False,
            tool=None,
            purpose=None,
            verified_by_student=True,
        ),
    )


def test_submission_asdict_has_contract_shape() -> None:
    raw = asdict(make_submission())

    assert raw == {
        "schema_version": 1,
        "submission_id": "sub-001",
        "student_id": "student-001",
        "assignment_id": "assignment-01",
        "submitted_at": "2026-09-01T10:01:00+03:00",
        "text": "Учебное решение.",
        "code": "def solve(values):\n    return 0\n",
        "template_id": "template-01",
        "ai_declaration": {
            "used": False,
            "tool": None,
            "purpose": None,
            "verified_by_student": True,
        },
    }


def test_models_are_frozen() -> None:
    submission = make_submission()

    with pytest.raises(FrozenInstanceError):
        submission.student_id = "another-student"  # type: ignore[misc]


def test_assignment_keeps_requirements_as_tuple() -> None:
    assignment = Assignment(
        assignment_id="assignment-01",
        allowed_template="def solve(values):\n    return 0\n",
        requirements=("Первое требование.", "Второе требование."),
    )

    assert assignment.requirements == (
        "Первое требование.",
        "Второе требование.",
    )


def test_acceptance_statuses() -> None:
    accepted = Acceptance("accepted", "sub-001", "abc")
    duplicate = Acceptance("duplicate", "sub-001", "abc")

    assert accepted.status == "accepted"
    assert duplicate.status == "duplicate"
    assert accepted.content_hash == duplicate.content_hash
