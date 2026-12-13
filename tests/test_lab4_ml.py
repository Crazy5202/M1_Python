"""ML-артефакты: несовместимая схема признаков и устаревший артефакт."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from lab4_helpers import FakeClock

from school_lab.artifacts import (
    ArtifactManifest,
    FeatureSchemaMismatch,
    StaleArtifact,
    check_artifact,
)
from school_lab.jobs import JobError, JobErrorCode
from school_lab.retry import ErrorClass, classify_error


def _manifest(
    *,
    schema: str = "features-1",
    created_at: datetime | None = None,
) -> ArtifactManifest:
    moment = created_at or datetime(2026, 12, 1, tzinfo=UTC)
    return ArtifactManifest(
        analyzer_id="ml-similarity",
        analyzer_version="1.0",
        feature_schema_version=schema,
        created_at=moment.isoformat(),
        artifact_hash="abc",
    )


def test_compatible_artifact_passes() -> None:
    check_artifact(
        _manifest(),
        expected_schema_version="features-1",
        max_age_days=30,
        now=datetime(2026, 12, 10, tzinfo=UTC),
    )


def test_incompatible_schema_is_permanent_error() -> None:
    with pytest.raises(FeatureSchemaMismatch) as error:
        check_artifact(
            _manifest(schema="features-0"),
            expected_schema_version="features-1",
            max_age_days=30,
            now=datetime(2026, 12, 10, tzinfo=UTC),
        )

    assert error.value.code is JobErrorCode.FEATURE_SCHEMA_MISMATCH
    assert isinstance(error.value, JobError)
    assert classify_error(error.value.code.value) is ErrorClass.PERMANENT


def test_stale_artifact_is_permanent_error() -> None:
    created = datetime(2026, 1, 1, tzinfo=UTC)
    with pytest.raises(StaleArtifact) as error:
        check_artifact(
            _manifest(created_at=created),
            expected_schema_version="features-1",
            max_age_days=30,
            now=created + timedelta(days=31),
        )

    assert error.value.code is JobErrorCode.STALE_ARTIFACT
    assert classify_error(error.value.code.value) is ErrorClass.PERMANENT


def test_fresh_artifact_within_limit_passes() -> None:
    created = datetime(2026, 1, 1, tzinfo=UTC)
    check_artifact(
        _manifest(created_at=created),
        expected_schema_version="features-1",
        max_age_days=30,
        now=created + timedelta(days=30),
    )


def test_naive_timestamp_is_rejected() -> None:
    manifest = ArtifactManifest(
        analyzer_id="ml",
        analyzer_version="1.0",
        feature_schema_version="features-1",
        created_at="2026-01-01T00:00:00",
        artifact_hash="abc",
    )
    with pytest.raises(FeatureSchemaMismatch, match="часовым поясом"):
        check_artifact(manifest, expected_schema_version="features-1", max_age_days=30)


def test_bad_timestamp_format_is_rejected() -> None:
    manifest = ArtifactManifest(
        analyzer_id="ml",
        analyzer_version="1.0",
        feature_schema_version="features-1",
        created_at="not-a-date",
        artifact_hash="abc",
    )
    with pytest.raises(FeatureSchemaMismatch, match="формат"):
        check_artifact(manifest, expected_schema_version="features-1", max_age_days=30)


def test_ml_config_versions_are_separated() -> None:
    from dataclasses import replace

    from school_lab.config import AnalysisMode, Settings

    settings = Settings()
    llm = replace(settings, mode=AnalysisMode.LLM)

    assert settings.config_version_for(AnalysisMode.ML) == settings.feature_schema_version
    assert llm.config_version_for(AnalysisMode.LLM) == llm.prompt_version
    assert settings.config_version() != llm.config_version()


def test_clock_helper_is_deterministic() -> None:
    clock = FakeClock()
    first = clock()
    clock.advance(60)
    assert (clock() - first).total_seconds() == 60
