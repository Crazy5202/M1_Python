from __future__ import annotations

import json

from school_lab.cli import main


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
    assert payload["accepted"] == 12
    assert payload["issues"] == []
    assert payload["manifest"] == str(manifest_path)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["submission_count"] == 12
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
    assert [report["analyzer"] for report in reports] == [
        "line_count",
        "template_match",
    ]
    assert reports[0]["metrics"] == {"line_count": 4}
    assert reports[1]["findings"] == ["template_match"]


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
