from __future__ import annotations

import copy

import pytest

from school_lab.errors import SubmissionError
from school_lab.hashing import submission_hash
from school_lab.parser import parse_submission


def changed(
    raw: dict[str, object],
    **updates: object,
) -> dict[str, object]:
    result = copy.deepcopy(raw)
    result.update(updates)
    return result


def test_first_accept_returns_accepted(
    raw_submission: dict[str, object],
    service,
    repository,
) -> None:
    acceptance = service.accept(raw_submission)

    assert acceptance.status == "accepted"
    assert acceptance.submission_id == "sub-001"
    assert acceptance.content_hash == submission_hash(parse_submission(raw_submission))
    assert len(repository) == 1


def test_identical_accept_returns_duplicate(
    raw_submission: dict[str, object],
    service,
    repository,
) -> None:
    first = service.accept(raw_submission)
    second = service.accept(copy.deepcopy(raw_submission))

    assert first.status == "accepted"
    assert second.status == "duplicate"
    assert second.content_hash == first.content_hash
    assert len(repository) == 1


def test_same_id_with_new_content_returns_conflict(
    raw_submission: dict[str, object],
    service,
    repository,
) -> None:
    service.accept(raw_submission)
    original = repository.get("sub-001")
    assert original is not None

    with pytest.raises(SubmissionError) as caught:
        service.accept(changed(raw_submission, code="print('new version')\n"))

    assert caught.value.code == "conflict"
    assert caught.value.field == "submission_id"
    assert repository.get("sub-001") == original
    assert len(repository) == 1


def test_invalid_schema_does_not_add_submission(
    raw_submission: dict[str, object],
    service,
    repository,
) -> None:
    with pytest.raises(SubmissionError) as caught:
        service.accept(changed(raw_submission, student_id=""))

    assert caught.value.code == "schema_error"
    assert caught.value.field == "student_id"
    assert len(repository) == 0


def test_new_id_with_same_content_is_accepted(
    raw_submission: dict[str, object],
    service,
    repository,
) -> None:
    service.accept(raw_submission)

    acceptance = service.accept(changed(raw_submission, submission_id="sub-new"))

    assert acceptance.status == "accepted"
    assert acceptance.submission_id == "sub-new"
    assert len(repository) == 2


def test_acceptance_is_recorded_for_new_version(
    raw_submission: dict[str, object],
    service,
    repository,
) -> None:
    first = service.accept(raw_submission)
    second = service.accept(
        changed(
            raw_submission,
            submission_id="sub-002",
            code="print('version 2')\n",
        )
    )

    assert first.content_hash != second.content_hash
    assert repository.get("sub-001") is not None
    assert repository.get("sub-002") is not None
    assert len(repository) == 2
