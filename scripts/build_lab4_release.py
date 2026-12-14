#!/usr/bin/env python3
"""Фиксация артефактов релиза ЛР 4, этап Б.

Записывает в один JSON всё, что нужно для воспроизводимости: версию пакета,
хеш зависимостей, хеши набора оценки, seed, версии схемы/промпта/обработки,
манифесты артефактов модели и выбранный провайдер (без значения ключа).

Запуск из корня проекта::

    uv run python scripts/build_lab4_release.py
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from school_lab import __version__
from school_lab.config import Settings
from school_lab.hashing import stable_hash

PROJECT_ROOT = Path(__file__).resolve().parents[1]
LAB2 = PROJECT_ROOT / "data" / "lab2"


def _sha256(path: Path) -> str | None:
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_jsonl(path: Path) -> list[Any]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def _corpus_fingerprint() -> dict[str, object]:
    corpus = LAB2 / "corpus.jsonl"
    pairs = LAB2 / "pairs.jsonl"
    split = LAB2 / "split.json"
    return {
        "corpus_sha256": _sha256(corpus),
        "pairs_sha256": _sha256(pairs),
        "split_sha256": _sha256(split),
        "corpus_records": len(_read_jsonl(corpus)),
        "pairs": len(_read_jsonl(pairs)),
        "split_seed": (_read_json(split).get("seed") if split.exists() else None),
        "manifest_sha256": _sha256(PROJECT_ROOT / "data" / "manifest.json"),
    }


def _artifact_manifests() -> dict[str, object]:
    """Опиши артефакты модели: путь, хеш и версия анализатора.

    Локальный stub не пишет модель, поэтому манифест фиксирует промпт и
    версию схемы признаков — то, что реально определяет поведение.
    """
    artifacts: dict[str, object] = {
        "stub-feedback": {
            "kind": "prompt+stub",
            "artifact_hash": stable_hash({"analyzer": "stub-feedback", "version": "1.0"}),
            "path": None,
        }
    }
    lab2_model = PROJECT_ROOT / "reports" / "lab2" / "experiment.json"
    if lab2_model.exists():
        payload = _read_json(lab2_model)
        artifacts["lab2-similarity"] = {
            "kind": "trained-model",
            "artifact_hash": payload.get("config_hash"),
            "config_hash": payload.get("config_hash"),
            "path": str(lab2_model.relative_to(PROJECT_ROOT)),
            "model": payload.get("model"),
            "seed": payload.get("seed"),
        }
    return artifacts


def build_release(settings: Settings) -> dict[str, object]:
    return {
        "release": "lab4b",
        "generated_at": datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"),
        "package_version": __version__,
        "dependencies": {
            "lock_sha256": _sha256(PROJECT_ROOT / "uv.lock"),
            "pyproject_sha256": _sha256(PROJECT_ROOT / "pyproject.toml"),
        },
        "settings": settings.provenance(),
        "seed": 42,
        "evaluation_set": _corpus_fingerprint(),
        "artifacts": _artifact_manifests(),
        "release_mode": {
            "network_required": settings.model_provider.value != "stub",
            "fallback": "local-stub",
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="reports/lab4/release.json")
    args = parser.parse_args()
    settings = Settings.from_env()
    release = build_release(settings)
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(release, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"output": str(target), "release": release["release"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
