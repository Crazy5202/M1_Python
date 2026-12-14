from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum


class AnalysisMode(StrEnum):
    ML = "ml"
    LLM = "llm"


class ModelProvider(StrEnum):
    """Откуда берётся модельный ответ.

    ``stub`` — локальная детерминированная заглушка без сети (режим релиза по
    умолчанию); ``http`` — внешний OpenAI-совместимый провайдер, включаемый
    только конфигурацией.
    """

    STUB = "stub"
    HTTP = "http"


DEFAULT_INPUT_MAX_CHARS = 20_000
DEFAULT_ARTIFACT_MAX_AGE_DAYS = 180
DEFAULT_MODEL_URL = "http://127.0.0.1:8080/v1/chat/completions"
DEFAULT_MODEL_NAME = "gpt-4o-mini"
DEFAULT_MODEL_TIMEOUT_S = 30.0


@dataclass(frozen=True, slots=True)
class Settings:
    mode: AnalysisMode = AnalysisMode.ML
    processing_version: str = "lab1-v1"
    feature_schema_version: str = "features-1"
    prompt_version: str = "prompt-1"
    input_max_chars: int = DEFAULT_INPUT_MAX_CHARS
    artifact_max_age_days: int = DEFAULT_ARTIFACT_MAX_AGE_DAYS
    model_provider: ModelProvider = ModelProvider.STUB
    model_url: str = DEFAULT_MODEL_URL
    model_name: str = DEFAULT_MODEL_NAME
    model_timeout_s: float = DEFAULT_MODEL_TIMEOUT_S
    model_api_key_env: str | None = None

    def __post_init__(self) -> None:
        if self.input_max_chars < 1:
            raise ValueError("input_max_chars должен быть положительным")
        if self.artifact_max_age_days < 1:
            raise ValueError("artifact_max_age_days должен быть положительным")
        if self.model_timeout_s <= 0:
            raise ValueError("model_timeout_s должен быть положительным")
        if not self.model_url.strip():
            raise ValueError("model_url не должен быть пустым")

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

        raw_provider = values.get("SCHOOL_LAB_MODEL_PROVIDER", ModelProvider.STUB.value)
        try:
            model_provider = ModelProvider(raw_provider)
        except ValueError as exc:
            raise ValueError(f"Неподдерживаемый провайдер модели: {raw_provider!r}") from exc

        model_url = values.get("SCHOOL_LAB_MODEL_URL", DEFAULT_MODEL_URL)
        if not model_url.strip():
            raise ValueError("URL провайдера модели не должен быть пустым")

        model_api_key_env = values.get("SCHOOL_LAB_MODEL_API_KEY_ENV") or None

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
            model_provider=model_provider,
            model_url=model_url,
            model_name=values.get("SCHOOL_LAB_MODEL_NAME", DEFAULT_MODEL_NAME),
            model_timeout_s=_env_float(
                values, "SCHOOL_LAB_MODEL_TIMEOUT_S", DEFAULT_MODEL_TIMEOUT_S
            ),
            model_api_key_env=model_api_key_env,
        )

    def provenance(self) -> dict[str, object]:
        """Публичное описание конфигурации без значения ключа провайдера."""
        return {
            "mode": self.mode.value,
            "processing_version": self.processing_version,
            "feature_schema_version": self.feature_schema_version,
            "prompt_version": self.prompt_version,
            "model_provider": self.model_provider.value,
            "model_name": self.model_name,
            "model_url": self.model_url,
            "model_api_key_env": self.model_api_key_env,
        }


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


def _env_float(values: Mapping[str, str], name: str, default: float) -> float:
    raw = values.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        parsed = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} должен быть числом") from exc
    if parsed <= 0:
        raise ValueError(f"{name} должен быть положительным")
    return parsed
