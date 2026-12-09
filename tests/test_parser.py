from __future__ import annotations

import copy
from dataclasses import asdict

import pytest

from school_lab.errors import SubmissionError
from school_lab.parser import (
    decode_json,
    parse_assignment,
    parse_submission,
)


def changed(
    raw: dict[str, object],
    **updates: object,
) -> dict[str, object]:
    result = copy.deepcopy(raw)
    result.update(updates)
    return result


def expect_error(
    action,
    *,
    code: str,
    field: str,
) -> SubmissionError:
    with pytest.raises(SubmissionError) as caught:
        action()
    assert caught.value.code == code
    assert caught.value.field == field
    return caught.value


def test_parse_valid_submission_preserves_input(
    raw_submission: dict[str, object],
) -> None:
    before = copy.deepcopy(raw_submission)

    submission = parse_submission(raw_submission)

    assert raw_submission == before
    assert asdict(submission) == raw_submission


def test_parse_valid_submission_preserves_text_and_code(
    raw_submission: dict[str, object],
) -> None:
    raw_submission["text"] = "  текст  \n"
    raw_submission["code"] = "  def solve():\n      return 0\n"

    submission = parse_submission(raw_submission)

    assert submission.text == "  текст  \n"
    assert submission.code == "  def solve():\n      return 0\n"


@pytest.mark.parametrize(
    ("updates", "code", "field"),
    [
        ({"schema_version": True}, "schema_error", "schema_version"),
        ({"schema_version": 2}, "unsupported_version", "schema_version"),
        ({"code": 123}, "schema_error", "code"),
        (
            {"submitted_at": "2026-09-01T10:00:00"},
            "schema_error",
            "submitted_at",
        ),
        ({"student_id": "   "}, "schema_error", "student_id"),
        ({"unknown": "value"}, "schema_error", "unknown"),
        (
            {"text": " ", "code": "\n"},
            "schema_error",
            "text/code",
        ),
        (
            {
                "ai_declaration": {
                    "used": True,
                    "tool": None,
                    "purpose": None,
                    "verified_by_student": False,
                }
            },
            "schema_error",
            "ai_declaration",
        ),
        (
            {
                "ai_declaration": {
                    "used": False,
                    "tool": None,
                    "verified_by_student": True,
                }
            },
            "schema_error",
            "ai_declaration.purpose",
        ),
        (
            {
                "ai_declaration": {
                    "used": "false",
                    "tool": None,
                    "purpose": None,
                    "verified_by_student": True,
                }
            },
            "schema_error",
            "ai_declaration.used",
        ),
        (
            {"template_id": "   "},
            "schema_error",
            "template_id",
        ),
        ({"student_id": None}, "schema_error", "student_id"),
        ({"text": None}, "schema_error", "text"),
        ({"ai_declaration": []}, "schema_error", "ai_declaration"),
    ],
)
def test_rejects_invalid_schema_values(
    raw_submission: dict[str, object],
    updates: dict[str, object],
    code: str,
    field: str,
) -> None:
    raw = changed(raw_submission, **updates)
    before = copy.deepcopy(raw)

    expect_error(lambda: parse_submission(raw), code=code, field=field)

    assert raw == before


def test_rejects_unknown_nested_declaration_field(
    raw_submission: dict[str, object],
) -> None:
    raw = copy.deepcopy(raw_submission)
    declaration = raw["ai_declaration"]
    assert isinstance(declaration, dict)
    declaration["model"] = "example"

    expect_error(
        lambda: parse_submission(raw),
        code="schema_error",
        field="ai_declaration.model",
    )


def test_rejects_missing_assignment_id(
    raw_submission: dict[str, object],
) -> None:
    raw = copy.deepcopy(raw_submission)
    del raw["assignment_id"]

    expect_error(
        lambda: parse_submission(raw),
        code="schema_error",
        field="assignment_id",
    )


def test_rejects_missing_submitted_at(
    raw_submission: dict[str, object],
) -> None:
    raw = copy.deepcopy(raw_submission)
    del raw["submitted_at"]

    expect_error(
        lambda: parse_submission(raw),
        code="schema_error",
        field="submitted_at",
    )


def test_rejects_list_instead_of_submission_object(
    raw_submission: dict[str, object],
) -> None:
    expect_error(
        lambda: parse_submission([raw_submission]),
        code="schema_error",
        field="submission",
    )


def test_rejects_typo_with_missing_id(
    raw_submission: dict[str, object],
) -> None:
    raw = copy.deepcopy(raw_submission)
    raw["studnet_id"] = raw.pop("student_id")

    expect_error(
        lambda: parse_submission(raw),
        code="schema_error",
        field="student_id",
    )


def test_decode_json_accepts_valid_object(
    raw_submission: dict[str, object],
) -> None:
    import json

    assert decode_json(json.dumps(raw_submission)) == raw_submission


def test_decode_json_rejects_repeated_keys() -> None:
    line = '{"student_id":"first","student_id":"second"}'

    expect_error(
        lambda: decode_json(line),
        code="invalid_json",
        field="student_id",
    )


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_decode_json_rejects_nonstandard_constants(constant: str) -> None:
    expect_error(
        lambda: decode_json(f'{{"value": {constant}}}'),
        code="invalid_json",
        field="json",
    )


def test_decode_json_rejects_malformed_json() -> None:
    expect_error(
        lambda: decode_json('{"student_id": '),
        code="invalid_json",
        field="json",
    )


def test_parse_assignment_accepts_valid_data() -> None:
    raw = {
        "assignment_id": "assignment-01",
        "allowed_template": "def solve(values):\n    return 0\n",
        "requirements": ["Первое требование.", "Второе требование."],
    }

    assignment = parse_assignment(raw)

    assert assignment.assignment_id == "assignment-01"
    assert assignment.allowed_template == raw["allowed_template"]
    assert assignment.requirements == (
        "Первое требование.",
        "Второе требование.",
    )


@pytest.mark.parametrize(
    ("updates", "field"),
    [
        ({"assignment_id": ""}, "assignment_id"),
        ({"allowed_template": " "}, "allowed_template"),
        ({"requirements": "not-a-list"}, "requirements"),
        ({"requirements": ["ok", "  "]}, "requirements[1]"),
        ({"unknown": "value"}, "unknown"),
    ],
)
def test_parse_assignment_rejects_invalid_data(
    updates: dict[str, object],
    field: str,
) -> None:
    raw: dict[str, object] = {
        "assignment_id": "assignment-01",
        "allowed_template": "def solve(values):\n    return 0\n",
        "requirements": ["Требование."],
    }
    raw.update(updates)

    expect_error(
        lambda: parse_assignment(raw),
        code="schema_error",
        field=field,
    )
