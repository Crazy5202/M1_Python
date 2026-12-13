"""Проверки ML-артефакта: совместимость схемы признаков и свежесть.

Устаревший артефакт или несовместимая схема признаков — постоянные ошибки:
повтор не поможет, нужен новый артефакт или ручной разбор.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol, runtime_checkable

from .config import Settings
from .jobs import JobError, JobErrorCode


class FeatureSchemaMismatch(JobError):
    """Артефакт обучен на другой схеме признаков."""

    def __init__(self, message: str) -> None:
        super().__init__(JobErrorCode.FEATURE_SCHEMA_MISMATCH, message)


class StaleArtifact(JobError):
    """Артефакт старше допустимого возраста."""

    def __init__(self, message: str) -> None:
        super().__init__(JobErrorCode.STALE_ARTIFACT, message)


@dataclass(frozen=True, slots=True)
class ArtifactManifest:
    """Минимальное описание обученного артефакта."""

    analyzer_id: str
    analyzer_version: str
    feature_schema_version: str
    created_at: str
    artifact_hash: str


def check_artifact(
    manifest: ArtifactManifest,
    *,
    expected_schema_version: str,
    max_age_days: int,
    now: datetime | None = None,
) -> None:
    """Отклонить несовместимый или устаревший артефакт."""
    if manifest.feature_schema_version != expected_schema_version:
        raise FeatureSchemaMismatch(
            "Схема признаков артефакта не совпадает с текущей: "
            f"{manifest.feature_schema_version} != {expected_schema_version}"
        )
    try:
        created = datetime.fromisoformat(manifest.created_at)
    except ValueError as exc:
        raise FeatureSchemaMismatch("Время создания артефакта имеет неверный формат") from exc
    if created.tzinfo is None:
        raise FeatureSchemaMismatch("Время создания артефакта должно быть с часовым поясом")
    moment = now or datetime.now(UTC)
    if moment - created > timedelta(days=max_age_days):
        raise StaleArtifact(f"Артефакт старше {max_age_days} дней: создан {created.isoformat()}")


@runtime_checkable
class ArtifactManifestSource(Protocol):
    """Источник манифеста артефакта, обученного для анализатора."""

    def manifest(self) -> ArtifactManifest | None: ...


def check_from_settings(
    manifest: ArtifactManifest,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> None:
    """Проверить артефакт по текущим настройкам анализа.

    Артефакт — обученная ML-модель, поэтому схема сверяется с
    `feature_schema_version`; предел возраста берётся из
    `artifact_max_age_days`. Явные аргументы `check_artifact` остаются для
    точечных вызовов.
    """
    check_artifact(
        manifest,
        expected_schema_version=settings.feature_schema_version,
        max_age_days=settings.artifact_max_age_days,
        now=now,
    )


__all__ = [
    "ArtifactManifest",
    "ArtifactManifestSource",
    "FeatureSchemaMismatch",
    "StaleArtifact",
    "check_artifact",
    "check_from_settings",
]
