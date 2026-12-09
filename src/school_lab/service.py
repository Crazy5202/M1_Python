from __future__ import annotations

from .errors import SubmissionError
from .hashing import submission_hash
from .models import Acceptance, Submission
from .parser import parse_submission
from .repository import SubmissionRepository


class SubmissionService:
    def __init__(self, repository: SubmissionRepository) -> None:
        self.repository = repository

    def accept(self, raw: object) -> Acceptance:
        return self.accept_submission(parse_submission(raw))

    def accept_submission(self, submission: Submission) -> Acceptance:
        digest = submission_hash(submission)
        previous = self.repository.get(submission.submission_id)
        if previous is not None:
            if submission_hash(previous) != digest:
                raise SubmissionError(
                    "conflict",
                    "submission_id",
                    "Для новой версии требуется новый ID",
                )
            return Acceptance(
                "duplicate",
                submission.submission_id,
                digest,
            )

        self.repository.add(submission)
        return Acceptance(
            "accepted",
            submission.submission_id,
            digest,
        )
