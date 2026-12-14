"""Повторы в менеджере: transient повторяются, permanent — нет, история цела."""

from __future__ import annotations

import asyncio

import pytest
from lab3b_helpers import make_runtime_with_config, one_submission_raw
from lab4_helpers import OkAnalyzer, PermanentAnalyzer, TransientAnalyzer

from school_lab.analysis import AnalysisContext
from school_lab.executor import ExecutionConfig
from school_lab.jobs import JobErrorCode, JobStatus
from school_lab.parser import parse_submission
from school_lab.registry import AnalyzerRegistry


def _runtime(tmp_path, *analyzers, **overrides):  # type: ignore[no-untyped-def]
    registry = AnalyzerRegistry()
    for analyzer in analyzers:
        registry.register(analyzer.analyzer_id, lambda a=analyzer: a)
    config = ExecutionConfig(
        concurrency_limit=1,
        queue_limit=8,
        backoff_base_s=0.0,
        jitter_ratio=0.0,
        retry_seed=1,
        **overrides,
    )
    return make_runtime_with_config(tmp_path, config=config, registry=registry)


def _submit(runtime, raw=None):  # type: ignore[no-untyped-def]
    submission = parse_submission(raw or one_submission_raw())
    runtime.repository.add(submission)
    context = AnalysisContext(assignment=runtime.service.assignments[submission.assignment_id])
    return submission, context


def test_transient_failure_is_retried_until_success(tmp_path) -> None:
    analyzer = TransientAnalyzer(failures=2)
    runtime = _runtime(tmp_path, analyzer)
    submission, context = _submit(runtime)
    job = runtime.manager.submit(submission, context, "transient")

    outcomes = asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    assert len(outcomes) == 1
    final = outcomes[0].job
    assert final.job_id == job.job_id
    assert final.status is JobStatus.SUCCEEDED
    assert final.attempt_no == 3
    assert analyzer.calls == 3
    attempts = [attempt.status for attempt in outcomes[0].attempts]
    assert attempts == [JobStatus.FAILED, JobStatus.FAILED, JobStatus.SUCCEEDED]


def test_permanent_failure_is_not_retried(tmp_path) -> None:
    analyzer = PermanentAnalyzer()
    runtime = _runtime(tmp_path, analyzer)
    submission, context = _submit(runtime)
    runtime.manager.submit(submission, context, "permanent")

    outcomes = asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    final = outcomes[0].job
    assert final.status is JobStatus.FAILED
    assert final.error_code == JobErrorCode.INVALID_MODEL_RESPONSE.value
    assert analyzer.calls == 1
    assert len(outcomes[0].attempts) == 1


def test_retries_stop_at_max_attempts(tmp_path) -> None:
    analyzer = TransientAnalyzer(failures=10)
    runtime = _runtime(tmp_path, analyzer, max_attempts=3)
    submission, context = _submit(runtime)
    runtime.manager.submit(submission, context, "transient")

    outcomes = asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    assert analyzer.calls == 3
    assert len(outcomes[0].attempts) == 3
    assert outcomes[0].job.status is JobStatus.FAILED
    # Повторяемый код исчерпал бюджет: итоговый код задания — retry_exhausted,
    # а фактическая причина остаётся в истории попыток.
    assert outcomes[0].job.error_code == JobErrorCode.RETRY_EXHAUSTED.value
    assert outcomes[0].attempts[-1].error_code == JobErrorCode.RETRY_EXHAUSTED.value
    assert outcomes[0].attempts[0].error_code == JobErrorCode.MODEL_UNAVAILABLE.value


def test_retry_exhausted_keeps_diagnostic_reports(tmp_path) -> None:
    analyzer = TransientAnalyzer(failures=10)
    runtime = _runtime(tmp_path, analyzer, max_attempts=2)
    submission, context = _submit(runtime)
    job = runtime.manager.submit(submission, context, "transient")

    asyncio.run(runtime.manager.run_pending())
    attempts = runtime.store.attempts(job.job_id)
    reports = [runtime.store.report_for_attempt(attempt.attempt_id) for attempt in attempts]
    summary = runtime.store.summary()
    runtime.store.close()

    assert all(report is not None for report in reports)
    assert all(report.review_required for report in reports if report is not None)
    assert runtime_canonical_reports(tmp_path) is None  # no canonical report
    assert summary["retries"] == 1
    assert summary["by_status"]["failed"] == 1
    # Фактическая причина последней попытки видна в её диагностическом отчёте,
    # а исчерпание бюджета отмечено флагом и итоговым кодом задания.
    last = reports[-1]
    assert last is not None
    provenance = last.provenance or {}
    assert provenance.get("processing_error") == JobErrorCode.MODEL_UNAVAILABLE.value
    assert provenance.get("retry_exhausted") is True
    assert summary["failed_by_code"][JobErrorCode.RETRY_EXHAUSTED.value] == 1
    assert summary["failed_by_code"][JobErrorCode.MODEL_UNAVAILABLE.value] == 1


def runtime_canonical_reports(tmp_path):  # type: ignore[no-untyped-def]
    from school_lab.sqlite_store import SqliteDatabase

    database = SqliteDatabase(tmp_path / "app.db")
    try:
        row = database.connection.execute(
            "SELECT COUNT(*) FROM reports WHERE is_canonical = 1"
        ).fetchone()
        return None if row[0] == 0 else row[0]
    finally:
        database.close()


def test_job_timeout_is_not_retried_by_default(tmp_path) -> None:
    from lab4_helpers import TimeoutAnalyzer

    analyzer = TimeoutAnalyzer()
    runtime = _runtime(tmp_path, analyzer)
    submission, context = _submit(runtime)
    runtime.manager.submit(submission, context, "timeout")

    outcomes = asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    assert len(outcomes[0].attempts) == 1
    assert outcomes[0].job.error_code == JobErrorCode.JOB_TIMEOUT.value


def test_job_timeout_is_retried_when_enabled(tmp_path) -> None:
    from lab4_helpers import TimeoutAnalyzer

    analyzer = TimeoutAnalyzer()
    runtime = _runtime(tmp_path, analyzer, retry_job_timeout=True, max_attempts=2)
    submission, context = _submit(runtime)
    runtime.manager.submit(submission, context, "timeout")

    outcomes = asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    assert len(outcomes[0].attempts) == 2


def test_retry_scheduled_in_store_is_idempotent_for_line(tmp_path) -> None:
    analyzer = OkAnalyzer()
    runtime = _runtime(tmp_path, analyzer)
    submission, context = _submit(runtime)
    job = runtime.manager.submit(submission, context, "ok")

    second = runtime.manager.submit(submission, context, "ok")
    runtime.store.close()

    assert second.job_id == job.job_id
    assert second.attempt_no == 1


@pytest.mark.parametrize("attempts", [1, 2, 3])
def test_attempt_numbers_are_contiguous(tmp_path, attempts: int) -> None:
    analyzer = TransientAnalyzer(failures=attempts - 1)
    runtime = _runtime(tmp_path, analyzer, max_attempts=attempts)
    submission, context = _submit(runtime)
    job = runtime.manager.submit(submission, context, "transient")

    asyncio.run(runtime.manager.run_pending())
    numbers = [attempt.attempt_no for attempt in runtime.store.attempts(job.job_id)]
    runtime.store.close()

    assert numbers == list(range(1, attempts + 1))
