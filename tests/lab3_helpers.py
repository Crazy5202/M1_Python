from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field

from school_lab.ai import ModelAdapter
from school_lab.analysis import (
    AnalysisContext,
    AnalysisFailure,
    AnalysisReport,
    Evidence,
    Finding,
    make_report,
)
from school_lab.models import Submission


@dataclass
class Probe:
    """Счётчик одновременных вызовов и журнал длительности."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    active: int = 0
    max_active: int = 0
    calls: int = 0
    durations: list[float] = field(default_factory=list)

    def enter(self) -> None:
        with self.lock:
            self.active += 1
            self.calls += 1
            self.max_active = max(self.max_active, self.active)

    def leave(self, started: float) -> None:
        with self.lock:
            self.active -= 1
            self.durations.append(time.perf_counter() - started)


class SlowAnalyzer:
    """Управляемая задержка, ошибка или зависание для тестов лимитов."""

    analyzer_id = "slow"
    analyzer_version = "1.0"

    def __init__(
        self,
        *,
        delay: float = 0.05,
        probe: Probe | None = None,
        fail_with: Exception | None = None,
        hang_event: threading.Event | None = None,
        make_finding: bool = True,
        analyzer_id: str = "slow",
    ) -> None:
        self.delay = delay
        self.probe = probe or Probe()
        self.fail_with = fail_with
        self.hang_event = hang_event
        self.make_finding = make_finding
        self.analyzer_id = analyzer_id

    def analyze(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> AnalysisReport:
        started = time.perf_counter()
        self.probe.enter()
        try:
            if self.hang_event is not None:
                self.hang_event.wait()
            else:
                time.sleep(self.delay)
            if self.fail_with is not None:
                raise self.fail_with
        finally:
            self.probe.leave(started)
        finding = Finding(
            kind="rubric_feedback",
            score=None,
            evidence=(Evidence(submission.submission_id, "code", 1, 1),),
            explanation="Тестовый анализатор с управляемой задержкой.",
        )
        return make_report(
            submission,
            context,
            self.analyzer_id,
            self.analyzer_version,
            (finding,),
        )


class FlakyAnalyzer(SlowAnalyzer):
    """Падает на первом вызове и работает дальше; проверяет collect-errors."""

    analyzer_id = "flaky"
    analyzer_version = "1.0"

    def __init__(self, **kwargs: object) -> None:
        super().__init__(delay=0.0, **kwargs)  # type: ignore[arg-type]
        self._seen = 0
        self._lock = threading.Lock()

    def analyze(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> AnalysisReport:
        with self._lock:
            self._seen += 1
            failed = self._seen % 2 == 1
        if failed:
            raise AnalysisFailure("Управляемый сбой тестового анализатора")
        return super().analyze(submission, context)


class ErrorModel:
    """Модельный адаптер, возвращающий ошибку выбранного типа."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    def generate(self, payload: Mapping[str, object]) -> object:
        raise self.error


class SlowModel:
    """Модель с задержкой и счётчиком конкурентных вызовов."""

    def __init__(self, delay: float = 0.05) -> None:
        self.delay = delay
        self.probe = Probe()

    def generate(self, payload: Mapping[str, object]) -> object:
        started = time.perf_counter()
        self.probe.enter()
        try:
            time.sleep(self.delay)
        finally:
            self.probe.leave(started)
        return {
            "schema_version": 1,
            "explanation": "Ответ медленной модели.",
            "review_required": False,
        }


class CountingAdapter:
    """Адаптер-обёртка, проверяющий, что интерфейс ModelAdapter не изменился."""

    def __init__(self) -> None:
        self.payloads: list[Mapping[str, object]] = []

    def generate(self, payload: Mapping[str, object]) -> object:
        self.payloads.append(payload)
        return {
            "schema_version": 1,
            "explanation": "Счётчик вызовов.",
            "review_required": True,
        }


def assert_model_adapter(value: object) -> None:
    assert isinstance(value, ModelAdapter)


__all__ = [
    "CountingAdapter",
    "ErrorModel",
    "FlakyAnalyzer",
    "Probe",
    "SlowAnalyzer",
    "SlowModel",
    "assert_model_adapter",
]
