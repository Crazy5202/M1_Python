from __future__ import annotations

from dataclasses import dataclass

from .ai import LocalModelStub, RequirementsAnalyzer, StubFeedbackAnalyzer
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


def build_registry() -> AnalyzerRegistry:
    registry = AnalyzerRegistry()
    registry.register("length", LengthAnalyzer)
    registry.register("template", TemplateAnalyzer)
    registry.register("declaration", DeclarationAnalyzer)
    registry.register("requirements", RequirementsAnalyzer)
    registry.register(
        "stub-feedback",
        lambda: StubFeedbackAnalyzer(LocalModelStub()),
    )
    return registry


def build_application() -> Application:
    repository = InMemorySubmissionRepository()
    registry = build_registry()
    return Application(
        repository=repository,
        submission_service=SubmissionService(repository),
        analysis_service=AnalysisService(repository, registry),
        registry=registry,
    )
