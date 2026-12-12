from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import cast

from .analysis import AnalysisContext, AnalysisReport
from .analysis_service import analyze_with_registry
from .registry import AnalyzerRegistry


def import_factory(path: str) -> Callable[[], AnalyzerRegistry]:
    """Импортировать фабрику реестра по строке `модуль:функция`.

    Строка вместо объекта нужна процессному исполнителю: она
    сериализуется и восстанавливается в рабочем процессе.
    """
    module_name, separator, attribute = path.partition(":")
    if not separator or not module_name or not attribute:
        raise ValueError(f"Ожидается 'модуль:функция', получено: {path}")
    module = importlib.import_module(module_name)
    factory = getattr(module, attribute)
    if not callable(factory):
        raise TypeError(f"Фабрика реестра не вызывается: {path}")
    return cast(Callable[[], AnalyzerRegistry], factory)


def run_analyzer(
    analyzer_name: str,
    submission: object,
    context: AnalysisContext,
    registry: AnalyzerRegistry,
) -> AnalysisReport:
    """Синхронный запуск в потоке с переданным реестром."""
    from .models import Submission

    assert isinstance(submission, Submission)
    return analyze_with_registry(registry, submission, context, analyzer_name)


def run_analyzer_in_worker(
    analyzer_name: str,
    submission: object,
    context: AnalysisContext,
    registry_factory: str | None = None,
) -> AnalysisReport:
    """Точка входа процесса: собирает реестр внутри воркера."""
    from .models import Submission

    assert isinstance(submission, Submission)
    if registry_factory is None:
        from .application import build_registry

        registry = build_registry()
    else:
        registry = import_factory(registry_factory)()
    return analyze_with_registry(registry, submission, context, analyzer_name)
