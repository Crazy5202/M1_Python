"""HTTP этапа Б: решения преподавателя, доступ и разрешённая обратная связь."""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from lab3b_helpers import (
    OTHER_STUDENT_TOKEN,
    OTHER_TEACHER_TOKEN,
    STUDENT_TOKEN,
    TEACHER_TOKEN,
    make_runtime,
    one_submission_raw,
    submission_variant,
)
from lab4_helpers import OkAnalyzer

from school_lab.jobs import JobStatus
from school_lab.lab3_api import create_app
from school_lab.registry import AnalyzerRegistry


def _headers(token: str | None) -> dict[str, str]:
    return {} if token is None else {"Authorization": f"Bearer {token}"}


def _registry():  # type: ignore[no-untyped-def]
    registry = AnalyzerRegistry()
    analyzer = OkAnalyzer()
    registry.register("ok", lambda: analyzer)
    return registry


@pytest.fixture
def runtime(tmp_path):  # type: ignore[no-untyped-def]
    value = make_runtime(tmp_path, registry=_registry())
    yield value
    value.store.close()


@pytest.fixture
def client(runtime) -> Iterator[TestClient]:  # type: ignore[no-untyped-def]
    with TestClient(create_app(runtime)) as test_client:
        yield test_client


def _run_analysis(client: TestClient, payload=None):  # type: ignore[no-untyped-def]
    payload = payload or one_submission_raw()
    accepted = client.post("/submissions", json=payload, headers=_headers(STUDENT_TOKEN))
    assert accepted.status_code == 201
    submission_id = accepted.json()["submission_id"]
    launch = client.post(
        f"/submissions/{submission_id}/analysis",
        json={"analyzer_id": "ok"},
        headers={**_headers(STUDENT_TOKEN), "Idempotency-Key": f"key-{submission_id}"},
    )
    assert launch.status_code == 202
    job_id = launch.json()["job_id"]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        view = client.get(f"/jobs/{job_id}", headers=_headers(STUDENT_TOKEN))
        if view.json()["status"] == JobStatus.SUCCEEDED.value:
            break
        time.sleep(0.01)
    reports = client.get(
        f"/submissions/{submission_id}/reports", headers=_headers(STUDENT_TOKEN)
    ).json()["reports"]
    canonical = next(item for item in reports if item["is_canonical"])
    return submission_id, canonical["report_id"]


def _decide(client: TestClient, report_id: str, token: str, **body: object):  # type: ignore[no-untyped-def]
    return client.post(
        f"/reports/{report_id}/decisions",
        json=body,
        headers=_headers(token),
    )


def test_teacher_saves_decision(client) -> None:
    _, report_id = _run_analysis(client)

    response = _decide(
        client,
        report_id,
        TEACHER_TOKEN,
        outcome="no_issue",
        rationale="работа самостоятельная",
        student_feedback="Замечаний нет",
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["outcome"] == "no_issue"
    assert payload["teacher_id"] == "user-teacher-1"
    assert payload["decision_id"]


def test_policy_violation_requires_rationale(client) -> None:
    _, report_id = _run_analysis(client)

    response = _decide(client, report_id, TEACHER_TOKEN, outcome="policy_violation")

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_decision"


def test_two_decisions_are_kept_as_history(client) -> None:
    _, report_id = _run_analysis(client)
    _decide(
        client,
        report_id,
        TEACHER_TOKEN,
        outcome="needs_clarification",
        rationale="первое",
    )
    _decide(
        client,
        report_id,
        TEACHER_TOKEN,
        outcome="policy_violation",
        rationale="второе",
    )

    history = client.get(f"/reports/{report_id}/decisions", headers=_headers(TEACHER_TOKEN)).json()[
        "decisions"
    ]

    assert [item["outcome"] for item in history] == [
        "needs_clarification",
        "policy_violation",
    ]


def test_other_student_cannot_read_report(client) -> None:
    submission_id, _ = _run_analysis(client)

    response = client.get(
        f"/submissions/{submission_id}/reports", headers=_headers(OTHER_STUDENT_TOKEN)
    )

    assert response.status_code == 404


def test_other_teacher_cannot_decide(client) -> None:
    _, report_id = _run_analysis(client)

    response = _decide(client, report_id, OTHER_TEACHER_TOKEN, outcome="no_issue")

    assert response.status_code == 404


def test_student_cannot_decide(client) -> None:
    _, report_id = _run_analysis(client)

    response = _decide(client, report_id, STUDENT_TOKEN, outcome="no_issue")

    assert response.status_code == 403


def test_student_sees_public_feedback_only(client) -> None:
    submission_id, report_id = _run_analysis(client)
    _decide(
        client,
        report_id,
        TEACHER_TOKEN,
        outcome="policy_violation",
        rationale="внутренняя заметка",
        student_feedback="Есть признаки заимствования",
    )

    reports = client.get(
        f"/submissions/{submission_id}/reports", headers=_headers(STUDENT_TOKEN)
    ).json()["reports"]
    decision = next(item["decision"] for item in reports if item["report_id"] == report_id)

    assert decision["outcome"] == "policy_violation"
    assert decision["student_feedback"] == "Есть признаки заимствования"
    assert "rationale" not in decision
    assert "teacher_id" not in decision


def test_teacher_sees_full_history_in_student_view(client) -> None:
    submission_id, report_id = _run_analysis(client)
    _decide(
        client,
        report_id,
        TEACHER_TOKEN,
        outcome="no_issue",
        rationale="внутренняя заметка",
    )

    reports = client.get(
        f"/submissions/{submission_id}/reports", headers=_headers(TEACHER_TOKEN)
    ).json()["reports"]
    decision = next(item["decision"] for item in reports if item["report_id"] == report_id)

    assert decision["rationale"] == "внутренняя заметка"
    assert decision["teacher_id"] == "user-teacher-1"


def test_analyzer_does_not_create_decision(client, runtime) -> None:  # type: ignore[no-untyped-def]
    _, report_id = _run_analysis(client)

    assert runtime.store.decisions_for_report(report_id) == ()


def test_decisions_survive_app_restart(tmp_path) -> None:
    runtime = make_runtime(tmp_path, registry=_registry())
    try:
        with TestClient(create_app(runtime)) as client:
            _, report_id = _run_analysis(client)
            _decide(client, report_id, TEACHER_TOKEN, outcome="no_issue")
    finally:
        runtime.store.close()

    reopened = make_runtime(tmp_path, registry=_registry())
    try:
        assert len(reopened.store.decisions_for_report(report_id)) == 1
    finally:
        reopened.store.close()


def test_unknown_report_is_not_found(client) -> None:
    response = _decide(client, "missing-report", TEACHER_TOKEN, outcome="no_issue")

    assert response.status_code == 404


def test_decision_rejects_extra_fields(client) -> None:
    _, report_id = _run_analysis(client)

    response = _decide(
        client,
        report_id,
        TEACHER_TOKEN,
        outcome="no_issue",
        score=1.0,
    )

    assert response.status_code == 422


def test_second_submission_visible_and_isolated(client) -> None:
    _, report_one = _run_analysis(client)
    _, report_two = _run_analysis(client, submission_variant(2))

    _decide(client, report_one, TEACHER_TOKEN, outcome="no_issue")

    assert (
        client.get(f"/reports/{report_two}/decisions", headers=_headers(TEACHER_TOKEN)).json()[
            "decisions"
        ]
        == []
    )
