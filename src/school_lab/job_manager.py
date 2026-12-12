from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from .ai import InvalidModelResponse
from .analysis import AnalysisContext, AnalysisFailure, AnalysisReport
from .executor import ExecutionConfig, Executor
from .jobs import (
    AnalysisJob,
    JobError,
    JobErrorCode,
    JobOutcome,
    JobQueueFull,
    JobRequest,
    JobSpec,
    JobStatus,
    RejectedJob,
    new_job,
)
from .models import Submission
from .registry import AnalyzerRegistry


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class PendingJob:
    """Поставленное, но ещё не запущенное задание."""

    job: AnalysisJob
    request: JobRequest


@dataclass(slots=True)
class JobManager:
    """Постановка заданий отделена от их выполнения.

    `submit` только регистрирует задание с проверкой лимита очереди, а
    `run_pending` выполняет его в исполнителе с тайм-аутом и поддержкой
    отмены. Отказ переполненной очереди не удаляет сдачу из репозитория.
    """

    config: ExecutionConfig
    registry: AnalyzerRegistry
    registry_factory: str | None = None
    _pending: list[PendingJob] = field(default_factory=list)
    _jobs: list[AnalysisJob] = field(default_factory=list)
    _rejected: list[RejectedJob] = field(default_factory=list)
    _reports: dict[str, AnalysisReport] = field(default_factory=dict)
    _sequence: int = 0
    _executor: Executor | None = None
    _tasks: dict[str, asyncio.Task[JobOutcome]] = field(default_factory=dict)
    _max_in_flight: int = 0
    _batch_positions: dict[str, int] = field(default_factory=dict)

    # --- постановка -----------------------------------------------------
    def submit(
        self,
        submission: Submission,
        context: AnalysisContext,
        analyzer_id: str,
    ) -> AnalysisJob:
        spec = JobSpec.for_submission(submission, context, analyzer_id)
        if len(self._pending) >= self.config.queue_limit:
            message = (
                f"Очередь заполнена ({self.config.queue_limit}); "
                "задание не создано, сдача сохранена"
            )
            self._rejected.append(
                RejectedJob(
                    submission_id=spec.submission_id,
                    analyzer_id=spec.analyzer_id,
                    code=JobErrorCode.QUEUE_FULL.value,
                    message=message,
                    sequence=self._sequence,
                )
            )
            self._sequence += 1
            raise JobQueueFull(message)

        self._sequence += 1
        batch_id: str | None = None
        batch_size = self.config.batch_size
        if batch_size > 1:
            index = self._batch_positions.get(spec.submission_id, 0)
            self._batch_positions[spec.submission_id] = index + 1
            batch_id = f"{spec.submission_id}:batch-{index // batch_size}"
        job = new_job(
            spec,
            sequence=self._sequence,
            created_at=_now(),
            batch_id=batch_id,
            batch_size=batch_size,
        )
        self._jobs.append(job)
        self._pending.append(
            PendingJob(
                job=job, request=JobRequest(spec=spec, submission=submission, context=context)
            )
        )
        return job

    def submit_many(
        self,
        submissions: Iterable[tuple[Submission, AnalysisContext]],
        analyzer_ids: Sequence[str],
    ) -> tuple[AnalysisJob, ...]:
        created: list[AnalysisJob] = []
        for submission, context in submissions:
            for analyzer_id in analyzer_ids:
                try:
                    job = self.submit(submission, context, analyzer_id)
                except JobQueueFull:
                    if self.config.fail_fast:
                        raise
                    continue
                created.append(job)
        return tuple(created)

    # --- отмена ---------------------------------------------------------
    def cancel(self, job_id: str) -> bool:
        """Отменить задание до старта. Запущенные отменяются через task.cancel."""
        for index, pending in enumerate(self._pending):
            if pending.job.job_id != job_id:
                continue
            del self._pending[index]
            self._update(
                job_id,
                JobStatus.CANCELLED,
                error_code=JobErrorCode.CANCELLED.value,
                error_message="Задание отменено до старта",
            )
            return True
        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
            if self.job(job_id).status is JobStatus.QUEUED:
                self._update(
                    job_id,
                    JobStatus.CANCELLED,
                    error_code=JobErrorCode.CANCELLED.value,
                    error_message="Задание отменено до старта",
                )
            return True
        for job in self._jobs:
            if job.job_id == job_id and job.status is JobStatus.QUEUED:
                self._update(
                    job_id,
                    JobStatus.CANCELLED,
                    error_code=JobErrorCode.CANCELLED.value,
                    error_message="Задание отменено до старта",
                )
                return True
        return False

    def cancel_pending(self) -> int:
        count = 0
        for pending in list(self._pending):
            if self.cancel(pending.job.job_id):
                count += 1
        return count

    # --- выполнение -----------------------------------------------------
    def _ensure_runtime(self) -> Executor:
        if self._executor is None:
            self._executor = Executor(
                self.config,
                registry=self.registry,
                registry_factory=self.registry_factory,
            )
        return self._executor

    async def run_pending(self) -> tuple[JobOutcome, ...]:
        """Выполнить все поставленные задания, соблюдая лимиты и тайм-ауты."""
        executor = self._ensure_runtime()
        pending = list(self._pending)
        self._pending.clear()
        gate = asyncio.Semaphore(self.config.concurrency_limit)

        async def guarded(item: PendingJob) -> JobOutcome:
            async with gate:
                return await self._execute(item, executor)

        tasks: list[asyncio.Task[JobOutcome]] = []
        for item in pending:
            task = asyncio.create_task(guarded(item))
            self._tasks[item.job.job_id] = task
            tasks.append(task)
        try:
            results = await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        finally:
            for item in pending:
                self._tasks.pop(item.job.job_id, None)

        failures = [
            result
            for result in results
            if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError)
        ]
        for item in pending:
            job = self.job(item.job.job_id)
            if job.status is not JobStatus.QUEUED:
                continue
            self._update(
                item.job.job_id,
                JobStatus.CANCELLED,
                error_code=JobErrorCode.CANCELLED.value,
                error_message="Задание отменено во время выполнения",
            )
        if failures and self.config.fail_fast:
            raise failures[0]
        return tuple(
            JobOutcome(job=self.job(item.job.job_id), report=self._reports.get(item.job.job_id))
            for item in pending
        )

    async def run_stream(
        self,
        items: AsyncIterable[tuple[Submission, AnalysisContext, str]],
    ) -> tuple[JobOutcome, ...]:
        """Ставить задания и выполнять их с обратным давлением.

        Окно ``concurrency_limit + queue_limit`` ограничивает число заданий
        «в полёте». Когда окно занято, источник приостанавливается, поэтому
        очередь не растёт без ограничения, а корпус больше лимита
        обрабатывается порциями. Прямой вызов `submit` при заполненной
        очереди по-прежнему отклоняется `JobQueueFull`.
        """
        executor = self._ensure_runtime()
        gate = asyncio.Semaphore(self.config.concurrency_limit)
        window = self.config.concurrency_limit + self.config.queue_limit
        active: set[asyncio.Task[JobOutcome]] = set()

        async def guarded(item: PendingJob) -> JobOutcome:
            async with gate:
                return await self._execute(item, executor)

        def launch(item: PendingJob) -> None:
            task = asyncio.create_task(guarded(item))
            self._tasks[item.job.job_id] = task
            active.add(task)
            self._max_in_flight = max(self._max_in_flight, len(active))

        async def drain_one() -> BaseException | None:
            done, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                active.discard(task)
            failure: BaseException | None = None
            for task in done:
                try:
                    task.result()
                except asyncio.CancelledError:
                    continue
                except BaseException as exc:  # noqa: BLE001 - ошибка задания
                    failure = failure or exc
            return failure

        try:
            async for submission, context, analyzer_id in items:
                while len(active) >= window:
                    failure = await drain_one()
                    if failure is not None and self.config.fail_fast:
                        raise failure
                job = self.submit(submission, context, analyzer_id)
                pending = self._pending.pop()
                assert pending.job.job_id == job.job_id
                launch(pending)
            while active:
                failure = await drain_one()
                if failure is not None and self.config.fail_fast:
                    raise failure
        except BaseException:
            # Источник заданий может упасть (битая запись) или сработать
            # fail-fast. Уже запущенные задачи всё равно нужно отменить и
            # дождаться, иначе они останутся неуправляемыми.
            for task in active:
                task.cancel()
            await asyncio.gather(*active, return_exceptions=True)
            self._cancel_still_queued()
            raise
        finally:
            for job_id in list(self._tasks):
                self._tasks.pop(job_id, None)

        self._cancel_still_queued()
        return self.outcomes()

    def _cancel_still_queued(self) -> None:
        """Закрыть задания, отменённые до входа в исполнитель."""
        for job in self.snapshot():
            if job.status is not JobStatus.QUEUED:
                continue
            self._update(
                job.job_id,
                JobStatus.CANCELLED,
                error_code=JobErrorCode.CANCELLED.value,
                error_message="Задание отменено до старта",
            )

    async def _execute(
        self,
        item: PendingJob,
        executor: Executor,
    ) -> JobOutcome:
        job_id = item.job.job_id
        try:
            self._update(job_id, JobStatus.RUNNING)
            async with asyncio.timeout(self.config.timeout_s):
                report = await executor.run(
                    item.request.spec.analyzer_id,
                    item.request.submission,
                    item.request.context,
                )
        except TimeoutError:
            job = self._update(
                job_id,
                JobStatus.TIMED_OUT,
                error_code=JobErrorCode.JOB_TIMEOUT.value,
                error_message=f"Тайм-аут {self.config.timeout_s} с",
            )
            return JobOutcome(job=job)
        except asyncio.CancelledError:
            self._update(
                job_id,
                JobStatus.CANCELLED,
                error_code=JobErrorCode.CANCELLED.value,
                error_message="Задание отменено во время выполнения",
            )
            raise
        except JobError as exc:
            job = self._update(
                job_id,
                JobStatus.FAILED,
                error_code=exc.code.value,
                error_message=exc.message,
            )
            if self.config.fail_fast:
                raise
            return JobOutcome(job=job)
        except Exception as exc:  # noqa: BLE001 - сбой изолируется в задании
            job = self._update(
                job_id,
                JobStatus.FAILED,
                error_code=error_code_for(exc),
                error_message=str(exc) or type(exc).__name__,
            )
            if self.config.fail_fast:
                raise
            return JobOutcome(job=job)
        job = self._update(job_id, JobStatus.SUCCEEDED)
        self._reports[job_id] = report
        return JobOutcome(job=job, report=report)

    def _update(
        self,
        job_id: str,
        status: JobStatus,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> AnalysisJob:
        current = self.job(job_id)
        updated = current.transition(
            status,
            error_code=error_code,
            error_message=error_message,
        )
        self._jobs = [updated if job.job_id == job_id else job for job in self._jobs]
        return updated

    # --- доступ ---------------------------------------------------------
    def job(self, job_id: str) -> AnalysisJob:
        for job in self._jobs:
            if job.job_id == job_id:
                return job
        raise KeyError(job_id)

    def snapshot(self) -> tuple[AnalysisJob, ...]:
        return tuple(sorted(self._jobs, key=lambda job: job.sequence))

    def rejected(self) -> tuple[RejectedJob, ...]:
        return tuple(self._rejected)

    def outcomes(self) -> tuple[JobOutcome, ...]:
        return tuple(
            JobOutcome(job=job, report=self._reports.get(job.job_id)) for job in self.snapshot()
        )

    def counts(self) -> dict[str, int]:
        counts = {status.value: 0 for status in JobStatus}
        counts[JobStatus.REJECTED.value] = len(self._rejected)
        for job in self._jobs:
            counts[job.status.value] += 1
        return counts

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    @property
    def max_in_flight(self) -> int:
        """Наибольшее число одновременно выполнявшихся или ждавших заданий."""
        return self._max_in_flight

    def shutdown(self) -> None:
        """Дождаться остановки пула; отменить ещё поставленные задания."""
        self.cancel_pending()
        if self._executor is not None:
            self._executor.shutdown()
            self._executor = None

    async def ashutdown(self) -> None:
        """Отменить управляемые задачи, дождаться их и остановить пул."""
        self.cancel_pending()
        tasks = [task for task in self._tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        if self._executor is not None:
            executor = self._executor
            self._executor = None
            await asyncio.to_thread(executor.shutdown)


def error_code_for(exc: BaseException) -> str:
    """Сопоставить исключение анализатора устойчивому коду задания."""
    if isinstance(exc, InvalidModelResponse):
        return JobErrorCode.INVALID_MODEL_RESPONSE.value
    if isinstance(exc, AnalysisFailure):
        return JobErrorCode.ANALYSIS_ERROR.value
    return JobErrorCode.INTERNAL_ERROR.value


__all__ = ["JobManager", "PendingJob", "error_code_for"]
