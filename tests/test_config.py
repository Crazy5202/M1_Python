from __future__ import annotations

import pytest

from school_lab.config import AnalysisMode, Settings


def test_default_settings() -> None:
    settings = Settings.from_env({})

    assert settings.mode is AnalysisMode.ML
    assert settings.processing_version == "lab1-v1"


def test_reads_llm_mode_from_environment() -> None:
    settings = Settings.from_env({"SCHOOL_LAB_MODE": "llm"})

    assert settings.mode is AnalysisMode.LLM


def test_reads_processing_version_from_environment() -> None:
    settings = Settings.from_env({"SCHOOL_LAB_PROCESSING_VERSION": "lab1-v2"})

    assert settings.processing_version == "lab1-v2"


def test_rejects_unknown_mode() -> None:
    with pytest.raises(ValueError, match="Неподдерживаемый режим"):
        Settings.from_env({"SCHOOL_LAB_MODE": "unknown"})


def test_rejects_blank_processing_version() -> None:
    with pytest.raises(ValueError, match="Версия обработки"):
        Settings.from_env({"SCHOOL_LAB_PROCESSING_VERSION": "   "})
