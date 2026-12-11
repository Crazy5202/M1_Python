from __future__ import annotations

import importlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .analyzers import template_ranges
from .lab2_models import CorpusRecord, Feature, PairLabel
from .models import Assignment
from .similarity import jaccard
from .tfidf import cosine_sparse

FEATURE_NAMES = (
    "token_jaccard",
    "tfidf_cosine",
    "length_ratio",
    "token_overlap",
    "left_has_template",
    "right_has_template",
    "token_missing",
    "tfidf_missing",
)


@dataclass(frozen=True, slots=True)
class PairFeatureRow:
    pair_id: str
    values: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class TrainedMLModel:
    pipeline: Any
    feature_names: tuple[str, ...]
    seed: int
    train_pairs: int

    def predict(self, rows: Sequence[Sequence[float]]) -> list[float]:
        probabilities = self.pipeline.predict_proba(rows)[:, 1]
        return [float(value) for value in probabilities]

    def to_dict(self) -> dict[str, object]:
        return {
            "type": "LogisticRegression",
            "feature_names": list(self.feature_names),
            "seed": self.seed,
            "train_pairs": self.train_pairs,
            "hyperparameters": {
                "max_iter": 1000,
                "class_weight": "balanced",
                "standard_scaler": True,
            },
        }


def _has_template(record: CorpusRecord, assignment: Assignment) -> float:
    return float(bool(template_ranges(record.source, assignment.allowed_template)))


def pair_features(
    left: CorpusRecord,
    right: CorpusRecord,
    assignment: Assignment,
    left_features: frozenset[Feature],
    right_features: frozenset[Feature],
    tfidf_score: float | None,
) -> tuple[float, ...]:
    token_score = jaccard(left_features, right_features)
    # Если у одной из сдач нет признаков (пустой или невалидный исходник),
    # score не имеет смысла, даже когда объединение непустое.
    token_missing = token_score is None or not left_features or not right_features
    intersection = len(left_features & right_features)
    smaller = min(len(left_features), len(right_features))
    token_overlap = intersection / smaller if smaller else 0.0
    max_length = max(len(left.source), len(right.source), 1)
    length_ratio = min(len(left.source), len(right.source)) / max_length
    return (
        token_score if token_score is not None else 0.0,
        tfidf_score if tfidf_score is not None else 0.0,
        length_ratio,
        token_overlap,
        _has_template(left, assignment),
        _has_template(right, assignment),
        float(token_missing),
        float(tfidf_score is None),
    )


def build_pair_feature_rows(
    pairs: Iterable[PairLabel],
    records: Mapping[str, CorpusRecord],
    assignments: Mapping[str, Assignment],
    feature_index: Mapping[str, frozenset[Feature]],
    vectors: Mapping[str, Mapping[Feature, float]],
) -> dict[str, PairFeatureRow]:
    result: dict[str, PairFeatureRow] = {}
    for pair in pairs:
        left = records[pair.left_id]
        right = records[pair.right_id]
        assignment = assignments[left.assignment_id]
        left_features = feature_index.get(left.submission_id, frozenset())
        right_features = feature_index.get(right.submission_id, frozenset())
        tfidf_score = cosine_sparse(
            vectors.get(left.submission_id, {}),
            vectors.get(right.submission_id, {}),
        )
        values = pair_features(
            left,
            right,
            assignment,
            left_features,
            right_features,
            tfidf_score,
        )
        result[pair.pair_id] = PairFeatureRow(pair.pair_id, values)
    return result


def train_ml_model(
    pairs: Iterable[PairLabel],
    rows: Mapping[str, PairFeatureRow],
    *,
    seed: int = 42,
) -> TrainedMLModel:
    materialized = list(pairs)
    labels = [pair.derivation_relation for pair in materialized]
    if len(set(labels)) < 2:
        raise ValueError("Для обучения классификатора нужны оба класса")
    try:
        linear_model = importlib.import_module("sklearn.linear_model")
        pipeline_module = importlib.import_module("sklearn.pipeline")
        preprocessing = importlib.import_module("sklearn.preprocessing")
    except ImportError as exc:  # pragma: no cover - зависит от окружения
        raise RuntimeError(
            "Для ML-эксперимента установите optional-группу: uv sync --extra ml"
        ) from exc
    pipeline = pipeline_module.make_pipeline(
        preprocessing.StandardScaler(),
        linear_model.LogisticRegression(
            random_state=seed,
            max_iter=1000,
            class_weight="balanced",
        ),
    )
    matrix = [list(rows[pair.pair_id].values) for pair in materialized]
    pipeline.fit(matrix, labels)
    return TrainedMLModel(
        pipeline=pipeline,
        feature_names=FEATURE_NAMES,
        seed=seed,
        train_pairs=len(materialized),
    )


def ml_rows(
    pairs: Iterable[PairLabel],
    rows: Mapping[str, PairFeatureRow],
    model: TrainedMLModel,
) -> list[tuple[bool, float | None]]:
    materialized = list(pairs)
    if not materialized:
        return []
    matrix = [list(rows[pair.pair_id].values) for pair in materialized]
    probabilities = model.predict(matrix)
    return [
        (pair.derivation_relation, probability)
        for pair, probability in zip(materialized, probabilities, strict=True)
    ]
