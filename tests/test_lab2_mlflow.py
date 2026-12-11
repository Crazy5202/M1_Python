from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from school_lab.lab2_mlflow import log_experiment


class _FakeRun:
    def __init__(self) -> None:
        self.info = SimpleNamespace(run_id="run-123")

    def __enter__(self):
        return self

    def __exit__(self, *args: object) -> None:
        return None


class _FakeMLflow:
    def __init__(self) -> None:
        self.params: dict[str, object] = {}
        self.metrics: dict[str, float] = {}
        self.artifacts: list[str] = []
        self.tracking_uri: str | None = None

    def set_tracking_uri(self, value: str) -> None:
        self.tracking_uri = value

    def set_experiment(self, value: str) -> None:
        self.experiment = value

    def start_run(self, run_name: str | None = None) -> _FakeRun:
        self.run_name = run_name
        return _FakeRun()

    def set_tags(self, values: dict[str, str]) -> None:
        self.tags = values

    def log_param(self, name: str, value: object) -> None:
        self.params[name] = value

    def log_metric(self, name: str, value: float) -> None:
        self.metrics[name] = value

    def log_artifact(self, path: str) -> None:
        self.artifacts.append(path)


def test_mlflow_export_logs_params_metrics_and_artifacts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake = _FakeMLflow()
    monkeypatch.setitem(sys.modules, "mlflow", fake)
    artifact = tmp_path / "experiment.json"
    artifact.write_text("{}", encoding="utf-8")
    experiment = {
        "seed": 42,
        "config_hash": "abcdef1234567890",
        "corpus_hash": "corpus",
        "pairs_hash": "pairs",
        "split_hash": "split",
        "config": {"method": "token+tfidf+ml", "n": 3},
        "thresholds": {"token": 0.2, "ml": 0.4},
        "model": {"hyperparameters": {"max_iter": 1000}},
        "validation": {"token": {"f1_defined": 0.5}, "ml": {"f1_defined": 0.7}},
        "test": {"token": {"precision": None, "recall_defined": 0.4}, "ml": {"precision": 0.8}},
    }

    run_id = log_experiment(
        experiment,
        artifacts=[artifact],
        tracking_uri=str(tmp_path / "mlruns"),
        experiment_name="test-experiment",
    )

    assert run_id == "run-123"
    assert fake.params["seed"] == 42
    assert fake.params["config.method"] == "token+tfidf+ml"
    assert fake.params["thresholds.ml"] == 0.4
    assert fake.metrics["validation.ml.f1_defined"] == 0.7
    assert fake.metrics["test.ml.precision"] == 0.8
    assert "test.token.precision" not in fake.metrics
    assert fake.artifacts == [str(artifact)]
    assert fake.tracking_uri is not None
    assert fake.tracking_uri.startswith("file://")


def test_mlflow_export_requires_package(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str) -> object:
        raise ImportError(name)

    monkeypatch.setattr("school_lab.lab2_mlflow.importlib.import_module", missing)
    with pytest.raises(RuntimeError, match="uv sync --extra ml"):
        log_experiment({"config_hash": "x"})
