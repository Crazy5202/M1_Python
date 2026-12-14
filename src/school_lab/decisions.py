"""Решение преподавателя по отчёту: отдельная сущность этапа Б ЛР 4.

`TeacherDecision` живёт отдельно от `AnalysisReport` и недоступна
анализатору: его создаёт только человек. Анализатор не может присвоить
`outcome`, не может заполнить `rationale` баллом и не видит таблицу решений.

Решение неизменяемо и append-only: два решения по одному отчёту
сохраняются как история, а не перезаписывают друг друга.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

DecisionOutcome = Literal["no_issue", "needs_clarification", "policy_violation"]

DECISION_OUTCOMES: frozenset[str] = frozenset(
    {"no_issue", "needs_clarification", "policy_violation"}
)

#: Outcome, для которого обоснование обязательно.
REQUIRES_RATIONALE: frozenset[str] = frozenset({"policy_violation"})


class InvalidDecision(ValueError):
    """Решение нарушает контракт: неизвестный outcome или пустое обоснование."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.code = "invalid_decision"
        self.field = field
        self.message = message


def _require_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidDecision(field, f"Поле {field} обязательно и не должно быть пустым")
    return value


@dataclass(frozen=True, slots=True)
class TeacherDecision:
    """Человеческое решение по конкретному отчёту.

    `rationale` — внутреннее обоснование для преподавателя и проверяющего.
    `student_feedback` — публичная часть, которую видит студент. Пустое
    обоснование при `policy_violation` отклоняется: балл анализатора
    (`score`) не может подставить его автоматически.
    """

    decision_id: str
    report_id: str
    teacher_id: str
    outcome: DecisionOutcome
    rationale: str
    created_at: str
    student_feedback: str = ""

    def __post_init__(self) -> None:
        _require_text(self.decision_id, "decision_id")
        _require_text(self.report_id, "report_id")
        _require_text(self.teacher_id, "teacher_id")
        if self.outcome not in DECISION_OUTCOMES:
            raise InvalidDecision("outcome", f"Неизвестный outcome: {self.outcome!r}")
        if not isinstance(self.rationale, str):
            raise InvalidDecision("rationale", "Поле rationale должно быть строкой")
        if not isinstance(self.student_feedback, str):
            raise InvalidDecision("student_feedback", "Поле student_feedback должно быть строкой")
        if self.outcome in REQUIRES_RATIONALE and not self.rationale.strip():
            raise InvalidDecision(
                "rationale",
                "Для policy_violation обоснование обязательно и не может быть пустым",
            )
        try:
            created = datetime.fromisoformat(self.created_at)
        except (TypeError, ValueError) as exc:
            raise InvalidDecision("created_at", "Время решения имеет неверный формат") from exc
        if created.tzinfo is None or created.utcoffset() is None:
            raise InvalidDecision("created_at", "Часовой пояс времени решения обязателен")

    def to_dict(self) -> dict[str, object]:
        return {
            "decision_id": self.decision_id,
            "report_id": self.report_id,
            "teacher_id": self.teacher_id,
            "outcome": self.outcome,
            "rationale": self.rationale,
            "student_feedback": self.student_feedback,
            "created_at": self.created_at,
        }

    def public_view(self) -> dict[str, object]:
        """Что разрешено показывать студенту: без внутреннего обоснования."""
        return {
            "decision_id": self.decision_id,
            "report_id": self.report_id,
            "outcome": self.outcome,
            "student_feedback": self.student_feedback,
            "created_at": self.created_at,
        }


def new_decision(
    *,
    report_id: str,
    teacher_id: str,
    outcome: str,
    rationale: str,
    student_feedback: str = "",
    decision_id: str | None = None,
    created_at: str | None = None,
) -> TeacherDecision:
    """Собрать проверенное решение человека."""
    return TeacherDecision(
        decision_id=decision_id or str(uuid4()),
        report_id=report_id,
        teacher_id=teacher_id,
        outcome=_require_outcome(outcome),
        rationale=rationale,
        created_at=created_at or datetime.now(UTC).isoformat(),
        student_feedback=student_feedback,
    )


def _require_outcome(value: str) -> DecisionOutcome:
    if value not in DECISION_OUTCOMES:
        raise InvalidDecision("outcome", f"Неизвестный outcome: {value!r}")
    return value  # type: ignore[return-value]


__all__ = [
    "DECISION_OUTCOMES",
    "REQUIRES_RATIONALE",
    "DecisionOutcome",
    "InvalidDecision",
    "TeacherDecision",
    "new_decision",
]
