from __future__ import annotations

import itertools
import random
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import cast

from .analyzers import template_ranges
from .features import InvalidSource, features, occurrences
from .lab2_models import (
    CorpusRecord,
    Feature,
    PairLabel,
    PairRelation,
    SplitManifest,
    SplitName,
)
from .models import Assignment
from .retrieval import eligible
from .similarity import evidence_for_indices, jaccard, occurrence_index
from .tfidf import cosine_sparse

SPLIT_NAMES: tuple[SplitName, SplitName, SplitName] = ("train", "validation", "test")


def pair_id(left: CorpusRecord, right: CorpusRecord) -> str:
    first, second = sorted((left.submission_id, right.submission_id))
    return f"{first}::{second}"


def _template_present(record: CorpusRecord, assignment: Assignment) -> bool:
    return bool(template_ranges(record.source, assignment.allowed_template))


def _relation(left: CorpusRecord, right: CorpusRecord) -> PairRelation:
    if left.family_id == right.family_id:
        return "derived"
    if left.transformation == "independent" and right.transformation == "independent":
        return "independent"
    if left.transformation == "edge" or right.transformation == "edge":
        return "edge"
    return "independent"


def build_pairs(
    records: Iterable[CorpusRecord],
    assignments: Mapping[str, Assignment],
    split: SplitManifest,
) -> list[PairLabel]:
    materialized = list(records)
    result: list[PairLabel] = []
    for left, right in itertools.combinations(materialized, 2):
        if not eligible(left, right):
            continue
        left_split = split.submissions.get(left.submission_id)
        right_split = split.submissions.get(right.submission_id)
        if left_split is None or left_split != right_split:
            continue
        assignment = assignments.get(left.assignment_id)
        if assignment is None:
            raise ValueError(f"Задание не найдено: {left.assignment_id}")
        relation = _relation(left, right)
        template_only = (
            relation != "derived"
            and _template_present(left, assignment)
            and _template_present(right, assignment)
        )
        result.append(
            PairLabel(
                pair_id=pair_id(left, right),
                left_id=left.submission_id,
                right_id=right.submission_id,
                derivation_relation=relation == "derived",
                template_only=template_only,
                relation=relation,
                split=cast(SplitName, left_split),
            )
        )
    result.sort(key=lambda pair: pair.pair_id)
    return result


def make_split(records: Iterable[CorpusRecord], seed: int = 42) -> SplitManifest:
    materialized = list(records)
    by_family: dict[str, list[CorpusRecord]] = {}
    for record in materialized:
        by_family.setdefault(record.family_id, []).append(record)
    families = sorted(by_family)
    rng = random.Random(seed)
    for _ in range(1000):
        shuffled = families[:]
        rng.shuffle(shuffled)
        parts: dict[str, list[str]] = {name: [] for name in SPLIT_NAMES}
        for index, family in enumerate(shuffled):
            parts[SPLIT_NAMES[index % len(SPLIT_NAMES)]].append(family)
        if _split_is_nonempty(parts):
            break
    else:
        raise ValueError("Не удалось построить split")

    submissions: dict[str, str] = {}
    for name in SPLIT_NAMES:
        for family in parts[name]:
            for record in by_family[family]:
                submissions[record.submission_id] = name
    return SplitManifest(
        seed=seed,
        parts={name: tuple(sorted(parts[name])) for name in SPLIT_NAMES},
        submissions=submissions,
    )


def _split_is_nonempty(parts: Mapping[str, list[str]]) -> bool:
    return all(parts[name] for name in SPLIT_NAMES)


def split_pairs(pairs: Iterable[PairLabel], name: SplitName) -> list[PairLabel]:
    return [pair for pair in pairs if pair.split == name]


def metrics(rows: Iterable[tuple[bool, float | None]], threshold: float) -> dict[str, object]:
    counts: Counter[str] = Counter({"tp": 0, "fp": 0, "fn": 0, "tn": 0})
    abstentions = 0
    positive_abstentions = 0
    positives = 0
    total = 0
    for label, score in rows:
        total += 1
        positives += bool(label)
        if score is None:
            abstentions += 1
            positive_abstentions += bool(label)
            continue
        predicted = score >= threshold
        key = "tp" if label and predicted else "fn" if label else "fp" if predicted else "tn"
        counts[key] += 1
    tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": counts["tn"],
        "precision": _safe_ratio(tp, tp + fp),
        "recall_defined": _safe_ratio(tp, tp + fn),
        "f1_defined": _safe_ratio(2 * tp, 2 * tp + fp + fn),
        "abstention_rate": _safe_ratio(abstentions, total),
        "positive_abstentions": positive_abstentions,
        "recall_all_positives": _safe_ratio(tp, positives),
    }


def _safe_ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def choose_threshold(
    rows: Iterable[tuple[bool, float | None]],
) -> tuple[float, dict[str, object]]:
    materialized = list(rows)
    thresholds = sorted({0.0, 1.000001} | {score for _, score in materialized if score is not None})
    candidates = [(threshold, metrics(materialized, threshold)) for threshold in thresholds]
    return max(
        candidates,
        key=lambda item: (
            item[1]["f1_defined"] if item[1]["f1_defined"] is not None else -1,
            item[0],
        ),
    )


def token_rows(
    pairs: Iterable[PairLabel],
    records: Mapping[str, CorpusRecord],
    assignments: Mapping[str, Assignment],
    *,
    n: int = 3,
    exclude_template: bool = True,
) -> list[tuple[bool, float | None]]:
    result: list[tuple[bool, float | None]] = []
    for pair in pairs:
        left = records[pair.left_id]
        right = records[pair.right_id]
        assignment = assignments[left.assignment_id]
        try:
            left_features = features(
                left.source,
                assignment.allowed_template,
                n,
                exclude_template=exclude_template,
            )
            right_features = features(
                right.source,
                assignment.allowed_template,
                n,
                exclude_template=exclude_template,
            )
        except InvalidSource:
            result.append((pair.derivation_relation, None))
            continue
        result.append((pair.derivation_relation, jaccard(left_features, right_features)))
    return result


def tfidf_rows(
    pairs: Iterable[PairLabel],
    vectors: Mapping[str, Mapping[Feature, float]],
) -> list[tuple[bool, float | None]]:
    return [
        (
            pair.derivation_relation,
            cosine_sparse(vectors.get(pair.left_id, {}), vectors.get(pair.right_id, {})),
        )
        for pair in pairs
    ]


def error_examples(
    pairs: Iterable[PairLabel],
    rows: Iterable[tuple[bool, float | None]],
    threshold: float,
    *,
    limit: int = 20,
    records: Mapping[str, CorpusRecord] | None = None,
    assignments: Mapping[str, Assignment] | None = None,
    n: int = 3,
    exclude_template: bool = True,
) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for pair, (label, score) in zip(pairs, rows, strict=False):
        if score is None:
            continue
        predicted = score >= threshold
        if predicted == label:
            continue
        item: dict[str, object] = {
            "pair_id": pair.pair_id,
            "left": pair.left_id,
            "right": pair.right_id,
            "relation": pair.relation,
            "template_only": pair.template_only,
            "label": label,
            "score": score,
            "threshold": threshold,
            "kind": "FP" if predicted else "FN",
        }
        if records is not None and assignments is not None:
            left = records.get(pair.left_id)
            right = records.get(pair.right_id)
            if left is not None and right is not None:
                assignment = assignments[left.assignment_id]
                try:
                    left_occurrences = occurrences(
                        left.source,
                        assignment.allowed_template,
                        n,
                        exclude_template=exclude_template,
                    )
                    right_occurrences = occurrences(
                        right.source,
                        assignment.allowed_template,
                        n,
                        exclude_template=exclude_template,
                    )
                except InvalidSource:
                    left_occurrences = []
                    right_occurrences = []
                item["evidence"] = [
                    evidence.to_dict()
                    for evidence in evidence_for_indices(
                        occurrence_index(left_occurrences),
                        occurrence_index(right_occurrences),
                    )
                ]
                item["left_template_ranges"] = [
                    list(value)
                    for value in template_ranges(left.source, assignment.allowed_template)
                ]
                item["right_template_ranges"] = [
                    list(value)
                    for value in template_ranges(right.source, assignment.allowed_template)
                ]
                item["token_features"] = len(
                    {occurrence.feature for occurrence in left_occurrences}
                ) + len({occurrence.feature for occurrence in right_occurrences})
        result.append(item)
        if len(result) >= limit:
            break
    return result


def pair_index(pairs: Iterable[PairLabel]) -> dict[str, PairLabel]:
    return {pair.pair_id: pair for pair in pairs}
