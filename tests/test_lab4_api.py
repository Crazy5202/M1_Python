"""API и CLI ЛР 4: сводка, correlation_id, review_required, attempts."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from lab3b_helpers import (
    STUDENT_TOKEN,
    TEACHER_TOKEN,
    await_status,
    make_runtime_with_config,
    one_submission_raw,
)
from lab4_helpers import OkAnalyzer, TransientAnalyzer

from school_lab.cli import main
from school_lab.executor import ExecutionConfig
from school_lab.jobs import JobStatus
from school_lab.lab3_api import create_app
from school_lab.parser import parse_submission
from school_lab.registry import AnalyzerRegistry


def _headers(token: str | None) -> dict[str, str]:
    return {} if token is None else {"Authorization": f"Bearer {token}"}


def _registry(*analyzers):  # type: ignore[no-untyped-def]
    registry = AnalyzerRegistry()
    for analyzer in analyzers:
        registry.register(analyzer.analyzer_id, lambda a=analyzer: a)
    return registry


def _runtime(tmp_path, *analyzers, **overrides):  # type: ignore[no-untyped-def]
    config = ExecutionConfig(
        concurrency_limit=2,
        queue_limit=8,
        backoff_base_s=0.0,
        jitter_ratio=0.0,
        **overrides,
    )
    return make_runtime_with_config(tmp_path, config=config, registry=_registry(*analyzers))


@pytest.fixture
def runtime(tmp_path):  # type: ignore[no-untyped-def]
    value = _runtime(tmp_path, OkAnalyzer())
    yield value
    value.store.close()


@pytest.fixture
def client(runtime) -> Iterator[TestClient]:  # type: ignore[no-untyped-def]
    with TestClient(create_app(runtime)) as test_client:
        yield test_client


def _accept(client: TestClient, payload=None):  # type: ignore[no-untyped-def]
    return client.post(
        "/submissions", json=payload or one_submission_raw(), headers=_headers(STUDENT_TOKEN)
    )


def _launch(client: TestClient, key: str, correlation_id: str | None = None):  # type: ignore[no-untyped-def]
    headers = {**_headers(STUDENT_TOKEN), "Idempotency-Key": key}
    if correlation_id:
        headers["X-Correlation-ID"] = correlation_id
    submission_id = one_submission_raw()["submission_id"]
    return client.post(
        f"/submissions/{submission_id}/analysis",
        json={"analyzer_id": "ok"},
        headers=headers,
    )


def _wait(client: TestClient, job_id: str, statuses):  # type: ignore[no-untyped-def]
    import time

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        response = client.get(f"/jobs/{job_id}", headers=_headers(STUDENT_TOKEN))
        if response.status_code == 200 and response.json()["status"] in {
            status.value for status in statuses
        }:
            return response.json()
        time.sleep(0.01)
    raise AssertionError("задание не достигло статуса")


def test_correlation_id_is_stored_and_returned(client) -> None:
    _accept(client)
    launch = _launch(client, "corr-1", correlation_id="corr-api-1")

    assert launch.status_code == 202
    assert launch.json()["correlation_id"] == "corr-api-1"

    job_id = launch.json()["job_id"]
    finished = _wait(client, job_id, (JobStatus.SUCCEEDED,))
    assert finished["correlation_id"] == "corr-api-1"


def test_correlation_id_is_generated_when_absent(client) -> None:
    _accept(client)
    launch = _launch(client, "corr-2")

    assert launch.json()["correlation_id"]


def test_job_view_lists_attempts(client) -> None:
    _accept(client)
    launch = _launch(client, "attempts-1")
    job_id = launch.json()["job_id"]
    finished = _wait(client, job_id, (JobStatus.SUCCEEDED,))

    assert len(finished["attempts"]) == 1
    attempt = finished["attempts"][0]
    assert attempt["attempt_no"] == 1
    assert attempt["status"] == "succeeded"
    assert attempt["duration_ms"] is not None


def test_reports_mark_canonical(client) -> None:
    _accept(client)
    _launch(client, "canonical-1")
    submission_id = one_submission_raw()["submission_id"]
    _wait(client, _launch(client, "canonical-2").json()["job_id"], (JobStatus.SUCCEEDED,))

    reports = client.get(
        f"/submissions/{submission_id}/reports", headers=_headers(STUDENT_TOKEN)
    ).json()["reports"]

    assert reports
    assert sum(1 for report in reports if report["is_canonical"]) == 1


def test_failed_job_reports_review_required(tmp_path) -> None:
    runtime = _runtime(tmp_path, TransientAnalyzer(failures=10), max_attempts=1)
    try:
        with TestClient(create_app(runtime)) as client:
            _accept(client)
            headers = {**_headers(STUDENT_TOKEN), "Idempotency-Key": "review-api-1"}
            submission_id = one_submission_raw()["submission_id"]
            launch = client.post(
                f"/submissions/{submission_id}/analysis",
                json={"analyzer_id": "transient"},
                headers=headers,
            )
            job_id = launch.json()["job_id"]
            finished = _wait(client, job_id, (JobStatus.FAILED,))

            assert finished["review_required"] is True
            reports = client.get(
                f"/submissions/{submission_id}/reports", headers=_headers(STUDENT_TOKEN)
            ).json()["reports"]
            assert reports
            assert reports[0]["is_canonical"] is False
            assert reports[0]["processing_error"] == "model_unavailable"
            assert reports[0]["review_required"] is True
    finally:
        runtime.store.close()


def test_stats_is_teacher_only(client) -> None:
    _accept(client)
    launch = _launch(client, "stats-1")
    _wait(client, launch.json()["job_id"], (JobStatus.SUCCEEDED,))

    forbidden = client.get("/stats", headers=_headers(STUDENT_TOKEN))
    allowed = client.get("/stats", headers=_headers(TEACHER_TOKEN))

    assert forbidden.status_code == 403
    assert allowed.status_code == 200
    assert allowed.json()["by_status"]["succeeded"] >= 1


def test_cli_summary_reads_database(tmp_path, capsys) -> None:
    runtime = _runtime(tmp_path, OkAnalyzer())
    submission = parse_submission(one_submission_raw())
    runtime.repository.add(submission)
    context = runtime.service._context(runtime.service.assignments[submission.assignment_id])
    launch = runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())
    runtime.store.close()

    exit_code = main(["summary", "--db", str(tmp_path / "app.db")])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["total_jobs"] == 1
    assert payload["by_status"]["succeeded"] == 1
    assert payload["retries"] == 0
    assert payload["total_duration_ms"] >= 0
    assert launch.job_id


def test_cli_summary_rejects_old_schema(tmp_path, capsys) -> None:
    import sqlite3

    db = tmp_path / "old.db"
    connection = sqlite3.connect(str(db))
    connection.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    connection.execute("INSERT INTO meta(key, value) VALUES ('schema_version', '1')")
    connection.commit()
    connection.close()

    exit_code = main(["summary", "--db", str(db)])

    assert exit_code == 1
    assert "schema_version" in capsys.readouterr().err


def test_analyze_show_jobs_includes_summary(data_dir, tmp_path, capsys) -> None:
    line = (data_dir / "submissions.jsonl").read_text(encoding="utf-8").splitlines()[0]
    source = tmp_path / "one.jsonl"
    source.write_text(line + "\n", encoding="utf-8")

    exit_code = main(
        [
            "analyze",
            "--source",
            str(source),
            "--assignment",
            str(data_dir / "assignments.json"),
            "--max-attempts",
            "2",
            "--retry-seed",
            "1",
            "--show-jobs",
        ]
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["total_jobs"] == 2
    assert payload["summary"]["retries"] == 0
    assert payload["execution_config"]["max_attempts"] == 2


def test_await_status_helper_is_unused_guard() -> None:
    assert callable(await_status)
