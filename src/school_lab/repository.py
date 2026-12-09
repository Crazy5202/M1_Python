from __future__ import annotations

from typing import Protocol, runtime_checkable

from .errors import SubmissionError
from .models import Submission


@runtime_checkable
class SubmissionRepository(Protocol):
    def get(self, submission_id: str) -> Submission | None: ...

    def add(self, submission: Submission) -> None: ...

    def __len__(self) -> int: ...


class InMemorySubmissionRepository:
    def __init__(self) -> None:
        self._items: dict[str, Submission] = {}

    def get(self, submission_id: str) -> Submission | None:
        return self._items.get(submission_id)

    def add(self, submission: Submission) -> None:
        if submission.submission_id in self._items:
            raise SubmissionError(
                "conflict",
                "submission_id",
                "Идентификатор уже сохранён",
            )
        self._items[submission.submission_id] = submission

    def __len__(self) -> int:
        return len(self._items)
