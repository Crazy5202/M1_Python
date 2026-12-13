"""Команда `recover`: восстановление незавершённой попытки из CLI."""

from __future__ import annotations

import asyncio
import json

from lab3b_helpers import make_runtime_with_config, one_submission_raw
from lab4_helpers import OkAnalyzer

from school_lab.analysis import AnalysisContext
from school_lab.cli import main
from school_lab.executor import ExecutionConfig
from school_lab.jobs import JobStatus
from school_lab.parser import parse_submission
from school_lab.registry import AnalyzerRegistry


def _crash_at(stage: str):
    def hook(current: str) -> None:
        from school_lab.job_manager import SimulatedCrash

        if current == stage:
            raise SimulatedCrash(stage)

    return hook


def _runtime(tmp_path, analyzer, **overrides):  # type: ignore[no-untyped-def]
    registry = AnalyzerRegistry()
    registry.register(analyzer.analyzer_id, lambda: analyzer)
    config = ExecutionConfig(
        concurrency_limit=1,
        queue_limit=8,
        backoff_base_s=0.0,
        jitter_ratio=0.0,
        retry_seed=1,
        **overrides,
    )
    return make_runtime_with_config(tmp_path, config=config, registry=registry)


def _prepare(runtime):  # type: ignore[no-untyped-def]
    submission = parse_submission(one_submission_raw())
    runtime.repository.add(submission)
    context = AnalysisContext(assignment=runtime.service.assignments[submission.assignment_id])
    return submission, context


def test_cli_recover_confirms_saved_attempt(tmp_path, capsys) -> None:
    analyzer = OkAnalyzer()
    runtime = _runtime(tmp_path, analyzer)
    runtime.manager.fault_hook = _crash_at("after_save")
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    exit_code = main(["recover", "--db", str(tmp_path / "app.db")])
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert payload["confirmed"] == [job.job_id]

    reopened = _runtime(tmp_path, analyzer)
    try:
        assert reopened.store.get(job.job_id).status is JobStatus.SUCCEEDED
    finally:
        reopened.store.close()


def test_cli_recover_marks_interrupted_without_retry(tmp_path, capsys) -> None:
    analyzer = OkAnalyzer()
    runtime = _runtime(tmp_path, analyzer)
    runtime.manager.fault_hook = _crash_at("after_compute")
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    exit_code = main(["recover", "--db", str(tmp_path / "app.db")])
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert payload["interrupted"] == [job.job_id]
    assert payload["retried"] == []


def test_cli_recover_retries_with_flag(tmp_path, capsys) -> None:
    analyzer = OkAnalyzer()
    runtime = _runtime(tmp_path, analyzer)
    runtime.manager.fault_hook = _crash_at("after_compute")
    submission, context = _prepare(runtime)
    job = runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    exit_code = main(["recover", "--db", str(tmp_path / "app.db"), "--retry-interrupted"])
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert payload["interrupted"] == [job.job_id]
    assert payload["retried"] == [job.job_id]


def test_recover_analyze_flag_parses() -> None:
    from school_lab.cli import build_parser

    args = build_parser().parse_args(
        [
            "analyze",
            "--retry-interrupted",
            "--show-jobs",
        ]
    )

    assert args.retry_interrupted is True
