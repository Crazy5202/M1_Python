"""Модель задания и его попыток.

`job_id` — устойчивая единица работы по линии анализа
``(submission_id, analyzer_id, config_hash)``. Попытки живут отдельно
(`job_attempts`) и никогда не перезаписывают друг друга: история хранится
целиком, а `AnalysisJob` — проекция последней попытки для чтения.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING
from uuid import uuid4

from .hashing import submission_hash
from .models import Submission

if TYPE_CHECKING:
    from .analysis import AnalysisContext, AnalysisReport


class JobStatus(StrEnum):
    """Статус попытки и проецируемый статус задания."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    REJECTED = "rejected"


TERMINAL_STATUSES: frozenset[JobStatus] = frozenset(
    {
        JobStatus.SUCCEEDED,
        JobStatus.FAILED,
        JobStatus.TIMED_OUT,
        JobStatus.CANCELLED,
        JobStatus.INTERRUPTED,
        JobStatus.REJECTED,
    }
)

#: Статусы попытки, которые уже не изменятся.
ATTEMPT_TERMINAL_STATUSES: frozenset[JobStatus] = TERMINAL_STATUSES - {JobStatus.REJECTED}

_ALLOWED_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.QUEUED: frozenset({JobStatus.RUNNING, JobStatus.CANCELLED, JobStatus.REJECTED}),
    JobStatus.RUNNING: frozenset(
        {
            JobStatus.SUCCEEDED,
            JobStatus.FAILED,
            JobStatus.TIMED_OUT,
            JobStatus.CANCELLED,
            JobStatus.INTERRUPTED,
        }
    ),
    JobStatus.SUCCEEDED: frozenset(),
    JobStatus.FAILED: frozenset({JobStatus.QUEUED}),
    JobStatus.TIMED_OUT: frozenset({JobStatus.QUEUED}),
    JobStatus.CANCELLED: frozenset(),
    JobStatus.INTERRUPTED: frozenset({JobStatus.QUEUED}),
    JobStatus.REJECTED: frozenset(),
}


class JobErrorCode(StrEnum):
    """Устойчивые коды ошибок задания, различимые в отчётах и CLI."""

    QUEUE_FULL = "queue_full"
    JOB_TIMEOUT = "job_timeout"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    MODEL_TIMEOUT = "model_timeout"
    MODEL_UNAVAILABLE = "model_unavailable"
    INVALID_MODEL_RESPONSE = "invalid_model_response"
    INVALID_EVIDENCE = "invalid_evidence"
    INPUT_TOO_LONG = "input_too_long"
    INVALID_SOURCE = "invalid_source"
    FEATURE_SCHEMA_MISMATCH = "feature_schema_mismatch"
    STALE_ARTIFACT = "stale_artifact"
    ANALYSIS_ERROR = "analysis_error"
    INTERNAL_ERROR = "internal_error"
    RETRY_EXHAUSTED = "retry_exhausted"


class JobError(Exception):
    """Ошибка выполнения задания с машинно-читаемым кодом."""

    def __init__(self, code: JobErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code.value, "message": self.message}


class JobQueueFull(JobError):
    """Очередь заданий заполнена; постановка отклонена явно."""

    def __init__(self, message: str) -> None:
        super().__init__(JobErrorCode.QUEUE_FULL, message)


def ensure_transition(current: JobStatus, target: JobStatus) -> None:
    """Разрешить только описанные переходы статусов."""
    if target not in _ALLOWED_TRANSITIONS[current]:
        raise ValueError(f"Недопустимый переход статуса: {current.value} -> {target.value}")


def attempt_is_terminal(status: JobStatus) -> bool:
    """Попытка завершена и не изменится."""
    return status in ATTEMPT_TERMINAL_STATUSES


def job_is_terminal(job: AnalysisJob) -> bool:
    """Задание завершено.

    Запланированный повтор возвращает задание в ``queued``, поэтому
    терминальность задания совпадает с терминальностью проекции.
    """
    return job.status in TERMINAL_STATUSES


@dataclass(frozen=True, slots=True)
class JobSpec:
    """Идентичность задания: что именно анализируется и с какой конфигурацией."""

    submission_id: str
    submission_hash: str
    analyzer_id: str
    config_hash: str

    def __post_init__(self) -> None:
        for name in (
            "submission_id",
            "submission_hash",
            "analyzer_id",
            "config_hash",
        ):
            if not getattr(self, name).strip():
                raise ValueError(f"Поле {name} задания обязательно")

    @classmethod
    def for_submission(
        cls,
        submission: Submission,
        context: AnalysisContext,
        analyzer_id: str,
    ) -> JobSpec:
        return cls(
            submission_id=submission.submission_id,
            submission_hash=submission_hash(submission),
            analyzer_id=analyzer_id,
            config_hash=context.config_hash(),
        )


@dataclass(frozen=True, slots=True)
class JobRequest:
    """Данные для выполнения задания; не входят в сериализуемую job-запись."""

    spec: JobSpec
    submission: Submission
    context: AnalysisContext


@dataclass(frozen=True, slots=True)
class JobAttempt:
    """Одна попытка выполнения задания: неизменяемая запись истории."""

    attempt_id: str
    job_id: str
    attempt_no: int
    status: JobStatus
    created_at: str
    batch_size: int = 1
    idempotency_key: str | None = None
    not_before: str | None = None
    retry_after_s: float | None = None
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: int | None = None
    error_code: str | None = None
    error_message: str | None = None

    def __post_init__(self) -> None:
        if not self.attempt_id.strip():
            raise ValueError("attempt_id обязателен")
        if self.attempt_no < 1:
            raise ValueError("attempt_no начинается с 1")
        if self.batch_size < 1:
            raise ValueError("batch_size должен быть положительным")
        if self.status not in JobStatus:
            raise ValueError(f"Неизвестный статус попытки: {self.status}")

    def transition(
        self,
        status: JobStatus,
        *,
        at: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        duration_ms: int | None = None,
    ) -> JobAttempt:
        ensure_transition(self.status, status)
        stamp = at or datetime.now(UTC).isoformat()
        return replace(
            self,
            status=status,
            error_code=error_code,
            error_message=error_message,
            duration_ms=duration_ms if duration_ms is not None else self.duration_ms,
            started_at=self.started_at or (stamp if status is JobStatus.RUNNING else None),
            finished_at=stamp if status in ATTEMPT_TERMINAL_STATUSES else None,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "attempt_id": self.attempt_id,
            "job_id": self.job_id,
            "attempt_no": self.attempt_no,
            "status": self.status.value,
            "created_at": self.created_at,
            "batch_size": self.batch_size,
            "not_before": self.not_before,
            "retry_after_s": self.retry_after_s,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_ms": self.duration_ms,
            "error_code": self.error_code,
            "error_message": self.error_message,
        }


@dataclass(frozen=True, slots=True)
class AnalysisJob:
    """Устойчивое задание и проекция его последней попытки."""

    job_id: str
    submission_id: str
    submission_hash: str
    analyzer_id: str
    config_hash: str
    status: JobStatus
    attempt_no: int
    created_at: str
    sequence: int = 0
    attempt_id: str | None = None
    batch_id: str | None = None
    batch_size: int = 1
    started_at: str | None = None
    finished_at: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    idempotency_key: str | None = None
    correlation_id: str | None = None
    duration_ms: int | None = None
    retry_after_s: float | None = None
    cancel_requested: bool = False

    def __post_init__(self) -> None:
        if not self.job_id.strip():
            raise ValueError("job_id обязателен")
        if self.attempt_no < 1:
            raise ValueError("attempt_no начинается с 1")
        if self.batch_size < 1:
            raise ValueError("batch_size должен быть положительным")
        if self.status not in JobStatus:
            raise ValueError(f"Неизвестный статус задания: {self.status}")

    def transition(
        self,
        status: JobStatus,
        *,
        at: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> AnalysisJob:
        ensure_transition(self.status, status)
        stamp = at or datetime.now(UTC).isoformat()
        return replace(
            self,
            status=status,
            error_code=error_code,
            error_message=error_message,
            started_at=self.started_at or (stamp if status is JobStatus.RUNNING else None),
            finished_at=stamp if status in TERMINAL_STATUSES else None,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "job_id": self.job_id,
            "submission_id": self.submission_id,
            "submission_hash": self.submission_hash,
            "analyzer_id": self.analyzer_id,
            "config_hash": self.config_hash,
            "status": self.status.value,
            "attempt_no": self.attempt_no,
            "attempt_id": self.attempt_id,
            "correlation_id": self.correlation_id,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_ms": self.duration_ms,
            "retry_after_s": self.retry_after_s,
            "batch_id": self.batch_id,
            "batch_size": self.batch_size,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "idempotency_key": self.idempotency_key,
        }


@dataclass(frozen=True, slots=True)
class RejectedJob:
    """Отклонённая постановка: сдача уже сохранена, задание не создано."""

    submission_id: str
    analyzer_id: str
    code: str
    message: str
    sequence: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "submission_id": self.submission_id,
            "analyzer_id": self.analyzer_id,
            "status": JobStatus.REJECTED.value,
            "code": self.code,
            "message": self.message,
        }


@dataclass(frozen=True, slots=True)
class JobOutcome:
    """Итог выполнения: задание и, при успехе, отчёт анализатора."""

    job: AnalysisJob
    report: AnalysisReport | None = None
    attempts: tuple[JobAttempt, ...] = ()

    @property
    def succeeded(self) -> bool:
        return self.job.status is JobStatus.SUCCEEDED

    @property
    def retries(self) -> int:
        return max(len(self.attempts) - 1, 0)

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {"job": self.job.to_dict()}
        if self.attempts:
            payload["attempts"] = [attempt.to_dict() for attempt in self.attempts]
        if self.report is not None:
            from .analysis import report_to_dict

            payload["report"] = report_to_dict(self.report)
        return payload


def new_job(
    spec: JobSpec,
    *,
    sequence: int,
    created_at: str,
    batch_id: str | None = None,
    batch_size: int = 1,
    attempt_no: int = 1,
    idempotency_key: str | None = None,
    correlation_id: str | None = None,
) -> AnalysisJob:
    return AnalysisJob(
        job_id=str(uuid4()),
        submission_id=spec.submission_id,
        submission_hash=spec.submission_hash,
        analyzer_id=spec.analyzer_id,
        config_hash=spec.config_hash,
        status=JobStatus.QUEUED,
        attempt_no=attempt_no,
        created_at=created_at,
        sequence=sequence,
        batch_id=batch_id,
        batch_size=batch_size,
        idempotency_key=idempotency_key,
        correlation_id=correlation_id,
    )


def new_attempt(
    job_id: str,
    *,
    attempt_no: int,
    created_at: str,
    batch_size: int = 1,
    idempotency_key: str | None = None,
    not_before: str | None = None,
) -> JobAttempt:
    return JobAttempt(
        attempt_id=str(uuid4()),
        job_id=job_id,
        attempt_no=attempt_no,
        status=JobStatus.QUEUED,
        created_at=created_at,
        batch_size=batch_size,
        idempotency_key=idempotency_key,
        not_before=not_before,
    )


__all__ = [
    "ATTEMPT_TERMINAL_STATUSES",
    "AnalysisJob",
    "JobAttempt",
    "JobError",
    "JobErrorCode",
    "JobOutcome",
    "JobQueueFull",
    "JobRequest",
    "JobSpec",
    "JobStatus",
    "RejectedJob",
    "TERMINAL_STATUSES",
    "attempt_is_terminal",
    "ensure_transition",
    "job_is_terminal",
    "new_attempt",
    "new_job",
]
