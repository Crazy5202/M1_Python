"""Постановка заданий и их выполнение через порт `JobStore`.

`submit` только регистрирует задание с проверкой лимита очереди, а
`run_pending`/`run_stream`/`run_forever` выполняют его в исполнителе с
тайм-аутом и поддержкой отмены. Отказ переполненной очереди не удаляет
сдачу из репозитория: задание просто не создаётся.

Выполнение попытки двухфазное:

1. вызов анализатора и замер длительности;
2. ``save_report`` — идемпотентная запись результата;
3. ``confirm_attempt`` — перевод попытки в ``succeeded``.

Разрыв между шагами 2 и 3 моделирует «остановку после сохранения до
подтверждения»: `JobStore.recover` находит отчёт и подтверждает попытку без
повторного запуска анализатора.

Временные ошибки повторяются по `RetryPolicy` с backoff и jitter; отложенная
попытка хранится в ``job_attempts.not_before`` и переживает рестарт.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import (
    AsyncIterable,
    AsyncIterator,
    Callable,
    Iterable,
    Sequence,
)
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import uuid4

from .ai import InputTooLong, InvalidEvidence, InvalidModelResponse
from .analysis import (
    AnalysisContext,
    AnalysisFailure,
    Finding,
    make_report,
)
from .executor import ExecutionConfig, Executor
from .job_store import (
    EnqueueOutcome,
    IdempotencyConflict,
    IdempotencyPayload,
    InMemoryJobStore,
    JobStore,
    PendingJob,
)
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
    attempt_is_terminal,
    job_is_terminal,
    new_job,
)
from .models import Submission
from .observability import JobLogger, JobLogRecord
from .registry import AnalyzerRegistry
from .retry import RetryPolicy


def _now() -> str:
    return datetime.now(UTC).isoformat()


class SimulatedCrash(BaseException):
    """Управляемая остановка процесса для проверки восстановления.

    Наследуется от `BaseException`, чтобы пройти мимо обработчиков ошибок
    попытки: тест хочет оставить задание в состоянии ``running``, как это
    произошло бы при убийстве процесса.
    """


FaultStage = str


@dataclass(slots=True)
class JobManager:
    """Постановка заданий отделена от их выполнения; состояние — в `JobStore`."""

    config: ExecutionConfig
    registry: AnalyzerRegistry
    registry_factory: str | None = None
    store: JobStore = field(default_factory=InMemoryJobStore)
    fault_hook: Callable[[FaultStage], None] | None = None
    log: JobLogger = field(default_factory=JobLogger)
    correlation_id: str | None = None
    _executor: Executor | None = None
    _tasks: dict[str, asyncio.Task[JobOutcome]] = field(default_factory=dict)
    _max_in_flight: int = 0
    _wake: asyncio.Event | None = None

    @property
    def policy(self) -> RetryPolicy:
        return self.config.retry_policy()

    # --- постановка -----------------------------------------------------
    def submit(
        self,
        submission: Submission,
        context: AnalysisContext,
        analyzer_id: str,
        *,
        correlation_id: str | None = None,
    ) -> AnalysisJob:
        spec = JobSpec.for_submission(submission, context, analyzer_id)
        job = new_job(
            spec,
            sequence=0,
            created_at=_now(),
            batch_size=self.config.batch_size,
            correlation_id=correlation_id or self.correlation_id or str(uuid4()),
        )
        request = JobRequest(spec=spec, submission=submission, context=context)
        try:
            outcome = self.store.enqueue(
                job,
                request,
                queue_limit=self.config.queue_limit,
                batch_size=self.config.batch_size,
            )
        except JobQueueFull as exc:
            self.store.record_rejected(
                RejectedJob(
                    submission_id=spec.submission_id,
                    analyzer_id=spec.analyzer_id,
                    code=JobErrorCode.QUEUE_FULL.value,
                    message=exc.message,
                )
            )
            raise
        return outcome.job

    def submit_idempotent(
        self,
        submission: Submission,
        context: AnalysisContext,
        analyzer_id: str,
        *,
        idempotency_key: str,
        correlation_id: str | None = None,
    ) -> EnqueueOutcome:
        """Поставить задание с дедупликацией по ключу клиента.

        Повтор ключа с той же нагрузкой возвращает прежнее задание
        (``replayed=True``); другая нагрузка поднимает `IdempotencyConflict`.
        """
        spec = JobSpec.for_submission(submission, context, analyzer_id)
        job = new_job(
            spec,
            sequence=0,
            created_at=_now(),
            batch_size=self.config.batch_size,
            idempotency_key=idempotency_key,
            correlation_id=correlation_id or str(uuid4()),
        )
        request = JobRequest(spec=spec, submission=submission, context=context)
        payload = IdempotencyPayload(
            idempotency_key=idempotency_key,
            submission_id=spec.submission_id,
            submission_hash=spec.submission_hash,
            analyzer_id=spec.analyzer_id,
            config_hash=spec.config_hash,
        )
        try:
            return self.store.enqueue(
                job,
                request,
                queue_limit=self.config.queue_limit,
                batch_size=self.config.batch_size,
                idempotency=payload,
            )
        except JobQueueFull as exc:
            self.store.record_rejected(
                RejectedJob(
                    submission_id=spec.submission_id,
                    analyzer_id=spec.analyzer_id,
                    code=JobErrorCode.QUEUE_FULL.value,
                    message=exc.message,
                )
            )
            raise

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
        """Отменить задание: ждущее — сразу, выполняющееся — через task.cancel."""
        job = self.store.find(job_id)
        if job is None or job_is_terminal(job):
            return False
        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
            current = self.store.find(job_id)
            if current is not None and current.status is JobStatus.RUNNING:
                self._finish_running(job_id, JobStatus.CANCELLED, JobErrorCode.CANCELLED)
            return True
        return self.store.request_cancel(job_id)

    def cancel_pending(self) -> int:
        return self.store.cancel_all_pending()

    def _finish_running(
        self,
        job_id: str,
        status: JobStatus,
        code: JobErrorCode,
        message: str = "Задание отменено во время выполнения",
    ) -> None:
        job = self.store.find(job_id)
        if job is None or job.attempt_id is None:
            return
        attempt = self.store.attempt(job.attempt_id)
        if attempt is None or attempt.status is not JobStatus.RUNNING:
            return
        self.store.finish_attempt(
            attempt.attempt_id,
            status,
            error_code=code.value,
            error_message=message,
        )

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
        """Выполнить все поставленные попытки, соблюдая лимиты и повторы."""
        executor = self._ensure_runtime()
        seen: list[str] = []
        async for batch in self._due_batches():
            for item in batch:
                if item.job.job_id not in seen:
                    seen.append(item.job.job_id)
            await self._run_batch(batch, executor)
        return self._outcomes_for(seen)

    async def _due_batches(self) -> AsyncIterator[list[PendingJob]]:
        """Порции готовых к запуску попыток; отложенные дожидаются `not_before`."""
        while True:
            batch = self.store.take_due_pending()
            if batch:
                yield list(batch)
                continue
            due = self.store.next_due_at()
            if due is None:
                return
            try:
                wait = (datetime.fromisoformat(due) - datetime.now(UTC)).total_seconds()
            except (TypeError, ValueError):
                return
            await asyncio.sleep(max(wait, 0.0))

    async def _run_batch(
        self,
        pending: Sequence[PendingJob],
        executor: Executor,
    ) -> None:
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
            job = self.store.find(item.job.job_id)
            if job is not None and job.status is JobStatus.QUEUED and job.retry_after_s is None:
                self.store.request_cancel(item.job.job_id)
        if failures and self.config.fail_fast:
            raise failures[0]

    async def run_stream(
        self,
        items: AsyncIterable[tuple[Submission, AnalysisContext, str]],
    ) -> tuple[JobOutcome, ...]:
        """Ставить задания и выполнять их с обратным давлением."""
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
                item = self.store.take(job.job_id)
                if item is None:
                    continue
                launch(item)
        except BaseException:
            for task in active:
                task.cancel()
            await asyncio.gather(*active, return_exceptions=True)
            self._cancel_still_queued()
            raise
        finally:
            for job_id in list(self._tasks):
                self._tasks.pop(job_id, None)

        while active:
            failure = await drain_one()
            if failure is not None and self.config.fail_fast:
                raise failure
        async for batch in self._due_batches():
            while len(active) >= window:
                failure = await drain_one()
                if failure is not None and self.config.fail_fast:
                    raise failure
            for item in batch:
                launch(item)
            while active:
                failure = await drain_one()
                if failure is not None and self.config.fail_fast:
                    raise failure
        self._cancel_still_queued()
        seen = [job.job_id for job in self.store.snapshot()]
        return self._outcomes_for(seen)

    async def run_forever(self) -> None:
        """Фоновый цикл: забирать готовые попытки, пока менеджер не остановлен."""
        executor = self._ensure_runtime()
        wake = asyncio.Event()
        self._wake = wake
        gate = asyncio.Semaphore(self.config.concurrency_limit)
        active: dict[asyncio.Task[JobOutcome], str] = {}

        async def guarded(item: PendingJob) -> JobOutcome:
            async with gate:
                return await self._execute(item, executor)

        def launch(item: PendingJob) -> None:
            task = asyncio.create_task(guarded(item))
            self._tasks[item.job.job_id] = task
            active[task] = item.job.job_id
            self._max_in_flight = max(self._max_in_flight, len(active))

        try:
            while True:
                self._cancel_requested_running()
                for task in [task for task in active if task.done()]:
                    job_id = active.pop(task)
                    self._tasks.pop(job_id, None)
                    task_result(task)
                while len(active) < self.config.concurrency_limit:
                    item = self.store.claim_next()
                    if item is None:
                        break
                    launch(item)
                wake.clear()
                timeout = self._next_wait()
                if active or timeout is not None:
                    waiter = asyncio.create_task(wake.wait())
                    try:
                        await asyncio.wait(
                            [*active, waiter],
                            return_when=asyncio.FIRST_COMPLETED,
                            timeout=timeout,
                        )
                    finally:
                        if not waiter.done():
                            waiter.cancel()
                else:
                    await wake.wait()
        finally:
            for task in list(active):
                task.cancel()
            if active:
                await asyncio.gather(*active, return_exceptions=True)
            active.clear()
            self._tasks.clear()
            self._wake = None

    def _next_wait(self) -> float | None:
        """Сколько ждать до ближайшей отложенной попытки."""
        due = self.store.next_due_at()
        if due is None:
            return None
        try:
            delta = (datetime.fromisoformat(due) - datetime.now(UTC)).total_seconds()
        except (TypeError, ValueError):
            return None
        return max(delta, 0.0)

    def _cancel_requested_running(self) -> None:
        """Применить отмены, запрошенные для уже забранных заданий."""
        for job_id in self.store.consume_cancel_requests():
            task = self._tasks.get(job_id)
            if task is not None and not task.done():
                task.cancel()
                continue
            job = self.store.find(job_id)
            if job is None:
                continue
            if job.status is JobStatus.QUEUED:
                self.store.cancel_pending(job_id)
            elif job.status is JobStatus.RUNNING:
                self._finish_running(job_id, JobStatus.CANCELLED, JobErrorCode.CANCELLED)

    def wake(self) -> None:
        """Разбудить `run_forever` после новой постановки или отмены."""
        if self._wake is not None:
            self._wake.set()

    def _cancel_still_queued(self) -> None:
        """Закрыть задания, отменённые до входа в исполнитель."""
        for job in self.store.snapshot():
            if job.status is not JobStatus.QUEUED or job.retry_after_s is not None:
                continue
            self.store.request_cancel(job.job_id)

    async def _execute(
        self,
        item: PendingJob,
        executor: Executor,
    ) -> JobOutcome:
        attempt = self.store.attempt(item.attempt.attempt_id)
        if attempt is None or attempt_is_terminal(attempt.status):
            return self._outcome(item.job.job_id)
        if attempt.status is JobStatus.QUEUED:
            claimed = self.store.claim_attempt(attempt.attempt_id)
            if claimed is None:
                return self._outcome(item.job.job_id)

        self._log(item.job, attempt.attempt_no, "attempt_started", status="running")
        started = time.perf_counter()
        try:
            async with asyncio.timeout(self.config.timeout_s):
                report = await executor.run(
                    item.request.spec.analyzer_id,
                    item.request.submission,
                    item.request.context,
                )
        except TimeoutError:
            self._fail(
                item,
                JobStatus.TIMED_OUT,
                JobErrorCode.JOB_TIMEOUT.value,
                f"Тайм-аут {self.config.timeout_s} с",
                _elapsed_ms(started),
            )
            if self.config.fail_fast:
                raise
            return self._outcome(item.job.job_id)
        except asyncio.CancelledError:
            self._finish_running(item.job.job_id, JobStatus.CANCELLED, JobErrorCode.CANCELLED)
            raise
        except JobError as exc:
            self._fail(
                item,
                JobStatus.FAILED,
                exc.code.value,
                exc.message,
                _elapsed_ms(started),
            )
            if self.config.fail_fast:
                raise
            return self._outcome(item.job.job_id)
        except Exception as exc:  # noqa: BLE001 - сбой изолируется в задании
            code = error_code_for(exc)
            self._fail(
                item,
                JobStatus.FAILED,
                code,
                _public_message(code, exc),
                _elapsed_ms(started),
            )
            if self.config.fail_fast:
                raise
            return self._outcome(item.job.job_id)

        duration = _elapsed_ms(started)
        self._fault("after_compute")
        stored = self.store.save_report(attempt.attempt_id, report, canonical=True)
        self._fault("after_save")
        confirmed = self.store.confirm_attempt(attempt.attempt_id, duration_ms=duration)
        self._log(
            confirmed,
            attempt.attempt_no,
            "attempt_succeeded",
            status="succeeded",
            duration_ms=duration,
            analyzer_version=stored.analyzer_version,
        )
        return JobOutcome(
            job=confirmed,
            report=stored,
            attempts=self.store.attempts(item.job.job_id),
        )

    def _log(
        self,
        job: AnalysisJob,
        attempt_no: int | None,
        event: str,
        *,
        status: str | None = None,
        duration_ms: int | None = None,
        error_code: str | None = None,
        analyzer_version: str | None = None,
    ) -> None:
        self.log.emit(
            JobLogRecord(
                event=event,
                correlation_id=job.correlation_id,
                job_id=job.job_id,
                attempt_id=job.attempt_id,
                attempt_no=attempt_no,
                status=status,
                duration_ms=duration_ms,
                error_code=error_code,
                analyzer_version=analyzer_version,
            )
        )

    def _fault(self, stage: FaultStage) -> None:
        if self.fault_hook is not None:
            self.fault_hook(stage)

    def _fail(
        self,
        item: PendingJob,
        status: JobStatus,
        code: str,
        message: str,
        duration_ms: int | None,
    ) -> None:
        """Закрыть попытку ошибкой и, если политика разрешает, запланировать повтор.

        Когда повторяемый код исчерпал попытки, итоговый код задания —
        ``retry_exhausted``: по нему видно, что причина не постоянная, а именно
        исчерпание бюджета повторов. Код последней фактической ошибки остаётся
        в журнале, в событии попытки и в диагностическом отчёте.
        """
        attempt_id = item.attempt.attempt_id
        attempt_no = item.attempt.attempt_no
        final_code = code
        final_message = message
        if self.policy.exhausts_retries(code, attempt_no):
            final_code = JobErrorCode.RETRY_EXHAUSTED.value
            final_message = (
                f"Повторы исчерпаны: {attempt_no} из {self.policy.max_attempts}; "
                f"последняя ошибка — {code}"
            )
        self.store.finish_attempt(
            attempt_id,
            status,
            error_code=final_code,
            error_message=final_message,
            duration_ms=duration_ms,
        )
        self._write_diagnostic(item, code, message, exhausted=code != final_code)
        self._log(
            item.job,
            attempt_no,
            "attempt_failed",
            status=status.value,
            duration_ms=duration_ms,
            error_code=code,
        )
        if code != final_code:
            self._log(
                item.job,
                attempt_no,
                "retry_exhausted",
                status=status.value,
                duration_ms=duration_ms,
                error_code=final_code,
            )
        if self.policy.should_retry(code, attempt_no):
            retry = self.store.schedule_retry(attempt_id, policy=self.policy)
            self._log(
                item.job,
                retry.attempt_no,
                "retry_scheduled",
                status="queued",
                error_code=code,
            )

    def _write_diagnostic(
        self,
        item: PendingJob,
        code: str,
        message: str,
        *,
        exhausted: bool = False,
    ) -> None:
        """Диагностический отчёт неудачной попытки: не канонический.

        `processing_error` и `review_required=True` делают ручной разбор
        видимым машинно, не выдавая сбой за результат анализатора. В
        `processing_error` остаётся фактическая причина попытки, а
        `retry_exhausted` говорит, что бюджет повторов уже израсходован.
        """
        try:
            finding = Finding(
                kind="processing_error",
                score=None,
                evidence=(),
                explanation=f"Попытка не завершилась: {code}. Требуется ручной разбор.",
            )
            provenance: dict[str, object] = {
                "processing_error": code,
                "stage": "attempt_failed",
            }
            if exhausted:
                provenance["retry_exhausted"] = True
            report = make_report(
                item.request.submission,
                item.request.context,
                item.request.spec.analyzer_id,
                _analyzer_version(self.registry, item.request.spec.analyzer_id),
                (finding,),
                review_required=True,
                provenance=provenance,
            )
        except (AnalysisFailure, KeyError, ValueError):
            return
        try:
            self.store.save_report(item.attempt.attempt_id, report, canonical=False)
        except (KeyError, ValueError):
            return

    def _outcome(self, job_id: str) -> JobOutcome:
        job = self.store.get(job_id)
        attempts = self.store.attempts(job_id)
        # Наружу отдаётся только канонический отчёт: диагностический отчёт
        # неудачной попытки остаётся в истории, но не выдаётся за результат.
        report = self.store.canonical_report(job.submission_id, job.analyzer_id, job.config_hash)
        return JobOutcome(job=job, report=report, attempts=attempts)

    def _outcomes_for(self, job_ids: Sequence[str]) -> tuple[JobOutcome, ...]:
        return tuple(self._outcome(job_id) for job_id in job_ids)

    # --- доступ ---------------------------------------------------------
    def job(self, job_id: str) -> AnalysisJob:
        return self.store.get(job_id)

    def snapshot(self) -> tuple[AnalysisJob, ...]:
        return self.store.snapshot()

    def rejected(self) -> tuple[RejectedJob, ...]:
        return self.store.rejected()

    def outcomes(self) -> tuple[JobOutcome, ...]:
        return self.store.outcomes()

    def counts(self) -> dict[str, int]:
        return self.store.counts()

    def summary(self) -> dict[str, object]:
        return self.store.summary()

    @property
    def pending_count(self) -> int:
        return self.store.pending_count()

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


def _elapsed_ms(started: float) -> int:
    return max(int((time.perf_counter() - started) * 1000), 0)


def _analyzer_version(registry: AnalyzerRegistry, analyzer_id: str) -> str:
    """Версия анализатора для диагностического отчёта; сбой не критичен."""
    try:
        return registry.create(analyzer_id).analyzer_version
    except Exception:  # noqa: BLE001 - метаданные не должны ломать отчёт
        return "unknown"


def task_result(task: asyncio.Task[JobOutcome]) -> BaseException | None:
    """Забрать исключение завершённой задачи, не поднимая его наружу."""
    try:
        task.result()
    except asyncio.CancelledError:
        return None
    except BaseException as exc:  # noqa: BLE001 - ошибка задания
        return exc
    return None


def error_code_for(exc: BaseException) -> str:
    """Сопоставить исключение анализатора устойчивому коду задания."""
    if isinstance(exc, InputTooLong):
        return JobErrorCode.INPUT_TOO_LONG.value
    if isinstance(exc, InvalidEvidence):
        return JobErrorCode.INVALID_EVIDENCE.value
    if isinstance(exc, InvalidModelResponse):
        return JobErrorCode.INVALID_MODEL_RESPONSE.value
    if isinstance(exc, AnalysisFailure):
        return JobErrorCode.ANALYSIS_ERROR.value
    return JobErrorCode.INTERNAL_ERROR.value


def _public_message(code: str, exc: BaseException) -> str:
    """Текст ошибки, пригодный для ответа API.

    Непредвиденный сбой может содержать секреты провайдера модели в тексте
    исключения, поэтому наружу отдаётся только тип ошибки.
    """
    if code in (
        JobErrorCode.ANALYSIS_ERROR.value,
        JobErrorCode.INVALID_MODEL_RESPONSE.value,
        JobErrorCode.INVALID_EVIDENCE.value,
        JobErrorCode.INPUT_TOO_LONG.value,
        JobErrorCode.MODEL_UNAVAILABLE.value,
        JobErrorCode.MODEL_TIMEOUT.value,
    ):
        return str(exc) or type(exc).__name__
    return f"Внутренняя ошибка выполнения: {type(exc).__name__}"


__all__ = [
    "EnqueueOutcome",
    "IdempotencyConflict",
    "JobManager",
    "PendingJob",
    "SimulatedCrash",
    "error_code_for",
    "task_result",
]
