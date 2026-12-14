from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .ai import (
    BatchConfig,
    HttpModelAdapter,
    LimitedModelAdapter,
    LocalModelStub,
    ModelAdapter,
    RequirementsAnalyzer,
    StubFeedbackAnalyzer,
)
from .analysis import AnalysisContext, AnalysisReport, Analyzer
from .analysis_service import AnalysisService
from .analyzers import (
    DeclarationAnalyzer,
    LengthAnalyzer,
    TemplateAnalyzer,
)
from .artifacts import (
    ArtifactManifest,
    ArtifactManifestSource,
    check_from_settings,
)
from .config import ModelProvider, Settings
from .models import Submission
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


class CheckedArtifactAnalyzer:
    """Обёртка анализатора: перед запуском проверяет манифест артефакта.

    Несовместимая схема признаков или устаревший артефакт поднимаются до
    вызова внутреннего анализатора как постоянные `JobError`; повтор тогда
    не выполняется.
    """

    def __init__(
        self,
        inner: Analyzer,
        source: ArtifactManifestSource,
        settings: Settings,
    ) -> None:
        self._inner = inner
        self._source = source
        self._settings = settings
        self.analyzer_id = inner.analyzer_id
        self.analyzer_version = inner.analyzer_version

    def analyze(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> AnalysisReport:
        manifest = self._source.manifest()
        if manifest is not None:
            check_from_settings(manifest, self._settings)
        return self._inner.analyze(submission, context)


def build_model_adapter(settings: Settings) -> ModelAdapter:
    """Выбрать модельный адаптер по конфигурации.

    `stub` (по умолчанию) не требует сети и работает в релизе; `http`
    подключает внешний провайдер. Выбор не меняет контракт `ModelAdapter`.
    """
    if settings.model_provider is ModelProvider.HTTP:
        return HttpModelAdapter(
            settings.model_url,
            model=settings.model_name,
            api_key_env=settings.model_api_key_env,
            timeout_s=settings.model_timeout_s,
        )
    return LocalModelStub()


def build_registry(
    model: ModelAdapter | None = None,
    *,
    settings: Settings | None = None,
    artifacts: Mapping[str, ArtifactManifest] | None = None,
) -> AnalyzerRegistry:
    """Собрать стандартный реестр анализаторов.

    `settings` задаёт лимит входа и параметры проверки артефактов;
    `artifacts` — манифесты обученных моделей по analyzer_id. Анализаторы с
    манифестом проверяются перед запуском.
    """
    active = settings or Settings()
    manifests = dict(artifacts or {})
    registry = AnalyzerRegistry()
    registry.register("length", LengthAnalyzer)
    registry.register("template", TemplateAnalyzer)
    registry.register("declaration", DeclarationAnalyzer)
    registry.register(
        "requirements",
        lambda: RequirementsAnalyzer(max_chars=active.input_max_chars),
    )
    adapter = model or build_model_adapter(active)

    def feedback() -> Analyzer:
        manifest = manifests.get("stub-feedback")
        analyzer = StubFeedbackAnalyzer(adapter, max_chars=active.input_max_chars)
        if manifest is None:
            return analyzer
        return CheckedArtifactAnalyzer(analyzer, _StaticManifest(manifest), active)

    registry.register("stub-feedback", feedback)
    return registry


class _StaticManifest:
    """Источник фиксированного манифеста для проверки артефакта."""

    def __init__(self, manifest: ArtifactManifest) -> None:
        self._manifest = manifest

    def manifest(self) -> ArtifactManifest:
        return self._manifest


def build_registry_with_limits(
    *,
    model_concurrency_limit: int = 4,
    batch_size: int = 1,
    model_timeout_s: float | None = None,
    inner: ModelAdapter | None = None,
    settings: Settings | None = None,
    artifacts: Mapping[str, ArtifactManifest] | None = None,
) -> AnalyzerRegistry:
    """Реестр с ограниченным модельным адаптером для конкурентного запуска."""
    adapter = LimitedModelAdapter(
        inner or build_model_adapter(settings or Settings()),
        batch=BatchConfig(
            batch_size=batch_size,
            model_concurrency_limit=model_concurrency_limit,
        ),
        timeout_s=model_timeout_s,
    )
    return build_registry(adapter, settings=settings, artifacts=artifacts)


def build_application(
    model: ModelAdapter | None = None,
    *,
    settings: Settings | None = None,
) -> Application:
    repository = InMemorySubmissionRepository()
    registry = build_registry(model, settings=settings)
    return Application(
        repository=repository,
        submission_service=SubmissionService(repository),
        analysis_service=AnalysisService(repository, registry),
        registry=registry,
    )
