from __future__ import annotations

import json

from school_lab.cli import main


def _one_submission(data_dir, tmp_path):
    line = (data_dir / "submissions.jsonl").read_text(encoding="utf-8").splitlines()[0]
    source = tmp_path / "one.jsonl"
    source.write_text(line + "\n", encoding="utf-8")
    return source


def test_analyze_default_output_keeps_report_array(data_dir, tmp_path, capsys) -> None:
    source = _one_submission(data_dir, tmp_path)

    exit_code = main(
        [
            "analyze",
            "--source",
            str(source),
            "--assignment",
            str(data_dir / "assignments.json"),
        ]
    )

    assert exit_code == 0
    reports = json.loads(capsys.readouterr().out)
    assert isinstance(reports, list)
    assert [report["analyzer_id"] for report in reports] == ["length", "template"]


def test_analyze_show_jobs_reports_execution_config(data_dir, tmp_path, capsys) -> None:
    source = _one_submission(data_dir, tmp_path)

    exit_code = main(
        [
            "analyze",
            "--source",
            str(source),
            "--assignment",
            str(data_dir / "assignments.json"),
            "--concurrency",
            "2",
            "--queue-limit",
            "4",
            "--timeout",
            "5",
            "--batch-size",
            "2",
            "--show-jobs",
        ]
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"]["succeeded"] == 2
    assert payload["execution_config"]["concurrency_limit"] == 2
    assert payload["execution_config"]["queue_limit"] == 4
    assert payload["execution_config"]["batch_size"] == 2
    assert len(payload["jobs"]) == 2
    assert {job["status"] for job in payload["jobs"]} == {"succeeded"}
    assert all(job["attempt_no"] == 1 for job in payload["jobs"])


def test_analyze_process_executor_matches_thread(data_dir, tmp_path, capsys) -> None:
    source = _one_submission(data_dir, tmp_path)

    exit_code = main(
        [
            "analyze",
            "--source",
            str(source),
            "--assignment",
            str(data_dir / "assignments.json"),
            "--executor",
            "process",
            "--analyzer",
            "length",
        ]
    )

    assert exit_code == 0
    reports = json.loads(capsys.readouterr().out)
    assert [report["analyzer_id"] for report in reports] == ["length"]


def test_analyze_queue_limit_bounds_in_flight_jobs(data_dir, tmp_path, capsys) -> None:
    lines = (data_dir / "submissions.jsonl").read_text(encoding="utf-8").splitlines()
    source = tmp_path / "three.jsonl"
    source.write_text("\n".join(lines[:3]) + "\n", encoding="utf-8")

    exit_code = main(
        [
            "analyze",
            "--source",
            str(source),
            "--assignment",
            str(data_dir / "assignments.json"),
            "--concurrency",
            "2",
            "--queue-limit",
            "1",
            "--show-jobs",
        ]
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"]["succeeded"] == 6
    assert payload["rejected"] == []
    # Окно «в полёте» ограничено concurrency + queue_limit.
    assert payload["max_in_flight"] <= 3


def test_analyze_fail_fast_is_available(data_dir, tmp_path, capsys) -> None:
    source = _one_submission(data_dir, tmp_path)

    exit_code = main(
        [
            "analyze",
            "--source",
            str(source),
            "--assignment",
            str(data_dir / "assignments.json"),
            "--fail-fast",
        ]
    )

    assert exit_code == 0
    assert len(json.loads(capsys.readouterr().out)) == 2
