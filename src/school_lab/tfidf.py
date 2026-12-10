from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Mapping

from .features import InvalidSource, occurrences
from .lab2_models import CorpusRecord, Feature, PairScore
from .models import Assignment
from .similarity import evidence_for


class TinyTfidf:
    """Небольшая TF-IDF-модель на стандартной библиотеке.

    Словарь и IDF определяются только методом fit. Метод transform не меняет
    параметры модели, поэтому validation/test не влияют на пространство
    признаков.
    """

    def __init__(self) -> None:
        self.idf: dict[Feature, float] = {}

    def fit(
        self,
        records: Iterable[CorpusRecord],
        assignments: Mapping[str, Assignment],
        *,
        n: int = 3,
        exclude_template: bool = True,
    ) -> TinyTfidf:
        documents: list[Counter[Feature]] = []
        for record in records:
            assignment = assignments.get(record.assignment_id)
            if assignment is None:
                raise ValueError(f"Задание не найдено: {record.assignment_id}")
            try:
                counts = Counter(
                    occurrence.feature
                    for occurrence in occurrences(
                        record.source,
                        assignment.allowed_template,
                        n,
                        exclude_template=exclude_template,
                    )
                )
            except InvalidSource:
                # Некорректный исходник не участвует в оценке IDF.
                continue
            documents.append(counts)
        if not documents:
            raise ValueError("Пустой train: нет корректных документов")
        document_frequency: Counter[Feature] = Counter()
        for document in documents:
            document_frequency.update(document.keys())
        self.idf = {
            term: math.log((1 + len(documents)) / (1 + count)) + 1
            for term, count in document_frequency.items()
        }
        return self

    def transform(
        self,
        record: CorpusRecord,
        assignment: Assignment,
        *,
        n: int = 3,
        exclude_template: bool = True,
    ) -> dict[Feature, float]:
        counts = Counter(
            occurrence.feature
            for occurrence in occurrences(
                record.source,
                assignment.allowed_template,
                n,
                exclude_template=exclude_template,
            )
        )
        vector = {
            term: count * self.idf[term] for term, count in counts.items() if term in self.idf
        }
        norm = math.sqrt(sum(weight * weight for weight in vector.values()))
        return {term: weight / norm for term, weight in vector.items()} if norm else {}


def cosine_sparse(a: Mapping[Feature, float], b: Mapping[Feature, float]) -> float | None:
    if not a or not b:
        return None
    value = sum(weight * b.get(term, 0.0) for term, weight in a.items())
    return min(1.0, max(0.0, value))


def build_vectors(
    model: TinyTfidf,
    records: Iterable[CorpusRecord],
    assignments: Mapping[str, Assignment],
    *,
    n: int = 3,
    exclude_template: bool = True,
) -> dict[str, dict[Feature, float]]:
    result: dict[str, dict[Feature, float]] = {}
    for record in records:
        assignment = assignments.get(record.assignment_id)
        if assignment is None:
            raise ValueError(f"Задание не найдено: {record.assignment_id}")
        try:
            result[record.submission_id] = model.transform(
                record,
                assignment,
                n=n,
                exclude_template=exclude_template,
            )
        except InvalidSource:
            result[record.submission_id] = {}
    return result


def compare_tfidf(
    left: CorpusRecord,
    right: CorpusRecord,
    vectors: Mapping[str, Mapping[Feature, float]],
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
    try:
        evidence = evidence_for(
            left,
            right,
            assignment.allowed_template,
            assignment.allowed_template,
            n,
            evidence_limit,
        )
    except InvalidSource as exc:
        return PairScore(
            left_id=left.submission_id,
            right_id=right.submission_id,
            method="tfidf",
            score=None,
            status="invalid_source",
            reason=str(exc),
        )
    score = cosine_sparse(vectors.get(left.submission_id, {}), vectors.get(right.submission_id, {}))
    if score is None:
        return PairScore(
            left_id=left.submission_id,
            right_id=right.submission_id,
            method="tfidf",
            score=None,
            status="insufficient_data",
            reason="Нулевой TF-IDF вектор",
        )
    return PairScore(
        left_id=left.submission_id,
        right_id=right.submission_id,
        method="tfidf",
        score=score,
        status="scored",
        evidence=evidence,
    )
