from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .models import Submission

Feature = tuple[tuple[str, str], ...]
PairStatus = Literal["scored", "insufficient_data", "invalid_source"]
SplitName = Literal["train", "validation", "test"]
PairRelation = Literal["derived", "independent", "version", "edge"]


@dataclass(frozen=True, slots=True)
class CorpusRecord:
    """Сдача ЛР 1 с происхождением варианта для сравнения работ."""

    submission: Submission
    family_id: str
    parent_id: str | None
    transformation: str

    @property
    def submission_id(self) -> str:
        return self.submission.submission_id

    @property
    def student_id(self) -> str:
        return self.submission.student_id

    @property
    def assignment_id(self) -> str:
        return self.submission.assignment_id

    @property
    def source(self) -> str:
        return self.submission.code

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.submission.schema_version,
            "submission_id": self.submission.submission_id,
            "student_id": self.submission.student_id,
            "assignment_id": self.submission.assignment_id,
            "submitted_at": self.submission.submitted_at,
            "text": self.submission.text,
            "code": self.submission.code,
            "template_id": self.submission.template_id,
            "ai_declaration": {
                "used": self.submission.ai_declaration.used,
                "tool": self.submission.ai_declaration.tool,
                "purpose": self.submission.ai_declaration.purpose,
                "verified_by_student": self.submission.ai_declaration.verified_by_student,
            },
            "family_id": self.family_id,
            "parent_id": self.parent_id,
            "transformation": self.transformation,
        }


@dataclass(frozen=True, slots=True)
class LocatedToken:
    value: tuple[str, str]
    start_line: int
    end_line: int


@dataclass(frozen=True, slots=True)
class Occurrence:
    feature: Feature
    start_line: int
    end_line: int


@dataclass(frozen=True, slots=True)
class PairEvidence:
    feature: Feature
    left_start_line: int
    left_end_line: int
    right_start_line: int
    right_end_line: int

    def to_dict(self) -> dict[str, object]:
        return {
            "feature": [list(item) for item in self.feature],
            "left_lines": [self.left_start_line, self.left_end_line],
            "right_lines": [self.right_start_line, self.right_end_line],
        }


@dataclass(frozen=True, slots=True)
class PairLabel:
    pair_id: str
    left_id: str
    right_id: str
    derivation_relation: bool
    template_only: bool
    relation: PairRelation
    split: SplitName

    def to_dict(self) -> dict[str, object]:
        return {
            "pair_id": self.pair_id,
            "left": self.left_id,
            "right": self.right_id,
            "derivation_relation": self.derivation_relation,
            "template_only": self.template_only,
            "relation": self.relation,
            "split": self.split,
        }


@dataclass(frozen=True, slots=True)
class PairScore:
    left_id: str
    right_id: str
    method: str
    score: float | None
    status: PairStatus
    evidence: tuple[PairEvidence, ...] = ()
    reason: str | None = None
    left_template_ranges: tuple[tuple[int, int], ...] = ()
    right_template_ranges: tuple[tuple[int, int], ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "left": self.left_id,
            "right": self.right_id,
            "method": self.method,
            "score": self.score,
            "status": self.status,
            "evidence": [item.to_dict() for item in self.evidence],
            "reason": self.reason,
            "left_template_ranges": [list(item) for item in self.left_template_ranges],
            "right_template_ranges": [list(item) for item in self.right_template_ranges],
        }


@dataclass(frozen=True, slots=True)
class RankedCandidate:
    submission_id: str
    score: float
    evidence: tuple[PairEvidence, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "submission_id": self.submission_id,
            "score": self.score,
            "evidence": [item.to_dict() for item in self.evidence],
        }


@dataclass(frozen=True, slots=True)
class SplitManifest:
    seed: int
    parts: dict[str, tuple[str, ...]]
    submissions: dict[str, str]

    def to_dict(self) -> dict[str, object]:
        return {
            "seed": self.seed,
            "parts": {name: list(families) for name, families in self.parts.items()},
            "submissions": dict(self.submissions),
        }
