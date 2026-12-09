from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from .config import AnalysisMode
from .models import Assignment, Submission

MetricValue = int | float | bool | str


@dataclass(frozen=True, slots=True)
class AnalysisContext:
    assignment: Assignment
    mode: AnalysisMode = AnalysisMode.ML


@dataclass(frozen=True, slots=True)
class AnalysisReport:
    submission_id: str
    analyzer: str
    findings: tuple[str, ...] = ()
    metrics: tuple[tuple[str, MetricValue], ...] = ()


@runtime_checkable
class Analyzer(Protocol):
    name: str

    def analyze(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> AnalysisReport: ...


class AnalysisRunner:
    def __init__(self, analyzers: Sequence[Analyzer]) -> None:
        self._analyzers = tuple(analyzers)

    @property
    def analyzers(self) -> tuple[Analyzer, ...]:
        return self._analyzers

    def analyze(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> tuple[AnalysisReport, ...]:
        return tuple(analyzer.analyze(submission, context) for analyzer in self._analyzers)
