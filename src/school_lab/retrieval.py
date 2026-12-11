from __future__ import annotations

import itertools
from collections import defaultdict
from collections.abc import Iterable, Mapping

from .features import InvalidSource, features, occurrences
from .lab2_models import CorpusRecord, Feature, Occurrence, PairEvidence, RankedCandidate
from .models import Assignment
from .similarity import evidence_for_indices, jaccard, occurrence_index


def eligible(left: CorpusRecord, right: CorpusRecord) -> bool:
    return (
        left.submission_id != right.submission_id
        and left.assignment_id == right.assignment_id
        and left.student_id != right.student_id
    )


def build_feature_index(
    records: Iterable[CorpusRecord],
    assignments: Mapping[str, Assignment],
    *,
    n: int = 3,
    exclude_template: bool = True,
) -> dict[str, frozenset[Feature]]:
    result: dict[str, frozenset[Feature]] = {}
    for record in records:
        assignment = assignments.get(record.assignment_id)
        if assignment is None:
            raise ValueError(f"Задание не найдено: {record.assignment_id}")
        try:
            result[record.submission_id] = features(
                record.source,
                assignment.allowed_template,
                n,
                exclude_template=exclude_template,
            )
        except InvalidSource:
            result[record.submission_id] = frozenset()
    return result


def build_postings(
    feature_index: Mapping[str, frozenset[Feature]],
) -> dict[Feature, set[str]]:
    postings: dict[Feature, set[str]] = defaultdict(set)
    for submission_id, values in feature_index.items():
        for value in values:
            postings[value].add(submission_id)
    return postings


def candidate_ids(
    query_id: str,
    feature_index: Mapping[str, frozenset[Feature]],
    postings: Mapping[Feature, set[str]],
) -> set[str]:
    result: set[str] = set()
    for value in feature_index.get(query_id, frozenset()):
        result.update(postings.get(value, set()))
    result.discard(query_id)
    return result


def top_k(
    query: CorpusRecord,
    records: Iterable[CorpusRecord],
    feature_index: Mapping[str, frozenset[Feature]],
    assignments: Mapping[str, Assignment],
    *,
    k: int = 5,
    n: int = 3,
    evidence_limit: int = 3,
) -> list[RankedCandidate]:
    if k < 1:
        raise ValueError("k должен быть положительным")
    assignment = assignments.get(query.assignment_id)
    if assignment is None:
        raise ValueError(f"Задание не найдено: {query.assignment_id}")
    query_features = feature_index.get(query.submission_id, frozenset())
    ranked: list[tuple[float, CorpusRecord]] = []
    for candidate in records:
        if not eligible(query, candidate):
            continue
        score = jaccard(query_features, feature_index.get(candidate.submission_id, frozenset()))
        if score is not None:
            ranked.append((score, candidate))
    ranked.sort(key=lambda item: (-item[0], item[1].submission_id))
    try:
        query_occurrences: list[Occurrence] = occurrences(
            query.source,
            assignment.allowed_template,
            n,
        )
    except InvalidSource:
        query_occurrences = []
    query_index = occurrence_index(query_occurrences)
    result: list[RankedCandidate] = []
    for score, candidate in ranked[:k]:
        try:
            candidate_occurrences = occurrences(
                candidate.source,
                assignment.allowed_template,
                n,
            )
        except InvalidSource:
            evidence: tuple[PairEvidence, ...] = ()
        else:
            evidence = evidence_for_indices(
                query_index,
                occurrence_index(candidate_occurrences),
                evidence_limit,
            )
        result.append(
            RankedCandidate(
                submission_id=candidate.submission_id,
                score=score,
                evidence=evidence,
            )
        )
    return result


def candidate_recall(
    reference: set[tuple[str, str]],
    candidates: set[tuple[str, str]],
) -> float | None:
    if not reference:
        return None
    return len(reference & candidates) / len(reference)


def all_eligible_pairs(records: Iterable[CorpusRecord]) -> list[tuple[CorpusRecord, CorpusRecord]]:
    return [
        (left, right) for left, right in itertools.combinations(records, 2) if eligible(left, right)
    ]


def version_pairs(records: Iterable[CorpusRecord]) -> list[tuple[CorpusRecord, CorpusRecord]]:
    return [
        (left, right)
        for left, right in itertools.combinations(records, 2)
        if left.submission_id != right.submission_id
        and left.assignment_id == right.assignment_id
        and left.student_id == right.student_id
    ]
