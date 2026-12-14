#!/usr/bin/env python3
"""Демонстрационный сценарий этапа Б ЛР 4.

Шаги (детерминированно, без сети, БД во временном каталоге):

1. студент отправляет работу и AI-декларацию;
2. система анализирует работу (локальный stub);
3. преподаватель читает отчёт и основания;
4. преподаватель сохраняет решение ``policy_violation`` с непустым
   обоснованием (пустое отклоняется);
5. второе решение сохраняется как история, а не перезаписывает первое;
6. студент получает свой отчёт и разрешённую обратную связь; чужой
   пользователь получает 404.

Запуск из корня проекта::

    uv run python scripts/demo_lab4b.py [--output reports/lab4/demo_trace.json]
"""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from school_lab.application import build_registry
from school_lab.config import Settings
from school_lab.lab3_api import build_runtime, create_app
from school_lab.lab3_auth import Principal, TokenAuthenticator
from school_lab.parser import parse_assignment

STUDENT_TOKEN = "demo-student"
OTHER_STUDENT_TOKEN = "demo-other-student"
TEACHER_TOKEN = "demo-teacher"
OTHER_TEACHER_TOKEN = "demo-other-teacher"

TEACHER_ID = "teacher-demo-1"
ASSIGNMENT_ID = "assignment-03"


def _submission_payload() -> dict[str, object]:
    for line in Path("data/submissions.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        payload = json.loads(line)
        if payload.get("assignment_id") == ASSIGNMENT_ID:
            return payload
    raise SystemExit(f"В data/submissions.jsonl нет сдачи для {ASSIGNMENT_ID}")


def _assignments() -> dict[str, Any]:
    raw = json.loads(Path("data/assignments.json").read_text(encoding="utf-8"))
    return {item["assignment_id"]: parse_assignment(item) for item in raw}


def _tokens() -> dict[str, Principal]:
    payload = _submission_payload()
    student_id = str(payload["student_id"])
    return {
        STUDENT_TOKEN: Principal(user_id="user-student", role="student", student_id=student_id),
        OTHER_STUDENT_TOKEN: Principal(
            user_id="user-other", role="student", student_id="student-other"
        ),
        TEACHER_TOKEN: Principal(
            user_id=TEACHER_ID, role="teacher", assignment_ids=(ASSIGNMENT_ID,)
        ),
        OTHER_TEACHER_TOKEN: Principal(
            user_id="teacher-other", role="teacher", assignment_ids=("assignment-01",)
        ),
    }


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def run_demo(db_path: Path) -> dict[str, object]:
    assignments = _assignments()
    settings = Settings.from_env({})
    registry = build_registry(settings=settings)
    runtime = build_runtime(
        db_path=str(db_path),
        assignments=assignments,
        registry=registry,
        authenticator=TokenAuthenticator(_tokens()),
        settings=settings,
    )
    trace: dict[str, object] = {"steps": []}
    steps: list[dict[str, object]] = trace["steps"]  # type: ignore[assignment]
    try:
        with TestClient(create_app(runtime)) as client:
            payload = _submission_payload()
            accepted = client.post("/submissions", json=payload, headers=_headers(STUDENT_TOKEN))
            steps.append(
                {
                    "step": "student_submits",
                    "status": accepted.status_code,
                    "submission_id": accepted.json().get("submission_id"),
                    "ai_declaration": payload.get("ai_declaration"),
                }
            )
            submission_id = accepted.json()["submission_id"]

            launch = client.post(
                f"/submissions/{submission_id}/analysis",
                json={"analyzer_id": "stub-feedback"},
                headers={**_headers(STUDENT_TOKEN), "Idempotency-Key": "demo-1"},
            )
            steps.append(
                {"step": "analysis_started", "status": launch.status_code, **launch.json()}
            )
            job_id = launch.json()["job_id"]

            _wait(client, job_id, STUDENT_TOKEN)
            reports = client.get(
                f"/submissions/{submission_id}/reports", headers=_headers(TEACHER_TOKEN)
            ).json()["reports"]
            canonical = next(item for item in reports if item["is_canonical"])
            steps.append(
                {
                    "step": "teacher_reads_report",
                    "status": 200,
                    "report_id": canonical["report_id"],
                    "analyzer_id": canonical["analyzer_id"],
                    "findings": len(canonical["findings"]),
                    "review_required": canonical["review_required"],
                }
            )
            report_id = canonical["report_id"]

            empty = client.post(
                f"/reports/{report_id}/decisions",
                json={"outcome": "policy_violation", "rationale": "  "},
                headers=_headers(TEACHER_TOKEN),
            )
            steps.append(
                {
                    "step": "empty_rationale_rejected",
                    "status": empty.status_code,
                    "code": empty.json().get("code"),
                }
            )

            first = client.post(
                f"/reports/{report_id}/decisions",
                json={
                    "outcome": "policy_violation",
                    "rationale": "Совпадение с чужой работой без ссылки",
                    "student_feedback": "Нужна ссылка на источник и пояснение",
                },
                headers=_headers(TEACHER_TOKEN),
            )
            steps.append(
                {
                    "step": "teacher_saves_violation",
                    "status": first.status_code,
                    "outcome": first.json().get("outcome"),
                    "teacher_id": first.json().get("teacher_id"),
                }
            )

            second = client.post(
                f"/reports/{report_id}/decisions",
                json={
                    "outcome": "needs_clarification",
                    "rationale": "Студент предоставил ссылку",
                    "student_feedback": "Уточните, какие фрагменты взяты из источника",
                },
                headers=_headers(TEACHER_TOKEN),
            )
            steps.append(
                {
                    "step": "teacher_saves_second_decision",
                    "status": second.status_code,
                    "outcome": second.json().get("outcome"),
                }
            )

            history = client.get(
                f"/reports/{report_id}/decisions", headers=_headers(TEACHER_TOKEN)
            ).json()["decisions"]
            steps.append(
                {
                    "step": "history_is_preserved",
                    "count": len(history),
                    "outcomes": [item["outcome"] for item in history],
                }
            )

            student_view = client.get(
                f"/submissions/{submission_id}/reports", headers=_headers(STUDENT_TOKEN)
            ).json()["reports"]
            public = next(item for item in student_view if item["report_id"] == report_id)[
                "decision"
            ]
            steps.append(
                {
                    "step": "student_reads_feedback",
                    "status": 200,
                    "outcome": public["outcome"],
                    "student_feedback": public["student_feedback"],
                    "rationale_hidden": "rationale" not in public,
                }
            )

            foreign = client.get(
                f"/submissions/{submission_id}/reports", headers=_headers(OTHER_STUDENT_TOKEN)
            )
            foreign_teacher = client.post(
                f"/reports/{report_id}/decisions",
                json={"outcome": "no_issue"},
                headers=_headers(OTHER_TEACHER_TOKEN),
            )
            steps.append(
                {
                    "step": "access_control",
                    "other_student_status": foreign.status_code,
                    "other_teacher_status": foreign_teacher.status_code,
                }
            )
            reports_after = client.get(
                f"/submissions/{submission_id}/reports", headers=_headers(TEACHER_TOKEN)
            ).json()["reports"]
            trace["canonical_reports"] = sum(1 for item in reports_after if item["is_canonical"])
    finally:
        runtime.store.close()
    return trace


def _wait(client: TestClient, job_id: str, token: str) -> None:
    import time

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        view = client.get(f"/jobs/{job_id}", headers=_headers(token))
        if view.json().get("status") in {"succeeded", "failed", "timed_out", "cancelled"}:
            return
        time.sleep(0.01)
    raise SystemExit(f"Задание {job_id} не завершилось")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="reports/lab4/demo_trace.json")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="school-lab-demo-") as tmp:
        trace = run_demo(Path(tmp) / "demo.db")
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(trace, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(target), **trace}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
