from __future__ import annotations

import json
import platform
import statistics
import sys
import tempfile
import time
import tracemalloc
from dataclasses import dataclass
from pathlib import Path

from .corpus import iter_corpus
from .features import features
from .hashing import code_hash, stable_hash
from .lab2_models import CorpusRecord
from .models import Assignment


@dataclass(frozen=True, slots=True)
class SimilarityConfig:
    method: str = "token"
    n: int = 3
    template_policy: str = "exact-block-line-overlap-v1"
    implementation_version: str = "lab2-v1"
    seed: int = 42
    exclude_template: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "method": self.method,
            "n": self.n,
            "template_policy": self.template_policy,
            "implementation_version": self.implementation_version,
            "seed": self.seed,
            "exclude_template": self.exclude_template,
        }

    def config_hash(self) -> str:
        return stable_hash(self.to_dict())


def corpus_hash(records: list[CorpusRecord]) -> str:
    return stable_hash([record.to_dict() for record in records])


def pair_cache_key(
    left: CorpusRecord,
    right: CorpusRecord,
    config: SimilarityConfig,
) -> str:
    return stable_hash(
        {
            "sources": sorted((code_hash(left.source), code_hash(right.source))),
            "config": config.to_dict(),
        }
    )


def build_index_from_path(
    path: Path,
    assignments: dict[str, Assignment],
    *,
    n: int = 3,
) -> dict[str, frozenset[tuple[tuple[str, str], ...]]]:
    index: dict[str, frozenset[tuple[tuple[str, str], ...]]] = {}
    for record in iter_corpus(path):
        assignment = assignments[record.assignment_id]
        try:
            index[record.submission_id] = features(record.source, assignment.allowed_template, n)
        except ValueError:
            index[record.submission_id] = frozenset()
    return index


def build_load_file(path: Path, size: int) -> None:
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


def run_benchmark(
    sizes: tuple[int, ...] = (100, 1000, 5000),
    repeats: int = 3,
) -> list[dict[str, object]]:
    assignments = {"load": Assignment("load", "", ())}
    result: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory(prefix="school_lab2_bench_") as directory:
        work = Path(directory)
        for size in sizes:
            path = work / f"load-{size}.jsonl"
            build_load_file(path, size)
            durations: list[float] = []
            peaks: list[int] = []
            for _ in range(repeats):
                started = time.perf_counter()
                index = build_index_from_path(path, assignments)
                durations.append(time.perf_counter() - started)
                if len(index) != size:
                    raise AssertionError("Индекс построен не для всех записей")
                del index

                tracemalloc.start()
                try:
                    index = build_index_from_path(path, assignments)
                    peaks.append(tracemalloc.get_traced_memory()[1])
                finally:
                    tracemalloc.stop()
                del index
            result.append(
                {
                    "records": size,
                    "repeats": repeats,
                    "seconds_median": statistics.median(durations),
                    "python_peak_bytes_median": statistics.median(peaks),
                    "seconds_runs": durations,
                    "peak_bytes_runs": peaks,
                }
            )
    return result


def environment() -> dict[str, object]:
    return {
        "python": sys.version,
        "platform": platform.platform(),
    }
