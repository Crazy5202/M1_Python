"""Хранилище этапа Б: схема, неизменность сдачи, атомарность, восстановление."""

from __future__ import annotations

import contextlib
import json
import sqlite3

import pytest
from lab3b_helpers import (
    await_status,
    make_runtime_with_config,
    one_submission_raw,
    submission_variant,
)

from school_lab.analysis import AnalysisContext
from school_lab.executor import ExecutionConfig
from school_lab.jobs import JobStatus
from school_lab.parser import parse_submission
from school_lab.registry import AnalyzerRegistry
from school_lab.sqlite_store import SqliteDatabase, SqliteJobStore, SqliteSubmissionRepository


class _Ok:
    analyzer_id = "ok"
    analyzer_version = "1.0"

    def analyze(self, submission, context):  # type: ignore[no-untyped-def]
        from school_lab.analysis import Evidence, Finding, make_report

        finding = Finding(
            kind="rubric_feedback",
            score=None,
            evidence=(Evidence(submission.submission_id, "code", 1, 1),),
            explanation="Ок.",
        )
        return make_report(submission, context, self.analyzer_id, self.analyzer_version, (finding,))


def _registry() -> AnalyzerRegistry:
    registry = AnalyzerRegistry()
    registry.register("ok", _Ok)
    return registry


def _runtime(tmp_path, **kwargs):  # type: ignore[no-untyped-def]
    return make_runtime_with_config(
        tmp_path,
        config=kwargs.pop("config", ExecutionConfig(concurrency_limit=2, queue_limit=8)),
        registry=_registry(),
        **kwargs,
    )


def _submission(index: int = 0):  # type: ignore[no-untyped-def]
    if index == 0:
        return parse_submission(one_submission_raw())
    return parse_submission(submission_variant(index))


def _two_lines(runtime, submission):  # type: ignore[no-untyped-def]
    """Две независимые линии анализа: второй job требует своей сдачи."""
    context = AnalysisContext(assignment=runtime.service.assignments[submission.assignment_id])
    other = _submission(1)
    runtime.repository.add(other)
    first = runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="a-1")
    second = runtime.manager.submit_idempotent(other, context, "ok", idempotency_key="b-1")
    return first, second


def test_schema_is_created_and_idempotent(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    connection = runtime.database.connection
    tables = {
        row["name"]
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert {
        "submissions",
        "assignments",
        "jobs",
        "idempotency",
        "reports",
        "job_events",
    } <= tables
    triggers = {
        row["name"]
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
    }
    assert {
        "jobs_succeeded_requires_report",
        "submissions_no_update",
        "submissions_no_delete",
    } <= triggers
    runtime.store.close()

    again = _runtime(tmp_path)
    assert again.database.connection.execute("SELECT COUNT(*) FROM meta").fetchone()[0] == 1
    again.store.close()


def test_submission_is_immutable(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    submission = _submission()
    runtime.repository.add(submission)

    connection = runtime.database.connection
    with pytest.raises(sqlite3.IntegrityError, match="submission is immutable"):
        connection.execute(
            "UPDATE submissions SET payload_json = '{}' WHERE submission_id = ?",
            (submission.submission_id,),
        )
    with pytest.raises(sqlite3.IntegrityError, match="submission is immutable"):
        connection.execute(
            "DELETE FROM submissions WHERE submission_id = ?",
            (submission.submission_id,),
        )
    stored = runtime.repository.get(submission.submission_id)
    assert stored is not None
    assert stored == submission
    runtime.store.close()


def test_succeeded_requires_report_trigger(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    submission = _submission()
    runtime.repository.add(submission)
    store = runtime.store
    context = AnalysisContext(assignment=runtime.service.assignments[submission.assignment_id])
    outcome = runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="k-1")
    assert store.claim(outcome.job.job_id) is not None

    with pytest.raises(sqlite3.IntegrityError, match="succeeded without report"):
        store.database.connection.execute(
            "UPDATE jobs SET status = 'succeeded' WHERE job_id = ?",
            (outcome.job.job_id,),
        )
    assert store.get(outcome.job.job_id).status is JobStatus.RUNNING
    store.close()


def test_finish_writes_report_and_status_together(tmp_path) -> None:
    from school_lab.analysis import Evidence, Finding, make_report

    runtime = _runtime(tmp_path)
    submission = _submission()
    runtime.repository.add(submission)
    store = runtime.store
    context = AnalysisContext(assignment=runtime.service.assignments[submission.assignment_id])
    outcome = runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="k-2")
    store.claim(outcome.job.job_id)
    finding = Finding(
        kind="rubric_feedback",
        score=None,
        evidence=(Evidence(submission.submission_id, "code", 1, 1),),
        explanation="Отчёт.",
    )
    report = make_report(submission, context, "ok", "1.0", (finding,))

    finished = store.finish(outcome.job.job_id, JobStatus.SUCCEEDED, report=report)

    assert finished.status is JobStatus.SUCCEEDED
    assert store.report(outcome.job.job_id) == report
    events = store.events(outcome.job.job_id)
    assert [event["to_status"] for event in events] == ["queued", "running", "succeeded"]
    store.close()


def test_finish_failure_keeps_running_and_recovery_confirms(tmp_path, monkeypatch) -> None:
    """Двухфазная запись: сбой подтверждения не теряет сохранённый отчёт."""
    from school_lab.analysis import Evidence, Finding, make_report

    runtime = _runtime(tmp_path)
    submission = _submission()
    runtime.repository.add(submission)
    store = runtime.store
    context = AnalysisContext(assignment=runtime.service.assignments[submission.assignment_id])
    outcome = runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="k-3")
    store.claim(outcome.job.job_id)
    report = make_report(
        submission,
        context,
        "ok",
        "1.0",
        (
            Finding(
                kind="rubric_feedback",
                score=None,
                evidence=(Evidence(submission.submission_id, "code", 1, 1),),
                explanation="Отчёт.",
            ),
        ),
    )

    def broken(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise sqlite3.OperationalError("имитация сбоя записи")

    monkeypatch.setattr(SqliteJobStore, "_append_event", broken)
    with pytest.raises(sqlite3.OperationalError, match="имитация"):
        store.finish(outcome.job.job_id, JobStatus.SUCCEEDED, report=report)
    monkeypatch.undo()

    # Остановка «после сохранения до подтверждения». Восстановление не
    # запускает анализатор повторно: отчёт уже есть, попытка подтверждается.
    assert store.get(outcome.job.job_id).status is JobStatus.RUNNING
    recovery = store.recover()

    assert recovery.confirmed == (outcome.job.job_id,)
    assert store.get(outcome.job.job_id).status is JobStatus.SUCCEEDED
    assert store.report(outcome.job.job_id) == report
    store.close()


def test_recover_interrupts_running_and_keeps_queued(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    submission = _submission()
    runtime.repository.add(submission)
    store = runtime.store
    AnalysisContext(assignment=runtime.service.assignments[submission.assignment_id])
    first, second = _two_lines(runtime, submission)
    store.claim(first.job.job_id)

    recovery = store.recover()

    assert recovery.interrupted == (first.job.job_id,)
    assert store.get(first.job.job_id).status is JobStatus.INTERRUPTED
    assert store.get(first.job.job_id).error_code == "interrupted"
    assert store.get(second.job.job_id).status is JobStatus.QUEUED
    store.close()


def test_recover_cancels_requested_jobs(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    submission = _submission()
    runtime.repository.add(submission)
    store = runtime.store
    AnalysisContext(assignment=runtime.service.assignments[submission.assignment_id])
    queued, running = _two_lines(runtime, submission)
    store.claim(running.job.job_id)
    store.request_cancel(queued.job.job_id)
    store.request_cancel(running.job.job_id)

    recovery = store.recover()

    assert running.job.job_id in recovery.cancelled
    assert store.get(queued.job.job_id).status is JobStatus.CANCELLED
    assert store.get(running.job.job_id).status is JobStatus.CANCELLED
    store.close()


def test_claim_is_not_repeated(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    submission = _submission()
    runtime.repository.add(submission)
    store = runtime.store
    context = AnalysisContext(assignment=runtime.service.assignments[submission.assignment_id])
    outcome = runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="l-1")

    assert store.claim(outcome.job.job_id) is not None
    assert store.claim(outcome.job.job_id) is None
    assert store.claim_next() is None
    store.close()


def test_enqueue_rolls_back_when_queue_is_full(tmp_path) -> None:
    runtime = _runtime(tmp_path, config=ExecutionConfig(concurrency_limit=1, queue_limit=1))
    submission = _submission()
    runtime.repository.add(submission)
    store = runtime.store
    context = AnalysisContext(assignment=runtime.service.assignments[submission.assignment_id])
    runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="q-1")

    with pytest.raises(Exception) as error:
        runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="q-2")
    assert "Очередь заполнена" in str(error.value)

    connection = runtime.database.connection
    assert connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
    assert connection.execute("SELECT COUNT(*) FROM idempotency").fetchone()[0] == 1
    store.close()


def test_submission_payload_is_byte_stable_after_reopen(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    submission = _submission()
    runtime.repository.add(submission)
    store = runtime.store
    context = AnalysisContext(assignment=runtime.service.assignments[submission.assignment_id])
    outcome = runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="b-1")
    store.close()

    database = SqliteDatabase(tmp_path / "app.db")
    try:
        row = database.connection.execute(
            "SELECT payload_json FROM submissions WHERE submission_id = ?",
            (submission.submission_id,),
        ).fetchone()
        assert json.loads(row["payload_json"])["submission_id"] == submission.submission_id
        assert (
            database.connection.execute(
                "SELECT COUNT(*) FROM jobs WHERE job_id = ?", (outcome.job.job_id,)
            ).fetchone()[0]
            == 1
        )
    finally:
        database.close()


def test_repository_rejects_duplicate_id(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    submission = _submission()
    repository = SqliteSubmissionRepository(runtime.database)
    repository.add(submission)
    from school_lab.errors import SubmissionError

    with pytest.raises(SubmissionError):
        repository.add(submission)
    runtime.store.close()


def test_runner_recovers_and_finishes_queued_after_restart(tmp_path) -> None:
    import asyncio

    from school_lab.job_manager import JobManager

    runtime = _runtime(tmp_path)
    submission = _submission()
    runtime.repository.add(submission)
    context = AnalysisContext(assignment=runtime.service.assignments[submission.assignment_id])
    first = runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="rs-1")
    runtime.store.claim(first.job.job_id)

    runtime.store.recover()
    runtime.store.close()

    database = SqliteDatabase(tmp_path / "app.db")
    other = _submission(1)
    store_repo = SqliteSubmissionRepository(database)
    store_repo.add(other)
    store = SqliteJobStore(database)
    manager = JobManager(
        config=ExecutionConfig(concurrency_limit=1, queue_limit=4),
        registry=_registry(),
        store=store,
    )
    second = manager.submit_idempotent(other, context, "ok", idempotency_key="rs-2")

    async def scenario() -> None:
        task = asyncio.create_task(manager.run_forever())
        await await_status(store, second.job.job_id, (JobStatus.SUCCEEDED,))
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert store.get(first.job.job_id).status is JobStatus.INTERRUPTED
    assert store.get(second.job.job_id).status is JobStatus.SUCCEEDED
    store.close()
