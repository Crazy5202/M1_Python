"""JSON-представления сдач и заданий для durable-хранилища.

Форматы совпадают с `submission.json`/`assignments.json`, поэтому
`payload_json` в БД — это ровно принятый документ, а не производная от него.
"""

from __future__ import annotations

from collections.abc import Mapping

from .models import AIDeclaration, Assignment, Submission


def _require_str(raw: Mapping[str, object], field: str) -> str:
    value = raw.get(field)
    if not isinstance(value, str):
        raise ValueError(f"Поле {field} должно быть строкой")
    return value


def _require_int(raw: Mapping[str, object], field: str) -> int:
    value = raw.get(field)
    if type(value) is not int:
        raise ValueError(f"Поле {field} должно быть целым числом")
    return value


def submission_to_dict(submission: Submission) -> dict[str, object]:
    return {
        "schema_version": submission.schema_version,
        "submission_id": submission.submission_id,
        "student_id": submission.student_id,
        "assignment_id": submission.assignment_id,
        "submitted_at": submission.submitted_at,
        "text": submission.text,
        "code": submission.code,
        "template_id": submission.template_id,
        "ai_declaration": {
            "used": submission.ai_declaration.used,
            "tool": submission.ai_declaration.tool,
            "purpose": submission.ai_declaration.purpose,
            "verified_by_student": submission.ai_declaration.verified_by_student,
        },
    }


def submission_from_dict(raw: object) -> Submission:
    if not isinstance(raw, Mapping):
        raise ValueError("Ожидается объект сдачи")
    declaration_raw = raw.get("ai_declaration")
    if not isinstance(declaration_raw, Mapping):
        raise ValueError("Ожидается объект ai_declaration")
    template_id = raw.get("template_id")
    if template_id is not None and not isinstance(template_id, str):
        raise ValueError("template_id должен быть строкой или null")
    tool = declaration_raw.get("tool")
    purpose = declaration_raw.get("purpose")
    if tool is not None and not isinstance(tool, str):
        raise ValueError("tool должен быть строкой или null")
    if purpose is not None and not isinstance(purpose, str):
        raise ValueError("purpose должен быть строкой или null")
    return Submission(
        schema_version=_require_int(raw, "schema_version"),
        submission_id=_require_str(raw, "submission_id"),
        student_id=_require_str(raw, "student_id"),
        assignment_id=_require_str(raw, "assignment_id"),
        submitted_at=_require_str(raw, "submitted_at"),
        text=_require_str(raw, "text"),
        code=_require_str(raw, "code"),
        template_id=template_id,
        ai_declaration=AIDeclaration(
            used=bool(declaration_raw.get("used")),
            tool=tool,
            purpose=purpose,
            verified_by_student=bool(declaration_raw.get("verified_by_student")),
        ),
    )


def assignment_to_dict(assignment: Assignment) -> dict[str, object]:
    return {
        "assignment_id": assignment.assignment_id,
        "allowed_template": assignment.allowed_template,
        "requirements": list(assignment.requirements),
    }


def assignment_from_dict(raw: object) -> Assignment:
    if not isinstance(raw, Mapping):
        raise ValueError("Ожидается объект задания")
    requirements = raw.get("requirements")
    if not isinstance(requirements, (list, tuple)):
        raise ValueError("requirements должен быть списком")
    return Assignment(
        assignment_id=_require_str(raw, "assignment_id"),
        allowed_template=_require_str(raw, "allowed_template"),
        requirements=tuple(str(item) for item in requirements),
    )


__all__ = [
    "assignment_from_dict",
    "assignment_to_dict",
    "submission_from_dict",
    "submission_to_dict",
]
