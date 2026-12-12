#!/usr/bin/env python3
"""Измерения ЛР 3: потоки против процессов и лаг event loop.

Запуск из корня проекта:

    uv run python scripts/measure_lab3.py --output reports/lab3/benchmark.json

Скрипт ничего не изменяет в данных: сдачи читаются из корпуса ЛР 1, а
нагрузка создаётся в памяти. Сравниваются:

* реальные анализаторы ``length`` и ``template``;
* синтетический CPU-bound анализатор, на котором видна разница между
  GIL-потоками и процессами;
* синтетический I/O-bound анализатор (сон), где потоки обычно не хуже.

Для каждого прогона измеряются wall time, максимальный лаг event loop
(тикер рядом), накладные расходы на задачу и пик памяти через
``tracemalloc``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import statistics
import sys
import time
import tracemalloc
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from school_lab.analysis import AnalysisContext
from school_lab.application import build_registry
from school_lab.executor import ExecutionConfig
from school_lab.importer import load_assignments
from school_lab.job_manager import JobManager
from school_lab.lab3_bench import cpu_registry, sleep_registry
from school_lab.models import Submission
from school_lab.parser import decode_json, parse_submission
from school_lab.registry import AnalyzerRegistry

ROOT = Path(__file__).resolve().parents[1]
SUBMISSIONS = ROOT / "data" / "submissions.jsonl"
ASSIGNMENTS = ROOT / "data" / "assignments.json"
REPEATS = 3

WORKLOADS: dict[str, tuple[Callable[[], AnalyzerRegistry], tuple[str, ...], str]] = {
    "real": (build_registry, ("length", "template"), ""),
    "cpu": (cpu_registry, ("cpu-bench",), "school_lab.lab3_bench:cpu_registry"),
    "sleep": (sleep_registry, ("sleep-bench",), "school_lab.lab3_bench:sleep_registry"),
}


@dataclass(frozen=True, slots=True)
class Scenario:
    name: str
    workload: str
    registry_factory: Callable[[], AnalyzerRegistry]
    analyzers: tuple[str, ...]
    registry_factory_path: str
    submissions: int
    repeat: int = REPEATS


def _load_corpus(limit: int) -> list[Submission]:
    result: list[Submission] = []
    with SUBMISSIONS.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            result.append(parse_submission(decode_json(line)))
            if len(result) >= limit:
                break
    return result


async def _run_once(scenario: Scenario, executor_name: str, concurrency: int) -> dict[str, object]:
    assignments = load_assignments(ASSIGNMENTS)
    submissions = _load_corpus(scenario.submissions)
    config = ExecutionConfig(
        executor=executor_name,  # type: ignore[arg-type]
        concurrency_limit=concurrency,
        queue_limit=128,
        timeout_s=120.0,
    )
    manager = JobManager(
        config=config,
        registry=scenario.registry_factory(),
        registry_factory=scenario.registry_factory_path or None,
    )

    ticks = 0
    max_gap = 0.0
    last = time.perf_counter()
    stop = asyncio.Event()

    async def ticker() -> None:
        nonlocal ticks, max_gap, last
        while not stop.is_set():
            await asyncio.sleep(0.005)
            now = time.perf_counter()
            if not stop.is_set():
                max_gap = max(max_gap, now - last)
            last = now
            ticks += 1

    tick_task = asyncio.create_task(ticker())
    # Первый запуск процесса включает импорт пакета; накладные расходы
    # старта пула измеряются отдельно от времени выполнения заданий.
    started = time.perf_counter()
    tracemalloc.start()
    try:
        for submission in submissions:
            context = AnalysisContext(assignment=assignments[submission.assignment_id])
            for analyzer_id in scenario.analyzers:
                manager.submit(submission, context, analyzer_id)
        outcomes = await manager.run_pending()
    finally:
        elapsed = time.perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        stop.set()
        tick_task.cancel()
        await asyncio.gather(tick_task, return_exceptions=True)
        manager.shutdown()

    succeeded = sum(1 for outcome in outcomes if outcome.report is not None)
    return {
        "scenario": scenario.name,
        "workload": scenario.workload,
        "executor": executor_name,
        "concurrency": concurrency,
        "jobs": len(outcomes),
        "succeeded": succeeded,
        "wall_s": round(elapsed, 4),
        "throughput_jobs_s": round(len(outcomes) / elapsed, 2) if elapsed else None,
        "overhead_ms_per_job": round(1000 * elapsed / len(outcomes), 3) if outcomes else None,
        "event_loop_max_gap_ms": round(1000 * max_gap, 2),
        "ticks": ticks,
        "peak_tracemalloc_mb": round(peak / (1024 * 1024), 2),
    }


async def _measure(scenario: Scenario, executor_name: str, concurrency: int) -> dict[str, object]:
    runs = [await _run_once(scenario, executor_name, concurrency) for _ in range(scenario.repeat)]
    walls = [float(run["wall_s"]) for run in runs]
    return {
        "scenario": scenario.name,
        "workload": scenario.workload,
        "executor": executor_name,
        "concurrency": concurrency,
        "median_wall_s": round(statistics.median(walls), 4),
        "min_wall_s": round(min(walls), 4),
        "max_wall_s": round(max(walls), 4),
        "median_event_loop_gap_ms": round(
            statistics.median(float(run["event_loop_max_gap_ms"]) for run in runs), 2
        ),
        "jobs": runs[0]["jobs"],
        "succeeded": runs[0]["succeeded"],
        "runs": runs,
    }


def _summarize(results: list[dict[str, object]]) -> dict[str, Any]:
    by_workload: dict[str, dict[str, dict[str, object]]] = {}
    for result in results:
        workload = str(result["workload"])
        executor = str(result["executor"])
        by_workload.setdefault(workload, {})[executor] = result

    comparisons: dict[str, object] = {}
    for workload, executors in by_workload.items():
        thread = executors.get("thread")
        process = executors.get("process")
        if not thread or not process:
            continue
        thread_wall = float(thread["median_wall_s"])  # type: ignore[arg-type]
        process_wall = float(process["median_wall_s"])  # type: ignore[arg-type]
        comparisons[workload] = {
            "thread_wall_s": thread_wall,
            "process_wall_s": process_wall,
            "ratio_thread_over_process": round(thread_wall / process_wall, 2)
            if process_wall
            else None,
            "faster": "process" if process_wall < thread_wall else "thread",
            "thread_loop_gap_ms": thread["median_event_loop_gap_ms"],
            "process_loop_gap_ms": process["median_event_loop_gap_ms"],
        }
    return comparisons


def _select_workload(name: str) -> Scenario | None:
    if name not in WORKLOADS:
        raise ValueError(f"Неизвестная нагрузка: {name}")
    factory, analyzers, path = WORKLOADS[name]
    return Scenario(
        name=f"{name}",
        workload=name,
        registry_factory=factory,
        analyzers=analyzers,
        registry_factory_path=path,
        submissions=0,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="reports/lab3/benchmark.json")
    parser.add_argument("--submissions", type=int, default=12)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--repeats", type=int, default=REPEATS)
    parser.add_argument(
        "--workloads",
        default="real,cpu,sleep",
        help="Список нагрузок через запятую: real,cpu,sleep",
    )
    args = parser.parse_args(argv)

    scenarios: list[Scenario] = []
    for name in (item.strip() for item in args.workloads.split(",") if item.strip()):
        base = _select_workload(name)
        assert base is not None
        scenarios.append(
            Scenario(
                name=f"{name}-{args.submissions}",
                workload=name,
                registry_factory=base.registry_factory,
                analyzers=base.analyzers,
                registry_factory_path=base.registry_factory_path,
                submissions=args.submissions,
                repeat=args.repeats,
            )
        )

    results: list[dict[str, object]] = []
    for scenario in scenarios:
        for executor_name in ("thread", "process"):
            results.append(asyncio.run(_measure(scenario, executor_name, args.concurrency)))

    payload = {
        "lab": "3-A",
        "python": sys.version,
        "platform": platform.platform(),
        "processor": platform.processor() or platform.machine(),
        "concurrency": args.concurrency,
        "submissions": args.submissions,
        "repeats": args.repeats,
        "note": (
            "tracemalloc показывает память Python-объектов, а не полный RSS; "
            "лаг event loop — максимальный интервал между тиками при работающем "
            "исполнителе. Время включает старт пула процессов."
        ),
        "results": results,
        "comparisons": _summarize(results),
    }

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {"output": str(output), "comparisons": payload["comparisons"]},
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
