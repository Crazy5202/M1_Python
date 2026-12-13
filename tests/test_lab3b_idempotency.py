"""Идемпотентность запуска анализа: replay, конфликт нагрузки, новые попытки."""

from __future__ import annotations

import threading

import pytest
from lab3b_helpers import make_runtime_with_config, one_submission_raw, submission_variant

from school_lab.analysis import AnalysisContext, Evidence, Finding, make_report
from school_lab.executor import ExecutionConfig
from school_lab.jobs import JobErrorCode, JobStatus
from school_lab.parser import parse_submission
from school_lab.registry import AnalyzerRegistry


class _Ok:
    analyzer_id = "ok"
    analyzer_version = "1.0"

    def analyze(self, submission, context):  # type: ignore[no-untyped-def]
        finding = Finding(
            kind="rubric_feedback",
            score=None,
            evidence=(Evidence(submission.submission_id, "code", 1, 1),),
            explanation="Ок.",
        )
        return make_report(submission, context, self.analyzer_id, self.analyzer_version, (finding,))


class _Broken:
    analyzer_id = "broken"
    analyzer_version = "1.0"

    def analyze(self, submission, context):  # type: ignore[no-untyped-def]
        raise RuntimeError("управляемый сбой")


def _registry() -> AnalyzerRegistry:
    registry = AnalyzerRegistry()
    registry.register("ok", _Ok)
    registry.register("broken", _Broken)
    return registry


def _setup(tmp_path, **config):  # type: ignore[no-untyped-def]
    runtime = make_runtime_with_config(
        tmp_path,
        config=ExecutionConfig(concurrency_limit=1, queue_limit=8, **config),
        registry=_registry(),
    )
    submission = parse_submission(one_submission_raw())
    runtime.repository.add(submission)
    context = AnalysisContext(assignment=runtime.service.assignments[submission.assignment_id])
    return runtime, submission, context


def _count(runtime, table: str) -> int:  # type: ignore[no-untyped-def]
    return int(runtime.database.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def test_same_key_same_payload_is_replayed(tmp_path) -> None:
    runtime, submission, context = _setup(tmp_path)
    first = runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="key-1")
    second = runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="key-1")

    assert second.replayed is True
    assert second.job.job_id == first.job.job_id
    assert _count(runtime, "jobs") == 1
    assert _count(runtime, "idempotency") == 1
    assert _count(runtime, "job_events") == 1
    runtime.store.close()


@pytest.mark.parametrize("field", ["analyzer_id", "config_hash", "submission_hash"])
def test_same_key_different_payload_conflicts(tmp_path, field) -> None:
    runtime, submission, context = _setup(tmp_path)
    stored = runtime.manager.store.enqueue(
        _job_stub(runtime, submission, context, "ok", "key-2"),
        _request(submission, context, "ok"),
        queue_limit=8,
        idempotency=_payload_fields(submission, context, "key-2", "ok"),
    )
    assert stored.replayed is False

    from school_lab.job_store import IdempotencyPayload

    broken_payload = IdempotencyPayload(
        idempotency_key="key-2",
        submission_id="sub-other" if field == "submission_hash" else submission.submission_id,
        submission_hash="deadbeef" if field == "submission_hash" else stored.job.submission_hash,
        analyzer_id="other" if field == "analyzer_id" else "ok",
        config_hash="cafe" if field == "config_hash" else stored.job.config_hash,
    )
    from school_lab.job_store import IdempotencyConflict

    with pytest.raises(IdempotencyConflict):
        runtime.store.enqueue(
            _job_stub(runtime, submission, context, "ok", "key-2"),
            _request(submission, context, "ok"),
            queue_limit=8,
            idempotency=broken_payload,
        )
    assert _count(runtime, "jobs") == 1
    runtime.store.close()


def test_new_key_after_failure_adds_attempt_to_same_job(tmp_path) -> None:
    """Новый ключ после сбоя — новая попытка того же job (линия анализа одна)."""
    runtime, submission, context = _setup(tmp_path)
    first = runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="k-1")
    runtime.store.claim(first.job.job_id)
    runtime.store.finish(
        first.job.job_id,
        JobStatus.FAILED,
        error_code=JobErrorCode.INTERNAL_ERROR.value,
        error_message="сбой",
    )

    second = runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="k-2")

    assert second.job.job_id == first.job.job_id
    assert second.job.attempt_no == 2
    assert [attempt.attempt_no for attempt in runtime.store.attempts(first.job.job_id)] == [1, 2]
    statuses = {job.job_id: job.status for job in runtime.store.snapshot()}
    assert statuses == {first.job.job_id: JobStatus.QUEUED}
    runtime.store.close()


def test_different_submission_is_new_job(tmp_path) -> None:
    runtime, submission, context = _setup(tmp_path)
    other = parse_submission(submission_variant(1))
    runtime.repository.add(other)
    first = runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="line-1")
    second = runtime.manager.submit_idempotent(other, context, "ok", idempotency_key="line-2")

    assert second.job.job_id != first.job.job_id
    assert second.job.attempt_no == 1
    assert _count(runtime, "jobs") == 2
    runtime.store.close()


def test_replay_after_failure_returns_same_failed_job(tmp_path) -> None:
    runtime, submission, context = _setup(tmp_path)
    first = runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="k-3")
    runtime.store.claim(first.job.job_id)
    runtime.store.finish(
        first.job.job_id,
        JobStatus.FAILED,
        error_code=JobErrorCode.INTERNAL_ERROR.value,
        error_message="сбой",
    )

    replay = runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="k-3")

    assert replay.replayed is True
    assert replay.job.job_id == first.job.job_id
    assert replay.job.status is JobStatus.FAILED
    assert _count(runtime, "jobs") == 1
    runtime.store.close()


def test_replay_does_not_consume_queue_slot(tmp_path) -> None:
    runtime = make_runtime_with_config(
        tmp_path,
        config=ExecutionConfig(concurrency_limit=1, queue_limit=1),
        registry=_registry(),
    )
    submission = parse_submission(one_submission_raw())
    runtime.repository.add(submission)
    context = AnalysisContext(assignment=runtime.service.assignments[submission.assignment_id])
    first = runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="k-4")

    replay = runtime.manager.submit_idempotent(submission, context, "ok", idempotency_key="k-4")

    assert replay.replayed is True
    assert replay.job.job_id == first.job.job_id
    runtime.store.close()


def test_concurrent_enqueue_of_same_key_yields_one_job(tmp_path) -> None:
    runtime, submission, context = _setup(tmp_path)
    results: list[object] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def worker() -> None:
        try:
            barrier.wait(timeout=5)
            results.append(
                runtime.manager.store.enqueue(
                    _job_stub(runtime, submission, context, "ok", "race"),
                    _request(submission, context, "ok"),
                    queue_limit=8,
                    idempotency=_payload_fields(submission, context, "race", "ok"),
                )
            )
        except BaseException as exc:  # noqa: BLE001 - тест собирает ошибки
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert errors == []
    assert len(results) == 2
    assert _count(runtime, "jobs") == 1
    assert _count(runtime, "idempotency") == 1
    runtime.store.close()


def _job_stub(runtime, submission, context, analyzer_id, key):  # type: ignore[no-untyped-def]
    from school_lab.jobs import JobSpec, new_job

    spec = JobSpec.for_submission(submission, context, analyzer_id)
    return new_job(spec, sequence=0, created_at="2026-12-13T00:00:00+00:00", idempotency_key=key)


def _request(submission, context, analyzer_id):  # type: ignore[no-untyped-def]
    from school_lab.jobs import JobRequest, JobSpec

    spec = JobSpec.for_submission(submission, context, analyzer_id)
    return JobRequest(spec=spec, submission=submission, context=context)


def _payload_fields(submission, context, key, analyzer_id):  # type: ignore[no-untyped-def]
    from school_lab.job_store import IdempotencyPayload
    from school_lab.jobs import JobSpec

    spec = JobSpec.for_submission(submission, context, analyzer_id)
    return IdempotencyPayload(
        idempotency_key=key,
        submission_id=spec.submission_id,
        submission_hash=spec.submission_hash,
        analyzer_id=spec.analyzer_id,
        config_hash=spec.config_hash,
    )


def test_make_report_fixture_is_valid(submission, assignment) -> None:
    context = AnalysisContext(assignment=assignment)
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
                explanation="Проверка контракта.",
            ),
        ),
    )
    assert report.report_id
