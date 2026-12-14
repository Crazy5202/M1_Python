"""Классификация ошибок и политика повторов.

Задание ЛР 4 требует разделить постоянные (permanent) и временные
(transient) ошибки: первые не повторяются автоматически, вторые — с
ограничением. Здесь сосредоточена только эта политика, без знания о
хранилище заданий.

`RetryPolicy` принимает внедряемые `rng` и `clock`, поэтому тесты получают
детерминированные backoff и jitter и не спят по-настоящему.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BASE_DELAY_S = 0.5
DEFAULT_BACKOFF_FACTOR = 2.0
DEFAULT_MAX_DELAY_S = 30.0
DEFAULT_JITTER_RATIO = 0.2


class ErrorClass(StrEnum):
    """Как политика относится к коду ошибки."""

    PERMANENT = "permanent"
    TRANSIENT = "transient"


#: Временная недоступность модели/сети: единственные коды, которые
#: повторяются по умолчанию.
TRANSIENT_CODES: frozenset[str] = frozenset({"model_unavailable", "model_timeout"})

#: Ошибки, которые повторяются только по явным флагам политики.
FLAGGED_CODES: frozenset[str] = frozenset({"job_timeout", "internal_error", "interrupted"})

PERMANENT_CODES: frozenset[str] = frozenset(
    {
        "invalid_json",
        "schema_error",
        "unsupported_version",
        "invalid_source",
        "input_too_long",
        "invalid_model_response",
        "invalid_evidence",
        "feature_schema_mismatch",
        "stale_artifact",
        "analysis_error",
        "queue_full",
        "cancelled",
    }
)


def classify_error(code: str) -> ErrorClass:
    """Отнести код к permanent или transient.

    Неизвестный код считается постоянным: повторять незнакомый сбой
    опаснее, чем остановиться и показать его человеку.
    """
    if code in TRANSIENT_CODES or code in FLAGGED_CODES:
        return ErrorClass.TRANSIENT
    return ErrorClass.PERMANENT


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(slots=True)
class RetryPolicy:
    """Конечное число попыток с экспоненциальным backoff и jitter."""

    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    base_delay_s: float = DEFAULT_BASE_DELAY_S
    backoff_factor: float = DEFAULT_BACKOFF_FACTOR
    max_delay_s: float = DEFAULT_MAX_DELAY_S
    jitter_ratio: float = DEFAULT_JITTER_RATIO
    retry_job_timeout: bool = False
    retry_internal_error: bool = False
    retry_interrupted: bool = False
    rng: random.Random = field(default_factory=random.Random)
    clock: Callable[[], datetime] = _now

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts должен быть не меньше 1")
        if self.base_delay_s < 0:
            raise ValueError("base_delay_s не может быть отрицательным")
        if self.backoff_factor < 1:
            raise ValueError("backoff_factor должен быть не меньше 1")
        if self.max_delay_s < 0:
            raise ValueError("max_delay_s не может быть отрицательным")
        if not 0 <= self.jitter_ratio < 1:
            raise ValueError("jitter_ratio должен быть в диапазоне [0, 1)")

    def retries_enabled(self, code: str) -> bool:
        """Повторяет ли политика такой код ошибки при бесконечном лимите попыток."""
        if code in TRANSIENT_CODES:
            return True
        if code == "job_timeout":
            return self.retry_job_timeout
        if code == "internal_error":
            return self.retry_internal_error
        if code == "interrupted":
            return self.retry_interrupted
        return False

    def should_retry(self, code: str, attempt_no: int) -> bool:
        """Нужен ли ещё один запуск после попытки `attempt_no` с кодом `code`."""
        return attempt_no < self.max_attempts and self.retries_enabled(code)

    def exhausts_retries(self, code: str, attempt_no: int) -> bool:
        """Попытки исчерпаны: код повторяемый, но лимит уже достигнут.

        Постоянные ошибки не повторяются вообще и исчерпанием не считаются:
        у них остаётся собственный код.
        """
        return self.retries_enabled(code) and attempt_no >= self.max_attempts

    def delay_for(self, attempt_no: int) -> float:
        """Задержка перед следующей попыткой; jitter управляется `rng`."""
        exponent = max(attempt_no - 1, 0)
        base = min(self.base_delay_s * (self.backoff_factor**exponent), self.max_delay_s)
        if self.jitter_ratio == 0 or base == 0:
            return max(base, 0.0)
        spread = base * self.jitter_ratio
        return max(base + self.rng.uniform(-spread, spread), 0.0)

    def not_before(self, attempt_no: int) -> tuple[datetime, float]:
        """Момент, раньше которого попытку не забирать, и сама задержка."""
        delay = self.delay_for(attempt_no)
        wait = math.ceil(delay * 1000) / 1000
        from datetime import timedelta

        moment = self.clock().astimezone(UTC) + timedelta(seconds=wait)
        return moment, delay


__all__ = [
    "DEFAULT_BACKOFF_FACTOR",
    "DEFAULT_BASE_DELAY_S",
    "DEFAULT_JITTER_RATIO",
    "DEFAULT_MAX_ATTEMPTS",
    "DEFAULT_MAX_DELAY_S",
    "ErrorClass",
    "FLAGGED_CODES",
    "PERMANENT_CODES",
    "RetryPolicy",
    "TRANSIENT_CODES",
    "classify_error",
]
