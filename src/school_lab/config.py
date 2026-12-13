from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum


class AnalysisMode(StrEnum):
    ML = "ml"
    LLM = "llm"


DEFAULT_INPUT_MAX_CHARS = 20_000
DEFAULT_ARTIFACT_MAX_AGE_DAYS = 180


@dataclass(frozen=True, slots=True)
class Settings:
    mode: AnalysisMode = AnalysisMode.ML
    processing_version: str = "lab1-v1"
    feature_schema_version: str = "features-1"
    prompt_version: str = "prompt-1"
    input_max_chars: int = DEFAULT_INPUT_MAX_CHARS
    artifact_max_age_days: int = DEFAULT_ARTIFACT_MAX_AGE_DAYS

    def __post_init__(self) -> None:
        if self.input_max_chars < 1:
            raise ValueError("input_max_chars должен быть положительным")
        if self.artifact_max_age_days < 1:
            raise ValueError("artifact_max_age_days должен быть положительным")

    def config_version(self) -> str:
        """Версия конфигурации анализа: схема признаков для ML, промпт для LLM."""
        return self.config_version_for(self.mode)

    def config_version_for(self, mode: AnalysisMode) -> str:
        """Версия конфигурации для явно выбранного режима."""
        if mode is AnalysisMode.LLM:
            return self.prompt_version
        return self.feature_schema_version

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
    ) -> Settings:
        values = os.environ if env is None else env
        raw_mode = values.get("SCHOOL_LAB_MODE", AnalysisMode.ML.value)
        try:
            mode = AnalysisMode(raw_mode)
        except ValueError as exc:
            raise ValueError(f"Неподдерживаемый режим анализа: {raw_mode!r}") from exc

        processing_version = values.get(
            "SCHOOL_LAB_PROCESSING_VERSION",
            "lab1-v1",
        )
        if not processing_version.strip():
            raise ValueError("Версия обработки не должна быть пустой")

        feature_schema_version = values.get(
            "SCHOOL_LAB_FEATURE_SCHEMA_VERSION",
            "features-1",
        )
        if not feature_schema_version.strip():
            raise ValueError("Версия схемы признаков не должна быть пустой")

        prompt_version = values.get(
            "SCHOOL_LAB_PROMPT_VERSION",
            "prompt-1",
        )
        if not prompt_version.strip():
            raise ValueError("Версия шаблона запроса не должна быть пустой")

        return cls(
            mode=mode,
            processing_version=processing_version,
            feature_schema_version=feature_schema_version,
            prompt_version=prompt_version,
            input_max_chars=_env_int(values, "SCHOOL_LAB_INPUT_MAX_CHARS", DEFAULT_INPUT_MAX_CHARS),
            artifact_max_age_days=_env_int(
                values, "SCHOOL_LAB_ARTIFACT_MAX_AGE_DAYS", DEFAULT_ARTIFACT_MAX_AGE_DAYS
            ),
        )


def _env_int(values: Mapping[str, str], name: str, default: int) -> int:
    raw = values.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        parsed = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} должен быть целым числом") from exc
    if parsed < 1:
        raise ValueError(f"{name} должен быть положительным")
    return parsed
