"""Ограниченный исполнитель этапа Б: 20 заданий, очередь, отмена, тайм-аут."""

from __future__ import annotations

import asyncio
import contextlib
import threading

import pytest
from lab3b_helpers import (
    BlockingAnalyzer,
    FailingAnalyzer,
    GateAnalyzer,
    await_status,
    make_runtime_with_config,
    one_submission_raw,
    submission_variant,
)

from school_lab.executor import ExecutionConfig
from school_lab.jobs import JobErrorCode, JobStatus
from school_lab.parser import parse_submission
from school_lab.registry import AnalyzerRegistry


def _submission(student_id: str | None = None):  # type: ignore[no-untyped-def]
    raw = one_submission_raw()
    if student_id is not None:
        raw["student_id"] = student_id
    return parse_submission(raw)


def _submit_variant(runtime, index: int, analyzer: str, key: str):  # type: ignore[no-untyped-def]
    """Новая линия анализа: своя сдача и свой job."""
    submission = parse_submission(submission_variant(index))
    runtime.repository.add(submission)
    context = runtime.service._context(runtime.service.assignments[submission.assignment_id])
    return runtime.manager.submit_idempotent(
        submission, context, analyzer, idempotency_key=key
    ).job


def _registry(*analyzers) -> AnalyzerRegistry:  # type: ignore[no-untyped-def]
    registry = AnalyzerRegistry()
    for analyzer in analyzers:
        name = analyzer.analyzer_id
        registry.register(name, lambda a=analyzer: a)
    return registry


def test_twenty_jobs_respect_concurrency_limit(tmp_path) -> None:
    gate = GateAnalyzer(parties=3)
    runtime = make_runtime_with_config(
        tmp_path,
        config=ExecutionConfig(concurrency_limit=3, queue_limit=32, timeout_s=10),
        registry=_registry(gate),
    )
    submission = _submission()
    runtime.repository.add(submission)
    runtime.service._context(runtime.service.assignments[submission.assignment_id])

    jobs = [_submit_variant(runtime, index, "gate", f"twenty-{index}") for index in range(20)]

    async def scenario() -> None:
        runner = asyncio.create_task(runtime.manager.run_forever())
        deadline = asyncio.get_running_loop().time() + 30
        while asyncio.get_running_loop().time() < deadline:
            if runtime.store.counts()["succeeded"] == 20:
                break
            await asyncio.sleep(0.005)
        runner.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await runner

    asyncio.run(scenario())

    statuses = [runtime.store.get(job.job_id).status for job in jobs]
    assert all(status is JobStatus.SUCCEEDED for status in statuses)
    assert gate.calls == 20
    assert gate.max_active == 3
    assert runtime.store.counts()["succeeded"] == 20
    runtime.store.close()


def test_queue_limit_rejects_with_429_and_keeps_submission(tmp_path) -> None:
    from school_lab.lab3_auth import Principal
    from school_lab.lab3_service import ApiError

    runtime = make_runtime_with_config(
        tmp_path,
        config=ExecutionConfig(concurrency_limit=1, queue_limit=2),
        registry=_registry(GateAnalyzer(parties=1)),
    )
    submission = _submission()
    principal = Principal(user_id="u1", role="student", student_id=submission.student_id)
    runtime.repository.add(submission)

    for index, key in enumerate(("overflow-1", "overflow-2")):
        variant = parse_submission(submission_variant(index))
        runtime.repository.add(variant)
        runtime.service.start_analysis(
            variant.submission_id,
            analyzer_id="gate",
            idempotency_key=key,
            principal=principal,
        )
    third = parse_submission(submission_variant(2))
    runtime.repository.add(third)
    with pytest.raises(ApiError) as error:
        runtime.service.start_analysis(
            third.submission_id,
            analyzer_id="gate",
            idempotency_key="overflow-3",
            principal=principal,
        )

    assert error.value.status == 429
    assert error.value.code == "queue_full"
    assert runtime.repository.get(third.submission_id) == third
    assert runtime.store.counts()["queued"] == 2
    runtime.store.close()


def test_timeout_marks_job_timed_out(tmp_path) -> None:
    blocker = BlockingAnalyzer()
    runtime = make_runtime_with_config(
        tmp_path,
        config=ExecutionConfig(concurrency_limit=1, queue_limit=4, timeout_s=0.05),
        registry=_registry(blocker),
    )
    submission = _submission()
    runtime.repository.add(submission)
    context = runtime.service._context(runtime.service.assignments[submission.assignment_id])
    job = runtime.manager.submit_idempotent(
        submission, context, "blocking", idempotency_key="timeout-1"
    ).job

    async def scenario() -> None:
        runner = asyncio.create_task(runtime.manager.run_forever())
        await await_status(runtime.store, job.job_id, (JobStatus.TIMED_OUT,), timeout=10)
        runner.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await runner

    try:
        asyncio.run(scenario())
    finally:
        blocker.release.set()

    finished = runtime.store.get(job.job_id)
    assert finished.status is JobStatus.TIMED_OUT
    assert finished.error_code == JobErrorCode.JOB_TIMEOUT.value
    assert runtime.store.report(job.job_id) is None
    runtime.store.close()


def test_adapter_error_marks_job_failed(tmp_path) -> None:
    runtime = make_runtime_with_config(
        tmp_path,
        config=ExecutionConfig(concurrency_limit=1, queue_limit=4),
        registry=_registry(FailingAnalyzer()),
    )
    submission = _submission()
    runtime.repository.add(submission)
    context = runtime.service._context(runtime.service.assignments[submission.assignment_id])
    job = runtime.manager.submit_idempotent(
        submission, context, "failing", idempotency_key="fail-1"
    ).job

    async def scenario() -> None:
        runner = asyncio.create_task(runtime.manager.run_forever())
        await await_status(runtime.store, job.job_id, (JobStatus.FAILED,), timeout=10)
        runner.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await runner

    asyncio.run(scenario())

    failed = runtime.store.get(job.job_id)
    assert failed.status is JobStatus.FAILED
    assert failed.error_code == JobErrorCode.ANALYSIS_ERROR.value
    assert runtime.store.report(job.job_id) is None
    runtime.store.close()


def test_cancel_during_execution(tmp_path) -> None:
    blocker = BlockingAnalyzer()
    runtime = make_runtime_with_config(
        tmp_path,
        config=ExecutionConfig(concurrency_limit=1, queue_limit=4, timeout_s=10),
        registry=_registry(blocker),
    )
    submission = _submission()
    runtime.repository.add(submission)
    principal = _student_principal(submission)
    launch = runtime.service.start_analysis(
        submission.submission_id,
        analyzer_id="blocking",
        idempotency_key="cancel-1",
        principal=principal,
    )

    async def scenario() -> None:
        runner = asyncio.create_task(runtime.manager.run_forever())
        await await_status(runtime.store, launch.job.job_id, (JobStatus.RUNNING,), timeout=10)
        runtime.service.cancel(launch.job.job_id, principal)
        await await_status(runtime.store, launch.job.job_id, (JobStatus.CANCELLED,), timeout=10)
        runner.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await runner

    try:
        asyncio.run(scenario())
    finally:
        blocker.release.set()

    cancelled = runtime.store.get(launch.job.job_id)
    assert cancelled.status is JobStatus.CANCELLED
    assert cancelled.error_code == JobErrorCode.CANCELLED.value
    runtime.store.close()


def test_cancel_queued_job_immediately(tmp_path) -> None:
    blocker = BlockingAnalyzer()
    runtime = make_runtime_with_config(
        tmp_path,
        config=ExecutionConfig(concurrency_limit=1, queue_limit=4, timeout_s=10),
        registry=_registry(blocker),
    )
    submission = _submission()
    runtime.repository.add(submission)
    principal = _student_principal(submission)
    other = parse_submission(submission_variant(1))
    runtime.repository.add(other)
    first = runtime.service.start_analysis(
        submission.submission_id,
        analyzer_id="blocking",
        idempotency_key="queued-1",
        principal=principal,
    )
    second = runtime.service.start_analysis(
        other.submission_id,
        analyzer_id="blocking",
        idempotency_key="queued-2",
        principal=principal,
    )

    result = runtime.service.cancel(second.job.job_id, principal)

    assert result["status"] == "cancelled"
    assert runtime.store.get(second.job.job_id).status is JobStatus.CANCELLED
    assert runtime.store.get(first.job.job_id).status is JobStatus.QUEUED
    blocker.release.set()
    runtime.store.close()


def test_terminal_job_cannot_be_cancelled(tmp_path) -> None:
    from school_lab.lab3_service import ApiError

    runtime = make_runtime_with_config(
        tmp_path,
        config=ExecutionConfig(concurrency_limit=1, queue_limit=4),
        registry=_registry(FailingAnalyzer()),
    )
    submission = _submission()
    runtime.repository.add(submission)
    principal = _student_principal(submission)
    launch = runtime.service.start_analysis(
        submission.submission_id,
        analyzer_id="failing",
        idempotency_key="terminal-1",
        principal=principal,
    )

    async def scenario() -> None:
        runner = asyncio.create_task(runtime.manager.run_forever())
        await await_status(runtime.store, launch.job.job_id, (JobStatus.FAILED,), timeout=10)
        runner.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await runner

    asyncio.run(scenario())
    with pytest.raises(ApiError) as error:
        runtime.service.cancel(launch.job.job_id, principal)
    assert error.value.status == 409
    assert error.value.code == "job_not_cancellable"
    runtime.store.close()


def test_no_jobs_left_in_flight_after_runner_stop(tmp_path) -> None:
    gate = GateAnalyzer(parties=1)
    runtime = make_runtime_with_config(
        tmp_path,
        config=ExecutionConfig(concurrency_limit=2, queue_limit=8),
        registry=_registry(gate),
    )
    submission = _submission()
    runtime.repository.add(submission)
    jobs = [_submit_variant(runtime, index, "gate", f"stop-{index}") for index in range(4)]

    async def scenario() -> None:
        runner = asyncio.create_task(runtime.manager.run_forever())
        deadline = asyncio.get_running_loop().time() + 15
        while asyncio.get_running_loop().time() < deadline:
            if runtime.store.counts()["succeeded"] == 4:
                break
            await asyncio.sleep(0.005)
        assert runtime.store.counts()["succeeded"] == 4
        runner.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await runner

    asyncio.run(scenario())
    statuses = {runtime.store.get(job.job_id).status for job in jobs}
    assert statuses == {JobStatus.SUCCEEDED}
    assert runtime.store.counts()["queued"] == 0
    assert runtime.store.counts()["running"] == 0
    runtime.store.close()


def test_cancel_all_pending_marks_queued(tmp_path) -> None:
    gate = GateAnalyzer(parties=1)
    runtime = make_runtime_with_config(
        tmp_path,
        config=ExecutionConfig(concurrency_limit=1, queue_limit=8),
        registry=_registry(gate),
    )
    submission = _submission()
    runtime.repository.add(submission)
    runtime.service._context(runtime.service.assignments[submission.assignment_id])
    _submit_variant(runtime, 1, "gate", "all-1")
    _submit_variant(runtime, 2, "gate", "all-2")

    assert runtime.manager.cancel_pending() == 2
    assert runtime.store.counts()["queued"] == 0
    assert runtime.store.counts()["cancelled"] == 2
    runtime.store.close()


def _student_principal(submission):  # type: ignore[no-untyped-def]
    from school_lab.lab3_auth import Principal

    return Principal(user_id="u1", role="student", student_id=submission.student_id)


_ = threading
