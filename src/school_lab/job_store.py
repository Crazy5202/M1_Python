"""Порт хранения заданий и его in-memory реализация.

Задание (`job`) — устойчивая единица работы по линии анализа
``(submission_id, analyzer_id, config_hash)``. Попытки хранятся отдельно,
неизменяемы и не перезаписывают историю. Порт разделяет две записи результата:

* ``save_report`` — только вставка отчёта (идемпотентна по попытке и по
  канонической линии);
* ``confirm_attempt`` — перевод попытки в ``succeeded`` при наличии отчёта.

Разделение нужно, чтобы смоделировать остановку «после сохранения до
подтверждения»: ``recover`` находит отчёт по незавершённой попытке и
подтверждает её без повторного запуска анализатора.

Ключевые инварианты порта:

* ``queued`` — попытка поставлена, но ещё не отдана исполнителю;
* ``not_before`` — момент, раньше которого попытку не забирать (backoff);
* ``succeeded`` невозможно без отчёта;
* один канонический отчёт на линию анализа, диагностические отчёты
  неудачных попыток допустимы и не перезаписывают историю.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

from .analysis import AnalysisReport
from .decisions import TeacherDecision
from .jobs import (
    ATTEMPT_TERMINAL_STATUSES,
    TERMINAL_STATUSES,
    AnalysisJob,
    JobAttempt,
    JobErrorCode,
    JobOutcome,
    JobQueueFull,
    JobRequest,
    JobStatus,
    RejectedJob,
    attempt_is_terminal,
    new_attempt,
)
from .retry import RetryPolicy


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class PendingJob:
    """Поставленная попытка вместе с её входом."""

    job: AnalysisJob
    attempt: JobAttempt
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

    def matches(self, other: IdempotencyPayload) -> bool:
        return (
            self.submission_id == other.submission_id
            and self.submission_hash == other.submission_hash
            and self.analyzer_id == other.analyzer_id
            and self.config_hash == other.config_hash
        )


@dataclass(frozen=True, slots=True)
class EnqueueOutcome:
    """Результат постановки: задание, попытка и признак повтора ключа."""

    job: AnalysisJob
    attempt: JobAttempt
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    """Что восстановление изменило при старте процесса."""

    interrupted: tuple[str, ...] = ()
    cancelled: tuple[str, ...] = ()
    confirmed: tuple[str, ...] = ()
    retried: tuple[str, ...] = ()

    @property
    def changed(self) -> int:
        return len(self.interrupted) + len(self.cancelled) + len(self.confirmed) + len(self.retried)

    def to_dict(self) -> dict[str, object]:
        return {
            "interrupted": list(self.interrupted),
            "cancelled": list(self.cancelled),
            "confirmed": list(self.confirmed),
            "retried": list(self.retried),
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

    def take_due_pending(self) -> tuple[PendingJob, ...]: ...

    def claim_next(self, *, now: str | None = None) -> PendingJob | None: ...

    def claim_attempt(self, attempt_id: str) -> AnalysisJob | None: ...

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

    def save_report(
        self,
        attempt_id: str,
        report: AnalysisReport,
        *,
        canonical: bool,
    ) -> AnalysisReport: ...

    def confirm_attempt(
        self, attempt_id: str, *, duration_ms: int | None = None
    ) -> AnalysisJob: ...

    def finish_attempt(
        self,
        attempt_id: str,
        status: JobStatus,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
        duration_ms: int | None = None,
    ) -> AnalysisJob: ...

    def schedule_retry(
        self,
        attempt_id: str,
        *,
        policy: RetryPolicy,
    ) -> JobAttempt: ...

    def request_cancel(self, job_id: str) -> bool: ...

    def consume_cancel_requests(self) -> tuple[str, ...]: ...

    def cancel_pending(self, job_id: str) -> bool: ...

    def cancel_all_pending(self) -> int: ...

    # --- чтение ---------------------------------------------------------
    def find(self, job_id: str) -> AnalysisJob | None: ...

    def get(self, job_id: str) -> AnalysisJob: ...

    def snapshot(self) -> tuple[AnalysisJob, ...]: ...

    def attempts(self, job_id: str) -> tuple[JobAttempt, ...]: ...

    def attempt(self, attempt_id: str) -> JobAttempt | None: ...

    def pending_count(self) -> int: ...

    def next_due_at(self) -> str | None: ...

    def rejected(self) -> tuple[RejectedJob, ...]: ...

    def counts(self) -> dict[str, int]: ...

    def report(self, job_id: str) -> AnalysisReport | None: ...

    def report_for_attempt(self, attempt_id: str) -> AnalysisReport | None: ...

    def canonical_report(
        self,
        submission_id: str,
        analyzer_id: str,
        config_hash: str,
    ) -> AnalysisReport | None: ...

    def report_for_submission(
        self, submission_id: str
    ) -> tuple[tuple[AnalysisReport, Mapping[str, object]], ...]: ...

    def report_meta(self, report_id: str) -> Mapping[str, object] | None: ...

    def outcomes(self) -> tuple[JobOutcome, ...]: ...

    def summary(self) -> dict[str, object]: ...

    # --- решения преподавателя ------------------------------------------
    def save_decision(self, decision: TeacherDecision) -> TeacherDecision: ...

    def decision(self, decision_id: str) -> TeacherDecision | None: ...

    def decisions_for_report(self, report_id: str) -> tuple[TeacherDecision, ...]: ...

    def latest_decision(self, report_id: str) -> TeacherDecision | None: ...

    def decisions_for_submission(self, submission_id: str) -> tuple[TeacherDecision, ...]: ...

    # --- восстановление --------------------------------------------------
    def recover(self, policy: RetryPolicy | None = None) -> RecoveryReport: ...

    def close(self) -> None: ...


def _line_key(job: AnalysisJob) -> tuple[str, str, str]:
    return (job.submission_id, job.analyzer_id, job.config_hash)


@dataclass(slots=True)
class InMemoryJobStore:
    """Поведение этапа А: задания, попытки и отчёты живут в памяти."""

    _jobs: dict[str, AnalysisJob] = field(default_factory=dict)
    _attempts: dict[str, JobAttempt] = field(default_factory=dict)
    _job_attempts: dict[str, list[str]] = field(default_factory=dict)
    _requests: dict[str, JobRequest] = field(default_factory=dict)
    _pending: dict[str, JobRequest] = field(default_factory=dict)
    _reserved: dict[str, JobRequest] = field(default_factory=dict)
    _reports: dict[str, AnalysisReport] = field(default_factory=dict)
    _canonical: dict[tuple[str, str, str], str] = field(default_factory=dict)
    _rejected: list[RejectedJob] = field(default_factory=list)
    _idempotency: dict[str, IdempotencyPayload] = field(default_factory=dict)
    _idempotency_attempts: dict[str, str] = field(default_factory=dict)
    _decisions: dict[str, TeacherDecision] = field(default_factory=dict)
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
                if previous.matches(idempotency):
                    attempt_id = self._idempotency_attempts[idempotency.idempotency_key]
                    attempt = self._attempts[attempt_id]
                    return EnqueueOutcome(
                        job=self._jobs[attempt.job_id],
                        attempt=attempt,
                        replayed=True,
                    )
                raise IdempotencyConflict(
                    idempotency.idempotency_key,
                    "Ключ уже использован с другой нагрузкой",
                )
        if self.pending_count() >= queue_limit:
            raise JobQueueFull(
                f"Очередь заполнена ({queue_limit}); задание не создано, сдача сохранена"
            )

        existing = next(
            (item for item in self._jobs.values() if _line_key(item) == _line_key(job)), None
        )
        if existing is None:
            self._sequence += 1
            batch_id: str | None = None
            if batch_size > 1:
                index = self._batch_positions.get(job.submission_id, 0)
                self._batch_positions[job.submission_id] = index + 1
                batch_id = f"{job.submission_id}:batch-{index // batch_size}"
            created_job = replace(
                job,
                sequence=self._sequence,
                batch_id=batch_id,
                batch_size=batch_size,
                attempt_no=1,
                status=JobStatus.QUEUED,
            )
            self._jobs[created_job.job_id] = created_job
            self._job_attempts[created_job.job_id] = []
            job_id = created_job.job_id
        else:
            job_id = existing.job_id
            created_job = existing

        attempt_no = 1 + len(self._job_attempts[job_id])
        attempt = new_attempt(
            job_id,
            attempt_no=attempt_no,
            created_at=_now(),
            batch_size=batch_size,
            idempotency_key=idempotency.idempotency_key if idempotency else None,
        )
        self._attempts[attempt.attempt_id] = attempt
        self._job_attempts[job_id].append(attempt.attempt_id)
        self._requests[attempt.attempt_id] = request
        self._pending[attempt.attempt_id] = request
        created_job = self._project(created_job, attempt)
        self._jobs[job_id] = created_job
        if idempotency is not None:
            self._idempotency[idempotency.idempotency_key] = idempotency
            self._idempotency_attempts[idempotency.idempotency_key] = attempt.attempt_id
        return EnqueueOutcome(job=created_job, attempt=attempt)

    def record_rejected(self, item: RejectedJob) -> None:
        self._sequence += 1
        self._rejected.append(replace(item, sequence=self._sequence))

    # --- очередь и исполнение -------------------------------------------
    def take(self, job_id: str) -> PendingJob | None:
        attempt = self._latest_queued(job_id)
        if attempt is None:
            return None
        request = self._pending.pop(attempt.attempt_id, None)
        if request is None:
            return None
        self._reserved[attempt.attempt_id] = request
        return PendingJob(job=self._jobs[job_id], attempt=attempt, request=request)

    def take_all_pending(self) -> tuple[PendingJob, ...]:
        items = []
        for attempt_id, request in list(self._pending.items()):
            attempt = self._attempts[attempt_id]
            items.append(
                PendingJob(
                    job=self._jobs[attempt.job_id],
                    attempt=attempt,
                    request=request,
                )
            )
        self._reserved.update(self._pending)
        self._pending.clear()
        return tuple(items)

    def take_due_pending(self, *, now: str | None = None) -> tuple[PendingJob, ...]:
        """Забрать попытки, чей backoff уже истёк."""
        stamp = now or _now()
        due: list[PendingJob] = []
        for attempt_id, request in list(self._pending.items()):
            attempt = self._attempts[attempt_id]
            if attempt.not_before is not None and attempt.not_before > stamp:
                continue
            self._pending.pop(attempt_id)
            self._reserved[attempt_id] = request
            due.append(
                PendingJob(
                    job=self._jobs[attempt.job_id],
                    attempt=attempt,
                    request=request,
                )
            )
        return tuple(due)

    def claim_next(self, *, now: str | None = None) -> PendingJob | None:
        stamp = now or _now()
        for attempt_id, request in list(self._pending.items()):
            attempt = self._attempts[attempt_id]
            if attempt.not_before is not None and attempt.not_before > stamp:
                continue
            self._pending.pop(attempt_id)
            claimed = self.claim_attempt(attempt_id)
            if claimed is None:
                continue
            return PendingJob(
                job=claimed,
                attempt=self._attempts[attempt_id],
                request=request,
            )
        return None

    def claim_attempt(self, attempt_id: str) -> AnalysisJob | None:
        attempt = self._attempts.get(attempt_id)
        if attempt is None or attempt.status is not JobStatus.QUEUED:
            return None
        self._pending.pop(attempt_id, None)
        self._reserved.pop(attempt_id, None)
        updated = attempt.transition(JobStatus.RUNNING)
        self._attempts[attempt_id] = updated
        job = self._project(self._jobs[attempt.job_id], updated)
        self._jobs[job.job_id] = job
        return job

    def claim(self, job_id: str) -> AnalysisJob | None:
        attempt = self._latest_queued(job_id)
        if attempt is None:
            return None
        return self.claim_attempt(attempt.attempt_id)

    def finish(
        self,
        job_id: str,
        status: JobStatus,
        *,
        report: AnalysisReport | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> AnalysisJob:
        attempts = self._job_attempts.get(job_id) or []
        if not attempts:
            raise KeyError(job_id)
        attempt = self._attempts[attempts[-1]]
        if status is JobStatus.SUCCEEDED:
            if report is None:
                raise ValueError("Готовый статус требует отчёта")
            self.save_report(attempt.attempt_id, report, canonical=True)
            return self.confirm_attempt(attempt.attempt_id)
        return self.finish_attempt(
            attempt.attempt_id,
            status,
            error_code=error_code,
            error_message=error_message,
        )

    def save_report(
        self,
        attempt_id: str,
        report: AnalysisReport,
        *,
        canonical: bool,
    ) -> AnalysisReport:
        attempt = self._attempts.get(attempt_id)
        if attempt is None:
            raise KeyError(attempt_id)
        existing = self._reports.get(attempt_id)
        if existing is not None:
            return existing
        if report.submission_id != self._jobs[attempt.job_id].submission_id:
            raise ValueError("Отчёт ссылается на другую сдачу")
        key = (report.submission_id, report.analyzer_id, report.config_hash)
        if canonical:
            current_id = self._canonical.get(key)
            if current_id is not None:
                if current_id == attempt_id:
                    return self._reports[current_id]
                # Канонический отчёт другой попытки уже есть: текущий
                # результат сохраняется как диагностический.
            else:
                self._canonical[key] = attempt_id
        self._reports[attempt_id] = report
        return report

    def confirm_attempt(self, attempt_id: str, *, duration_ms: int | None = None) -> AnalysisJob:
        attempt = self._attempts.get(attempt_id)
        if attempt is None:
            raise KeyError(attempt_id)
        if attempt.status is JobStatus.SUCCEEDED:
            return self._jobs[attempt.job_id]
        if attempt_id not in self._reports:
            raise ValueError("Готовый статус требует отчёта")
        updated = attempt.transition(JobStatus.SUCCEEDED, duration_ms=duration_ms)
        self._attempts[attempt_id] = updated
        job = self._project(self._jobs[attempt.job_id], updated)
        self._jobs[attempt.job_id] = job
        self._pending.pop(attempt_id, None)
        self._reserved.pop(attempt_id, None)
        self._cancel_requests.discard(attempt.job_id)
        return job

    def finish_attempt(
        self,
        attempt_id: str,
        status: JobStatus,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
        duration_ms: int | None = None,
    ) -> AnalysisJob:
        attempt = self._attempts.get(attempt_id)
        if attempt is None:
            raise KeyError(attempt_id)
        if status not in ATTEMPT_TERMINAL_STATUSES:
            raise ValueError("Финальный статус попытки ожидается")
        job = self._jobs[attempt.job_id]
        if attempt_is_terminal(attempt.status):
            return job
        updated = attempt.transition(
            status,
            error_code=error_code,
            error_message=error_message,
            duration_ms=duration_ms,
        )
        self._attempts[attempt_id] = updated
        projected = self._project(job, updated)
        self._jobs[attempt.job_id] = projected
        self._pending.pop(attempt_id, None)
        self._reserved.pop(attempt_id, None)
        return projected

    def schedule_retry(
        self,
        attempt_id: str,
        *,
        policy: RetryPolicy,
    ) -> JobAttempt:
        attempt = self._attempts[attempt_id]
        if not attempt_is_terminal(attempt.status):
            raise ValueError("Повтор планируется только после завершённой попытки")
        moment, delay = policy.not_before(attempt.attempt_no)
        retry = new_attempt(
            attempt.job_id,
            attempt_no=attempt.attempt_no + 1,
            created_at=_now(),
            batch_size=attempt.batch_size,
            not_before=moment.isoformat(),
        )
        retried = replace(retry, retry_after_s=delay)
        self._attempts[retried.attempt_id] = retried
        self._job_attempts[attempt.job_id].append(retried.attempt_id)
        request = self._requests[attempt_id]
        self._requests[retried.attempt_id] = request
        self._pending[retried.attempt_id] = request
        job = self._jobs[attempt.job_id]
        self._jobs[attempt.job_id] = replace(
            job,
            status=JobStatus.QUEUED,
            attempt_no=retried.attempt_no,
            attempt_id=retried.attempt_id,
            retry_after_s=delay,
            error_code=None,
            error_message=None,
            finished_at=None,
        )
        return retried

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
        attempt = self._projected_attempt(job_id)
        if attempt is None or attempt.status is not JobStatus.QUEUED:
            return False
        self.finish_attempt(
            attempt.attempt_id,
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

    def attempts(self, job_id: str) -> tuple[JobAttempt, ...]:
        return tuple(
            self._attempts[attempt_id] for attempt_id in self._job_attempts.get(job_id, ())
        )

    def attempt(self, attempt_id: str) -> JobAttempt | None:
        return self._attempts.get(attempt_id)

    def pending_count(self) -> int:
        return len(self._pending)

    def next_due_at(self) -> str | None:
        moments = [self._attempts[attempt_id].not_before or _now() for attempt_id in self._pending]
        return min(moments) if moments else None

    def rejected(self) -> tuple[RejectedJob, ...]:
        return tuple(self._rejected)

    def counts(self) -> dict[str, int]:
        counts = {status.value: 0 for status in JobStatus}
        counts[JobStatus.REJECTED.value] = len(self._rejected)
        for job in self._jobs.values():
            counts[job.status.value] += 1
        return counts

    def report(self, job_id: str) -> AnalysisReport | None:
        """Канонический отчёт задания; диагностические отчёты сюда не входят."""
        job = self._jobs.get(job_id)
        if job is None:
            return None
        return self.canonical_report(job.submission_id, job.analyzer_id, job.config_hash)

    def report_for_attempt(self, attempt_id: str) -> AnalysisReport | None:
        return self._reports.get(attempt_id)

    def canonical_report(
        self,
        submission_id: str,
        analyzer_id: str,
        config_hash: str,
    ) -> AnalysisReport | None:
        attempt_id = self._canonical.get((submission_id, analyzer_id, config_hash))
        return self._reports.get(attempt_id) if attempt_id is not None else None

    def report_for_submission(
        self, submission_id: str
    ) -> tuple[tuple[AnalysisReport, Mapping[str, object]], ...]:
        items: list[tuple[AnalysisReport, Mapping[str, object]]] = []
        for job in self.snapshot():
            if job.submission_id != submission_id:
                continue
            canonical_id = self._canonical.get(
                (job.submission_id, job.analyzer_id, job.config_hash)
            )
            for attempt in self.attempts(job.job_id):
                report = self._reports.get(attempt.attempt_id)
                if report is None:
                    continue
                items.append(
                    (
                        report,
                        {
                            "analyzer_id": job.analyzer_id,
                            "attempt_no": attempt.attempt_no,
                            "status": job.status.value,
                            "config_hash": job.config_hash,
                            "config_version": "",
                            "is_canonical": attempt.attempt_id == canonical_id,
                            "model_version": None,
                            "index_version": None,
                            "prompt_version": None,
                            "mlflow_run_id": None,
                        },
                    )
                )
        return tuple(items)

    def outcomes(self) -> tuple[JobOutcome, ...]:
        items: list[JobOutcome] = []
        for job in self.snapshot():
            attempts = self.attempts(job.job_id)
            report = None
            if attempts:
                report = self._reports.get(attempts[-1].attempt_id)
                if report is None:
                    report = self.canonical_report(
                        job.submission_id, job.analyzer_id, job.config_hash
                    )
            items.append(JobOutcome(job=job, report=report, attempts=attempts))
        return tuple(items)

    def summary(self) -> dict[str, object]:
        jobs = list(self._jobs.values())
        attempts = list(self._attempts.values())
        durations = [attempt.duration_ms for attempt in attempts if attempt.duration_ms is not None]
        failed_by_code: dict[str, int] = {}
        for attempt in attempts:
            if attempt.error_code:
                failed_by_code[attempt.error_code] = failed_by_code.get(attempt.error_code, 0) + 1
        total = sum(durations)
        return {
            "total_jobs": len(jobs),
            "total_attempts": len(attempts),
            "retries": sum(max(len(self._job_attempts[job.job_id]) - 1, 0) for job in jobs),
            "by_status": self.counts(),
            "total_duration_ms": total,
            "avg_duration_ms": (total / len(durations)) if durations else 0,
            "failed_by_code": failed_by_code,
        }

    def report_meta(self, report_id: str) -> Mapping[str, object] | None:
        """Метаданные отчёта для авторизации решения преподавателя."""
        for job in self.snapshot():
            canonical_id = self._canonical.get(
                (job.submission_id, job.analyzer_id, job.config_hash)
            )
            for attempt in self.attempts(job.job_id):
                report = self._reports.get(attempt.attempt_id)
                if report is None or report.report_id != report_id:
                    continue
                return {
                    "report_id": report.report_id,
                    "submission_id": job.submission_id,
                    "analyzer_id": job.analyzer_id,
                    "job_id": job.job_id,
                    "attempt_id": attempt.attempt_id,
                    "attempt_no": attempt.attempt_no,
                    "is_canonical": attempt.attempt_id == canonical_id,
                }
        return None

    # --- решения преподавателя ------------------------------------------
    def save_decision(self, decision: TeacherDecision) -> TeacherDecision:
        if decision.decision_id in self._decisions:
            return self._decisions[decision.decision_id]
        if self.report_meta(decision.report_id) is None:
            raise KeyError(decision.report_id)
        self._decisions[decision.decision_id] = decision
        return decision

    def decision(self, decision_id: str) -> TeacherDecision | None:
        return self._decisions.get(decision_id)

    def decisions_for_report(self, report_id: str) -> tuple[TeacherDecision, ...]:
        items = [
            decision for decision in self._decisions.values() if decision.report_id == report_id
        ]
        return tuple(sorted(items, key=lambda item: (item.created_at, item.decision_id)))

    def latest_decision(self, report_id: str) -> TeacherDecision | None:
        items = self.decisions_for_report(report_id)
        return items[-1] if items else None

    def decisions_for_submission(self, submission_id: str) -> tuple[TeacherDecision, ...]:
        item = [
            decision
            for decision in self._decisions.values()
            if (meta := self.report_meta(decision.report_id)) is not None
            and meta["submission_id"] == submission_id
        ]
        return tuple(sorted(item, key=lambda decision: (decision.created_at, decision.decision_id)))

    # --- восстановление --------------------------------------------------
    def recover(self, policy: RetryPolicy | None = None) -> RecoveryReport:
        """Подтвердить сохранённые отчёты и закрыть прерванные попытки."""
        effective = policy or RetryPolicy()
        interrupted: list[str] = []
        cancelled: list[str] = []
        confirmed: list[str] = []
        retried: list[str] = []
        for attempt in list(self._attempts.values()):
            if attempt.status is not JobStatus.RUNNING:
                continue
            job = self._jobs[attempt.job_id]
            if attempt.job_id in self._cancel_requests:
                self.finish_attempt(
                    attempt.attempt_id,
                    JobStatus.CANCELLED,
                    error_code=JobErrorCode.CANCELLED.value,
                    error_message="Отмена запрошена до остановки процесса",
                )
                cancelled.append(job.job_id)
                continue
            if attempt.attempt_id in self._reports:
                self.confirm_attempt(attempt.attempt_id)
                confirmed.append(job.job_id)
                continue
            exhausted = effective.exhausts_retries(
                JobErrorCode.INTERRUPTED.value, attempt.attempt_no
            )
            self.finish_attempt(
                attempt.attempt_id,
                JobStatus.INTERRUPTED,
                error_code=(
                    JobErrorCode.RETRY_EXHAUSTED.value
                    if exhausted
                    else JobErrorCode.INTERRUPTED.value
                ),
                error_message=(
                    f"Повторы прерванных попыток исчерпаны: {attempt.attempt_no} "
                    f"из {effective.max_attempts}"
                    if exhausted
                    else "Процесс остановлен во время выполнения; попытка закрыта"
                ),
            )
            interrupted.append(job.job_id)
            if effective.should_retry(JobErrorCode.INTERRUPTED.value, attempt.attempt_no):
                self.schedule_retry(attempt.attempt_id, policy=effective)
                retried.append(job.job_id)
        self._reserved.clear()
        self._cancel_requests.clear()
        return RecoveryReport(
            interrupted=tuple(interrupted),
            cancelled=tuple(cancelled),
            confirmed=tuple(confirmed),
            retried=tuple(retried),
        )

    def close(self) -> None:
        """In-memory хранилище не требует освобождения ресурсов."""

    # --- служебное -------------------------------------------------------
    def _projected_attempt(self, job_id: str) -> JobAttempt | None:
        job = self._jobs.get(job_id)
        if job is None or job.attempt_id is None:
            return None
        return self._attempts.get(job.attempt_id)

    def _latest_queued(self, job_id: str) -> JobAttempt | None:
        for attempt_id in reversed(self._job_attempts.get(job_id, ())):
            attempt = self._attempts[attempt_id]
            if attempt.status is JobStatus.QUEUED:
                return attempt
        return None

    def _project(self, job: AnalysisJob, attempt: JobAttempt) -> AnalysisJob:
        return replace(
            job,
            status=attempt.status,
            attempt_no=attempt.attempt_no,
            attempt_id=attempt.attempt_id,
            started_at=attempt.started_at or job.started_at,
            finished_at=attempt.finished_at,
            error_code=attempt.error_code,
            error_message=attempt.error_message,
            duration_ms=attempt.duration_ms,
            retry_after_s=attempt.retry_after_s,
            batch_size=attempt.batch_size,
        )


__all__ = [
    "EnqueueOutcome",
    "IdempotencyConflict",
    "IdempotencyPayload",
    "InMemoryJobStore",
    "JobStore",
    "PendingJob",
    "RecoveryReport",
]
