#!/usr/bin/env python3
"""Замеры этапа Б: sequential против concurrent на одном наборе данных.

Запуск из корня проекта:

    uv run python scripts/measure_lab3b.py --output reports/lab3/benchmark_b.json

Сравниваются два режима на одинаковых сдачах и одинаковой нагрузке:

* ``sequential`` — ``concurrency_limit=1``;
* ``concurrent`` — ``concurrency_limit=3``, ``queue_limit=8``.

Нагрузка: по одному заданию ``length`` на каждую сдачу плюс
``sleep-bench`` (имитация внешней модели с задержкой). Каждый седьмой
анализатор падает управляемо, чтобы в таблице была и колонка ошибок.
Скрипт ничего не пишет в ``data/``: БД создаётся во временном каталоге.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import statistics
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from school_lab.analysis import AnalysisContext
from school_lab.application import build_registry
from school_lab.executor import ExecutionConfig
from school_lab.job_manager import JobManager
from school_lab.jobs import JobQueueFull
from school_lab.lab3_bench import SLEEP_ANALYZER, SleepAnalyzer
from school_lab.parser import parse_assignment, parse_submission
from school_lab.registry import AnalyzerRegistry
from school_lab.sqlite_store import SqliteDatabase, SqliteJobStore, SqliteSubmissionRepository

SUBMISSION_LIMIT = 20
REPEATS = 3
FAIL_EVERY = 7


@dataclass(frozen=True, slots=True)
class Mode:
    name: str
    concurrency_limit: int
    queue_limit: int


MODES = (
    Mode("sequential", concurrency_limit=1, queue_limit=32),
    Mode("concurrent", concurrency_limit=3, queue_limit=8),
)


class _Failing:
    """Всегда падает; имитирует сбой адаптера в потоке заданий."""

    analyzer_id = "failing-bench"
    analyzer_version = "1.0"

    def analyze(self, submission, context):  # type: ignore[no-untyped-def]
        raise RuntimeError("управляемый сбой замера")


def _registry() -> AnalyzerRegistry:
    registry = build_registry()
    registry.register(SLEEP_ANALYZER, lambda: SleepAnalyzer(0.02))
    failing = _Failing()
    registry.register(failing.analyzer_id, lambda: failing)
    return registry


def _corpus(data_dir: Path) -> list[object]:
    assignments_raw = json.loads((data_dir / "assignments.json").read_text(encoding="utf-8"))
    assignments = {item["assignment_id"]: parse_assignment(item) for item in assignments_raw}
    lines = (data_dir / "submissions.jsonl").read_text(encoding="utf-8").splitlines()
    submissions = [
        parse_submission(json.loads(line)) for line in lines[:SUBMISSION_LIMIT] if line.strip()
    ]
    return [
        (submission, AnalysisContext(assignment=assignments[submission.assignment_id]))
        for submission in submissions
    ]


def _run_once(mode: Mode, corpus, tmp_dir: Path) -> dict[str, object]:  # type: ignore[no-untyped-def]
    database = SqliteDatabase(tmp_dir / f"{mode.name}.db")
    repository = SqliteSubmissionRepository(database)
    store = SqliteJobStore(database)
    registry = _registry()
    for submission, context in corpus:
        repository.add(submission)
        repository.save_assignment(context.assignment)
    manager = JobManager(
        config=ExecutionConfig(
            concurrency_limit=mode.concurrency_limit,
            queue_limit=mode.queue_limit,
            timeout_s=20,
        ),
        registry=registry,
        store=store,
    )

    started = time.perf_counter()
    jobs: list[object] = []

    async def run_all() -> None:
        runner = asyncio.create_task(manager.run_forever())
        try:
            for index, (submission, context) in enumerate(corpus):
                for offset, analyzer in enumerate(("length", SLEEP_ANALYZER)):
                    checker = (
                        "failing-bench" if (index * 2 + offset) % FAIL_EVERY == 0 else analyzer
                    )
                    while True:
                        try:
                            outcome = manager.submit_idempotent(
                                submission,
                                context,
                                checker,
                                idempotency_key=f"{mode.name}-{index}-{offset}",
                            )
                        except JobQueueFull:
                            # Очередь полна: даём раннеру забрать задания и
                            # повторяем постановку, не теряя нагрузку.
                            await asyncio.sleep(0.005)
                            continue
                        jobs.append(outcome.job)
                        break
                    await asyncio.sleep(0)
            while any(store.get(job.job_id).status.value in ("queued", "running") for job in jobs):
                await asyncio.sleep(0.01)
        finally:
            runner.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await runner

    asyncio.run(run_all())
    wall = time.perf_counter() - started
    counts = store.counts()
    errors = counts["failed"] + counts["timed_out"] + counts["cancelled"]
    manager.shutdown()
    store.close()
    return {
        "mode": mode.name,
        "concurrency_limit": mode.concurrency_limit,
        "queue_limit": mode.queue_limit,
        "jobs": len(jobs),
        "wall_s": round(wall, 6),
        "throughput_jobs_s": round(len(jobs) / wall, 6) if wall > 0 else None,
        "succeeded": counts["succeeded"],
        "errors": errors,
        "error_rate": round(errors / len(jobs), 6) if jobs else None,
        "max_in_flight": manager.max_in_flight,
    }


def measure(data_dir: Path) -> dict[str, object]:
    corpus = _corpus(data_dir)
    runs: dict[str, list[dict[str, object]]] = {mode.name: [] for mode in MODES}
    with tempfile.TemporaryDirectory() as directory:
        tmp_dir = Path(directory)
        for repeat in range(REPEATS):
            (tmp_dir / f"r{repeat}").mkdir()
            for mode in MODES:
                run = _run_once(mode, corpus, tmp_dir / f"r{repeat}")
                runs[mode.name].append(run)
    summary = {}
    for name, entries in runs.items():
        summary[name] = {
            "median_wall_s": round(statistics.median(e["wall_s"] for e in entries), 6),
            "median_throughput_jobs_s": round(
                statistics.median(e["throughput_jobs_s"] for e in entries), 6
            ),
            "median_errors": statistics.median(e["errors"] for e in entries),
            "runs": entries,
        }
    sequential = summary["sequential"]["median_wall_s"]
    concurrent = summary["concurrent"]["median_wall_s"]
    return {
        "dataset": {
            "submissions": len(corpus),
            "analyzers": ["length", "sleep-bench"],
            "fail_every": FAIL_EVERY,
            "repeats": REPEATS,
        },
        "modes": summary,
        "speedup_sequential_over_concurrent": round(sequential / concurrent, 4)
        if concurrent
        else None,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", default="data", help="Каталог с submissions.jsonl")
    parser.add_argument("--output", default="reports/lab3/benchmark_b.json")
    args = parser.parse_args(argv)

    result = measure(Path(args.data))
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
