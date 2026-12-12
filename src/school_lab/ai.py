from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from threading import BoundedSemaphore, Lock
from typing import Protocol, cast, runtime_checkable

from .analysis import (
    AnalysisContext,
    AnalysisFailure,
    AnalysisReport,
    Evidence,
    Finding,
    make_report,
)
from .errors import SubmissionError
from .jobs import JobError, JobErrorCode
from .models import Submission
from .parser import require_bool, require_fields, require_object, require_string


@dataclass(frozen=True, slots=True)
class PreparedInput:
    """Вход анализатора, отделённый от конкретного model-adapter."""

    submission_id: str
    text: str
    code: str
    requirements: tuple[str, ...]
    version: str

    def as_payload(self) -> dict[str, object]:
        return {
            "submission_id": self.submission_id,
            "text": self.text,
            "code": self.code,
            "requirements": list(self.requirements),
            "version": self.version,
        }


@runtime_checkable
class InputPreparer(Protocol):
    @property
    def version(self) -> str: ...

    def prepare(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> PreparedInput: ...


class FeatureInputPreparer:
    """ML-траектория: фиксирует версию схемы признаков."""

    version = "features-1"

    def prepare(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> PreparedInput:
        return PreparedInput(
            submission_id=submission.submission_id,
            text=submission.text,
            code=submission.code,
            requirements=context.assignment.requirements,
            version=self.version,
        )


class PromptInputPreparer:
    """LLM-траектория: фиксирует версию шаблона запроса."""

    version = "prompt-1"

    def prepare(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> PreparedInput:
        return PreparedInput(
            submission_id=submission.submission_id,
            text=submission.text,
            code=submission.code,
            requirements=context.assignment.requirements,
            version=self.version,
        )


@dataclass(frozen=True, slots=True)
class ModelFeedback:
    schema_version: int
    explanation: str
    review_required: bool


@runtime_checkable
class FeedbackBuilder(Protocol):
    def build(
        self,
        feedback: ModelFeedback,
        submission: Submission,
        context: AnalysisContext,
    ) -> Finding: ...


class RubricFeedbackBuilder:
    """Формирует доменное наблюдение из проверенного ответа модели."""

    def build(
        self,
        feedback: ModelFeedback,
        submission: Submission,
        context: AnalysisContext,
    ) -> Finding:
        return Finding(
            kind="rubric_feedback",
            score=None,
            evidence=(),
            explanation=feedback.explanation,
        )


@runtime_checkable
class ModelAdapter(Protocol):
    def generate(self, payload: Mapping[str, object]) -> object: ...


class LocalModelStub:
    """Локальная заглушка без сети; проверяет программную связку."""

    def __init__(self, explanation: str | None = None) -> None:
        self._explanation = explanation or (
            "Локальный stub принял данные. Семантическая корректность решения не проверена."
        )

    def generate(self, payload: Mapping[str, object]) -> object:
        return {
            "schema_version": 1,
            "explanation": self._explanation,
            "review_required": True,
        }


class ModelUnavailable(Exception):
    """Модельный адаптер недоступен (сеть, сервис, лимиты провайдера)."""


class InvalidModelResponse(AnalysisFailure):
    """Ответ модели не соответствует контракту; отдельный код задания."""


@dataclass(frozen=True, slots=True)
class BatchConfig:
    """Фиксированная конфигурация пакетной обработки модельных запросов."""

    batch_size: int = 1
    model_concurrency_limit: int = 1

    def __post_init__(self) -> None:
        if self.batch_size < 1:
            raise ValueError("batch_size должен быть не меньше 1")
        if self.model_concurrency_limit < 1:
            raise ValueError("model_concurrency_limit должен быть не меньше 1")

    def to_dict(self) -> dict[str, object]:
        return {
            "batch_size": self.batch_size,
            "model_concurrency_limit": self.model_concurrency_limit,
        }

    def config_hash(self) -> str:
        from .hashing import stable_hash

        return stable_hash(self.to_dict())


class LimitedModelAdapter:
    """Ограничивает конкурентные обращения к модельному адаптеру.

    Замена stub на настоящий адаптер не меняет управление заданием:
    снаружи тот же `ModelAdapter.generate`.
    """

    def __init__(
        self,
        inner: ModelAdapter,
        *,
        batch: BatchConfig | None = None,
        timeout_s: float | None = None,
    ) -> None:
        self._inner = inner
        self._batch = batch or BatchConfig()
        self._timeout_s = timeout_s
        self._semaphore = BoundedSemaphore(self._batch.model_concurrency_limit)
        self._lock = Lock()
        self._active = 0
        self.max_active = 0
        self.call_count = 0

    @property
    def batch_config(self) -> BatchConfig:
        return self._batch

    def generate(self, payload: Mapping[str, object]) -> object:
        return self._call(lambda: self._inner.generate(payload))

    def generate_batch(
        self,
        payloads: Sequence[Mapping[str, object]],
    ) -> list[object]:
        """Обработать пакеты фиксированного размера под одной квотой."""
        results: list[object] = []
        for start in range(0, len(payloads), self._batch.batch_size):
            chunk = tuple(payloads[start : start + self._batch.batch_size])
            results.extend(self._generate_chunk(chunk))
        return results

    def _generate_chunk(
        self,
        chunk: tuple[Mapping[str, object], ...],
    ) -> list[object]:
        return cast(
            list[object],
            self._call(lambda: [self._inner.generate(item) for item in chunk]),
        )

    def _call(self, operation: Callable[[], object]) -> object:
        if self._timeout_s:
            if not self._semaphore.acquire(timeout=self._timeout_s):
                raise JobError(
                    JobErrorCode.MODEL_TIMEOUT,
                    "Модельный адаптер не получил разрешение за отведённое время",
                )
        else:
            self._semaphore.acquire()
        with self._lock:
            self._active += 1
            self.max_active = max(self.max_active, self._active)
            self.call_count += 1
        try:
            return operation()
        except TimeoutError as exc:
            raise JobError(
                JobErrorCode.MODEL_TIMEOUT,
                "Модельный адаптер превысил тайм-аут",
            ) from exc
        except (ConnectionError, ModelUnavailable) as exc:
            raise JobError(
                JobErrorCode.MODEL_UNAVAILABLE,
                "Модельный адаптер недоступен",
            ) from exc
        finally:
            with self._lock:
                self._active -= 1
            self._semaphore.release()


def parse_feedback(raw: object) -> ModelFeedback:
    try:
        data = require_object(raw, "feedback")
        require_fields(
            data,
            frozenset({"schema_version", "explanation", "review_required"}),
        )
        version = data["schema_version"]
        if type(version) is not int or version != 1:
            raise SubmissionError(
                "schema_error",
                "schema_version",
                "Поддерживается версия ответа 1",
            )
        return ModelFeedback(
            schema_version=1,
            explanation=require_string(data["explanation"], "explanation"),
            review_required=require_bool(
                data["review_required"],
                "review_required",
            ),
        )
    except SubmissionError as exc:
        raise InvalidModelResponse(f"Ответ модели отклонён: {exc.field}: {exc.message}") from exc


class RequirementsAnalyzer:
    """Локальная эвристика: проверяет только наличие объявления solve."""

    analyzer_id = "requirements"
    analyzer_version = "1.0"

    def __init__(self, preparer: InputPreparer | None = None) -> None:
        self._preparer = preparer or FeatureInputPreparer()

    def analyze(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> AnalysisReport:
        prepared = self._preparer.prepare(submission, context)
        code_lines = prepared.code.splitlines()
        match_line = next(
            (number for number, line in enumerate(code_lines, 1) if "def solve" in line),
            None,
        )
        evidence = (
            (Evidence(submission.submission_id, "code", match_line, match_line),)
            if match_line is not None
            else ()
        )
        found = match_line is not None
        explanation = (
            f"Локальная проверка: объявление solve {'найдено' if found else 'не найдено'}. "
            f"Требований в задании: {len(prepared.requirements)}; "
            "поиск подстроки не доказывает корректность алгоритма."
        )
        finding = Finding(
            kind="rubric_feedback",
            score=None,
            evidence=evidence,
            explanation=explanation,
        )
        return make_report(
            submission,
            context,
            self.analyzer_id,
            self.analyzer_version,
            (finding,),
        )


class StubFeedbackAnalyzer:
    """Stub модели с тем же контрактом результата, что и локальный анализатор."""

    analyzer_id = "stub-feedback"
    analyzer_version = "1.0"

    def __init__(
        self,
        model: ModelAdapter,
        *,
        preparer: InputPreparer | None = None,
        builder: FeedbackBuilder | None = None,
    ) -> None:
        self._model = model
        self._preparer = preparer or PromptInputPreparer()
        self._builder = builder or RubricFeedbackBuilder()

    def analyze(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> AnalysisReport:
        prepared = self._preparer.prepare(submission, context)
        raw = self._model.generate(prepared.as_payload())
        feedback = parse_feedback(raw)
        finding = self._builder.build(feedback, submission, context)
        return make_report(
            submission,
            context,
            self.analyzer_id,
            self.analyzer_version,
            (finding,),
            review_required=feedback.review_required,
        )
