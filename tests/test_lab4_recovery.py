"""Остановка после вычисления и после сохранения: восстановление без дублей."""

from __future__ import annotations

import asyncio

import pytest
from lab3b_helpers import make_runtime_with_config, one_submission_raw
from lab4_helpers import OkAnalyzer

from school_lab.analysis import AnalysisContext
from school_lab.executor import ExecutionConfig
from school_lab.jobs import JobErrorCode, JobStatus
from school_lab.parser import parse_submission
from school_lab.registry import AnalyzerRegistry
from school_lab.sqlite_store import SqliteDatabase, SqliteJobStore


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


def _crash_at(stage: str):
    def hook(current: str) -> None:
        from school_lab.job_manager import SimulatedCrash

        if current == stage:
            raise SimulatedCrash(stage)

    return hook


def test_crash_after_compute_leaves_running_without_report(tmp_path) -> None:
    analyzer = OkAnalyzer()
    runtime = _runtime(tmp_path, analyzer)
    runtime.manager.fault_hook = _crash_at("after_compute")
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "ok")

    asyncio.run(runtime.manager.run_pending())

    assert runtime.store.get(job.job_id).status is JobStatus.RUNNING
    assert runtime.store.report(job.job_id) is None
    runtime.store.close()


def test_recovery_after_compute_crash_marks_interrupted(tmp_path) -> None:
    analyzer = OkAnalyzer()
    runtime = _runtime(tmp_path, analyzer)
    runtime.manager.fault_hook = _crash_at("after_compute")
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    reopened = _runtime(tmp_path, analyzer)
    recovery = reopened.store.recover()
    reopened.store.close()

    assert recovery.interrupted == (job.job_id,)
    database = SqliteDatabase(tmp_path / "app.db")
    try:
        status = database.connection.execute(
            "SELECT status FROM jobs WHERE job_id = ?", (job.job_id,)
        ).fetchone()[0]
        reports = database.connection.execute(
            "SELECT COUNT(*) FROM reports WHERE job_id = ?", (job.job_id,)
        ).fetchone()[0]
    finally:
        database.close()
    assert status == "interrupted"
    assert reports == 0


def test_crash_after_save_is_confirmed_by_recovery(tmp_path) -> None:
    analyzer = OkAnalyzer()
    runtime = _runtime(tmp_path, analyzer)
    runtime.manager.fault_hook = _crash_at("after_save")
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())

    # Остановка «после сохранения до подтверждения»: отчёт есть, статус running.
    assert runtime.store.get(job.job_id).status is JobStatus.RUNNING
    assert runtime.store.report(job.job_id) is not None
    runtime.store.close()

    reopened = _runtime(tmp_path, analyzer)
    recovery = reopened.store.recover()
    assert recovery.confirmed == (job.job_id,)
    assert reopened.store.get(job.job_id).status is JobStatus.SUCCEEDED
    reopened.store.close()


def test_recovery_does_not_run_analyzer_again(tmp_path) -> None:
    analyzer = OkAnalyzer()
    runtime = _runtime(tmp_path, analyzer)
    runtime.manager.fault_hook = _crash_at("after_save")
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    reopened = _runtime(tmp_path, analyzer)
    reopened.store.recover()
    reopened.store.close()

    database = SqliteDatabase(tmp_path / "app.db")
    try:
        count = database.connection.execute(
            "SELECT COUNT(*) FROM job_attempts WHERE job_id = ?", (job.job_id,)
        ).fetchone()[0]
    finally:
        database.close()
    assert count == 1


def test_restart_after_save_keeps_single_canonical_report(tmp_path) -> None:
    analyzer = OkAnalyzer()
    runtime = _runtime(tmp_path, analyzer)
    runtime.manager.fault_hook = _crash_at("after_save")
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    for _ in range(3):
        reopened = _runtime(tmp_path, analyzer)
        reopened.store.recover()
        reopened.store.close()

    database = SqliteDatabase(tmp_path / "app.db")
    try:
        canonical = database.connection.execute(
            "SELECT COUNT(*) FROM reports WHERE is_canonical = 1 AND job_id = ?",
            (job.job_id,),
        ).fetchone()[0]
        total = database.connection.execute(
            "SELECT COUNT(*) FROM reports WHERE job_id = ?", (job.job_id,)
        ).fetchone()[0]
    finally:
        database.close()
    assert (canonical, total) == (1, 1)


def test_recovery_retries_interrupted_when_policy_allows(tmp_path) -> None:
    analyzer = OkAnalyzer()
    runtime = _runtime(tmp_path, analyzer, retry_interrupted=True)
    runtime.manager.fault_hook = _crash_at("after_compute")
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    database = SqliteDatabase(tmp_path / "app.db")
    store = SqliteJobStore(database)
    store.recovery_policy = runtime.manager.policy
    recovery = store.recover()
    queued = store.get(job.job_id)
    store.close()

    assert recovery.retried == (job.job_id,)
    assert queued.status is JobStatus.QUEUED
    assert queued.attempt_no == 2


def test_recovery_marks_retry_exhausted_when_budget_spent(tmp_path) -> None:
    analyzer = OkAnalyzer()
    runtime = _runtime(tmp_path, analyzer, retry_interrupted=True, max_attempts=1)
    runtime.manager.fault_hook = _crash_at("after_compute")
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    database = SqliteDatabase(tmp_path / "app.db")
    store = SqliteJobStore(database)
    store.recovery_policy = runtime.manager.policy
    recovery = store.recover()
    closed = store.get(job.job_id)
    store.close()

    # Политика повторяет interrupted, но лимит уже израсходован: задание
    # закрывается кодом retry_exhausted, а не выглядит «просто прерванным».
    assert recovery.retried == ()
    assert recovery.interrupted == (job.job_id,)
    assert closed.status is JobStatus.INTERRUPTED
    assert closed.error_code == JobErrorCode.RETRY_EXHAUSTED.value


def test_recovery_keeps_interrupted_code_without_retry_policy(tmp_path) -> None:
    analyzer = OkAnalyzer()
    runtime = _runtime(tmp_path, analyzer)
    runtime.manager.fault_hook = _crash_at("after_compute")
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    database = SqliteDatabase(tmp_path / "app.db")
    store = SqliteJobStore(database)
    store.recovery_policy = runtime.manager.policy
    store.recover()
    closed = store.get(job.job_id)
    store.close()

    # Без retry_interrupted повтора бы не было, значит и «исчерпания» нет.
    assert closed.error_code == JobErrorCode.INTERRUPTED.value


def test_recovery_separates_confirmed_and_interrupted(tmp_path) -> None:
    analyzer = OkAnalyzer()
    runtime = _runtime(tmp_path, analyzer)
    submission, context = _prepare(runtime)
    confirmed = runtime.manager.submit(submission, context, "ok")
    other_submission, other_context = _prepare(
        runtime, {**one_submission_raw(), "submission_id": "sub-001-second"}
    )
    interrupted = runtime.manager.submit(other_submission, other_context, "ok")

    # Первое задание: отчёт сохранён, подтверждения не было.
    saved_attempt = runtime.store.get(confirmed.job_id).attempt_id or ""
    runtime.store.claim_attempt(saved_attempt)
    from school_lab.analysis import Evidence, Finding, make_report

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
    runtime.store.save_report(saved_attempt, report, canonical=True)
    # Второе задание: процесс остановился до сохранения.
    runtime.store.claim_attempt(runtime.store.get(interrupted.job_id).attempt_id or "")
    runtime.store.close()

    reopened = _runtime(tmp_path, analyzer)
    recovery = reopened.store.recover()
    reopened.store.close()

    assert recovery.confirmed == (confirmed.job_id,)
    assert recovery.interrupted == (interrupted.job_id,)


@pytest.mark.parametrize("stage", ["after_compute", "after_save"])
def test_repeated_recovery_does_not_duplicate_history(tmp_path, stage: str) -> None:
    analyzer = OkAnalyzer()
    runtime = _runtime(tmp_path, analyzer)
    runtime.manager.fault_hook = _crash_at(stage)
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    reopened = _runtime(tmp_path, analyzer)
    first = reopened.store.events(job.job_id)
    reopened.store.recover()
    after_first = reopened.store.attempts(job.job_id)
    reopened.store.recover()
    after_second = reopened.store.attempts(job.job_id)
    reopened.store.close()

    # Повторное восстановление не добавляет попыток и событий успеха.
    assert first
    assert len(after_first) == len(after_second) == 1
    successes = [
        event
        for event in reopened_events(tmp_path, job.job_id)
        if event["to_status"] == "succeeded"
    ]
    expected = 1 if stage == "after_save" else 0
    assert len(successes) == expected


def reopened_events(tmp_path, job_id: str):  # type: ignore[no-untyped-def]
    database = SqliteDatabase(tmp_path / "app.db")
    try:
        return database.connection.execute(
            "SELECT * FROM job_events WHERE job_id = ? ORDER BY event_id", (job_id,)
        ).fetchall()
    finally:
        database.close()
