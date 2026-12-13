"""CLI этапа Б: init-db идемпотентен, add-user не пишет токен в БД."""

from __future__ import annotations

import json

from school_lab.cli import main


def test_init_db_is_idempotent(data_dir, tmp_path, capsys) -> None:
    db = tmp_path / "app.db"
    arguments = [
        "init-db",
        "--db",
        str(db),
        "--source",
        str(data_dir / "submissions.jsonl"),
        "--assignments",
        str(data_dir / "assignments.json"),
    ]

    assert main(arguments) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["accepted"] == 18
    assert first["duplicates"] == 0

    assert main(arguments) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["accepted"] == 0
    assert second["duplicates"] == 18


def test_add_user_writes_token_to_config_not_db(tmp_path, capsys) -> None:
    db = tmp_path / "app.db"
    config = tmp_path / "auth.json"
    assert main(["init-db", "--db", str(db)]) == 0
    capsys.readouterr()

    exit_code = main(
        [
            "add-user",
            "--role",
            "teacher",
            "--user-id",
            "teacher-9",
            "--assignment",
            "assignment-01",
            "--auth-config",
            str(config),
        ]
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    token = payload["token"]
    assert token and len(token) > 20
    stored = json.loads(config.read_text(encoding="utf-8"))
    assert stored[token]["role"] == "teacher"
    assert stored[token]["user_id"] == "teacher-9"
    assert db.read_bytes().find(token.encode()) == -1


def test_add_user_appends_without_rewriting(tmp_path, capsys) -> None:
    config = tmp_path / "auth.json"
    assert (
        main(
            [
                "add-user",
                "--role",
                "student",
                "--user-id",
                "student-9",
                "--student-id",
                "student-001",
                "--auth-config",
                str(config),
            ]
        )
        == 0
    )
    first = json.loads(capsys.readouterr().out)["token"]
    assert (
        main(
            [
                "add-user",
                "--role",
                "teacher",
                "--user-id",
                "teacher-9",
                "--assignment",
                "assignment-01",
                "--auth-config",
                str(config),
            ]
        )
        == 0
    )
    second = json.loads(capsys.readouterr().out)["token"]

    stored = json.loads(config.read_text(encoding="utf-8"))
    assert set(stored) == {first, second}
    assert stored[first]["role"] == "student"
    assert stored[second]["role"] == "teacher"


def test_token_authenticator_reads_config(tmp_path, capsys) -> None:
    from school_lab.lab3_auth import TokenAuthenticator

    config = tmp_path / "auth.json"
    assert (
        main(
            [
                "add-user",
                "--role",
                "student",
                "--user-id",
                "student-9",
                "--student-id",
                "student-001",
                "--auth-config",
                str(config),
            ]
        )
        == 0
    )
    token = json.loads(capsys.readouterr().out)["token"]

    authenticator = TokenAuthenticator.from_file(config)
    principal = authenticator.authenticate(f"Bearer {token}")
    assert principal.role == "student"
    assert principal.student_id == "student-001"


def test_init_db_creates_importable_database(data_dir, tmp_path, capsys) -> None:
    from school_lab.sqlite_store import SqliteDatabase, SqliteSubmissionRepository

    db = tmp_path / "app.db"
    assert (
        main(
            [
                "init-db",
                "--db",
                str(db),
                "--source",
                str(data_dir / "submissions.jsonl"),
                "--assignments",
                str(data_dir / "assignments.json"),
            ]
        )
        == 0
    )
    capsys.readouterr()

    database = SqliteDatabase(db)
    try:
        repository = SqliteSubmissionRepository(database)
        assert len(repository) == 18
        assignment = repository.assignment("assignment-01")
        assert assignment is not None
        assert assignment.requirements
    finally:
        database.close()
