from __future__ import annotations

from dataclasses import dataclass

from .ai import (
    BatchConfig,
    LimitedModelAdapter,
    LocalModelStub,
    ModelAdapter,
    RequirementsAnalyzer,
    StubFeedbackAnalyzer,
)
from .analysis_service import AnalysisService
from .analyzers import (
    DeclarationAnalyzer,
    LengthAnalyzer,
    TemplateAnalyzer,
)
from .registry import AnalyzerRegistry
from .repository import InMemorySubmissionRepository
from .service import SubmissionService

DEFAULT_ANALYZERS: tuple[str, ...] = ("length", "template")


@dataclass(frozen=True, slots=True)
class Application:
    repository: InMemorySubmissionRepository
    submission_service: SubmissionService
    analysis_service: AnalysisService
    registry: AnalyzerRegistry


def build_registry(model: ModelAdapter | None = None) -> AnalyzerRegistry:
    registry = AnalyzerRegistry()
    registry.register("length", LengthAnalyzer)
    registry.register("template", TemplateAnalyzer)
    registry.register("declaration", DeclarationAnalyzer)
    registry.register("requirements", RequirementsAnalyzer)
    adapter = model or LocalModelStub()
    registry.register(
        "stub-feedback",
        lambda: StubFeedbackAnalyzer(adapter),
    )
    return registry


def build_registry_with_limits(
    *,
    model_concurrency_limit: int = 4,
    batch_size: int = 1,
    model_timeout_s: float | None = None,
    inner: ModelAdapter | None = None,
) -> AnalyzerRegistry:
    """Реестр с ограниченным модельным адаптером для конкурентного запуска."""
    adapter = LimitedModelAdapter(
        inner or LocalModelStub(),
        batch=BatchConfig(
            batch_size=batch_size,
            model_concurrency_limit=model_concurrency_limit,
        ),
        timeout_s=model_timeout_s,
    )
    return build_registry(adapter)


def build_application(model: ModelAdapter | None = None) -> Application:
    repository = InMemorySubmissionRepository()
    registry = build_registry(model)
    return Application(
        repository=repository,
        submission_service=SubmissionService(repository),
        analysis_service=AnalysisService(repository, registry),
        registry=registry,
    )
