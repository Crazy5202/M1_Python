"""Проверка артефакта и лимита входа подключены к конвейеру заданий."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from lab3b_helpers import one_submission_raw
from lab4_helpers import OkAnalyzer

from school_lab.analysis import AnalysisContext
from school_lab.application import build_registry
from school_lab.artifacts import ArtifactManifest
from school_lab.config import Settings
from school_lab.executor import ExecutionConfig
from school_lab.job_manager import JobManager
from school_lab.jobs import JobErrorCode, JobStatus
from school_lab.models import Assignment
from school_lab.parser import parse_submission
from school_lab.registry import AnalyzerRegistry


def _submission():  # type: ignore[no-untyped-def]
    return parse_submission(one_submission_raw())


def _plain_context() -> AnalysisContext:
    return AnalysisContext(assignment=Assignment("assignment-01", "", ("Критерий A",)))


def _run(registry: AnalyzerRegistry, analyzer_id: str, **config_overrides):  # type: ignore[no-untyped-def]
    config = ExecutionConfig(
        concurrency_limit=1,
        queue_limit=4,
        backoff_base_s=0.0,
        jitter_ratio=0.0,
        retry_seed=1,
        **config_overrides,
    )
    manager = JobManager(config=config, registry=registry)
    manager.submit(_submission(), _plain_context(), analyzer_id)
    outcomes = asyncio.run(manager.run_pending())
    manager.shutdown()
    return outcomes[0]


def _manifest(*, schema: str = "features-1", created_at: datetime | None = None):  # type: ignore[no-untyped-def]
    moment = created_at or datetime.now(UTC)
    return ArtifactManifest(
        analyzer_id="stub-feedback",
        analyzer_version="1.0",
        feature_schema_version=schema,
        created_at=moment.isoformat(),
        artifact_hash="abc",
    )


def test_input_max_chars_is_wired_into_registry() -> None:
    registry = build_registry(settings=Settings(input_max_chars=5))
    outcome = _run(registry, "requirements")

    assert outcome.job.status is JobStatus.FAILED
    assert outcome.job.error_code == JobErrorCode.INPUT_TOO_LONG.value
    assert len(outcome.attempts) == 1


def test_compatible_artifact_is_checked_and_allows_run() -> None:
    registry = build_registry(
        settings=Settings(),
        artifacts={"stub-feedback": _manifest()},
    )
    outcome = _run(registry, "stub-feedback")

    assert outcome.job.status is JobStatus.SUCCEEDED


def test_incompatible_schema_stops_pipeline_without_retry() -> None:
    registry = build_registry(
        settings=Settings(),
        artifacts={"stub-feedback": _manifest(schema="features-0")},
    )
    outcome = _run(registry, "stub-feedback", max_attempts=3)

    assert outcome.job.status is JobStatus.FAILED
    assert outcome.job.error_code == JobErrorCode.FEATURE_SCHEMA_MISMATCH.value
    assert len(outcome.attempts) == 1


def test_stale_artifact_stops_pipeline_without_retry() -> None:
    old = datetime.now(UTC) - timedelta(days=999)
    registry = build_registry(
        settings=Settings(artifact_max_age_days=30),
        artifacts={"stub-feedback": _manifest(created_at=old)},
    )
    outcome = _run(registry, "stub-feedback", max_attempts=3)

    assert outcome.job.status is JobStatus.FAILED
    assert outcome.job.error_code == JobErrorCode.STALE_ARTIFACT.value
    assert len(outcome.attempts) == 1


def test_registry_without_artifact_does_not_check() -> None:
    registry = build_registry(settings=Settings())
    registry.register("ok", OkAnalyzer)
    outcome = _run(registry, "ok")

    assert outcome.job.status is JobStatus.SUCCEEDED
