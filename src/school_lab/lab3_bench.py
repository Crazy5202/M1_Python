"""Синтетические анализаторы для замеров ЛР 3.

Модуль импортируемый: процессный исполнитель собирает реестр в рабочем
процессе по строке ``school_lab.lab3_bench:cpu_registry``. В продакшн-
траектории эти анализаторы не регистрируются.
"""

from __future__ import annotations

import time

from .analysis import (
    AnalysisContext,
    AnalysisReport,
    Evidence,
    Finding,
    make_report,
)
from .models import Submission
from .registry import AnalyzerRegistry

CPU_ANALYZER = "cpu-bench"
SLEEP_ANALYZER = "sleep-bench"


class CpuAnalyzer:
    """Чистый Python-цикл: показывает цену GIL для потоков."""

    analyzer_id = CPU_ANALYZER
    analyzer_version = "1.0"

    def __init__(self, iterations: int = 400_000) -> None:
        self.iterations = iterations

    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        total = 0
        for index in range(self.iterations):
            total += index * index % 7
        finding = Finding(
            kind="rubric_feedback",
            score=None,
            evidence=(Evidence(submission.submission_id, "code", 1, 1),),
            explanation=f"CPU-нагрузка завершена, контрольная сумма {total % 1000}.",
        )
        return make_report(
            submission,
            context,
            self.analyzer_id,
            self.analyzer_version,
            (finding,),
        )


class SleepAnalyzer:
    """Имитация внешнего вызова: потоки здесь эффективны."""

    analyzer_id = SLEEP_ANALYZER
    analyzer_version = "1.0"

    def __init__(self, delay: float = 0.02) -> None:
        self.delay = delay

    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        time.sleep(self.delay)
        finding = Finding(
            kind="rubric_feedback",
            score=None,
            evidence=(),
            explanation="Ожидание внешнего вызова завершено.",
        )
        return make_report(
            submission,
            context,
            self.analyzer_id,
            self.analyzer_version,
            (finding,),
        )


def cpu_registry(iterations: int = 400_000) -> AnalyzerRegistry:
    registry = AnalyzerRegistry()
    registry.register(CPU_ANALYZER, lambda: CpuAnalyzer(iterations))
    return registry


def sleep_registry(delay: float = 0.02) -> AnalyzerRegistry:
    registry = AnalyzerRegistry()
    registry.register(SLEEP_ANALYZER, lambda: SleepAnalyzer(delay))
    return registry


__all__ = [
    "CPU_ANALYZER",
    "SLEEP_ANALYZER",
    "CpuAnalyzer",
    "SleepAnalyzer",
    "cpu_registry",
    "sleep_registry",
]
