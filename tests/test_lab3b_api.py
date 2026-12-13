"""HTTP API этапа Б: 202/409, матрица доступа, отсутствие утечек, рестарт."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from lab3b_helpers import (
    ASSIGNMENT_ID,
    OTHER_STUDENT_ID,
    OTHER_STUDENT_TOKEN,
    OTHER_TEACHER_TOKEN,
    STUDENT_TOKEN,
    TEACHER_TOKEN,
    await_status,
    default_tokens,
    make_runtime_with_config,
    one_submission_raw,
)

from school_lab.executor import ExecutionConfig
from school_lab.jobs import JobStatus
from school_lab.lab3_api import create_app
from school_lab.registry import AnalyzerRegistry


class _Ok:
    analyzer_id = "ok"
    analyzer_version = "1.0"

    def analyze(self, submission, context):  # type: ignore[no-untyped-def]
        from school_lab.analysis import Evidence, Finding, make_report

        finding = Finding(
            kind="rubric_feedback",
            score=None,
            evidence=(Evidence(submission.submission_id, "code", 1, 1),),
            explanation="Ок.",
        )
        return make_report(submission, context, self.analyzer_id, self.analyzer_version, (finding,))


class _Broken:
    analyzer_id = "broken"
    analyzer_version = "1.0"

    def analyze(self, submission, context):  # type: ignore[no-untyped-def]
        raise RuntimeError("секретный-маркер-provider-key")


def _registry() -> AnalyzerRegistry:
    registry = AnalyzerRegistry()
    registry.register("ok", _Ok)
    registry.register("broken", _Broken)
    return registry


def _runtime(tmp_path, **kwargs):  # type: ignore[no-untyped-def]
    return make_runtime_with_config(
        tmp_path,
        config=kwargs.pop("config", ExecutionConfig(concurrency_limit=2, queue_limit=16)),
        registry=_registry(),
        **kwargs,
    )


def _headers(token: str | None) -> dict[str, str]:
    return {} if token is None else {"Authorization": f"Bearer {token}"}


@pytest.fixture
def runtime(tmp_path):  # type: ignore[no-untyped-def]
    value = _runtime(tmp_path)
    yield value
    value.store.close()


@pytest.fixture
def client(runtime) -> Iterator[TestClient]:  # type: ignore[no-untyped-def]
    with TestClient(create_app(runtime)) as test_client:
        yield test_client


def _accept(client, token: str, payload: dict[str, object] | None = None):  # type: ignore[no-untyped-def]
    body = payload if payload is not None else one_submission_raw()
    return client.post("/submissions", json=body, headers=_headers(token))


def _wait_job(client, job_id: str, statuses, token: str = STUDENT_TOKEN):  # type: ignore[no-untyped-def]
    import time

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        response = client.get(f"/jobs/{job_id}", headers=_headers(token))
        if response.status_code == 200 and response.json()["status"] in {
            status.value for status in statuses
        }:
            return response.json()
        time.sleep(0.01)
    raise AssertionError("задание не достигло ожидаемого статуса")


def test_health_needs_no_token(client) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_missing_token_is_401(client) -> None:
    assert client.post("/submissions", json=one_submission_raw()).status_code == 401
    assert client.get("/jobs/x").status_code == 401
    assert client.get("/submissions/x/reports").status_code == 401
    assert client.post("/jobs/x/cancel").status_code == 401


def test_unknown_token_is_401(client) -> None:
    response = client.get("/jobs/x", headers=_headers("bogus-token"))
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_submission_accepted_then_duplicate(client) -> None:
    first = _accept(client, STUDENT_TOKEN)
    assert first.status_code == 201
    assert first.json()["status"] == "accepted"

    second = _accept(client, STUDENT_TOKEN)
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"


def test_submission_conflict_on_changed_payload(client) -> None:
    _accept(client, STUDENT_TOKEN)
    changed = one_submission_raw()
    changed["text"] = "Другой текст"
    response = _accept(client, STUDENT_TOKEN, changed)
    assert response.status_code == 409
    assert response.json()["code"] == "conflict"


def test_forged_student_id_does_not_grant_access(client) -> None:
    forged = one_submission_raw(student_id=OTHER_STUDENT_ID)
    response = _accept(client, STUDENT_TOKEN, forged)
    assert response.status_code == 409
    assert response.json()["code"] == "student_mismatch"
    # Чужая сдача не появилась
    other = client.get(
        f"/submissions/{forged['submission_id']}/reports", headers=_headers(STUDENT_TOKEN)
    )
    assert other.status_code == 404


def test_teacher_cannot_submit(client) -> None:
    assert _accept(client, TEACHER_TOKEN).status_code == 403


def test_analysis_requires_idempotency_key_and_analyzer(client) -> None:
    _accept(client, STUDENT_TOKEN)
    submission_id = one_submission_raw()["submission_id"]

    missing_key = client.post(
        f"/submissions/{submission_id}/analysis",
        json={"analyzer_id": "ok"},
        headers=_headers(STUDENT_TOKEN),
    )
    assert missing_key.status_code == 422
    assert missing_key.json()["code"] == "idempotency_key_required"

    missing_analyzer = client.post(
        f"/submissions/{submission_id}/analysis",
        json={},
        headers={**_headers(STUDENT_TOKEN), "Idempotency-Key": "k-1"},
    )
    assert missing_analyzer.status_code == 422
    assert missing_analyzer.json()["code"] == "analyzer_id_required"

    unknown = client.post(
        f"/submissions/{submission_id}/analysis",
        json={"analyzer_id": "nope"},
        headers={**_headers(STUDENT_TOKEN), "Idempotency-Key": "k-2"},
    )
    assert unknown.status_code == 422
    assert unknown.json()["code"] == "unknown_analyzer"


def test_first_launch_is_202_and_replay_is_200(client) -> None:
    _accept(client, STUDENT_TOKEN)
    submission_id = one_submission_raw()["submission_id"]
    headers = {**_headers(STUDENT_TOKEN), "Idempotency-Key": "replay-1"}
    body = {"analyzer_id": "ok"}

    first = client.post(f"/submissions/{submission_id}/analysis", json=body, headers=headers)
    assert first.status_code == 202
    assert first.json()["replayed"] is False
    assert "idempotency_key" not in first.json()

    second = client.post(f"/submissions/{submission_id}/analysis", json=body, headers=headers)
    assert second.status_code == 200
    assert second.json()["replayed"] is True
    assert second.json()["job_id"] == first.json()["job_id"]


def test_idempotency_conflict_returns_409(client) -> None:
    _accept(client, STUDENT_TOKEN)
    submission_id = one_submission_raw()["submission_id"]
    headers = {**_headers(STUDENT_TOKEN), "Idempotency-Key": "conflict-1"}

    first = client.post(
        f"/submissions/{submission_id}/analysis", json={"analyzer_id": "ok"}, headers=headers
    )
    assert first.status_code == 202
    second = client.post(
        f"/submissions/{submission_id}/analysis", json={"analyzer_id": "broken"}, headers=headers
    )
    assert second.status_code == 409
    assert second.json()["code"] == "idempotency_conflict"


def test_job_and_reports_readable_by_owner_and_teacher(client, runtime) -> None:  # type: ignore[no-untyped-def]
    _accept(client, STUDENT_TOKEN)
    submission_id = one_submission_raw()["submission_id"]
    launch = client.post(
        f"/submissions/{submission_id}/analysis",
        json={"analyzer_id": "ok"},
        headers={**_headers(STUDENT_TOKEN), "Idempotency-Key": "read-1"},
    )
    job_id = launch.json()["job_id"]
    finished = _wait_job(client, job_id, (JobStatus.SUCCEEDED,))

    assert finished["status"] == "succeeded"
    assert [event["to_status"] for event in finished["events"]] == [
        "queued",
        "running",
        "succeeded",
    ]

    owner_job = client.get(f"/jobs/{job_id}", headers=_headers(STUDENT_TOKEN))
    assert owner_job.status_code == 200

    teacher_job = client.get(f"/jobs/{job_id}", headers=_headers(TEACHER_TOKEN))
    assert teacher_job.status_code == 200

    reports = client.get(f"/submissions/{submission_id}/reports", headers=_headers(STUDENT_TOKEN))
    assert reports.status_code == 200
    payload = reports.json()
    assert len(payload["reports"]) == 1
    report = payload["reports"][0]
    assert report["attempt_no"] == 1
    assert report["job_status"] == "succeeded"
    assert report["model_version"] == "stub-1"


def test_foreign_student_gets_404(client) -> None:
    _accept(client, STUDENT_TOKEN)
    submission_id = one_submission_raw()["submission_id"]
    launch = client.post(
        f"/submissions/{submission_id}/analysis",
        json={"analyzer_id": "ok"},
        headers={**_headers(STUDENT_TOKEN), "Idempotency-Key": "foreign-1"},
    )
    job_id = launch.json()["job_id"]

    assert client.get(f"/jobs/{job_id}", headers=_headers(OTHER_STUDENT_TOKEN)).status_code == 404
    assert (
        client.get(
            f"/submissions/{submission_id}/reports", headers=_headers(OTHER_STUDENT_TOKEN)
        ).status_code
        == 404
    )
    assert (
        client.post(f"/jobs/{job_id}/cancel", headers=_headers(OTHER_STUDENT_TOKEN)).status_code
        == 404
    )
    assert (
        client.post(
            f"/submissions/{submission_id}/analysis",
            json={"analyzer_id": "ok"},
            headers={**_headers(OTHER_STUDENT_TOKEN), "Idempotency-Key": "foreign-2"},
        ).status_code
        == 404
    )


def test_teacher_of_other_assignment_gets_404(client) -> None:
    _accept(client, STUDENT_TOKEN)
    submission_id = one_submission_raw()["submission_id"]
    launch = client.post(
        f"/submissions/{submission_id}/analysis",
        json={"analyzer_id": "ok"},
        headers={**_headers(STUDENT_TOKEN), "Idempotency-Key": "other-teacher-1"},
    )
    job_id = launch.json()["job_id"]

    assert client.get(f"/jobs/{job_id}", headers=_headers(OTHER_TEACHER_TOKEN)).status_code == 404
    assert (
        client.get(
            f"/submissions/{submission_id}/reports", headers=_headers(OTHER_TEACHER_TOKEN)
        ).status_code
        == 404
    )


def test_teacher_cannot_cancel_or_launch(client) -> None:
    _accept(client, STUDENT_TOKEN)
    submission_id = one_submission_raw()["submission_id"]
    launch = client.post(
        f"/submissions/{submission_id}/analysis",
        json={"analyzer_id": "ok"},
        headers={**_headers(STUDENT_TOKEN), "Idempotency-Key": "teacher-cancel-1"},
    )
    job_id = launch.json()["job_id"]
    _wait_job(client, job_id, (JobStatus.SUCCEEDED,))

    cancel = client.post(f"/jobs/{job_id}/cancel", headers=_headers(TEACHER_TOKEN))
    assert cancel.status_code == 403

    launch_attempt = client.post(
        f"/submissions/{submission_id}/analysis",
        json={"analyzer_id": "ok"},
        headers={**_headers(TEACHER_TOKEN), "Idempotency-Key": "teacher-launch-1"},
    )
    assert launch_attempt.status_code == 403


def test_nonexistent_and_foreign_are_indistinguishable(client) -> None:
    _accept(client, STUDENT_TOKEN)
    submission_id = one_submission_raw()["submission_id"]
    foreign = client.get(
        f"/submissions/{submission_id}/reports", headers=_headers(OTHER_STUDENT_TOKEN)
    )
    missing = client.get("/submissions/sub-999/reports", headers=_headers(OTHER_STUDENT_TOKEN))
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()


def test_queue_full_returns_429_and_keeps_submission(tmp_path) -> None:
    from lab3b_helpers import BlockingAnalyzer

    blocker = BlockingAnalyzer()
    registry = AnalyzerRegistry()
    registry.register("blocking", lambda: blocker)
    runtime = make_runtime_with_config(
        tmp_path,
        config=ExecutionConfig(concurrency_limit=1, queue_limit=1, timeout_s=10),
        registry=registry,
    )
    try:
        with TestClient(create_app(runtime)) as client:
            _accept(client, STUDENT_TOKEN)
            submission_id = one_submission_raw()["submission_id"]
            first = client.post(
                f"/submissions/{submission_id}/analysis",
                json={"analyzer_id": "blocking"},
                headers={**_headers(STUDENT_TOKEN), "Idempotency-Key": "full-1"},
            )
            assert first.status_code == 202
            _wait_job(client, first.json()["job_id"], (JobStatus.RUNNING,))

            second = client.post(
                f"/submissions/{submission_id}/analysis",
                json={"analyzer_id": "blocking"},
                headers={**_headers(STUDENT_TOKEN), "Idempotency-Key": "full-2"},
            )
            assert second.status_code == 202

            third = client.post(
                f"/submissions/{submission_id}/analysis",
                json={"analyzer_id": "blocking"},
                headers={**_headers(STUDENT_TOKEN), "Idempotency-Key": "full-3"},
            )
            assert third.status_code == 429
            assert third.json()["code"] == "queue_full"
            assert runtime.repository.get(submission_id) is not None
    finally:
        blocker.release.set()
        runtime.store.close()


def test_analyzer_error_reports_failed_without_secret(client) -> None:  # type: ignore[no-untyped-def]
    _accept(client, STUDENT_TOKEN)
    submission_id = one_submission_raw()["submission_id"]
    launch = client.post(
        f"/submissions/{submission_id}/analysis",
        json={"analyzer_id": "broken"},
        headers={**_headers(STUDENT_TOKEN), "Idempotency-Key": "broken-1"},
    )
    job_id = launch.json()["job_id"]
    finished = _wait_job(client, job_id, (JobStatus.FAILED,))

    assert finished["error_code"] == "internal_error"
    assert "секретный-маркер" not in json.dumps(finished, ensure_ascii=False)


def test_responses_contain_no_secrets(client, runtime) -> None:  # type: ignore[no-untyped-def]
    _accept(client, STUDENT_TOKEN)
    submission_id = one_submission_raw()["submission_id"]
    client.post(
        f"/submissions/{submission_id}/analysis",
        json={"analyzer_id": "ok"},
        headers={**_headers(STUDENT_TOKEN), "Idempotency-Key": "secrets-1"},
    )
    payloads = [
        client.get("/health").json(),
        _accept(client, STUDENT_TOKEN).json(),
        client.get(f"/submissions/{submission_id}/reports", headers=_headers(STUDENT_TOKEN)).json(),
    ]
    forbidden = {"token", "secret", "api_key", "password", "env"}
    for payload in payloads:
        keys = _all_keys(payload)
        assert forbidden.isdisjoint(keys), keys
        text = json.dumps(payload, ensure_ascii=False)
        assert STUDENT_TOKEN not in text
        assert TEACHER_TOKEN not in text


def _all_keys(value: object) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            keys.add(str(key))
            keys |= _all_keys(item)
    elif isinstance(value, list):
        for item in value:
            keys |= _all_keys(item)
    return keys


def test_report_survives_restart(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    with TestClient(create_app(runtime)) as client:
        _accept(client, STUDENT_TOKEN)
        submission_id = one_submission_raw()["submission_id"]
        launch = client.post(
            f"/submissions/{submission_id}/analysis",
            json={"analyzer_id": "ok"},
            headers={**_headers(STUDENT_TOKEN), "Idempotency-Key": "restart-1"},
        )
        job_id = launch.json()["job_id"]
        _wait_job(client, job_id, (JobStatus.SUCCEEDED,))

    # Приложение закрыто; новый экземпляр читает тот же файл.
    reopened = _runtime(tmp_path)
    try:
        with TestClient(create_app(reopened)) as client:
            job = client.get(f"/jobs/{job_id}", headers=_headers(STUDENT_TOKEN))
            assert job.status_code == 200
            assert job.json()["status"] == "succeeded"
            reports = client.get(
                f"/submissions/{submission_id}/reports", headers=_headers(STUDENT_TOKEN)
            )
            assert reports.status_code == 200
            assert len(reports.json()["reports"]) == 1
            assert reports.json()["reports"][0]["analyzer_version"] == "1.0"
    finally:
        reopened.store.close()


def test_interrupted_job_visible_after_restart(tmp_path) -> None:
    from school_lab.parser import parse_submission

    runtime = _runtime(tmp_path)
    submission = parse_submission(one_submission_raw())
    runtime.repository.add(submission)
    context = runtime.service._context(runtime.service.assignments[assignment := ASSIGNMENT_ID])
    assert assignment
    launch = runtime.manager.submit_idempotent(
        submission, context, "ok", idempotency_key="interrupt-1"
    )
    runtime.store.claim(launch.job.job_id)
    runtime.store.close()

    reopened = _runtime(tmp_path)
    try:
        recovery = reopened.store.recover()
        assert recovery.interrupted == (launch.job.job_id,)
        with TestClient(create_app(reopened)) as client:
            job = client.get(f"/jobs/{launch.job.job_id}", headers=_headers(STUDENT_TOKEN))
            assert job.status_code == 200
            assert job.json()["status"] == "interrupted"
    finally:
        reopened.store.close()


def test_cancel_running_job_via_api(tmp_path) -> None:
    from lab3b_helpers import BlockingAnalyzer

    blocker = BlockingAnalyzer()
    registry = AnalyzerRegistry()
    registry.register("blocking", lambda: blocker)
    runtime = make_runtime_with_config(
        tmp_path,
        config=ExecutionConfig(concurrency_limit=1, queue_limit=4, timeout_s=10),
        registry=registry,
    )
    try:
        with TestClient(create_app(runtime)) as client:
            _accept(client, STUDENT_TOKEN)
            submission_id = one_submission_raw()["submission_id"]
            launch = client.post(
                f"/submissions/{submission_id}/analysis",
                json={"analyzer_id": "blocking"},
                headers={**_headers(STUDENT_TOKEN), "Idempotency-Key": "cancel-api-1"},
            )
            job_id = launch.json()["job_id"]
            _wait_job(client, job_id, (JobStatus.RUNNING,))

            cancel = client.post(f"/jobs/{job_id}/cancel", headers=_headers(STUDENT_TOKEN))
            assert cancel.status_code == 200
            assert cancel.json()["status"] == "cancelled"

            finished = _wait_job(client, job_id, (JobStatus.CANCELLED,))
            assert finished["error_code"] == "cancelled"
    finally:
        blocker.release.set()
        runtime.store.close()


def test_cancel_terminal_job_is_409(client) -> None:
    _accept(client, STUDENT_TOKEN)
    submission_id = one_submission_raw()["submission_id"]
    launch = client.post(
        f"/submissions/{submission_id}/analysis",
        json={"analyzer_id": "ok"},
        headers={**_headers(STUDENT_TOKEN), "Idempotency-Key": "terminal-1"},
    )
    job_id = launch.json()["job_id"]
    _wait_job(client, job_id, (JobStatus.SUCCEEDED,))

    response = client.post(f"/jobs/{job_id}/cancel", headers=_headers(STUDENT_TOKEN))
    assert response.status_code == 409
    assert response.json()["code"] == "job_not_cancellable"


def test_teacher_token_is_not_accepted_as_student(client) -> None:
    response = client.get("/submissions/sub-001/reports", headers=_headers(TEACHER_TOKEN))
    assert response.status_code == 404


def test_default_tokens_cover_both_roles() -> None:
    tokens = default_tokens()
    roles = {principal.role for principal in tokens.values()}
    assert roles == {"student", "teacher"}


def test_runtime_runner_completes_without_test_client(runtime) -> None:  # type: ignore[no-untyped-def]
    import asyncio

    from school_lab.parser import parse_submission

    submission = parse_submission(one_submission_raw())
    runtime.repository.add(submission)
    context = runtime.service._context(runtime.service.assignments[ASSIGNMENT_ID])
    launch = runtime.manager.submit_idempotent(
        submission, context, "ok", idempotency_key="runner-1"
    )

    async def scenario() -> None:
        runner = asyncio.create_task(runtime.manager.run_forever())
        await await_status(runtime.store, launch.job.job_id, (JobStatus.SUCCEEDED,))
        runner.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await runner

    asyncio.run(scenario())
    assert runtime.store.get(launch.job.job_id).status is JobStatus.SUCCEEDED
