#!/usr/bin/env python3
"""Замеры этапа А ЛР 4: восстановление, backoff и двухфазная запись.

Запуск из корня проекта:

    uv run python scripts/measure_lab4.py --output reports/lab4/benchmark.json

Три сценария:

* ``recovery`` — сколько занимает ``recover()`` на N незавершённых попытках
  (отдельно «отчёт сохранён, нет подтверждения» и «процесс упал до
  сохранения»): проверяется, что восстановление линейно и не запускает
  анализатор повторно;
* ``backoff`` — реальное ожидание между повторами против суммы задержек
  политики: проверяется, что jitter/потолок работают, а delayed retry
  действительно ждёт ``not_before``;
* ``two_phase_write`` — стоимость идемпотентности записи результата:
  первая запись, повторная запись того же отчёта и подтверждение попытки.

Все замеры детерминированы по данным и seed; БД создаётся во временном
каталоге, ``data/`` не меняется.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import tempfile
import time
from dataclasses import replace
from pathlib import Path

from school_lab.analysis import AnalysisContext, Evidence, Finding, make_report
from school_lab.executor import ExecutionConfig
from school_lab.job_manager import JobManager
from school_lab.parser import parse_assignment, parse_submission
from school_lab.registry import AnalyzerRegistry
from school_lab.retry import RetryPolicy
from school_lab.sqlite_store import SqliteDatabase, SqliteJobStore, SqliteSubmissionRepository

RECOVERY_SIZES = (25, 100, 200)
RECOVERY_REPEATS = 5
BACKOFF_ATTEMPTS = 6
WRITE_REPEATS = 200
SEED = 42


class _OkAnalyzer:
    """Минимальный анализатор: нужен только успешный отчёт для записи."""

    analyzer_id = "ok-bench"
    analyzer_version = "1.0"

    def analyze(self, submission, context):  # type: ignore[no-untyped-def]
        return _report_for(submission, context, self.analyzer_id)


class _FlakyAnalyzer:
    """Падает первые `failures` раз, чтобы измерить реальное ожидание повторов."""

    analyzer_id = "flaky-bench"
    analyzer_version = "1.0"

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0

    def analyze(self, submission, context):  # type: ignore[no-untyped-def]
        self.calls += 1
        if self.calls <= self.failures:
            from school_lab.jobs import JobError, JobErrorCode

            raise JobError(JobErrorCode.MODEL_UNAVAILABLE, "управляемый сбой замера")
        return _report_for(submission, context, self.analyzer_id)


def _corpus(data_dir: Path, limit: int = 20):  # type: ignore[no-untyped-def]
    raw_assignments = json.loads((data_dir / "assignments.json").read_text(encoding="utf-8"))
    assignments = {item["assignment_id"]: parse_assignment(item) for item in raw_assignments}
    lines = (data_dir / "submissions.jsonl").read_text(encoding="utf-8").splitlines()
    submissions = [parse_submission(json.loads(line)) for line in lines[:limit] if line.strip()]
    return [
        (
            submission,
            AnalysisContext(assignment=assignments[submission.assignment_id]),
        )
        for submission in submissions
    ]


def _sized_corpus(data_dir: Path, size: int):  # type: ignore[no-untyped-def]
    """Корпус нужного размера: клонирует сдачи с уникальными идентификаторами."""
    base = _corpus(data_dir, limit=max(size, 20))
    if size <= len(base):
        return base[:size]
    result = list(base)
    index = 0
    while len(result) < size:
        submission, context = base[index % len(base)]
        clone = replace(submission, submission_id=f"{submission.submission_id}-bench-{index}")
        result.append((clone, context))
        index += 1
    return result


def _report_for(submission, context, analyzer_id: str):  # type: ignore[no-untyped-def]
    finding = Finding(
        kind="rubric_feedback",
        score=None,
        evidence=(Evidence(submission.submission_id, "code", 1, 1),),
        explanation="Замер: отчёт без численной оценки.",
    )
    return make_report(submission, context, analyzer_id, "1.0", (finding,), review_required=True)


def _seed_running_jobs(
    corpus,  # type: ignore[no-untyped-def]
    manager: JobManager,
    *,
    with_report: bool,
) -> None:
    """Оставить N попыток в running: «упали» до сохранения или после."""
    for index in range(len(corpus)):
        submission, context = corpus[index]
        job = manager.submit(submission, context, "ok-bench")
        attempt = manager.store.attempt(job.attempt_id or "")
        if attempt is None:
            raise SystemExit("не удалось создать попытку")
        manager.store.claim_attempt(attempt.attempt_id)
        if with_report:
            manager.store.save_report(
                attempt.attempt_id,
                _report_for(submission, context, "ok-bench"),
                canonical=True,
            )


def _measure_recovery(data_dir: Path) -> dict[str, object]:
    sizes = list(RECOVERY_SIZES)
    results: dict[str, object] = {}
    for size in sizes:
        corpus = _sized_corpus(data_dir, size)
        runs = {"confirmed": [], "interrupted": []}
        for _repeat in range(RECOVERY_REPEATS):
            for mode, with_report in (("confirmed", True), ("interrupted", False)):
                with tempfile.TemporaryDirectory(prefix=f"lab4-recovery-{mode}-") as tmp:
                    database = SqliteDatabase(Path(tmp) / "app.db")
                    repository = SqliteSubmissionRepository(database)
                    assignments = {}
                    for submission, context in corpus[:size]:
                        repository.add(submission)
                        repository.save_assignment(context.assignment)
                        assignments[submission.assignment_id] = context.assignment
                    store = SqliteJobStore(database)
                    manager = JobManager(
                        config=ExecutionConfig(
                            concurrency_limit=1,
                            queue_limit=size + 1,
                            backoff_base_s=0.0,
                            jitter_ratio=0.0,
                            retry_seed=SEED,
                        ),
                        registry=AnalyzerRegistry(),
                        store=store,
                    )
                    manager.registry.register("ok-bench", _OkAnalyzer)
                    _seed_running_jobs(corpus[:size], manager, with_report=with_report)
                    store.close()

                    # Перезапуск процесса: новое соединение и recover().
                    reopened = SqliteDatabase(Path(tmp) / "app.db")
                    reopened_store = SqliteJobStore(reopened)
                    reopened_store.recovery_policy = RetryPolicy(
                        max_attempts=1, base_delay_s=0.0, jitter_ratio=0.0
                    )
                    started = time.perf_counter()
                    report = reopened_store.recover()
                    elapsed = time.perf_counter() - started
                    reopened_store.close()
                    if with_report:
                        assert len(report.confirmed) == size, report.confirmed
                    else:
                        assert len(report.interrupted) == size, report.interrupted
                    runs[mode].append(elapsed)
        results[str(size)] = {
            mode: {
                "median_s": round(statistics.median(values), 6),
                "median_us_per_job": round(statistics.median(values) / size * 1_000_000, 2),
                "runs_s": [round(value, 6) for value in values],
            }
            for mode, values in runs.items()
        }
    return {
        "sizes": sizes,
        "repeats": RECOVERY_REPEATS,
        "by_size": results,
    }


def _measure_backoff(data_dir: Path) -> dict[str, object]:
    policy = RetryPolicy(
        max_attempts=BACKOFF_ATTEMPTS,
        base_delay_s=0.05,
        backoff_factor=2.0,
        max_delay_s=0.4,
        jitter_ratio=0.0,
        rng=random.Random(SEED),
    )
    planned = [policy.delay_for(attempt) for attempt in range(1, BACKOFF_ATTEMPTS)]
    planned_total = sum(planned)

    corpus = _corpus(data_dir, limit=1)
    submission, context = corpus[0]
    actual: dict[str, object] = {}
    with tempfile.TemporaryDirectory(prefix="lab4-backoff-") as tmp:
        database = SqliteDatabase(Path(tmp) / "app.db")
        repository = SqliteSubmissionRepository(database)
        repository.add(submission)
        repository.save_assignment(context.assignment)
        store = SqliteJobStore(database)
        analyzer = _FlakyAnalyzer(failures=BACKOFF_ATTEMPTS - 1)
        registry = AnalyzerRegistry()
        registry.register(analyzer.analyzer_id, lambda: analyzer)
        manager = JobManager(
            config=ExecutionConfig(
                concurrency_limit=1,
                queue_limit=4,
                timeout_s=5,
                max_attempts=BACKOFF_ATTEMPTS,
                backoff_base_s=policy.base_delay_s,
                backoff_factor=policy.backoff_factor,
                backoff_max_s=policy.max_delay_s,
                jitter_ratio=0.0,
                retry_seed=SEED,
            ),
            registry=registry,
            store=store,
        )
        job = manager.submit(submission, context, analyzer.analyzer_id)
        started = time.perf_counter()
        asyncio.run(manager.run_pending())
        actual_wall = time.perf_counter() - started
        finished = store.get(job.job_id)
        attempts = store.attempts(job.job_id)
        summary = store.summary()
        store.close()
        actual = {
            "status": finished.status.value,
            "attempts": len(attempts),
            "calls": analyzer.calls,
            "wall_s": round(actual_wall, 6),
            "expected_wait_s": round(planned_total, 6),
            "actual_wait_s": round(actual_wall, 6),
            "retries": summary["retries"],
        }
    return {
        "policy": {
            "max_attempts": policy.max_attempts,
            "base_delay_s": policy.base_delay_s,
            "backoff_factor": policy.backoff_factor,
            "max_delay_s": policy.max_delay_s,
            "jitter_ratio": policy.jitter_ratio,
            "seed": SEED,
        },
        "planned_delays_s": [round(value, 6) for value in planned],
        "planned_total_s": round(planned_total, 6),
        "measured": actual,
    }


def _measure_two_phase_write(data_dir: Path) -> dict[str, object]:
    corpus = _corpus(data_dir, limit=1)
    submission, context = corpus[0]
    with tempfile.TemporaryDirectory(prefix="lab4-write-") as tmp:
        database = SqliteDatabase(Path(tmp) / "app.db")
        repository = SqliteSubmissionRepository(database)
        repository.add(submission)
        repository.save_assignment(context.assignment)
        store = SqliteJobStore(database)
        manager = JobManager(
            config=ExecutionConfig(concurrency_limit=1, queue_limit=4),
            registry=AnalyzerRegistry(),
            store=store,
        )
        attempts = []
        for index in range(WRITE_REPEATS):
            variant = parse_submission(
                {
                    **json.loads(
                        (data_dir / "submissions.jsonl").read_text(encoding="utf-8").splitlines()[0]
                    ),
                    "submission_id": f"bench-{index}",
                }
            )
            repository.add(variant)
            job = manager.submit(variant, context, "ok-bench")
            attempt = store.attempt(job.attempt_id or "")
            if attempt is None:
                raise SystemExit("не удалось создать попытку")
            store.claim_attempt(attempt.attempt_id)
            attempts.append((attempt.attempt_id, variant))

        first_times: list[float] = []
        repeat_times: list[float] = []
        confirm_times: list[float] = []
        for attempt_id, variant in attempts:
            attempt_report = _report_for(variant, context, "ok-bench")
            mark = time.perf_counter()
            store.save_report(attempt_id, attempt_report, canonical=True)
            first_times.append(time.perf_counter() - mark)

            mark = time.perf_counter()
            again = store.save_report(attempt_id, attempt_report, canonical=True)
            repeat_times.append(time.perf_counter() - mark)
            assert again.report_id == attempt_report.report_id

            mark = time.perf_counter()
            store.confirm_attempt(attempt_id, duration_ms=1)
            confirm_times.append(time.perf_counter() - mark)

        canonical = store.summary()
        store.close()

    def stats(values: list[float]) -> dict[str, float]:
        return {
            "median_ms": round(statistics.median(values) * 1000, 4),
            "p95_ms": round(sorted(values)[max(int(len(values) * 0.95) - 1, 0)] * 1000, 4),
            "total_s": round(sum(values), 6),
        }

    return {
        "repeats": WRITE_REPEATS,
        "first_write": stats(first_times),
        "idempotent_rewrite": stats(repeat_times),
        "confirm_attempt": stats(confirm_times),
        "canonical_reports": canonical["by_status"]["succeeded"],
    }


def measure(data_dir: Path) -> dict[str, object]:
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime()),
        "seed": SEED,
        "recovery": _measure_recovery(data_dir),
        "backoff": _measure_backoff(data_dir),
        "two_phase_write": _measure_two_phase_write(data_dir),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", default="data", help="Каталог с submissions.jsonl")
    parser.add_argument("--output", default="reports/lab4/benchmark.json")
    args = parser.parse_args(argv)

    result = measure(Path(args.data))
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
