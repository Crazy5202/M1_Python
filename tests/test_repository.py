from __future__ import annotations

import pytest

from school_lab.errors import SubmissionError
from school_lab.repository import (
    InMemorySubmissionRepository,
    SubmissionRepository,
)


def test_repository_add_and_get(submission) -> None:
    repository = InMemorySubmissionRepository()

    repository.add(submission)

    assert repository.get(submission.submission_id) == submission
    assert len(repository) == 1


def test_repository_returns_none_for_unknown_id() -> None:
    repository = InMemorySubmissionRepository()

    assert repository.get("missing") is None


def test_repository_rejects_duplicate_id(submission) -> None:
    repository = InMemorySubmissionRepository()
    repository.add(submission)

    with pytest.raises(SubmissionError) as caught:
        repository.add(submission)

    assert caught.value.code == "conflict"
    assert caught.value.field == "submission_id"
    assert len(repository) == 1


def test_in_memory_repository_satisfies_protocol(
    repository: InMemorySubmissionRepository,
) -> None:
    assert isinstance(repository, SubmissionRepository)
