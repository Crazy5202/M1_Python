#!/usr/bin/env python3
"""Измерения ЛР 2: метрики корпуса, время этапов и расход памяти индекса.

Запуск из корня проекта:

    uv run python scripts/measure_lab2.py \
        --output reports/lab2/benchmark.json

Скрипт ничего не изменяет в данных: корпус только читается, нагрузочные
файлы создаются во временном каталоге, индекс не сохраняется. Время и
память измеряются отдельными прогонами, потому что `tracemalloc` добавляет
накладные расходы. `tracemalloc` показывает память Python-объектов и не
равен полному RSS процесса.
"""

from __future__ import annotations

import argparse
import cProfile
import io
import json
import platform
import pstats
import statistics
import sys
import tempfile
import time
import tracemalloc
from collections.abc import Callable, Iterable
from pathlib import Path

from school_lab.corpus import iter_corpus, load_corpus, load_pairs, load_split
from school_lab.evaluation import pair_id
from school_lab.features import features
from school_lab.hashing import stable_hash
from school_lab.importer import load_assignments
from school_lab.lab2_experiments import SimilarityConfig, corpus_hash
from school_lab.lab2_models import CorpusRecord
from school_lab.models import Assignment
from school_lab.retrieval import (
    all_eligible_pairs,
    build_feature_index,
    top_k,
    version_pairs,
)
from school_lab.similarity import compare_pair, jaccard
from school_lab.tfidf import TinyTfidf, build_vectors

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "lab2"
CORPUS = DATA / "corpus.jsonl"
ASSIGNMENTS = DATA / "assignments.json"
PAIRS = DATA / "pairs.jsonl"
SPLIT = DATA / "split.json"
DEFAULT_SIZES = (100, 1000, 5000)


def measure(operation: Callable[[], object], repeat: int) -> dict[str, float | int]:
    operation()  # прогрев
    samples: list[float] = []
    for _ in range(repeat):
        started = time.perf_counter()
        operation()
        samples.append((time.perf_counter() - started) * 1000)
    ordered = sorted(samples)
    p95_index = min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))
    return {
        "repeat": repeat,
        "min_ms": round(ordered[0], 4),
        "median_ms": round(statistics.median(ordered), 4),
        "mean_ms": round(statistics.fmean(ordered), 4),
        "p95_ms": round(ordered[p95_index], 4),
        "max_ms": round(ordered[-1], 4),
    }


def build_index(
    records: Iterable[CorpusRecord],
    assignments: dict[str, Assignment],
    *,
    n: int = 3,
) -> dict[str, frozenset[tuple[tuple[str, str], ...]]]:
    result: dict[str, frozenset[tuple[tuple[str, str], ...]]] = {}
    for record in records:
        assignment = assignments[record.assignment_id]
        try:
            result[record.submission_id] = features(
                record.source,
                assignment.allowed_template,
                n,
            )
        except ValueError:
            result[record.submission_id] = frozenset()
    return result


def index_peak_bytes(
    records: list[CorpusRecord],
    assignments: dict[str, Assignment],
    *,
    n: int = 3,
) -> tuple[int, dict[str, frozenset[tuple[tuple[str, str], ...]]]]:
    tracemalloc.start()
    try:
        index = build_index(records, assignments, n=n)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return peak, index


def read_peak_bytes(path: Path) -> int:
    tracemalloc.start()
    try:
        records = list(iter_corpus(path))
        peak = tracemalloc.get_traced_memory()[1]
        if not records:
            raise AssertionError("Не прочитано ни одной записи")
    finally:
        tracemalloc.stop()
    return peak


def collect_metrics() -> dict[str, object]:
    records = load_corpus(CORPUS)
    assignments = load_assignments(ASSIGNMENTS)
    pairs = load_pairs(PAIRS)
    split = load_split(SPLIT)

    by_id = {record.submission_id: record for record in records}
    index_peak, index = index_peak_bytes(records, assignments)
    vocabulary = set().union(*index.values()) if index else set()
    per_document = [len(values) for values in index.values()]

    eligible = all_eligible_pairs(records)
    versions = version_pairs(records)
    config = SimilarityConfig()

    return {
        "corpus": {
            "submissions": len(records),
            "families": len({record.family_id for record in records}),
            "assignments": len({record.assignment_id for record in records}),
            "pairs": len(pairs),
            "derived_pairs": sum(pair.derivation_relation for pair in pairs),
            "template_only_pairs": sum(pair.template_only for pair in pairs),
            "eligible_pairs": len(eligible),
            "version_pairs": len(versions),
        },
        "split": {
            name: {
                "families": len(split.parts[name]),
                "submissions": sum(
                    1 for record in records if split.submissions.get(record.submission_id) == name
                ),
            }
            for name in ("train", "validation", "test")
        },
        "index": {
            "documents": len(index),
            "distinct_features": len(vocabulary),
            "features_total": sum(per_document),
            "features_per_document_mean": round(statistics.fmean(per_document), 3)
            if per_document
            else 0.0,
            "python_peak_bytes": index_peak,
        },
        "hashes": {
            "config": config.config_hash(),
            "corpus": corpus_hash(records),
            "pairs": stable_hash([pair.to_dict() for pair in pairs]),
            "split": stable_hash(split.to_dict()),
            "pairs_file": stable_hash(
                [pair_id(by_id[p.left_id], by_id[p.right_id]) for p in pairs]
            ),
        },
    }


def write_load_file(path: Path, size: int) -> None:
    with path.open("w", encoding="utf-8") as stream:
        for index in range(size):
            row = {
                "schema_version": 1,
                "submission_id": f"load-{index}",
                "student_id": f"student-{index}",
                "assignment_id": "load",
                "submitted_at": "2026-12-01T10:00:00+00:00",
                "text": "Нагрузочная запись.",
                "code": f"def solve(x):\n    return x + {index % 17}\n",
                "template_id": None,
                "ai_declaration": {
                    "used": False,
                    "tool": None,
                    "purpose": None,
                    "verified_by_student": True,
                },
                "family_id": f"load-family-{index}",
                "parent_id": None,
                "transformation": "load",
            }
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def measure_scaling(
    sizes: tuple[int, ...],
    repeats: int,
) -> list[dict[str, object]]:
    assignments = {"load": Assignment("load", "", ())}
    result: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory(prefix="school_lab2_measure_") as directory:
        work = Path(directory)
        for size in sizes:
            path = work / f"load-{size}.jsonl"
            write_load_file(path, size)

            read_seconds: list[float] = []
            index_seconds: list[float] = []
            peaks: list[int] = []
            read_peaks: list[int] = []
            feature_totals: list[int] = []
            for _ in range(repeats):
                started = time.perf_counter()
                materialized = list(iter_corpus(path))
                read_seconds.append((time.perf_counter() - started) * 1000)
                if len(materialized) != size:
                    raise AssertionError("Прочитаны не все записи")

                started = time.perf_counter()
                index = build_index(materialized, assignments)
                index_seconds.append((time.perf_counter() - started) * 1000)
                if len(index) != size:
                    raise AssertionError("Индекс построен не для всех записей")
                feature_totals.append(sum(len(values) for values in index.values()))
                del index

                peak, measured = index_peak_bytes(materialized, assignments)
                peaks.append(peak)
                if len(measured) != size:
                    raise AssertionError("Индекс памяти построен не для всех записей")
                del measured
                read_peaks.append(read_peak_bytes(path))
                del materialized

            result.append(
                {
                    "records": size,
                    "repeats": repeats,
                    "read_validate_ms": measure_duration_summary(read_seconds),
                    "index_build_ms": measure_duration_summary(index_seconds),
                    "read_peak_bytes_median": statistics.median(read_peaks),
                    "read_peak_bytes_runs": read_peaks,
                    "index_peak_bytes_median": statistics.median(peaks),
                    "index_peak_bytes_runs": peaks,
                    "python_peak_bytes_median": statistics.median(peaks),
                    "features_total_median": statistics.median(feature_totals),
                }
            )
    return result


def measure_duration_summary(samples: list[float]) -> dict[str, float]:
    ordered = sorted(samples)
    return {
        "min_ms": round(ordered[0], 4),
        "median_ms": round(statistics.median(ordered), 4),
        "max_ms": round(ordered[-1], 4),
    }


def run_corpus_benchmarks(
    records: list[CorpusRecord],
    assignments: dict[str, Assignment],
) -> list[dict[str, object]]:
    first = records[0]
    second = records[1]
    assignment = assignments[first.assignment_id]
    first_features = features(first.source, assignment.allowed_template)
    second_features = features(second.source, assignment.allowed_template)
    index = build_feature_index(records, assignments)

    split = load_split(SPLIT)
    train_records = [
        record for record in records if split.submissions.get(record.submission_id) == "train"
    ]
    model = TinyTfidf().fit(train_records, assignments)
    pairs = all_eligible_pairs(records)

    def read_all() -> object:
        return list(iter_corpus(CORPUS))

    def features_one() -> object:
        return features(first.source, assignment.allowed_template)

    def index_all() -> object:
        return build_feature_index(records, assignments)

    def jaccard_one() -> object:
        return jaccard(first_features, second_features)

    def compare_one() -> object:
        return compare_pair(first, second, assignments)

    def compare_all() -> object:
        return [compare_pair(left, right, assignments) for left, right in pairs]

    def top_k_one() -> object:
        return top_k(first, records, index, assignments, k=5)

    def fit_train() -> object:
        return TinyTfidf().fit(train_records, assignments)

    def transform_all() -> object:
        return build_vectors(model, records, assignments)

    plan: list[tuple[str, Callable[[], object], int]] = [
        ("iter_corpus: разбор 41 сдачи", read_all, 300),
        ("features: одна сдача, 3-граммы", features_one, 500),
        ("build_feature_index: 41 сдача", index_all, 100),
        ("jaccard: одна пара признаков", jaccard_one, 2000),
        ("compare_pair: одна пара + evidence", compare_one, 500),
        ("compare_pair: все допустимые пары", compare_all, 10),
        ("top_k: одна сдача, k=5", top_k_one, 200),
        ("TinyTfidf.fit: только train", fit_train, 100),
        ("build_vectors: все сдачи", transform_all, 100),
    ]
    return [{"name": name, **measure(operation, repeat)} for name, operation, repeat in plan]


def profile_processing(
    records: list[CorpusRecord],
    assignments: dict[str, Assignment],
    output: Path | None,
) -> dict[str, object]:
    profiler = cProfile.Profile()
    profiler.enable()
    index = build_feature_index(records, assignments)
    pairs = all_eligible_pairs(records)
    for left, right in pairs:
        compare_pair(left, right, assignments)
    profiler.disable()
    del index
    buffer = io.StringIO()
    stats = pstats.Stats(profiler, stream=buffer).strip_dirs().sort_stats("cumulative")
    stats.print_stats(20)
    text = buffer.getvalue()
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
    return {
        "profile_output": str(output) if output is not None else None,
        "profiled": "read -> validate -> features -> index -> all eligible pairs",
        "top_functions": 20,
        "pairs": len(pairs),
    }


def environment() -> dict[str, object]:
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "python": sys.version,
        "platform": platform.platform(),
        "seed": 42,
        "protocol": {
            "n_gram": 3,
            "template_policy": "exact-block-line-overlap-v1",
            "time_unit": "ms",
            "warmup": 1,
            "time_and_memory": "измеряются отдельными прогонами",
            "load_files": "создаются вне измерения",
            "concurrency": "не измеряется в этой работе",
            "scaling_operation": "read -> validate -> features -> index",
        },
        "limitations": [
            "Синтетический учебный корпус, не реальные студенты.",
            "tracemalloc измеряет память Python-объектов, а не полный RSS.",
            "Время под tracemalloc не смешивается с чистым временем.",
            "Полный попарный перебор не равен времени построения индекса.",
            "Результаты зависят от машины и не являются абсолютным бенчмарком.",
        ],
    }


def build_report(
    sizes: tuple[int, ...],
    repeats: int,
    profile_output: Path | None = None,
) -> dict[str, object]:
    records = load_corpus(CORPUS)
    assignments = load_assignments(ASSIGNMENTS)
    return {
        **environment(),
        "metrics": collect_metrics(),
        "profile": profile_processing(records, assignments, profile_output),
        "timings": run_corpus_benchmarks(records, assignments),
        "scaling": measure_scaling(sizes, repeats),
    }


def parse_sizes(value: str) -> tuple[int, ...]:
    sizes = tuple(int(item) for item in value.split(",") if item.strip())
    if not sizes or any(size < 1 for size in sizes):
        raise argparse.ArgumentTypeError("Размеры должны быть положительными целыми")
    return sizes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Измерения ЛР 2")
    parser.add_argument("--sizes", type=parse_sizes, default=DEFAULT_SIZES)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--output", default=None)
    parser.add_argument("--profile-output", default=None)
    args = parser.parse_args(argv)
    if args.repeats < 1:
        raise SystemExit("--repeats должен быть положительным")

    profile_output = Path(args.profile_output) if args.profile_output else None
    payload = build_report(args.sizes, args.repeats, profile_output)
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
