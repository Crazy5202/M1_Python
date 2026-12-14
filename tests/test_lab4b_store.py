"""Хранилище решений: история, append-only, изоляция анализатора, миграция."""

from __future__ import annotations

import asyncio

import pytest
from lab3b_helpers import make_runtime, one_submission_raw
from lab4_helpers import OkAnalyzer

from school_lab.decisions import InvalidDecision, new_decision
from school_lab.parser import parse_submission
from school_lab.sqlite_store import SCHEMA_VERSION, SqliteDatabase, SqliteJobStore


def _prepare(tmp_path):  # type: ignore[no-untyped-def]
    from school_lab.registry import AnalyzerRegistry

    registry = AnalyzerRegistry()
    analyzer = OkAnalyzer()
    registry.register("ok", lambda: analyzer)
    runtime = make_runtime(tmp_path, registry=registry)
    submission = parse_submission(one_submission_raw())
    runtime.repository.add(submission)
    context = runtime.service._context(runtime.service.assignments[submission.assignment_id])
    launch = runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())
    return runtime, launch, submission


def _report_id(store: SqliteJobStore, job_id: str) -> str:
    reports = store.report_for_submission(store.get(job_id).submission_id)
    return reports[0][0].report_id


def _decision(report_id: str, *, outcome: str = "no_issue", rationale: str = "", **kwargs):  # type: ignore[no-untyped-def]
    return new_decision(
        report_id=report_id,
        teacher_id="teacher-1",
        outcome=outcome,
        rationale=rationale,
        **kwargs,
    )


def test_schema_v3_is_created(tmp_path) -> None:
    database = SqliteDatabase(tmp_path / "app.db")
    try:
        version = database.connection.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()[0]
        tables = {
            row["name"]
            for row in database.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        triggers = {
            row["name"]
            for row in database.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger'"
            )
        }
    finally:
        database.close()

    assert SCHEMA_VERSION == 3
    assert version == "3"
    assert "teacher_decisions" in tables
    assert {"teacher_decisions_no_update", "teacher_decisions_no_delete"} <= triggers


def test_decisions_history_is_append_only(tmp_path) -> None:
    runtime, launch, _ = _prepare(tmp_path)
    try:
        report_id = _report_id(runtime.store, launch.job_id)
        first = _decision(report_id, outcome="needs_clarification", rationale="первое")
        second = _decision(
            report_id,
            outcome="policy_violation",
            rationale="второе",
        )
        runtime.store.save_decision(first)
        runtime.store.save_decision(second)

        items = runtime.store.decisions_for_report(report_id)

        assert [item.decision_id for item in items] == [
            first.decision_id,
            second.decision_id,
        ]
        assert runtime.store.latest_decision(report_id).decision_id == second.decision_id
        assert runtime.store.decision(first.decision_id) == first
    finally:
        runtime.store.close()


def test_analyzer_cannot_create_decisions(tmp_path) -> None:
    runtime, launch, _ = _prepare(tmp_path)
    try:
        assert runtime.store.decisions_for_report(_report_id(runtime.store, launch.job_id)) == ()
        assert runtime.store.decisions_for_submission(launch.job_id) == ()
    finally:
        runtime.store.close()


def test_policy_violation_without_rationale_is_rejected(tmp_path) -> None:
    runtime, launch, _ = _prepare(tmp_path)
    try:
        report_id = _report_id(runtime.store, launch.job_id)
        with pytest.raises(InvalidDecision, match="policy_violation"):
            runtime.store.save_decision(_decision(report_id, outcome="policy_violation"))
    finally:
        runtime.store.close()


def test_sqlite_check_rejects_empty_rationale(tmp_path) -> None:
    runtime, launch, _ = _prepare(tmp_path)
    try:
        report_id = _report_id(runtime.store, launch.job_id)
        import sqlite3

        with pytest.raises(sqlite3.IntegrityError), runtime.database.write() as connection:
            connection.execute(
                """
                    INSERT INTO teacher_decisions(
                        decision_id, report_id, teacher_id, outcome, rationale,
                        student_feedback, created_at
                    ) VALUES ('bad', ?, 'teacher-1', 'policy_violation', '  ', '', '2026-12-14')
                    """,
                (report_id,),
            )
    finally:
        runtime.store.close()


def test_decision_survives_reopen(tmp_path) -> None:
    runtime, launch, _ = _prepare(tmp_path)
    report_id = _report_id(runtime.store, launch.job_id)
    decision = _decision(report_id, outcome="no_issue")
    runtime.store.save_decision(decision)
    path = runtime.database.path
    runtime.store.close()

    database = SqliteDatabase(path)
    store = SqliteJobStore(database)
    try:
        restored = store.decision(decision.decision_id)
    finally:
        store.close()

    assert restored == decision


def test_save_decision_for_unknown_report_fails(tmp_path) -> None:
    runtime, _, _ = _prepare(tmp_path)
    try:
        with pytest.raises(KeyError):
            runtime.store.save_decision(_decision("missing-report"))
    finally:
        runtime.store.close()


def test_duplicate_decision_id_is_idempotent(tmp_path) -> None:
    runtime, launch, _ = _prepare(tmp_path)
    try:
        report_id = _report_id(runtime.store, launch.job_id)
        decision = _decision(report_id)
        runtime.store.save_decision(decision)
        runtime.store.save_decision(decision)

        assert len(runtime.store.decisions_for_report(report_id)) == 1
    finally:
        runtime.store.close()


def test_report_meta_locates_report(tmp_path) -> None:
    runtime, launch, submission = _prepare(tmp_path)
    try:
        report_id = _report_id(runtime.store, launch.job_id)
        meta = runtime.store.report_meta(report_id)
    finally:
        runtime.store.close()

    assert meta is not None
    assert meta["submission_id"] == submission.submission_id
    assert meta["is_canonical"] is True
    assert meta["job_id"] == launch.job_id


def test_in_memory_store_history() -> None:
    from lab3b_helpers import default_assignments

    from school_lab.analysis import AnalysisContext, Finding, make_report
    from school_lab.job_store import InMemoryJobStore
    from school_lab.jobs import JobRequest, JobSpec, new_job

    store = InMemoryJobStore()
    submission = parse_submission(one_submission_raw())
    assignment = default_assignments()[submission.assignment_id]
    context = AnalysisContext(assignment=assignment)
    spec = JobSpec(
        submission_id=submission.submission_id,
        submission_hash="hash",
        analyzer_id="ok",
        config_hash=context.config_hash(),
    )
    job = new_job(spec=spec, sequence=1, created_at="2026-12-14T10:00:00+00:00")
    store.enqueue(job, JobRequest(spec=spec, submission=submission, context=context), queue_limit=4)
    attempt = store.attempts(job.job_id)[0]
    store.claim_attempt(attempt.attempt_id)
    report = make_report(
        submission,
        context,
        "ok",
        "1.0",
        (Finding(kind="rubric_feedback", score=None, evidence=(), explanation="ok"),),
    )
    store.save_report(attempt.attempt_id, report, canonical=True)
    store.confirm_attempt(attempt.attempt_id)

    first = _decision(report.report_id, outcome="needs_clarification")
    second = _decision(report.report_id, outcome="no_issue")
    store.save_decision(first)
    store.save_decision(second)

    assert store.decisions_for_report(report.report_id) == (first, second)
    assert store.latest_decision(report.report_id) == second
    assert store.decisions_for_submission(submission.submission_id) == (first, second)
