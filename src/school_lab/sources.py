from __future__ import annotations

import copy
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TextIO, runtime_checkable

from .errors import SubmissionError
from .parser import decode_json


@dataclass(frozen=True, slots=True)
class SourceRecord:
    line_no: int
    raw: object = None
    error: SubmissionError | None = None


@runtime_checkable
class SubmissionSource(Protocol):
    def open(self) -> AbstractContextManager[Iterator[SourceRecord]]: ...


class InMemorySource:
    """Источник записей из коллекции; потребитель получает глубокие копии."""

    def __init__(self, values: list[dict[str, object]]) -> None:
        self._values = copy.deepcopy(values)
        self.last_closed: bool | None = None

    @contextmanager
    def open(self) -> Iterator[Iterator[SourceRecord]]:
        self.last_closed = False
        try:
            yield self._records()
        finally:
            self.last_closed = True

    def _records(self) -> Iterator[SourceRecord]:
        for number, raw in enumerate(self._values, start=1):
            yield SourceRecord(number, copy.deepcopy(raw))


class JSONLSource:
    """Построчный JSONL-источник; файлом владеет контекстный менеджер."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.last_closed: bool | None = None

    @contextmanager
    def open(self) -> Iterator[Iterator[SourceRecord]]:
        handle = self.path.open("r", encoding="utf-8")
        try:
            with handle:
                yield self._records(handle)
        finally:
            self.last_closed = handle.closed

    @staticmethod
    def _records(handle: TextIO) -> Iterator[SourceRecord]:
        for number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                raw = decode_json(line)
            except SubmissionError as exc:
                yield SourceRecord(number, error=exc)
            else:
                yield SourceRecord(number, raw=raw)
