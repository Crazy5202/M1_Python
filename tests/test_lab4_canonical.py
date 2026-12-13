"""Один канонический отчёт на линию анализа; идемпотентная запись и конкуренция."""

from __future__ import annotations

import asyncio
import sqlite3
import threading

import pytest
from lab3b_helpers import make_runtime_with_config, one_submission_raw
from lab4_helpers import OkAnalyzer, TransientAnalyzer

from school_lab.analysis import AnalysisContext
from school_lab.executor import ExecutionConfig
from school_lab.jobs import JobStatus
from school_lab.parser import parse_submission
from school_lab.registry import AnalyzerRegistry


def _runtime(tmp_path, *analyzers, **overrides):  # type: ignore[no-untyped-def]
    registry = AnalyzerRegistry()
    for analyzer in analyzers:
        registry.register(analyzer.analyzer_id, lambda a=analyzer: a)
    config = ExecutionConfig(
        concurrency_limit=2,
        queue_limit=8,
        backoff_base_s=0.0,
        jitter_ratio=0.0,
        retry_seed=1,
        **overrides,
    )
    return make_runtime_with_config(tmp_path, config=config, registry=registry)


def _prepare(runtime, raw=None):  # type: ignore[no-untyped-def]
    submission = parse_submission(raw or one_submission_raw())
    runtime.repository.add(submission)
    context = AnalysisContext(assignment=runtime.service.assignments[submission.assignment_id])
    return submission, context


def _canonical_count(runtime) -> int:
    return int(
        runtime.database.connection.execute(
            "SELECT COUNT(*) FROM reports WHERE is_canonical = 1"
        ).fetchone()[0]
    )


def test_successful_run_writes_one_canonical_report(tmp_path) -> None:
    runtime = _runtime(tmp_path, OkAnalyzer())
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "ok")

    asyncio.run(runtime.manager.run_pending())
    assert _canonical_count(runtime) == 1
    assert runtime.store.report(job.job_id) is not None
    runtime.store.close()


def test_repeat_save_report_is_idempotent(tmp_path) -> None:
    runtime = _runtime(tmp_path, OkAnalyzer())
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())

    attempt = runtime.store.get(job.job_id).attempt_id
    assert attempt is not None
    report = runtime.store.report(job.job_id)
    assert report is not None

    again = runtime.store.save_report(attempt, report, canonical=True)
    confirmed = runtime.store.confirm_attempt(attempt)

    assert again == report
    assert confirmed.status is JobStatus.SUCCEEDED
    assert _canonical_count(runtime) == 1
    runtime.store.close()


def test_canonical_index_rejects_second_report_for_line(tmp_path) -> None:
    runtime = _runtime(tmp_path, OkAnalyzer())
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())

    attempt = runtime.store.get(job.job_id).attempt_id
    assert attempt is not None
    report = runtime.store.report(job.job_id)
    assert report is not None

    # Второй канонический отчёт для той же линии отклоняется индексом БД.
    with pytest.raises(sqlite3.IntegrityError):
        runtime.database.connection.execute(
            """
            INSERT INTO reports(
                report_id, job_id, attempt_id, submission_id, content_json,
                analyzer_id, analyzer_version, config_version, config_hash,
                is_canonical, created_at
            ) VALUES ('dup', ?, ?, ?, '{}', ?, ?, 'v', ?, 1, 'now')
            """,
            (
                job.job_id,
                attempt,
                report.submission_id,
                report.analyzer_id,
                report.analyzer_version,
                report.config_hash,
            ),
        )
    runtime.store.close()


def test_failed_attempts_keep_diagnostic_non_canonical_reports(tmp_path) -> None:
    analyzer = TransientAnalyzer(failures=2)
    runtime = _runtime(tmp_path, analyzer, max_attempts=3)
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "transient")

    asyncio.run(runtime.manager.run_pending())
    attempts = runtime.store.attempts(job.job_id)
    statuses = [attempt.status for attempt in attempts]
    diagnostics = [
        runtime.store.report_for_attempt(attempt.attempt_id) for attempt in attempts[:-1]
    ]
    runtime.store.close()

    assert statuses == [JobStatus.FAILED, JobStatus.FAILED, JobStatus.SUCCEEDED]
    assert all(report is not None for report in diagnostics)
    assert all(report.review_required for report in diagnostics if report is not None)


def test_concurrent_recovery_creates_no_duplicate_report(tmp_path) -> None:
    runtime = _runtime(tmp_path, OkAnalyzer())
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())

    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def worker() -> None:
        try:
            barrier.wait(timeout=5)
            runtime.store.recover()
        except BaseException as exc:  # noqa: BLE001 - тест собирает ошибки
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert errors == []
    assert _canonical_count(runtime) == 1
    assert runtime.store.counts()["succeeded"] == 1
    assert runtime.store.get(job.job_id).status is JobStatus.SUCCEEDED
    runtime.store.close()


def test_second_submission_gets_own_canonical_report(tmp_path) -> None:
    runtime = _runtime(tmp_path, OkAnalyzer())
    first, context = _prepare(runtime)
    second, _ = _prepare(runtime, {**one_submission_raw(), "submission_id": "sub-002"})
    runtime.manager.submit(first, context, "ok")
    runtime.manager.submit(second, context, "ok")

    asyncio.run(runtime.manager.run_pending())

    assert _canonical_count(runtime) == 2
    assert runtime.store.counts()["succeeded"] == 2
    runtime.store.close()


def test_report_content_is_immutable(tmp_path) -> None:
    runtime = _runtime(tmp_path, OkAnalyzer())
    submission, context = _prepare(runtime)
    runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())

    with pytest.raises(sqlite3.IntegrityError, match="report is immutable"):
        runtime.database.connection.execute("UPDATE reports SET content_json = '{}'")
    runtime.store.close()


def test_events_keep_attempt_numbers(tmp_path) -> None:
    analyzer = TransientAnalyzer(failures=1)
    runtime = _runtime(tmp_path, analyzer)
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "transient")

    asyncio.run(runtime.manager.run_pending())
    events = runtime.store.events(job.job_id)
    runtime.store.close()

    assert [event["to_status"] for event in events] == [
        "queued",
        "running",
        "failed",
        "queued",
        "running",
        "succeeded",
    ]
    assert [event["attempt_no"] for event in events] == [1, 1, 1, 2, 2, 2]
