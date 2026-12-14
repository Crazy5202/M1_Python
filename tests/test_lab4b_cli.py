"""Ядро-сценарий ЛР 4: CLI `decide`/`decisions` и защита контракта решения."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from lab3b_helpers import make_runtime, one_submission_raw
from lab4_helpers import OkAnalyzer

from school_lab.cli import main
from school_lab.parser import parse_submission
from school_lab.registry import AnalyzerRegistry


def _runtime_with_report(tmp_path):  # type: ignore[no-untyped-def]
    registry = AnalyzerRegistry()
    analyzer = OkAnalyzer()
    registry.register("ok", lambda: analyzer)
    runtime = make_runtime(tmp_path, registry=registry)
    submission = parse_submission(one_submission_raw())
    runtime.repository.add(submission)
    context = runtime.service._context(runtime.service.assignments[submission.assignment_id])
    runtime.manager.submit(submission, context, "ok")
    asyncio.run(runtime.manager.run_pending())
    reports = runtime.store.report_for_submission(submission.submission_id)
    report_id = reports[0][0].report_id
    runtime.store.close()
    return tmp_path / "app.db", report_id


def test_cli_decide_and_decisions(tmp_path, capsys) -> None:
    db, report_id = _runtime_with_report(tmp_path)
    assignments = Path("data/assignments.json")

    first = main(
        [
            "decide",
            "--db",
            str(db),
            "--assignments",
            str(assignments),
            "--report-id",
            report_id,
            "--teacher-id",
            "teacher-1",
            "--outcome",
            "needs_clarification",
            "--rationale",
            "нужно уточнение",
        ]
    )
    assert first == 0
    saved = json.loads(capsys.readouterr().out)
    assert saved["outcome"] == "needs_clarification"

    second = main(
        [
            "decide",
            "--db",
            str(db),
            "--assignments",
            str(assignments),
            "--report-id",
            report_id,
            "--teacher-id",
            "teacher-1",
            "--outcome",
            "policy_violation",
            "--rationale",
            "нарушение",
            "--student-feedback",
            "Работа требует разбора",
        ]
    )
    assert second == 0
    capsys.readouterr()

    history = main(["decisions", "--db", str(db), "--report-id", report_id])
    assert history == 0
    payload = json.loads(capsys.readouterr().out)
    assert [item["outcome"] for item in payload["decisions"]] == [
        "needs_clarification",
        "policy_violation",
    ]


def test_cli_decide_requires_rationale_for_violation(tmp_path, capsys) -> None:
    db, report_id = _runtime_with_report(tmp_path)

    exit_code = main(
        [
            "decide",
            "--db",
            str(db),
            "--assignments",
            "data/assignments.json",
            "--report-id",
            report_id,
            "--teacher-id",
            "teacher-1",
            "--outcome",
            "policy_violation",
        ]
    )

    assert exit_code == 1
    assert "policy_violation" in capsys.readouterr().err


def test_cli_decide_unknown_report(tmp_path, capsys) -> None:
    db, _ = _runtime_with_report(tmp_path)

    exit_code = main(
        [
            "decide",
            "--db",
            str(db),
            "--assignments",
            "data/assignments.json",
            "--report-id",
            "missing",
            "--teacher-id",
            "teacher-1",
            "--outcome",
            "no_issue",
        ]
    )

    assert exit_code == 1
    assert "не найден" in capsys.readouterr().err


def test_cli_decisions_by_submission(tmp_path, capsys) -> None:
    db, report_id = _runtime_with_report(tmp_path)
    submission_id = one_submission_raw()["submission_id"]
    main(
        [
            "decide",
            "--db",
            str(db),
            "--assignments",
            "data/assignments.json",
            "--report-id",
            report_id,
            "--teacher-id",
            "teacher-1",
            "--outcome",
            "no_issue",
        ]
    )
    capsys.readouterr()

    exit_code = main(["decisions", "--db", str(db), "--submission-id", submission_id])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["decisions"]) == 1


def test_cli_decisions_requires_selector(tmp_path, capsys) -> None:
    db, _ = _runtime_with_report(tmp_path)

    exit_code = main(["decisions", "--db", str(db)])

    assert exit_code == 1
    assert "report-id" in capsys.readouterr().err
