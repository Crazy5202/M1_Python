from __future__ import annotations

from typing import Literal

ErrorCode = Literal[
    "invalid_json",
    "schema_error",
    "unsupported_version",
    "conflict",
]


class SubmissionError(Exception):
    """Structured error raised by the submission domain."""

    def __init__(self, code: ErrorCode, field: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.field = field
        self.message = message

    def to_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "field": self.field,
            "message": self.message,
        }


class SchemaVersionError(RuntimeError):
    """Файл БД создан другой, несовместимой версией схемы."""


__all__ = ["ErrorCode", "SchemaVersionError", "SubmissionError"]
