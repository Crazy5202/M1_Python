from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from lab3_helpers import Probe, SlowAnalyzer

from school_lab.analysis import AnalysisContext
from school_lab.executor import ExecutionConfig
from school_lab.job_manager import JobManager
from school_lab.jobs import JobErrorCode, JobQueueFull, JobStatus
from school_lab.registry import AnalyzerRegistry


def _registry(analyzer: SlowAnalyzer) -> AnalyzerRegistry:
    registry = AnalyzerRegistry()
    registry.register("slow", lambda: analyzer)
    return registry


def _manager(config: ExecutionConfig, analyzer: SlowAnalyzer) -> JobManager:
    return JobManager(config=config, registry=_registry(analyzer))


def _context(assignment) -> AnalysisContext:
    return AnalysisContext(assignment=assignment)


def test_concurrency_limit_is_enforced(submission, assignment) -> None:
    probe = Probe()
    analyzer = SlowAnalyzer(delay=0.05, probe=probe)
    config = ExecutionConfig(concurrency_limit=2, queue_limit=16, timeout_s=10)
    manager = _manager(config, analyzer)

    for _ in range(6):
        manager.submit(submission, _context(assignment), "slow")

    outcomes = asyncio.run(manager.run_pending())
    manager.shutdown()

    assert all(outcome.job.status is JobStatus.SUCCEEDED for outcome in outcomes)
    assert probe.calls == 6
    assert probe.max_active <= config.concurrency_limit
    assert probe.max_active == 2


def test_queue_limit_rejects_explicitly(submission, assignment) -> None:
    analyzer = SlowAnalyzer(delay=0.0)
    config = ExecutionConfig(concurrency_limit=1, queue_limit=2, timeout_s=5)
    manager = _manager(config, analyzer)

    manager.submit(submission, _context(assignment), "slow")
    manager.submit(submission, _context(assignment), "slow")

    with pytest.raises(JobQueueFull) as error:
        manager.submit(submission, _context(assignment), "slow")

    assert error.value.code is JobErrorCode.QUEUE_FULL
    assert len(manager.rejected()) == 1
    assert len(manager.snapshot()) == 2
    assert manager.pending_count == 2


def test_rejected_submission_stays_in_repository(
    submission, assignment, repository, service
) -> None:
    service.accept_submission(submission)
    analyzer = SlowAnalyzer(delay=0.0)
    config = ExecutionConfig(concurrency_limit=1, queue_limit=1, timeout_s=5)
    manager = _manager(config, analyzer)
    context = _context(assignment)

    manager.submit(submission, context, "slow")
    with pytest.raises(JobQueueFull):
        manager.submit(submission, context, "slow")

    assert repository.get(submission.submission_id) is not None
    assert len(repository) == 1


def test_submit_many_stops_on_queue_full_with_fail_fast(submission, assignment) -> None:
    analyzer = SlowAnalyzer(delay=0.0)
    config = ExecutionConfig(concurrency_limit=1, queue_limit=1, timeout_s=5, fail_fast=True)
    manager = _manager(config, analyzer)

    with pytest.raises(JobQueueFull):
        manager.submit_many([(submission, _context(assignment))], ["slow", "slow"])

    assert manager.pending_count == 1


def test_submit_many_collects_until_limit_without_fail_fast(submission, assignment) -> None:
    analyzer = SlowAnalyzer(delay=0.0)
    config = ExecutionConfig(concurrency_limit=1, queue_limit=2, timeout_s=5)
    manager = _manager(config, analyzer)

    created = manager.submit_many([(submission, _context(assignment))], ["slow", "slow", "slow"])

    assert len(created) == 2
    assert manager.counts()["rejected"] == 1


def test_batch_configuration_is_fixed_on_jobs(submission, assignment) -> None:
    analyzer = SlowAnalyzer(delay=0.0)
    config = ExecutionConfig(concurrency_limit=1, queue_limit=8, timeout_s=5, batch_size=2)
    manager = _manager(config, analyzer)

    manager.submit_many([(submission, _context(assignment))], ["slow", "slow", "slow"])
    jobs = manager.snapshot()

    assert [job.batch_size for job in jobs] == [2, 2, 2]
    assert [job.batch_id for job in jobs] == [
        f"{submission.submission_id}:batch-0",
        f"{submission.submission_id}:batch-0",
        f"{submission.submission_id}:batch-1",
    ]


def test_execution_config_hash_is_independent_of_analysis_config() -> None:
    base = ExecutionConfig()
    changed = replace(base, concurrency_limit=8)

    assert base.config_hash() != changed.config_hash()
    assert base.to_dict()["executor"] == "thread"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"executor": "green"},
        {"concurrency_limit": 0},
        {"queue_limit": 0},
        {"timeout_s": 0},
        {"batch_size": 0},
        {"model_concurrency_limit": 0},
    ],
)
def test_execution_config_rejects_invalid_values(kwargs) -> None:
    with pytest.raises(ValueError):
        ExecutionConfig(**kwargs)


def test_counts_include_rejected_and_statuses(submission, assignment) -> None:
    analyzer = SlowAnalyzer(delay=0.0)
    config = ExecutionConfig(concurrency_limit=1, queue_limit=1, timeout_s=5)
    manager = _manager(config, analyzer)
    manager.submit(submission, _context(assignment), "slow")
    with pytest.raises(JobQueueFull):
        manager.submit(submission, _context(assignment), "slow")

    counts = manager.counts()

    assert counts["queued"] == 1
    assert counts["rejected"] == 1


def test_run_stream_handles_corpus_larger_than_queue(submission, assignment) -> None:
    probe = Probe()
    analyzer = SlowAnalyzer(delay=0.01, probe=probe)
    config = ExecutionConfig(concurrency_limit=2, queue_limit=2, timeout_s=5)
    manager = _manager(config, analyzer)
    context = _context(assignment)

    async def items():
        for _ in range(10):
            yield submission, context, "slow"

    outcomes = asyncio.run(manager.run_stream(items()))
    manager.shutdown()

    assert len(outcomes) == 10
    assert all(outcome.job.status is JobStatus.SUCCEEDED for outcome in outcomes)
    assert manager.rejected() == ()
    assert probe.max_active <= 2
    assert manager.max_in_flight <= config.concurrency_limit + config.queue_limit


def test_run_stream_stops_source_at_window_bound(submission, assignment) -> None:
    analyzer = SlowAnalyzer(delay=0.01)
    config = ExecutionConfig(concurrency_limit=1, queue_limit=2, timeout_s=5)
    manager = _manager(config, analyzer)
    context = _context(assignment)
    pulled = 0

    async def items():
        nonlocal pulled
        for _ in range(20):
            pulled += 1
            yield submission, context, "slow"

    asyncio.run(manager.run_stream(items()))
    manager.shutdown()

    assert pulled == 20
    assert manager.max_in_flight <= config.concurrency_limit + config.queue_limit


def test_run_stream_fail_fast_stops_source(submission, assignment) -> None:
    registry = AnalyzerRegistry()
    registry.register("flaky", _Flaky)
    config = ExecutionConfig(concurrency_limit=1, queue_limit=1, timeout_s=5, fail_fast=True)
    manager = JobManager(config=config, registry=registry)
    context = _context(assignment)
    pulled = 0

    async def items():
        nonlocal pulled
        for _ in range(10):
            pulled += 1
            yield submission, context, "flaky"

    with pytest.raises(RuntimeError, match="управляемый сбой"):
        asyncio.run(manager.run_stream(items()))
    manager.shutdown()

    assert pulled < 10


class _Flaky:
    analyzer_id = "flaky"
    analyzer_version = "1.0"

    def analyze(self, submission, context):  # type: ignore[no-untyped-def]
        raise RuntimeError("управляемый сбой")


def test_run_stream_source_error_cancels_active_jobs(submission, assignment) -> None:
    probe = Probe()
    analyzer = SlowAnalyzer(delay=0.3, probe=probe)
    config = ExecutionConfig(concurrency_limit=2, queue_limit=4, timeout_s=5)
    manager = _manager(config, analyzer)
    context = _context(assignment)

    async def items():
        yield submission, context, "slow"
        yield submission, context, "slow"
        raise RuntimeError("битая запись")

    with pytest.raises(RuntimeError, match="битая запись"):
        asyncio.run(manager.run_stream(items()))
    manager.shutdown()

    assert all(job.status in (JobStatus.CANCELLED, JobStatus.FAILED) for job in manager.snapshot())
    assert manager._tasks == {}
