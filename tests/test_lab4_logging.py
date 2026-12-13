"""Структурированные журналы и сводка: поля, отсутствие секретов, счётчики."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest
from lab3b_helpers import make_runtime_with_config, one_submission_raw, submission_variant
from lab4_helpers import OkAnalyzer, TransientAnalyzer

from school_lab.analysis import AnalysisContext
from school_lab.executor import ExecutionConfig
from school_lab.jobs import JobStatus
from school_lab.observability import (
    FORBIDDEN_LOG_KEYS,
    LOG_FIELDS,
    JobLogger,
    JobLogRecord,
    capture_handler,
    configure_logging,
)
from school_lab.parser import parse_submission
from school_lab.registry import AnalyzerRegistry

SECRET = "секретный-маркер"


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


def _prepare(runtime, raw=None):  # type: ignore[no-untyped-def]
    submission = parse_submission(raw or one_submission_raw())
    runtime.repository.add(submission)
    context = AnalysisContext(assignment=runtime.service.assignments[submission.assignment_id])
    return submission, context


@pytest.fixture
def logs():
    handler = capture_handler()
    logger = logging.getLogger("school_lab.jobs")
    yield handler
    logger.removeHandler(handler)


def test_log_records_only_allowlisted_fields() -> None:
    record = JobLogRecord(
        event="attempt_succeeded",
        correlation_id="corr-1",
        job_id="job-1",
        attempt_no=2,
        status="succeeded",
        duration_ms=12,
        analyzer_version="1.0",
    )
    payload = json.loads(record.message())

    assert set(payload) <= set(LOG_FIELDS) | {"ts"}
    assert FORBIDDEN_LOG_KEYS.isdisjoint(payload)
    assert payload["correlation_id"] == "corr-1"
    assert payload["attempt_no"] == 2


def test_successful_attempt_logs_required_fields(tmp_path, logs) -> None:
    runtime = _runtime(tmp_path, OkAnalyzer())
    submission, context = _prepare(runtime)
    runtime.manager.submit(submission, context, "ok", correlation_id="corr-42")

    asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    succeeded = [item for item in logs.records if item.get("event") == "attempt_succeeded"]
    assert succeeded
    record = succeeded[-1]
    assert record["correlation_id"] == "corr-42"
    assert record["job_id"]
    assert record["attempt_no"] == 1
    assert record["status"] == "succeeded"
    assert isinstance(record["duration_ms"], int)
    assert record["analyzer_version"] == "1.0"


def test_failure_logs_error_code(tmp_path, logs) -> None:
    analyzer = TransientAnalyzer(failures=10)
    runtime = _runtime(tmp_path, analyzer, max_attempts=2)
    submission, context = _prepare(runtime)
    runtime.manager.submit(submission, context, "transient")

    asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    failures = [item for item in logs.records if item.get("event") == "attempt_failed"]
    assert len(failures) == 2
    assert all(item["error_code"] == "model_unavailable" for item in failures)
    retries = [item for item in logs.records if item.get("event") == "retry_scheduled"]
    assert len(retries) == 1


def test_logs_contain_no_submission_code_or_secrets(tmp_path, logs) -> None:
    runtime = _runtime(tmp_path, OkAnalyzer())
    submission, context = _prepare(runtime)
    runtime.manager.submit(submission, context, "ok")

    asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    dumped = json.dumps(logs.records, ensure_ascii=False)
    assert SECRET not in dumped
    assert submission.code not in dumped
    assert submission.text not in dumped
    for record in logs.records:
        assert FORBIDDEN_LOG_KEYS.isdisjoint(record)


def test_configure_logging_writes_json_lines(tmp_path) -> None:
    path = tmp_path / "jobs.log"
    configure_logging(log_file=path)
    JobLogger().emit(JobLogRecord(event="attempt_started", job_id="job-1", status="running"))
    logging.getLogger("school_lab.jobs").handlers.clear()

    [line] = path.read_text(encoding="utf-8").strip().splitlines()
    payload = json.loads(line)
    assert payload["event"] == "attempt_started"
    assert payload["job_id"] == "job-1"


def test_summary_counts_statuses_time_and_retries(tmp_path) -> None:
    analyzer = TransientAnalyzer(failures=1)
    runtime = _runtime(tmp_path, analyzer, max_attempts=3)
    first, context = _prepare(runtime)
    second, _ = _prepare(runtime, submission_variant(1))
    runtime.manager.submit(first, context, "transient")
    runtime.manager.submit(second, context, "transient")

    asyncio.run(runtime.manager.run_pending())
    summary = runtime.store.summary()
    runtime.store.close()

    assert summary["total_jobs"] == 2
    # Один общий анализатор: первый вызов сбоит, значит у первого задания
    # две попытки, у второго — одна.
    assert summary["total_attempts"] == 3
    assert summary["retries"] == 1
    assert summary["by_status"]["succeeded"] == 2
    assert summary["total_duration_ms"] >= 0
    assert summary["avg_duration_ms"] >= 0
    assert summary["failed_by_code"]["model_unavailable"] == 1


def test_in_memory_store_has_summary(tmp_path) -> None:
    from school_lab.job_manager import JobManager
    from school_lab.job_store import InMemoryJobStore

    registry = AnalyzerRegistry()
    registry.register("ok", OkAnalyzer)
    manager = JobManager(
        config=ExecutionConfig(backoff_base_s=0.0, jitter_ratio=0.0),
        registry=registry,
        store=InMemoryJobStore(),
    )
    submission = parse_submission(one_submission_raw())
    context = AnalysisContext(assignment=_assignment())
    manager.submit(submission, context, "ok")
    asyncio.run(manager.run_pending())
    summary = manager.summary()

    assert summary["total_jobs"] == 1
    assert summary["by_status"]["succeeded"] == 1


def _assignment():  # type: ignore[no-untyped-def]
    from lab3b_helpers import default_assignments

    return default_assignments()["assignment-01"]


def test_job_view_reports_review_required_for_failure(tmp_path, logs) -> None:
    from lab3b_helpers import default_tokens

    runtime = _runtime(tmp_path, TransientAnalyzer(failures=10), max_attempts=1)
    submission, context = _prepare(runtime)
    launch = runtime.manager.submit_idempotent(
        submission,
        context,
        "transient",
        idempotency_key="review-1",
        correlation_id="corr-review",
    )
    asyncio.run(runtime.manager.run_pending())

    principal = default_tokens()["student-token-1"]
    view = runtime.service.job_view(launch.job.job_id, principal)
    runtime.store.close()

    assert view["status"] == JobStatus.FAILED.value
    assert view["review_required"] is True
    assert view["correlation_id"] == "corr-review"
    assert len(view["attempts"]) == 1
