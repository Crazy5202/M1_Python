from __future__ import annotations

import asyncio
import time

import pytest
from lab3_helpers import SlowAnalyzer

from school_lab.analysis import AnalysisContext
from school_lab.executor import ExecutionConfig, Executor
from school_lab.job_manager import JobManager
from school_lab.jobs import JobStatus
from school_lab.registry import AnalyzerRegistry


def _context(assignment) -> AnalysisContext:
    return AnalysisContext(assignment=assignment)


def test_thread_executor_runs_real_registry(submission, assignment, application_registry) -> None:
    executor = Executor(ExecutionConfig(concurrency_limit=2), registry=application_registry)

    async def scenario():
        return await executor.run("length", submission, _context(assignment))

    try:
        report = asyncio.run(scenario())
    finally:
        executor.shutdown()

    assert report.analyzer_id == "length"


def test_process_executor_runs_real_registry(submission, assignment) -> None:
    executor = Executor(ExecutionConfig(executor="process", concurrency_limit=1))

    async def scenario():
        return await executor.run("length", submission, _context(assignment))

    try:
        report = asyncio.run(scenario())
    finally:
        executor.shutdown()

    assert report.analyzer_id == "length"
    assert report.submission_id == submission.submission_id


def test_thread_and_process_produce_same_findings(
    submission, assignment, application_registry
) -> None:
    context = _context(assignment)

    reports = []
    for name in ("thread", "process"):
        executor = Executor(
            ExecutionConfig(executor=name, concurrency_limit=1), registry=application_registry
        )
        try:
            reports.append(asyncio.run(executor.run("template", submission, context)))
        finally:
            executor.shutdown()

    assert [finding.kind for finding in reports[0].findings] == [
        finding.kind for finding in reports[1].findings
    ]
    assert [evidence.field for evidence in reports[0].findings[0].evidence] == [
        evidence.field for evidence in reports[1].findings[0].evidence
    ]


def test_event_loop_is_not_blocked_by_cpu_analysis(submission, assignment) -> None:
    class BusyAnalyzer(SlowAnalyzer):
        analyzer_id = "busy"

        def analyze(self, submission, context):  # type: ignore[no-untyped-def]
            deadline = time.perf_counter() + 0.2
            while time.perf_counter() < deadline:
                pass
            return super().analyze(submission, context)

    registry = AnalyzerRegistry()
    registry.register("busy", lambda: BusyAnalyzer(analyzer_id="busy"))
    config = ExecutionConfig(concurrency_limit=1, queue_limit=2, timeout_s=5)
    manager = JobManager(config=config, registry=registry)

    async def scenario() -> tuple[float, int]:
        ticks = 0
        max_gap = 0.0
        last = time.perf_counter()

        async def ticker() -> None:
            nonlocal ticks, max_gap, last
            while True:
                await asyncio.sleep(0.01)
                now = time.perf_counter()
                max_gap = max(max_gap, now - last)
                last = now
                ticks += 1

        tick_task = asyncio.create_task(ticker())
        manager.submit(submission, _context(assignment), "busy")
        outcomes = await manager.run_pending()
        tick_task.cancel()
        await asyncio.gather(tick_task, return_exceptions=True)
        return max_gap, sum(1 for outcome in outcomes if outcome.job.status is JobStatus.SUCCEEDED)

    try:
        max_gap, succeeded = asyncio.run(scenario())
    finally:
        manager.shutdown()

    assert succeeded == 1
    assert max_gap < 0.15, f"event loop блокировался на {max_gap:.3f} с"


def test_executor_requires_registry_for_threads(submission, assignment) -> None:
    executor = Executor(ExecutionConfig())

    with pytest.raises(ValueError, match="реестр"):
        asyncio.run(executor.run("length", submission, _context(assignment)))
    executor.shutdown()


@pytest.fixture
def application_registry():
    from school_lab.application import build_registry

    return build_registry()
