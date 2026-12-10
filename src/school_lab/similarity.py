from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping

from .analyzers import template_ranges
from .features import InvalidSource, occurrences
from .lab2_models import (
    CorpusRecord,
    Feature,
    Occurrence,
    PairEvidence,
    PairScore,
)
from .models import Assignment


def jaccard(
    a: frozenset[Feature] | set[Feature], b: frozenset[Feature] | set[Feature]
) -> float | None:
    union_size = len(a) + len(b) - len(a & b)
    return len(a & b) / union_size if union_size else None


def occurrence_index(occurrences_list: list[Occurrence]) -> dict[Feature, list[Occurrence]]:
    result: dict[Feature, list[Occurrence]] = defaultdict(list)
    for occurrence in occurrences_list:
        result[occurrence.feature].append(occurrence)
    return result


def evidence_for_indices(
    left: Mapping[Feature, list[Occurrence]],
    right: Mapping[Feature, list[Occurrence]],
    limit: int = 3,
) -> tuple[PairEvidence, ...]:
    if limit < 0:
        raise ValueError("limit < 0")
    result: list[PairEvidence] = []
    for feature in sorted(left.keys() & right.keys())[:limit]:
        first_left = left[feature][0]
        first_right = right[feature][0]
        result.append(
            PairEvidence(
                feature=feature,
                left_start_line=first_left.start_line,
                left_end_line=first_left.end_line,
                right_start_line=first_right.start_line,
                right_end_line=first_right.end_line,
            )
        )
    return tuple(result)


def evidence_for(
    left: CorpusRecord,
    right: CorpusRecord,
    left_template: str,
    right_template: str,
    n: int = 3,
    limit: int = 3,
) -> tuple[PairEvidence, ...]:
    left_index = occurrence_index(occurrences(left.source, left_template, n))
    right_index = occurrence_index(occurrences(right.source, right_template, n))
    return evidence_for_indices(left_index, right_index, limit)


def _invalid_reason(record: CorpusRecord, exc: InvalidSource) -> str:
    return f"{record.submission_id}: {exc}"


def compare_pair(
    left: CorpusRecord,
    right: CorpusRecord,
    assignments: Mapping[str, Assignment],
    *,
    n: int = 3,
    evidence_limit: int = 3,
) -> PairScore:
    if left.assignment_id != right.assignment_id:
        raise ValueError("Нельзя сравнивать работы разных заданий")
    assignment = assignments.get(left.assignment_id)
    if assignment is None:
        raise ValueError(f"Задание не найдено: {left.assignment_id}")

    reasons: list[str] = []
    left_occurrences: list[Occurrence] = []
    right_occurrences: list[Occurrence] = []
    try:
        left_occurrences = occurrences(left.source, assignment.allowed_template, n)
    except InvalidSource as exc:
        reasons.append(_invalid_reason(left, exc))
    try:
        right_occurrences = occurrences(right.source, assignment.allowed_template, n)
    except InvalidSource as exc:
        reasons.append(_invalid_reason(right, exc))

    left_ranges = _template_ranges(left, assignment.allowed_template)
    right_ranges = _template_ranges(right, assignment.allowed_template)
    if reasons:
        return PairScore(
            left_id=left.submission_id,
            right_id=right.submission_id,
            method="token",
            score=None,
            status="invalid_source",
            reason="; ".join(reasons),
            left_template_ranges=left_ranges,
            right_template_ranges=right_ranges,
        )

    left_features = frozenset(item.feature for item in left_occurrences)
    right_features = frozenset(item.feature for item in right_occurrences)
    score = jaccard(left_features, right_features)
    if score is None:
        return PairScore(
            left_id=left.submission_id,
            right_id=right.submission_id,
            method="token",
            score=None,
            status="insufficient_data",
            reason="Объединение признаков пусто",
            left_template_ranges=left_ranges,
            right_template_ranges=right_ranges,
        )
    evidence = evidence_for_indices(
        occurrence_index(left_occurrences),
        occurrence_index(right_occurrences),
        evidence_limit,
    )
    return PairScore(
        left_id=left.submission_id,
        right_id=right.submission_id,
        method="token",
        score=score,
        status="scored",
        evidence=evidence,
        left_template_ranges=left_ranges,
        right_template_ranges=right_ranges,
    )


def _template_ranges(record: CorpusRecord, allowed_template: str) -> tuple[tuple[int, int], ...]:
    return template_ranges(record.source, allowed_template)
