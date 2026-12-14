"""Домен решения преподавателя: контракт, история и изоляция от анализатора."""

from __future__ import annotations

import pytest

from school_lab.decisions import (
    DECISION_OUTCOMES,
    InvalidDecision,
    TeacherDecision,
    new_decision,
)


def _decision(**overrides: object) -> TeacherDecision:
    payload: dict[str, object] = {
        "report_id": "report-1",
        "teacher_id": "teacher-1",
        "outcome": "no_issue",
        "rationale": "",
        "created_at": "2026-12-14T10:00:00+00:00",
    }
    payload.update(overrides)
    return TeacherDecision(
        decision_id=str(payload.pop("decision_id", "decision-1")),
        **payload,  # type: ignore[arg-type]
    )


def test_outcome_set_is_fixed() -> None:
    assert {"no_issue", "needs_clarification", "policy_violation"} == DECISION_OUTCOMES


def test_valid_decision_round_trip() -> None:
    decision = _decision()

    payload = decision.to_dict()

    assert payload["outcome"] == "no_issue"
    assert payload["student_feedback"] == ""


def test_policy_violation_requires_rationale() -> None:
    with pytest.raises(InvalidDecision, match="policy_violation"):
        _decision(outcome="policy_violation", rationale="   ")


def test_policy_violation_accepts_nonblank_rationale() -> None:
    decision = _decision(outcome="policy_violation", rationale="Скопирован чужой код")

    assert decision.outcome == "policy_violation"


def test_unknown_outcome_is_rejected() -> None:
    with pytest.raises(InvalidDecision, match="Неизвестный outcome"):
        _decision(outcome="accepted")


def test_created_at_requires_timezone() -> None:
    with pytest.raises(InvalidDecision, match="Часовой пояс"):
        _decision(created_at="2026-12-14T10:00:00")


def test_identical_fields_are_required() -> None:
    with pytest.raises(InvalidDecision):
        _decision(report_id=" ")


def test_new_decision_generates_identity_and_time() -> None:
    decision = new_decision(
        report_id="report-1",
        teacher_id="teacher-1",
        outcome="needs_clarification",
        rationale="Уточнить требование",
        student_feedback="Дополните объяснение",
    )

    assert decision.decision_id
    assert decision.created_at.endswith("+00:00")
    assert decision.student_feedback == "Дополните объяснение"


def test_public_view_hides_rationale_and_teacher() -> None:
    decision = _decision(
        outcome="policy_violation",
        rationale="внутренняя заметка",
        student_feedback="Работа требует разбора",
    )

    view = decision.public_view()

    assert view["outcome"] == "policy_violation"
    assert view["student_feedback"] == "Работа требует разбора"
    assert "rationale" not in view
    assert "teacher_id" not in view


def test_decision_has_no_score_field() -> None:
    decision = _decision()

    assert "score" not in decision.to_dict()
