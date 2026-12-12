from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from concurrent.futures import Executor as ConcurrentExecutor
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypeVar, runtime_checkable

from .analysis import AnalysisContext, AnalysisReport
from .hashing import stable_hash
from .models import Submission
from .registry import AnalyzerRegistry
from .worker import import_factory, run_analyzer, run_analyzer_in_worker

ExecutorName = Literal["thread", "process"]
T = TypeVar("T")

DEFAULT_CONCURRENCY = 4
DEFAULT_QUEUE_LIMIT = 64
DEFAULT_TIMEOUT_S = 30.0
DEFAULT_BATCH_SIZE = 1


@dataclass(frozen=True, slots=True)
class ExecutionConfig:
    """Параметры исполнения; хеш не смешивается с config_hash анализа."""

    executor: ExecutorName = "thread"
    concurrency_limit: int = DEFAULT_CONCURRENCY
    queue_limit: int = DEFAULT_QUEUE_LIMIT
    timeout_s: float = DEFAULT_TIMEOUT_S
    batch_size: int = DEFAULT_BATCH_SIZE
    model_concurrency_limit: int = DEFAULT_CONCURRENCY
    fail_fast: bool = False

    def __post_init__(self) -> None:
        if self.executor not in ("thread", "process"):
            raise ValueError(f"Неизвестный исполнитель: {self.executor}")
        if self.concurrency_limit < 1:
            raise ValueError("concurrency_limit должен быть не меньше 1")
        if self.queue_limit < 1:
            raise ValueError("queue_limit должен быть не меньше 1")
        if not self.timeout_s > 0:
            raise ValueError("timeout должен быть положительным")
        if self.batch_size < 1:
            raise ValueError("batch_size должен быть не меньше 1")
        if self.model_concurrency_limit < 1:
            raise ValueError("model_concurrency_limit должен быть не меньше 1")

    def to_dict(self) -> dict[str, object]:
        return {
            "executor": self.executor,
            "concurrency_limit": self.concurrency_limit,
            "queue_limit": self.queue_limit,
            "timeout_s": self.timeout_s,
            "batch_size": self.batch_size,
            "model_concurrency_limit": self.model_concurrency_limit,
            "fail_fast": self.fail_fast,
        }

    def config_hash(self) -> str:
        return stable_hash(self.to_dict())


@runtime_checkable
class ExecutorPort(Protocol):
    async def run(
        self,
        analyzer_name: str,
        submission: Submission,
        context: AnalysisContext,
    ) -> AnalysisReport: ...

    def shutdown(self) -> None: ...


class Executor:
    """Обёртка над пулом потоков или процессов с ожиданием в event loop.

    Потоки используют переданный реестр и подходят для адаптеров с
    внешними вызовами; процессы получают реестр, собранный внутри воркера,
    и дают настоящий параллелизм для CPU-анализов.
    """

    def __init__(
        self,
        config: ExecutionConfig,
        *,
        registry: AnalyzerRegistry | None = None,
        registry_factory: str | None = None,
    ) -> None:
        self.config = config
        self._registry = registry
        self._registry_factory = registry_factory
        self._pool: ConcurrentExecutor | None = None

    @property
    def pool(self) -> ConcurrentExecutor:
        if self._pool is None:
            if self.config.executor == "process":
                self._pool = ProcessPoolExecutor(
                    max_workers=self.config.concurrency_limit,
                )
            else:
                self._pool = ThreadPoolExecutor(
                    max_workers=self.config.concurrency_limit,
                )
        return self._pool

    def _submit(
        self,
        analyzer_name: str,
        submission: Submission,
        context: AnalysisContext,
    ) -> Any:
        if self.config.executor == "process":
            return self.pool.submit(
                run_analyzer_in_worker,
                analyzer_name,
                submission,
                context,
                self._registry_factory,
            )
        if self._registry is None:
            raise ValueError("Для исполнения в потоках требуется реестр анализаторов")
        return self.pool.submit(
            run_analyzer,
            analyzer_name,
            submission,
            context,
            self._registry,
        )

    async def run(
        self,
        analyzer_name: str,
        submission: Submission,
        context: AnalysisContext,
    ) -> AnalysisReport:
        loop = asyncio.get_running_loop()
        future = self._submit(analyzer_name, submission, context)
        return await asyncio.wrap_future(future, loop=loop)

    def shutdown(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=True, cancel_futures=True)
            self._pool = None


def run_coroutine_sync[T](factory: Callable[[], Coroutine[Any, Any, T]]) -> T:
    """Запустить корутину из синхронного CLI без вложенного event loop."""
    return asyncio.run(factory())


__all__ = [
    "DEFAULT_BATCH_SIZE",
    "DEFAULT_CONCURRENCY",
    "DEFAULT_QUEUE_LIMIT",
    "DEFAULT_TIMEOUT_S",
    "ExecutionConfig",
    "Executor",
    "ExecutorName",
    "ExecutorPort",
    "import_factory",
    "run_analyzer",
    "run_analyzer_in_worker",
    "run_coroutine_sync",
]
