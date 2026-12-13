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
    """Жизненный цикл задания: постановка отделена от выполнения."""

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
    JobStatus.FAILED: frozenset(),
    JobStatus.TIMED_OUT: frozenset(),
    JobStatus.CANCELLED: frozenset(),
    JobStatus.INTERRUPTED: frozenset(),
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
    ANALYSIS_ERROR = "analysis_error"
    INTERNAL_ERROR = "internal_error"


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
class AnalysisJob:
    job_id: str
    submission_id: str
    submission_hash: str
    analyzer_id: str
    config_hash: str
    status: JobStatus
    attempt_no: int
    created_at: str
    sequence: int = 0
    batch_id: str | None = None
    batch_size: int = 1
    started_at: str | None = None
    finished_at: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    idempotency_key: str | None = None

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
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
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

    @property
    def succeeded(self) -> bool:
        return self.job.status is JobStatus.SUCCEEDED

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {"job": self.job.to_dict()}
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
    )


__all__ = [
    "AnalysisJob",
    "JobError",
    "JobErrorCode",
    "JobQueueFull",
    "JobRequest",
    "JobSpec",
    "JobStatus",
    "RejectedJob",
    "TERMINAL_STATUSES",
    "ensure_transition",
    "new_job",
]
