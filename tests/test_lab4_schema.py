"""Схема v2: старая БД отвергается, новая создаётся и переоткрывается."""

from __future__ import annotations

import sqlite3

import pytest

from school_lab.errors import SchemaVersionError
from school_lab.sqlite_store import SCHEMA_VERSION, SqliteDatabase, SqliteJobStore


def test_new_database_has_schema_version_3(tmp_path) -> None:
    database = SqliteDatabase(tmp_path / "app.db")
    try:
        version = database.connection.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()[0]
        tables = {
            row["name"]
            for row in database.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        triggers = {
            row["name"]
            for row in database.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger'"
            )
        }
        indexes = {
            row["name"]
            for row in database.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }
    finally:
        database.close()

    assert SCHEMA_VERSION == 3
    assert version == "3"
    assert {
        "jobs",
        "job_attempts",
        "reports",
        "idempotency",
        "job_events",
        "teacher_decisions",
    } <= tables
    assert {
        "attempts_succeeded_requires_report",
        "jobs_succeeded_requires_report",
        "reports_no_update",
        "submissions_no_update",
        "submissions_no_delete",
        "teacher_decisions_no_update",
        "teacher_decisions_no_delete",
    } <= triggers
    assert "reports_one_canonical" in indexes


def test_reopening_same_database_is_idempotent(tmp_path) -> None:
    path = tmp_path / "app.db"
    first = SqliteDatabase(path)
    first.close()
    second = SqliteDatabase(path)
    try:
        count = second.connection.execute("SELECT COUNT(*) FROM meta").fetchone()[0]
    finally:
        second.close()

    assert count == 1


def test_version_1_database_is_rejected(tmp_path) -> None:
    path = tmp_path / "old.db"
    connection = sqlite3.connect(str(path))
    connection.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    connection.execute("INSERT INTO meta(key, value) VALUES ('schema_version', '1')")
    connection.commit()
    connection.close()

    with pytest.raises(SchemaVersionError, match="init-db --reset"):
        SqliteDatabase(path)


def test_future_version_is_rejected(tmp_path) -> None:
    path = tmp_path / "future.db"
    connection = sqlite3.connect(str(path))
    connection.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    connection.execute("INSERT INTO meta(key, value) VALUES ('schema_version', '99')")
    connection.commit()
    connection.close()

    with pytest.raises(SchemaVersionError, match="Несовместимая версия"):
        SqliteDatabase(path)


def test_cli_init_db_reset_recreates_database(tmp_path) -> None:
    from school_lab.cli import main

    db = tmp_path / "app.db"
    old = sqlite3.connect(str(db))
    old.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    old.execute("INSERT INTO meta(key, value) VALUES ('schema_version', '1')")
    old.commit()
    old.close()

    exit_code = main(["init-db", "--db", str(db), "--reset"])

    assert exit_code == 0
    database = SqliteDatabase(db)
    try:
        version = database.connection.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()[0]
    finally:
        database.close()
    assert version == "3"


def test_cli_init_db_without_reset_reports_schema_error(tmp_path, capsys) -> None:
    from school_lab.cli import main

    db = tmp_path / "app.db"
    old = sqlite3.connect(str(db))
    old.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    old.execute("INSERT INTO meta(key, value) VALUES ('schema_version', '1')")
    old.commit()
    old.close()

    exit_code = main(["init-db", "--db", str(db)])

    assert exit_code == 1
    assert "schema_version" in capsys.readouterr().err


def test_store_summary_on_empty_database(tmp_path) -> None:
    database = SqliteDatabase(tmp_path / "app.db")
    store = SqliteJobStore(database)
    try:
        summary = store.summary()
    finally:
        store.close()

    assert summary["total_jobs"] == 0
    assert summary["retries"] == 0
    assert summary["by_status"]["queued"] == 0
