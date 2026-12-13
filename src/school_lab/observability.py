"""Структурированные журналы заданий и сводка.

Задание ЛР 4 требует поля ``correlation_id``, ``job_id``, ``attempt_no``,
``status``, ``duration_ms``, ``error_code``, ``analyzer_version`` и запрещает
писать полный код сдачи, токены и секреты.

Здесь используется allowlist: в запись попадают только перечисленные поля
плюс короткое событие. Тексты сдачи и произвольные сообщения исключений в
журнал не передаются — для них есть отдельные поля-коды.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

LOGGER_NAME = "school_lab.jobs"

LOG_FIELDS: tuple[str, ...] = (
    "event",
    "correlation_id",
    "job_id",
    "attempt_id",
    "attempt_no",
    "status",
    "duration_ms",
    "error_code",
    "analyzer_version",
)

FORBIDDEN_LOG_KEYS: frozenset[str] = frozenset(
    {"text", "code", "token", "secret", "api_key", "password", "env", "payload"}
)


@dataclass(frozen=True, slots=True)
class JobLogRecord:
    """Одна запись журнала; чужие поля отбрасываются."""

    event: str
    correlation_id: str | None = None
    job_id: str | None = None
    attempt_id: str | None = None
    attempt_no: int | None = None
    status: str | None = None
    duration_ms: int | None = None
    error_code: str | None = None
    analyzer_version: str | None = None

    def to_dict(self) -> dict[str, object]:
        values: Mapping[str, object] = {
            "event": self.event,
            "correlation_id": self.correlation_id,
            "job_id": self.job_id,
            "attempt_id": self.attempt_id,
            "attempt_no": self.attempt_no,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "error_code": self.error_code,
            "analyzer_version": self.analyzer_version,
        }
        return {key: values[key] for key in LOG_FIELDS if values[key] is not None}

    def message(self) -> str:
        payload = {
            "ts": datetime.now(UTC).isoformat(),
            **self.to_dict(),
        }
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)


class JobLogger:
    """Пишет записи журнала, соблюдая allowlist полей."""

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self._logger = logger or logging.getLogger(LOGGER_NAME)

    def emit(self, record: JobLogRecord) -> None:
        self._logger.info(record.message())


class InMemoryLogHandler(logging.Handler):
    """Журнал в памяти для тестов и CLI-вывода."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[dict[str, object]] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            payload = json.loads(record.getMessage())
        except ValueError:
            return
        if isinstance(payload, dict):
            self.records.append(payload)


def configure_logging(*, log_file: str | Path | None = None, level: int = logging.INFO) -> None:
    """Настроить JSON-журнал заданий (файл и/или stderr)."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    if log_file is not None:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = logging.FileHandler(path, encoding="utf-8")
    else:
        handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.handlers.clear()
    logger.addHandler(handler)
    logger.propagate = False


def capture_handler() -> InMemoryLogHandler:
    """Подключить in-memory handler к журналу заданий."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.INFO)
    handler = InMemoryLogHandler()
    logger.addHandler(handler)
    return handler


def sanitize(value: Mapping[str, object]) -> dict[str, object]:
    """Оставить только разрешённые поля журнала."""
    return {key: item for key, item in value.items() if key in LOG_FIELDS}


__all__ = [
    "FORBIDDEN_LOG_KEYS",
    "InMemoryLogHandler",
    "JobLogRecord",
    "JobLogger",
    "LOGGER_NAME",
    "LOG_FIELDS",
    "capture_handler",
    "configure_logging",
    "sanitize",
]
