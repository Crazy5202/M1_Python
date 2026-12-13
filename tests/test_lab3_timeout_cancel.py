from __future__ import annotations

import asyncio
import threading

import pytest
from lab3_helpers import SlowAnalyzer

from school_lab.analysis import AnalysisContext
from school_lab.executor import ExecutionConfig
from school_lab.job_manager import JobManager
from school_lab.jobs import JobErrorCode, JobStatus
from school_lab.registry import AnalyzerRegistry


def _manager(config: ExecutionConfig, analyzer: SlowAnalyzer) -> JobManager:
    registry = AnalyzerRegistry()
    registry.register("slow", lambda: analyzer)
    return JobManager(config=config, registry=registry)


def _context(assignment) -> AnalysisContext:
    return AnalysisContext(assignment=assignment)


def _variants(submission, count: int):  # type: ignore[no-untyped-def]
    from dataclasses import replace

    return [
        replace(submission, submission_id=f"{submission.submission_id}-{index}")
        for index in range(count)
    ]


def test_timeout_marks_job_timed_out(submission, assignment) -> None:
    release = threading.Event()
    analyzer = SlowAnalyzer(delay=1.0, hang_event=release)
    config = ExecutionConfig(concurrency_limit=2, queue_limit=4, timeout_s=0.1)
    manager = _manager(config, analyzer)

    job = manager.submit(submission, _context(assignment), "slow")
    try:
        outcomes = asyncio.run(manager.run_pending())
    finally:
        release.set()
        manager.shutdown()

    assert outcomes[0].job.status is JobStatus.TIMED_OUT
    assert outcomes[0].job.error_code == JobErrorCode.JOB_TIMEOUT.value
    assert outcomes[0].report is None
    assert manager.job(job.job_id).finished_at is not None


def test_timeout_does_not_stop_other_jobs(submission, assignment) -> None:
    release = threading.Event()
    slow = SlowAnalyzer(delay=0.5, hang_event=release)
    fast = SlowAnalyzer(delay=0.0, analyzer_id="fast")
    registry = AnalyzerRegistry()
    registry.register("slow", lambda: slow)
    registry.register("fast", lambda: fast)
    config = ExecutionConfig(concurrency_limit=2, queue_limit=8, timeout_s=0.2)
    manager = JobManager(config=config, registry=registry)

    context = _context(assignment)
    slow_job = manager.submit(submission, context, "slow")
    fast_job = manager.submit(submission, context, "fast")
    try:
        outcomes = asyncio.run(manager.run_pending())
    finally:
        release.set()
        manager.shutdown()

    by_id = {outcome.job.job_id: outcome for outcome in outcomes}
    assert by_id[slow_job.job_id].job.status is JobStatus.TIMED_OUT
    assert by_id[fast_job.job_id].job.status is JobStatus.SUCCEEDED
    assert by_id[fast_job.job_id].report is not None


def test_cancel_before_start(submission, assignment) -> None:
    analyzer = SlowAnalyzer(delay=0.0)
    config = ExecutionConfig(concurrency_limit=1, queue_limit=4, timeout_s=5)
    manager = _manager(config, analyzer)

    job = manager.submit(submission, _context(assignment), "slow")
    assert manager.cancel(job.job_id) is True

    assert manager.job(job.job_id).status is JobStatus.CANCELLED
    assert manager.pending_count == 0
    assert asyncio.run(manager.run_pending()) == ()
    manager.shutdown()


def test_cancel_during_execution_marks_cancelled(submission, assignment) -> None:
    release = threading.Event()
    analyzer = SlowAnalyzer(delay=1.0, hang_event=release)
    config = ExecutionConfig(concurrency_limit=1, queue_limit=4, timeout_s=5)
    manager = _manager(config, analyzer)
    job = manager.submit(submission, _context(assignment), "slow")

    async def scenario() -> tuple[object, ...]:
        task = asyncio.create_task(manager.run_pending())
        while manager.job(job.job_id).status is not JobStatus.RUNNING:
            await asyncio.sleep(0.01)
        assert manager.cancel(job.job_id) is True
        return await asyncio.wait_for(task, timeout=5)

    try:
        result = asyncio.run(scenario())
    finally:
        release.set()
        manager.shutdown()

    assert len(result) == 1
    assert manager.job(job.job_id).status is JobStatus.CANCELLED
    assert manager.job(job.job_id).error_code == JobErrorCode.CANCELLED.value


def test_cancelled_error_is_not_swallowed_by_manager(submission, assignment) -> None:
    release = threading.Event()
    analyzer = SlowAnalyzer(delay=1.0, hang_event=release)
    config = ExecutionConfig(concurrency_limit=1, queue_limit=4, timeout_s=5)
    manager = _manager(config, analyzer)
    manager.submit(submission, _context(assignment), "slow")

    async def scenario() -> None:
        outer = asyncio.create_task(manager.run_pending())
        await asyncio.sleep(0.05)
        outer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await outer

    try:
        asyncio.run(scenario())
    finally:
        release.set()
        manager.shutdown()


def test_shutdown_leaves_no_running_jobs(submission, assignment) -> None:
    analyzer = SlowAnalyzer(delay=0.0)
    config = ExecutionConfig(concurrency_limit=2, queue_limit=8, timeout_s=5)
    manager = _manager(config, analyzer)

    for item in _variants(submission, 4):
        manager.submit(item, _context(assignment), "slow")

    asyncio.run(manager.run_pending())
    manager.shutdown()

    assert all(job.status is JobStatus.SUCCEEDED for job in manager.snapshot())
    assert manager.pending_count == 0
    assert manager._executor is None


def test_shutdown_cancels_pending_jobs(submission, assignment) -> None:
    analyzer = SlowAnalyzer(delay=0.0)
    config = ExecutionConfig(concurrency_limit=1, queue_limit=4, timeout_s=5)
    manager = _manager(config, analyzer)
    first, second = _variants(submission, 2)
    manager.submit(first, _context(assignment), "slow")
    manager.submit(second, _context(assignment), "slow")

    manager.shutdown()

    statuses = [job.status for job in manager.snapshot()]
    assert statuses == [JobStatus.CANCELLED, JobStatus.CANCELLED]
