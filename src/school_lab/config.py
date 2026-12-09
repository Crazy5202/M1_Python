from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum


class AnalysisMode(StrEnum):
    ML = "ml"
    LLM = "llm"


@dataclass(frozen=True, slots=True)
class Settings:
    mode: AnalysisMode = AnalysisMode.ML
    processing_version: str = "lab1-v1"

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
        return cls(
            mode=mode,
            processing_version=processing_version,
        )
