from __future__ import annotations

import json

from school_lab.analysis import AnalysisContext
from school_lab.cli import main
from school_lab.config import AnalysisMode, Settings
from school_lab.importer import load_assignments


def read_lines(path):
    return path.read_text(encoding="utf-8").splitlines()


def test_accept_command(
    raw_submission,
    tmp_path,
    capsys,
) -> None:
    path = tmp_path / "submission.json"
    path.write_text(
        json.dumps(raw_submission, ensure_ascii=False),
        encoding="utf-8",
    )

    exit_code = main(["accept", "--input", str(path)])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "accepted"
    assert payload["submission_id"] == "sub-001"


def test_import_command_writes_manifest(
    data_dir,
    tmp_path,
    capsys,
) -> None:
    manifest_path = tmp_path / "manifest.json"

    exit_code = main(
        [
            "import",
            "--source",
            str(data_dir / "submissions.jsonl"),
            "--manifest",
            str(manifest_path),
        ]
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["accepted"] == 18
    assert payload["issues"] == []
    assert payload["manifest"] == str(manifest_path)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["submission_count"] == 18
    assert manifest["processing_version"] == "lab1-v1"


def test_import_command_reports_invalid_lines(
    data_dir,
    capsys,
) -> None:
    exit_code = main(
        [
            "import",
            "--source",
            str(data_dir / "invalid_submissions.jsonl"),
        ]
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["accepted"] == 0
    assert len(payload["issues"]) == 21
    assert payload["issues"][0]["line_number"] == 1


def test_analyze_command(
    data_dir,
    tmp_path,
    capsys,
) -> None:
    line = read_lines(data_dir / "submissions.jsonl")[0]
    source = tmp_path / "one.jsonl"
    source.write_text(line + "\n", encoding="utf-8")

    exit_code = main(
        [
            "analyze",
            "--source",
            str(source),
            "--assignment",
            str(data_dir / "assignments.json"),
            "--mode",
            "llm",
        ]
    )

    assert exit_code == 0
    reports = json.loads(capsys.readouterr().out)
    assert len(reports) == 2
    assert [report["analyzer_id"] for report in reports] == [
        "length",
        "template",
    ]
    assert reports[0]["findings"][0]["kind"] == "rubric_feedback"
    assert reports[0]["findings"][0]["score"] is None
    assert reports[1]["findings"][0]["kind"] == "similarity"
    assert reports[1]["findings"][0]["evidence"][0]["start_line"] == 1
    assert reports[0]["config_hash"] == reports[1]["config_hash"]


def test_analyze_mode_selects_config_version(
    data_dir,
    tmp_path,
    capsys,
) -> None:
    line = read_lines(data_dir / "submissions.jsonl")[0]
    source = tmp_path / "one.jsonl"
    source.write_text(line + "\n", encoding="utf-8")

    exit_code = main(
        [
            "analyze",
            "--source",
            str(source),
            "--assignment",
            str(data_dir / "assignments.json"),
            "--mode",
            "llm",
            "--analyzer",
            "length",
        ]
    )

    assert exit_code == 0
    report = json.loads(capsys.readouterr().out)[0]
    assignment = load_assignments(data_dir / "assignments.json")["assignment-01"]
    expected = AnalysisContext(
        assignment=assignment,
        mode=AnalysisMode.LLM,
        config_version=Settings().prompt_version,
    )
    assert report["config_hash"] == expected.config_hash()


def test_analyze_command_selects_analyzer_by_registry(
    data_dir,
    tmp_path,
    capsys,
) -> None:
    line = read_lines(data_dir / "submissions.jsonl")[0]
    source = tmp_path / "one.jsonl"
    source.write_text(line + "\n", encoding="utf-8")

    exit_code = main(
        [
            "analyze",
            "--source",
            str(source),
            "--assignment",
            str(data_dir / "assignments.json"),
            "--analyzer",
            "requirements",
        ]
    )

    assert exit_code == 0
    reports = json.loads(capsys.readouterr().out)
    assert [report["analyzer_id"] for report in reports] == ["requirements"]
    assert reports[0]["findings"][0]["evidence"][0]["start_line"] == 3


def test_bad_accept_returns_error(
    tmp_path,
    capsys,
) -> None:
    path = tmp_path / "broken.json"
    path.write_text('{"schema_version": 1,', encoding="utf-8")

    exit_code = main(["accept", "--input", str(path)])

    assert exit_code == 1
    captured = capsys.readouterr()
    payload = json.loads(captured.err)
    assert payload["code"] == "invalid_json"
    assert payload["field"] == "json"
