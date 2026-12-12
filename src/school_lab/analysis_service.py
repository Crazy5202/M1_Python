from __future__ import annotations

from collections.abc import Iterable

from .analysis import (
    AnalysisContext,
    AnalysisFailure,
    AnalysisReport,
    Analyzer,
    validate_report,
)
from .models import Submission
from .registry import AnalyzerRegistry
from .repository import SubmissionRepository


def analyze_with_registry(
    registry: AnalyzerRegistry,
    submission: Submission,
    context: AnalysisContext,
    analyzer_name: str,
) -> AnalysisReport:
    """Один синхронный запуск анализатора с проверкой контракта отчёта.

    Функция не зависит от репозитория и пригодна для вызова в рабочем
    процессе исполнителя.
    """
    if submission.assignment_id != context.assignment.assignment_id:
        raise AnalysisFailure("Требуется контекст соответствующего задания")
    analyzer = registry.create(analyzer_name)
    report = analyzer.analyze(submission, context)
    validate_report(report, submission, context)
    if (
        report.analyzer_id != analyzer.analyzer_id
        or report.analyzer_version != analyzer.analyzer_version
    ):
        raise AnalysisFailure("Отчёт не соответствует вызванному анализатору")
    return report


class AnalysisService:
    """Центральный сервис выбирает анализатор по реестру, без if/elif по классам."""

    def __init__(
        self,
        repository: SubmissionRepository,
        registry: AnalyzerRegistry,
    ) -> None:
        self.repository = repository
        self.registry = registry

    def run(
        self,
        submission_id: str,
        analyzer_name: str,
        context: AnalysisContext,
    ) -> AnalysisReport:
        submission = self.repository.get(submission_id)
        if submission is None:
            raise AnalysisFailure("Анализ возможен после приёма сдачи")
        return analyze_with_registry(self.registry, submission, context, analyzer_name)

    def run_all(
        self,
        submission_id: str,
        context: AnalysisContext,
        analyzer_names: Iterable[str] | None = None,
    ) -> tuple[AnalysisReport, ...]:
        names = self.registry.names if analyzer_names is None else tuple(analyzer_names)
        return tuple(self.run(submission_id, name, context) for name in names)

    def available_analyzers(self) -> tuple[Analyzer, ...]:
        return tuple(self.registry.create(name) for name in self.registry.names)
