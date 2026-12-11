from __future__ import annotations

import importlib
import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any


def _load_mlflow() -> Any:
    # MLflow 3.x по умолчанию запрещает filesystem backend, но для учебного
    # проекта локальный mlruns удобнее и не требует сервера.
    os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")
    os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
    try:
        return importlib.import_module("mlflow")
    except ImportError as exc:  # pragma: no cover - зависит от окружения
        raise RuntimeError(
            "Для экспорта MLflow установите optional-группу: uv sync --extra ml"
        ) from exc


def _flatten(
    value: object,
    prefix: str = "",
) -> list[tuple[str, object]]:
    if isinstance(value, Mapping):
        result: list[tuple[str, object]] = []
        for key, item in value.items():
            name = f"{prefix}.{key}" if prefix else str(key)
            result.extend(_flatten(item, name))
        return result
    if isinstance(value, (list, tuple)):
        return []
    return [(prefix, value)] if prefix else []


def _iter_metrics(experiment: Mapping[str, object]) -> dict[str, float]:
    metrics: dict[str, float] = {}
    for section in ("validation", "test"):
        payload = experiment.get(section)
        if not isinstance(payload, Mapping):
            continue
        for name, value in _flatten(payload, section):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            metrics[name] = float(value)
    return metrics


def _iter_params(experiment: Mapping[str, object]) -> dict[str, object]:
    params: dict[str, object] = {}
    for key in ("seed", "config", "thresholds", "model", "ablations"):
        payload = experiment.get(key)
        if payload is None:
            continue
        for name, value in _flatten(payload, key):
            if isinstance(value, (str, int, float, bool)):
                params[name] = value
    return params


def log_experiment(
    experiment: Mapping[str, object],
    *,
    artifacts: Iterable[Path] = (),
    tracking_uri: str = "reports/lab2/mlruns",
    experiment_name: str = "lab2-similarity",
    run_name: str | None = None,
) -> str:
    mlflow = _load_mlflow()
    Path(tracking_uri).mkdir(parents=True, exist_ok=True)
    mlflow.set_tracking_uri(Path(tracking_uri).resolve().as_uri())
    mlflow.set_experiment(experiment_name)
    config_hash = str(experiment.get("config_hash", "unknown"))
    resolved_run_name = run_name or f"similarity-{config_hash[:12]}"
    with mlflow.start_run(run_name=resolved_run_name) as run:
        mlflow.set_tags(
            {
                "corpus_hash": str(experiment.get("corpus_hash", "")),
                "pairs_hash": str(experiment.get("pairs_hash", "")),
                "split_hash": str(experiment.get("split_hash", "")),
            }
        )
        for name, value in _iter_params(experiment).items():
            mlflow.log_param(name, value)
        for name, value in _iter_metrics(experiment).items():
            mlflow.log_metric(name, value)
        for path in artifacts:
            resolved = Path(path)
            if resolved.exists():
                mlflow.log_artifact(str(resolved))
        return str(run.info.run_id)
