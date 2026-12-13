"""Помощники тестов ЛР 4: управляемые сбои, часы, RNG и анализаторы."""

from __future__ import annotations

import random
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from school_lab.analysis import (
    AnalysisContext,
    AnalysisReport,
    Evidence,
    Finding,
    make_report,
)
from school_lab.jobs import JobError, JobErrorCode
from school_lab.models import Submission
from school_lab.retry import RetryPolicy


class FakeClock:
    """Детерминированные часы для backoff."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 12, 13, 12, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)


def policy(
    *,
    max_attempts: int = 3,
    base_delay_s: float = 0.0,
    retry_job_timeout: bool = False,
    retry_internal_error: bool = False,
    retry_interrupted: bool = False,
    seed: int = 7,
) -> RetryPolicy:
    """Политика без реальных ожиданий и с воспроизводимым jitter."""
    return RetryPolicy(
        max_attempts=max_attempts,
        base_delay_s=base_delay_s,
        backoff_factor=2.0,
        max_delay_s=5.0,
        jitter_ratio=0.2,
        retry_job_timeout=retry_job_timeout,
        retry_internal_error=retry_internal_error,
        retry_interrupted=retry_interrupted,
        rng=random.Random(seed),
        clock=FakeClock(),
    )


class OkAnalyzer:
    analyzer_id = "ok"
    analyzer_version = "1.0"

    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        return _report(submission, context, self.analyzer_id, self.analyzer_version)


class TransientAnalyzer:
    """Падает `failures` раз модельной ошибкой, затем отвечает успехом."""

    analyzer_id = "transient"
    analyzer_version = "1.0"

    def __init__(self, failures: int = 2) -> None:
        self.failures = failures
        self.calls = 0

    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        self.calls += 1
        if self.calls <= self.failures:
            raise JobError(JobErrorCode.MODEL_UNAVAILABLE, "модель недоступна")
        return _report(submission, context, self.analyzer_id, self.analyzer_version)


class PermanentAnalyzer:
    """Постоянная ошибка: повтор не должен происходить."""

    analyzer_id = "permanent"
    analyzer_version = "1.0"

    def __init__(self) -> None:
        self.calls = 0

    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        self.calls += 1
        raise JobError(JobErrorCode.INVALID_MODEL_RESPONSE, "невалидный ответ")


class TimeoutAnalyzer:
    analyzer_id = "timeout"
    analyzer_version = "1.0"

    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        raise JobError(JobErrorCode.JOB_TIMEOUT, "тайм-аут")


@dataclass
class CountingModel:
    """Модель, которая запоминает payload и возвращает заданный ответ."""

    response: Mapping[str, object]
    payloads: list[Mapping[str, object]] = field(default_factory=list)

    def generate(self, payload: Mapping[str, object]) -> object:
        self.payloads.append(dict(payload))
        return dict(self.response)


def _report(
    submission: Submission,
    context: AnalysisContext,
    analyzer_id: str,
    analyzer_version: str,
) -> AnalysisReport:
    finding = Finding(
        kind="rubric_feedback",
        score=None,
        evidence=(Evidence(submission.submission_id, "code", 1, 1),),
        explanation="Ок.",
    )
    return make_report(submission, context, analyzer_id, analyzer_version, (finding,))


__all__ = [
    "CountingModel",
    "FakeClock",
    "OkAnalyzer",
    "PermanentAnalyzer",
    "TimeoutAnalyzer",
    "TransientAnalyzer",
    "policy",
]
