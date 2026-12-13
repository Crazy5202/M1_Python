"""Порт хранения заданий и его in-memory реализация.

`JobStore` описывает состояние конвейера заданий, но ничего не знает о том,
где оно живёт: в памяти (CLI и тесты) или в SQLite (этап Б). `JobManager`
работает только через этот интерфейс, поэтому жизненный цикл задания —
переходы статусов, отмена, восстановление — описан один раз.

Ключевые инварианты порта:

* ``queued`` — задание поставлено, но ещё не отдано исполнителю;
* ``reserved`` (внутреннее состояние адаптера) — задание забрано в окно
  исполнения, но ещё ждёт семафор. Оно не считается очередью, иначе
  обратное давление ``run_stream`` упиралось бы в ``queue_limit``;
* ``succeeded`` невозможно без отчёта — адаптер обязан отклонить такой
  переход (в SQLite это дополнительно закреплено триггером);
* отчёт и финальный статус пишутся одной операцией ``finish``.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field, replace
from typing import Protocol, runtime_checkable

from .analysis import AnalysisReport
from .jobs import (
    TERMINAL_STATUSES,
    AnalysisJob,
    JobErrorCode,
    JobOutcome,
    JobQueueFull,
    JobRequest,
    JobStatus,
    RejectedJob,
    ensure_transition,
)


@dataclass(frozen=True, slots=True)
class PendingJob:
    """Поставленное, но ещё не запущенное задание вместе с входом."""

    job: AnalysisJob
    request: JobRequest


@dataclass(frozen=True, slots=True)
class IdempotencyPayload:
    """Идентичность запуска для дедупликации по ключу клиента."""

    idempotency_key: str
    submission_id: str
    submission_hash: str
    analyzer_id: str
    config_hash: str

    def __post_init__(self) -> None:
        if not self.idempotency_key.strip():
            raise ValueError("idempotency_key обязателен")
        for name in ("submission_id", "submission_hash", "analyzer_id", "config_hash"):
            if not getattr(self, name).strip():
                raise ValueError(f"Поле {name} идемпотентности обязательно")


@dataclass(frozen=True, slots=True)
class EnqueueOutcome:
    """Результат постановки: задание и признак повтора ключа."""

    job: AnalysisJob
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    """Что восстановление изменило при старте процесса."""

    interrupted: tuple[str, ...] = ()
    cancelled: tuple[str, ...] = ()

    @property
    def changed(self) -> int:
        return len(self.interrupted) + len(self.cancelled)

    def to_dict(self) -> dict[str, object]:
        return {
            "interrupted": list(self.interrupted),
            "cancelled": list(self.cancelled),
        }


class IdempotencyConflict(Exception):
    """Ключ уже использован с другой нагрузкой."""

    def __init__(self, key: str, message: str) -> None:
        super().__init__(message)
        self.key = key
        self.message = message
        self.code = "idempotency_conflict"


@runtime_checkable
class JobStore(Protocol):
    """Хранилище состояния заданий; единственный источник истины для менеджера."""

    # --- постановка -----------------------------------------------------
    def enqueue(
        self,
        job: AnalysisJob,
        request: JobRequest,
        *,
        queue_limit: int,
        batch_size: int = 1,
        idempotency: IdempotencyPayload | None = None,
    ) -> EnqueueOutcome: ...

    def record_rejected(self, item: RejectedJob) -> None: ...

    # --- очередь и исполнение -------------------------------------------
    def take(self, job_id: str) -> PendingJob | None: ...

    def take_all_pending(self) -> tuple[PendingJob, ...]: ...

    def claim_next(self) -> PendingJob | None: ...

    def claim(self, job_id: str) -> AnalysisJob | None: ...

    def finish(
        self,
        job_id: str,
        status: JobStatus,
        *,
        report: AnalysisReport | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> AnalysisJob: ...

    def request_cancel(self, job_id: str) -> bool: ...

    def consume_cancel_requests(self) -> tuple[str, ...]: ...

    def cancel_pending(self, job_id: str) -> bool: ...

    def cancel_all_pending(self) -> int: ...

    # --- чтение ---------------------------------------------------------
    def find(self, job_id: str) -> AnalysisJob | None: ...

    def get(self, job_id: str) -> AnalysisJob: ...

    def snapshot(self) -> tuple[AnalysisJob, ...]: ...

    def pending_count(self) -> int: ...

    def rejected(self) -> tuple[RejectedJob, ...]: ...

    def counts(self) -> dict[str, int]: ...

    def report(self, job_id: str) -> AnalysisReport | None: ...

    def outcomes(self) -> tuple[JobOutcome, ...]: ...

    # --- восстановление --------------------------------------------------
    def recover(self) -> RecoveryReport: ...

    def close(self) -> None: ...


def _next_attempt(jobs: Collection[AnalysisJob], key: tuple[str, str, str]) -> int:
    return 1 + max(
        (
            job.attempt_no
            for job in jobs
            if (job.submission_id, job.analyzer_id, job.config_hash) == key
        ),
        default=0,
    )


@dataclass(slots=True)
class InMemoryJobStore:
    """Поведение этапа А: задания, очередь и отчёты живут в памяти."""

    _jobs: dict[str, AnalysisJob] = field(default_factory=dict)
    _pending: dict[str, JobRequest] = field(default_factory=dict)
    _reserved: dict[str, JobRequest] = field(default_factory=dict)
    _reports: dict[str, AnalysisReport] = field(default_factory=dict)
    _rejected: list[RejectedJob] = field(default_factory=list)
    _idempotency: dict[str, IdempotencyPayload] = field(default_factory=dict)
    _idempotency_jobs: dict[str, str] = field(default_factory=dict)
    _sequence: int = 0
    _batch_positions: dict[str, int] = field(default_factory=dict)
    _cancel_requests: set[str] = field(default_factory=set)

    # --- постановка -----------------------------------------------------
    def enqueue(
        self,
        job: AnalysisJob,
        request: JobRequest,
        *,
        queue_limit: int,
        batch_size: int = 1,
        idempotency: IdempotencyPayload | None = None,
    ) -> EnqueueOutcome:
        if idempotency is not None:
            previous = self._idempotency.get(idempotency.idempotency_key)
            if previous is not None:
                if self._payload_matches(previous, idempotency):
                    stored = self._idempotency_jobs[idempotency.idempotency_key]
                    return EnqueueOutcome(job=self._jobs[stored], replayed=True)
                raise IdempotencyConflict(
                    idempotency.idempotency_key,
                    "Ключ уже использован с другой нагрузкой",
                )
        if self.pending_count() >= queue_limit:
            raise JobQueueFull(
                f"Очередь заполнена ({queue_limit}); задание не создано, сдача сохранена"
            )

        self._sequence += 1
        batch_id: str | None = None
        if batch_size > 1:
            index = self._batch_positions.get(job.submission_id, 0)
            self._batch_positions[job.submission_id] = index + 1
            batch_id = f"{job.submission_id}:batch-{index // batch_size}"
        attempt_no = _next_attempt(
            self._jobs.values(),
            (job.submission_id, job.analyzer_id, job.config_hash),
        )
        created = replace(
            job,
            sequence=self._sequence,
            batch_id=batch_id,
            batch_size=batch_size,
            attempt_no=attempt_no,
            idempotency_key=idempotency.idempotency_key if idempotency else None,
        )
        self._jobs[created.job_id] = created
        self._pending[created.job_id] = request
        if idempotency is not None:
            self._idempotency[idempotency.idempotency_key] = idempotency
            self._idempotency_jobs[idempotency.idempotency_key] = created.job_id
        return EnqueueOutcome(job=created)

    @staticmethod
    def _payload_matches(left: IdempotencyPayload, right: IdempotencyPayload) -> bool:
        return (
            left.submission_id == right.submission_id
            and left.submission_hash == right.submission_hash
            and left.analyzer_id == right.analyzer_id
            and left.config_hash == right.config_hash
        )

    def record_rejected(self, item: RejectedJob) -> None:
        self._sequence += 1
        self._rejected.append(replace(item, sequence=self._sequence))

    # --- очередь и исполнение -------------------------------------------
    def take(self, job_id: str) -> PendingJob | None:
        request = self._pending.pop(job_id, None)
        if request is None:
            return None
        self._reserved[job_id] = request
        return PendingJob(job=self._jobs[job_id], request=request)

    def take_all_pending(self) -> tuple[PendingJob, ...]:
        items = [
            PendingJob(job=self._jobs[job_id], request=request)
            for job_id, request in self._pending.items()
        ]
        self._reserved.update(self._pending)
        self._pending.clear()
        return tuple(items)

    def claim_next(self) -> PendingJob | None:
        for job_id, request in self._pending.items():
            self._pending.pop(job_id)
            job = self.claim(job_id)
            if job is None:
                continue
            return PendingJob(job=job, request=request)
        return None

    def claim(self, job_id: str) -> AnalysisJob | None:
        current = self._jobs.get(job_id)
        if current is None or current.status is not JobStatus.QUEUED:
            return None
        self._pending.pop(job_id, None)
        self._reserved.pop(job_id, None)
        updated = current.transition(JobStatus.RUNNING)
        self._jobs[job_id] = updated
        return updated

    def finish(
        self,
        job_id: str,
        status: JobStatus,
        *,
        report: AnalysisReport | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> AnalysisJob:
        if status is JobStatus.SUCCEEDED and report is None:
            raise ValueError("Готовый статус требует отчёта")
        current = self._jobs[job_id]
        ensure_transition(current.status, status)
        updated = current.transition(
            status,
            error_code=error_code,
            error_message=error_message,
        )
        self._jobs[job_id] = updated
        self._pending.pop(job_id, None)
        self._reserved.pop(job_id, None)
        self._cancel_requests.discard(job_id)
        if report is not None:
            if report.submission_id != current.submission_id:
                raise ValueError("Отчёт ссылается на другую сдачу")
            self._reports[job_id] = report
        return updated

    def request_cancel(self, job_id: str) -> bool:
        current = self._jobs.get(job_id)
        if current is None or current.status in TERMINAL_STATUSES:
            return False
        if current.status is JobStatus.QUEUED:
            return self.cancel_pending(job_id)
        self._cancel_requests.add(job_id)
        return True

    def consume_cancel_requests(self) -> tuple[str, ...]:
        pending = tuple(self._cancel_requests)
        self._cancel_requests.clear()
        return pending

    def cancel_pending(self, job_id: str) -> bool:
        current = self._jobs.get(job_id)
        if current is None or current.status is not JobStatus.QUEUED:
            return False
        self.finish(
            job_id,
            JobStatus.CANCELLED,
            error_code=JobErrorCode.CANCELLED.value,
            error_message="Задание отменено до старта",
        )
        return True

    def cancel_all_pending(self) -> int:
        count = 0
        for job in self.snapshot():
            if job.status is not JobStatus.QUEUED:
                continue
            if self.cancel_pending(job.job_id):
                count += 1
        return count

    # --- чтение ---------------------------------------------------------
    def find(self, job_id: str) -> AnalysisJob | None:
        return self._jobs.get(job_id)

    def get(self, job_id: str) -> AnalysisJob:
        try:
            return self._jobs[job_id]
        except KeyError as exc:
            raise KeyError(job_id) from exc

    def snapshot(self) -> tuple[AnalysisJob, ...]:
        return tuple(sorted(self._jobs.values(), key=lambda job: job.sequence))

    def pending_count(self) -> int:
        return len(self._pending)

    def rejected(self) -> tuple[RejectedJob, ...]:
        return tuple(self._rejected)

    def counts(self) -> dict[str, int]:
        counts = {status.value: 0 for status in JobStatus}
        counts[JobStatus.REJECTED.value] = len(self._rejected)
        for job in self._jobs.values():
            counts[job.status.value] += 1
        return counts

    def report(self, job_id: str) -> AnalysisReport | None:
        return self._reports.get(job_id)

    def outcomes(self) -> tuple[JobOutcome, ...]:
        return tuple(
            JobOutcome(job=job, report=self._reports.get(job.job_id)) for job in self.snapshot()
        )

    # --- восстановление --------------------------------------------------
    def recover(self) -> RecoveryReport:
        """Закрыть задания, которые не могли пережить перезапуск процесса."""
        interrupted: list[str] = []
        cancelled: list[str] = []
        for job_id in list(self._reserved) + list(self._pending):
            current = self._jobs[job_id]
            if current.status is not JobStatus.QUEUED:
                continue
            if job_id in self._cancel_requests:
                self.finish(
                    job_id,
                    JobStatus.CANCELLED,
                    error_code=JobErrorCode.CANCELLED.value,
                    error_message="Задание отменено до старта",
                )
                cancelled.append(job_id)
        for job in self.snapshot():
            if job.status is not JobStatus.RUNNING:
                continue
            self.finish(
                job.job_id,
                JobStatus.INTERRUPTED,
                error_code=JobErrorCode.INTERRUPTED.value,
                error_message="Процесс остановлен во время выполнения; попытка закрыта",
            )
            interrupted.append(job.job_id)
        self._reserved.clear()
        self._cancel_requests.clear()
        return RecoveryReport(interrupted=tuple(interrupted), cancelled=tuple(cancelled))

    def close(self) -> None:
        """In-memory хранилище не требует освобождения ресурсов."""


__all__ = [
    "EnqueueOutcome",
    "IdempotencyConflict",
    "IdempotencyPayload",
    "InMemoryJobStore",
    "JobStore",
    "PendingJob",
    "RecoveryReport",
]
