from __future__ import annotations

from collections.abc import Callable

from .analysis import AnalysisFailure, Analyzer

AnalyzerFactory = Callable[[], Analyzer]


class AnalyzerRegistry:
    """Реестр фабрик анализаторов, передаваемый сервису при сборке."""

    def __init__(self) -> None:
        self._factories: dict[str, AnalyzerFactory] = {}

    def register(self, name: str, factory: AnalyzerFactory) -> None:
        if not name.strip() or name in self._factories:
            raise AnalysisFailure("Требуется непустое уникальное имя анализатора")
        self._factories[name] = factory

    def create(self, name: str) -> Analyzer:
        try:
            factory = self._factories[name]
        except KeyError as exc:
            raise AnalysisFailure(f"Неизвестный анализатор: {name}") from exc
        analyzer = factory()
        if analyzer.analyzer_id != name:
            raise AnalysisFailure("Имя регистрации не совпадает с analyzer_id")
        return analyzer

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._factories))

    def __len__(self) -> int:
        return len(self._factories)
