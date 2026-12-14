#!/usr/bin/env python3
"""Сравнение финальной версии с результатами ЛР 2 и поиск регрессии.

Пересчитывает те же модели (token, TF-IDF, ML) на том же сплите и порогах,
что зафиксированы в ``reports/lab2/experiment.json``, и печатает дельты
метрик. Регрессией считается падение ``f1_defined`` больше допуска
(по умолчанию 0.02).

ML-часть требует ``scikit-learn``; без него она помечается ``unavailable``,
а token и TF-IDF всё равно пересчитываются.

Запуск из корня проекта::

    uv run python scripts/compare_lab2_regression.py --baseline reports/lab2/experiment.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from school_lab.corpus import load_corpus, load_pairs, load_split
from school_lab.evaluation import (
    metrics,
    tfidf_rows,
    token_rows,
)
from school_lab.importer import load_assignments
from school_lab.tfidf import TinyTfidf, build_vectors

PROJECT_ROOT = Path(__file__).resolve().parents[1]
LAB2 = PROJECT_ROOT / "data" / "lab2"


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _delta(baseline: dict[str, object], current: dict[str, object], key: str) -> float | None:
    before = baseline.get(key)
    after = current.get(key)
    if not isinstance(before, (int, float)) or not isinstance(after, (int, float)):
        return None
    return float(after) - float(before)


def compare(threshold: float = 0.02, *, without_ml: bool = False) -> dict[str, object]:
    experiment = _read(PROJECT_ROOT / "reports" / "lab2" / "experiment.json")
    records = load_corpus(LAB2 / "corpus.jsonl")
    assignments = load_assignments(LAB2 / "assignments.json")
    pairs = load_pairs(LAB2 / "pairs.jsonl")
    split = load_split(LAB2 / "split.json")
    records_by_id = {record.submission_id: record for record in records}
    train_records = [
        record for record in records if split.submissions.get(record.submission_id) == "train"
    ]
    test_pairs = [pair for pair in pairs if pair.split == "test"]
    config = experiment.get("config", {})
    n = int(config.get("n", 3))
    exclude_template = bool(config.get("exclude_template", True))

    token_test = token_rows(
        test_pairs, records_by_id, assignments, n=n, exclude_template=exclude_template
    )
    token_threshold = float(experiment["thresholds"]["token"])
    current_token = metrics(token_test, token_threshold)

    tfidf_model = TinyTfidf().fit(
        train_records, assignments, n=n, exclude_template=exclude_template
    )
    vectors = build_vectors(
        tfidf_model, records, assignments, n=n, exclude_template=exclude_template
    )
    tfidf_test = tfidf_rows(test_pairs, vectors)
    tfidf_threshold = float(experiment["thresholds"]["tfidf"])
    current_tfidf = metrics(tfidf_test, tfidf_threshold)

    baseline_test = experiment.get("test", {})
    payload: dict[str, object] = {
        "baseline": "reports/lab2/experiment.json",
        "threshold": threshold,
        "models": {},
    }
    models: dict[str, object] = payload["models"]  # type: ignore[assignment]
    regressed = False
    for name, current in (("token", current_token), ("tfidf", current_tfidf)):
        before = baseline_test.get(name, {})
        delta = _delta(before, current, "f1_defined")
        is_regression = delta is not None and delta < -threshold
        regressed = regressed or is_regression
        models[name] = {
            "baseline": before,
            "current": current,
            "delta_f1": delta,
            "regressed": is_regression,
        }

    if without_ml:
        models["ml"] = {"status": "skipped", "reason": "--without-ml"}
    else:
        try:
            import sklearn  # noqa: F401
        except ImportError:
            models["ml"] = {"status": "unavailable", "reason": "scikit-learn не установлен"}
        else:
            models["ml"] = _compare_ml(
                experiment,
                records,
                assignments,
                records_by_id,
                pairs,
                split,
                train_records,
                test_pairs,
                vectors,
                threshold,
            )
            ml = models["ml"]
            if isinstance(ml, dict) and ml.get("regressed") is True:
                regressed = True

    payload["regressed"] = regressed
    return payload


def _compare_ml(
    experiment: dict[str, object],
    records: list[Any],
    assignments: dict[str, Any],
    records_by_id: dict[str, Any],
    pairs: list[Any],
    split: Any,
    train_records: list[Any],
    test_pairs: list[Any],
    vectors: dict[str, Any],
    threshold: float,
) -> dict[str, object]:
    from school_lab.lab2_ml import (
        build_pair_feature_rows,
        ml_rows,
        train_ml_model,
    )
    from school_lab.retrieval import build_feature_index

    config = experiment.get("config", {})
    n = int(config.get("n", 3))
    exclude_template = bool(config.get("exclude_template", True))
    train_pairs = [pair for pair in pairs if pair.split == "train"]
    feature_index = build_feature_index(
        records, assignments, n=n, exclude_template=exclude_template
    )
    pair_features = build_pair_feature_rows(
        pairs, records_by_id, assignments, feature_index, vectors
    )
    model = train_ml_model(train_pairs, pair_features, seed=split.seed)
    rows = ml_rows(test_pairs, pair_features, model)
    ml_threshold = float(experiment["thresholds"]["ml"])
    current = metrics(rows, ml_threshold)
    before = experiment.get("test", {}).get("ml", {})
    delta = _delta(before, current, "f1_defined")
    return {
        "baseline": before,
        "current": current,
        "delta_f1": delta,
        "regressed": delta is not None and delta < -threshold,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", default="reports/lab2/experiment.json")
    parser.add_argument("--output", default="reports/lab4/regression.json")
    parser.add_argument("--tolerance", type=float, default=0.02)
    parser.add_argument("--without-ml", action="store_true")
    args = parser.parse_args()
    if Path(args.baseline).resolve() != (PROJECT_ROOT / "reports/lab2/experiment.json").resolve():
        raise SystemExit(
            "Скрипт сравнивает с reports/lab2/experiment.json; другой baseline не поддержан"
        )
    payload = compare(args.tolerance, without_ml=args.without_ml)
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "output": str(target),
                "regressed": payload["regressed"],
                "models": {
                    name: (
                        item.get("delta_f1")
                        if isinstance(item, dict) and "delta_f1" in item
                        else item.get("status")
                    )
                    for name, item in payload["models"].items()  # type: ignore[union-attr]
                },
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
