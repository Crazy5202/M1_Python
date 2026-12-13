from __future__ import annotations

import pytest

from school_lab.analysis import AnalysisContext
from school_lab.hashing import stable_hash, submission_hash
from school_lab.jobs import (
    AnalysisJob,
    JobError,
    JobErrorCode,
    JobOutcome,
    JobQueueFull,
    JobRequest,
    JobSpec,
    JobStatus,
    RejectedJob,
    ensure_transition,
    new_job,
)


def _spec(submission, context) -> JobSpec:
    return JobSpec.for_submission(submission, context, "length")


def test_spec_uses_contract_hashes(submission, assignment) -> None:
    context = AnalysisContext(assignment=assignment)
    spec = _spec(submission, context)

    assert spec.submission_id == submission.submission_id
    assert spec.submission_hash == submission_hash(submission)
    assert spec.config_hash == context.config_hash()
    assert spec.analyzer_id == "length"


def test_spec_rejects_empty_fields() -> None:
    with pytest.raises(ValueError, match="submission_id"):
        JobSpec("", "hash", "length", "config")


def test_new_job_starts_queued_with_first_attempt(submission, assignment) -> None:
    context = AnalysisContext(assignment=assignment)
    job = new_job(_spec(submission, context), sequence=1, created_at="2026-12-13T00:00:00+00:00")

    assert job.status is JobStatus.QUEUED
    assert job.attempt_no == 1
    assert job.batch_size == 1
    assert job.started_at is None and job.finished_at is None
    assert job.to_dict()["status"] == "queued"


def test_status_transitions_are_guarded(submission, assignment) -> None:
    context = AnalysisContext(assignment=assignment)
    job = new_job(_spec(submission, context), sequence=1, created_at="2026-12-13T00:00:00+00:00")

    running = job.transition(JobStatus.RUNNING, at="2026-12-13T00:00:01+00:00")
    assert running.started_at == "2026-12-13T00:00:01+00:00"

    done = running.transition(JobStatus.SUCCEEDED, at="2026-12-13T00:00:02+00:00")
    assert done.finished_at == "2026-12-13T00:00:02+00:00"

    with pytest.raises(ValueError, match="Недопустимый переход"):
        done.transition(JobStatus.RUNNING)
    with pytest.raises(ValueError, match="Недопустимый переход"):
        job.transition(JobStatus.SUCCEEDED)
    with pytest.raises(ValueError, match="Недопустимый переход"):
        ensure_transition(JobStatus.CANCELLED, JobStatus.RUNNING)


def test_cancelled_before_start_has_finish_time(submission, assignment) -> None:
    context = AnalysisContext(assignment=assignment)
    job = new_job(_spec(submission, context), sequence=1, created_at="2026-12-13T00:00:00+00:00")

    cancelled = job.transition(
        JobStatus.CANCELLED,
        at="2026-12-13T00:00:01+00:00",
        error_code=JobErrorCode.CANCELLED.value,
    )

    assert cancelled.started_at is None
    assert cancelled.finished_at == "2026-12-13T00:00:01+00:00"
    assert cancelled.error_code == "cancelled"


def test_job_rejects_invalid_batch_and_attempt(submission, assignment) -> None:
    context = AnalysisContext(assignment=assignment)
    job = new_job(_spec(submission, context), sequence=1, created_at="2026-12-13T00:00:00+00:00")

    with pytest.raises(ValueError, match="attempt_no"):
        AnalysisJob(
            job_id=job.job_id,
            submission_id=job.submission_id,
            submission_hash=job.submission_hash,
            analyzer_id=job.analyzer_id,
            config_hash=job.config_hash,
            status=JobStatus.QUEUED,
            attempt_no=0,
            created_at=job.created_at,
        )
    with pytest.raises(ValueError, match="batch_size"):
        AnalysisJob(
            job_id=job.job_id,
            submission_id=job.submission_id,
            submission_hash=job.submission_hash,
            analyzer_id=job.analyzer_id,
            config_hash=job.config_hash,
            status=JobStatus.QUEUED,
            attempt_no=1,
            created_at=job.created_at,
            batch_size=0,
        )


def test_job_is_immutable(submission, assignment) -> None:
    from dataclasses import FrozenInstanceError, replace

    context = AnalysisContext(assignment=assignment)
    job = new_job(_spec(submission, context), sequence=1, created_at="2026-12-13T00:00:00+00:00")

    with pytest.raises(FrozenInstanceError):
        job.status = JobStatus.RUNNING  # type: ignore[misc]
    assert replace(job, batch_size=4).batch_size == 4


def test_job_error_codes_are_distinct() -> None:
    codes = {
        JobErrorCode.QUEUE_FULL,
        JobErrorCode.JOB_TIMEOUT,
        JobErrorCode.CANCELLED,
        JobErrorCode.INTERRUPTED,
        JobErrorCode.MODEL_TIMEOUT,
        JobErrorCode.MODEL_UNAVAILABLE,
        JobErrorCode.INVALID_MODEL_RESPONSE,
        JobErrorCode.ANALYSIS_ERROR,
        JobErrorCode.INTERNAL_ERROR,
    }

    assert len(codes) == 9
    error = JobError(JobErrorCode.MODEL_TIMEOUT, "медленно")
    assert error.to_dict() == {"code": "model_timeout", "message": "медленно"}
    assert isinstance(JobQueueFull("полно"), JobError)
    assert isinstance(JobQueueFull("полно"), JobError)


def test_outcome_serializes_job_and_optional_report(submission, assignment) -> None:
    context = AnalysisContext(assignment=assignment)
    job = new_job(_spec(submission, context), sequence=1, created_at="2026-12-13T00:00:00+00:00")

    payload = JobOutcome(job=job).to_dict()
    assert "report" not in payload
    assert payload["job"]["job_id"] == job.job_id


def test_rejected_job_reports_queue_full() -> None:
    rejected = RejectedJob(
        submission_id="sub-001",
        analyzer_id="length",
        code=JobErrorCode.QUEUE_FULL.value,
        message="очередь заполнена",
    )

    assert rejected.to_dict()["status"] == "rejected"
    assert rejected.to_dict()["code"] == "queue_full"


def test_job_request_keeps_execution_inputs(submission, assignment) -> None:
    context = AnalysisContext(assignment=assignment)
    spec = _spec(submission, context)
    request = JobRequest(spec=spec, submission=submission, context=context)

    assert request.spec == spec
    assert request.submission is submission
    assert stable_hash(request.spec.config_hash) == stable_hash(spec.config_hash)


def test_running_job_can_be_interrupted_after_restart(submission, assignment) -> None:
    context = AnalysisContext(assignment=assignment)
    job = new_job(_spec(submission, context), sequence=1, created_at="2026-12-13T00:00:00+00:00")

    running = job.transition(JobStatus.RUNNING, at="2026-12-13T00:00:01+00:00")
    interrupted = running.transition(
        JobStatus.INTERRUPTED,
        at="2026-12-13T00:00:02+00:00",
        error_code=JobErrorCode.INTERRUPTED.value,
        error_message="Процесс остановлен во время выполнения",
    )

    assert interrupted.status is JobStatus.INTERRUPTED
    assert interrupted.error_code == "interrupted"
    assert interrupted.finished_at == "2026-12-13T00:00:02+00:00"
    with pytest.raises(ValueError, match="Недопустимый переход"):
        job.transition(JobStatus.INTERRUPTED)


def test_new_job_accepts_attempt_and_idempotency_key(submission, assignment) -> None:
    context = AnalysisContext(assignment=assignment)
    job = new_job(
        _spec(submission, context),
        sequence=1,
        created_at="2026-12-13T00:00:00+00:00",
        attempt_no=2,
        idempotency_key="key-2",
    )

    assert job.attempt_no == 2
    assert job.idempotency_key == "key-2"
    assert job.to_dict()["idempotency_key"] == "key-2"
