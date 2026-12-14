"""Durable-хранилище: SQLite для сдач, заданий, попыток и отчётов.

Схема v3 добавляет к требованиям ЛР 4 таблицу решений преподавателя:

* ``jobs`` — устойчивая единица работы по линии
  ``(submission_id, analyzer_id, config_hash)``; ``UNIQUE`` по линии не даёт
  создать второе задание для того же анализа;
* ``job_attempts`` — неизменяемая история попыток, ``UNIQUE(job_id,
  attempt_no)``; ``not_before`` хранит backoff, поэтому отложенная попытка
  переживает рестарт процесса;
* ``reports`` — отчёты привязаны к попытке; частичный уникальный индекс
  ``reports_one_canonical`` разрешает ровно один канонический отчёт на
  линию анализа, диагностические отчёты неудачных попыток допустимы;
* ``teacher_decisions`` — решения человека по отчёту, append-only; два
  решения по одному отчёту живут как история, а не перезаписываются;
* ``attempts_succeeded_requires_report`` и ``jobs_succeeded_requires_report``
  запрещают ``succeeded`` без сохранённого отчёта;
* ``submissions_no_update`` / ``submissions_no_delete`` — принятая версия
  сдачи неизменна.

Один процесс — один writer: SQLite в режиме WAL и ``BEGIN IMMEDIATE`` для
писательских транзакций. Горизонтальное масштабирование не поддерживается.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from .analysis import AnalysisContext, AnalysisReport
from .config import AnalysisMode
from .decisions import TeacherDecision
from .errors import SchemaVersionError, SubmissionError
from .hashing import submission_hash
from .job_io import (
    assignment_from_dict,
    assignment_to_dict,
    submission_from_dict,
    submission_to_dict,
)
from .job_store import (
    EnqueueOutcome,
    IdempotencyConflict,
    IdempotencyPayload,
    PendingJob,
    RecoveryReport,
)
from .jobs import (
    ATTEMPT_TERMINAL_STATUSES,
    TERMINAL_STATUSES,
    AnalysisJob,
    JobAttempt,
    JobErrorCode,
    JobOutcome,
    JobQueueFull,
    JobRequest,
    JobSpec,
    JobStatus,
    RejectedJob,
    attempt_is_terminal,
    new_attempt,
)
from .models import Assignment, Submission
from .report_io import report_from_dict, report_to_dict
from .retry import RetryPolicy

SCHEMA_VERSION = 3

_META_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_SCHEMA = """
CREATE TABLE IF NOT EXISTS assignments (
    assignment_id TEXT PRIMARY KEY,
    payload_json  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS submissions (
    submission_id TEXT PRIMARY KEY,
    student_id    TEXT NOT NULL,
    assignment_id TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    payload_json  TEXT NOT NULL,
    accepted_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS submissions_student ON submissions(student_id);

CREATE TABLE IF NOT EXISTS jobs (
    job_id          TEXT PRIMARY KEY,
    submission_id   TEXT NOT NULL REFERENCES submissions(submission_id),
    submission_hash TEXT NOT NULL,
    analyzer_id     TEXT NOT NULL,
    config_hash     TEXT NOT NULL,
    mode            TEXT NOT NULL,
    config_version  TEXT NOT NULL,
    correlation_id  TEXT,
    -- проекция последней попытки: читается без join, но пишется в той же
    -- транзакции, что и сама попытка
    status          TEXT NOT NULL,
    attempt_no      INTEGER NOT NULL DEFAULT 1,
    attempt_id      TEXT,
    batch_size      INTEGER NOT NULL DEFAULT 1,
    idempotency_key TEXT,
    retry_after_s   REAL,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    sequence        INTEGER NOT NULL,
    batch_id        TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    started_at      TEXT,
    finished_at     TEXT,
    duration_ms     INTEGER,
    error_code      TEXT,
    error_message   TEXT,
    UNIQUE (submission_id, analyzer_id, config_hash)
);
CREATE INDEX IF NOT EXISTS jobs_submission ON jobs(submission_id);

CREATE TABLE IF NOT EXISTS job_attempts (
    attempt_id      TEXT PRIMARY KEY,
    job_id          TEXT NOT NULL REFERENCES jobs(job_id),
    attempt_no      INTEGER NOT NULL CHECK (attempt_no >= 1),
    status          TEXT NOT NULL,
    batch_size      INTEGER NOT NULL DEFAULT 1,
    idempotency_key TEXT,
    not_before      TEXT,
    retry_after_s   REAL,
    created_at      TEXT NOT NULL,
    started_at      TEXT,
    finished_at     TEXT,
    duration_ms     INTEGER,
    error_code      TEXT,
    error_message   TEXT,
    UNIQUE (job_id, attempt_no)
);
CREATE INDEX IF NOT EXISTS job_attempts_ready ON job_attempts(status, not_before);
CREATE INDEX IF NOT EXISTS job_attempts_job ON job_attempts(job_id, attempt_no);

CREATE TABLE IF NOT EXISTS idempotency (
    idempotency_key TEXT PRIMARY KEY,
    submission_id   TEXT NOT NULL,
    submission_hash TEXT NOT NULL,
    analyzer_id     TEXT NOT NULL,
    config_hash     TEXT NOT NULL,
    job_id          TEXT NOT NULL REFERENCES jobs(job_id),
    attempt_id      TEXT NOT NULL REFERENCES job_attempts(attempt_id),
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reports (
    report_id         TEXT PRIMARY KEY,
    job_id            TEXT NOT NULL REFERENCES jobs(job_id),
    attempt_id        TEXT NOT NULL UNIQUE REFERENCES job_attempts(attempt_id),
    submission_id     TEXT NOT NULL,
    content_json      TEXT NOT NULL,
    analyzer_id       TEXT NOT NULL,
    analyzer_version  TEXT NOT NULL,
    config_version    TEXT NOT NULL,
    config_hash       TEXT NOT NULL,
    is_canonical      INTEGER NOT NULL DEFAULT 0,
    model_version     TEXT,
    index_version     TEXT,
    prompt_version    TEXT,
    mlflow_run_id     TEXT,
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reports_submission ON reports(submission_id);
CREATE UNIQUE INDEX IF NOT EXISTS reports_one_canonical
    ON reports(submission_id, analyzer_id, config_hash)
    WHERE is_canonical = 1;

CREATE TABLE IF NOT EXISTS job_events (
    event_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      TEXT NOT NULL REFERENCES jobs(job_id),
    attempt_no  INTEGER,
    from_status TEXT,
    to_status   TEXT NOT NULL,
    at          TEXT NOT NULL,
    reason      TEXT,
    error_code  TEXT,
    duration_ms INTEGER
);
CREATE INDEX IF NOT EXISTS job_events_job ON job_events(job_id, event_id);

CREATE TABLE IF NOT EXISTS teacher_decisions (
    decision_id      TEXT PRIMARY KEY,
    report_id        TEXT NOT NULL REFERENCES reports(report_id),
    teacher_id       TEXT NOT NULL,
    outcome          TEXT NOT NULL
        CHECK (outcome IN ('no_issue', 'needs_clarification', 'policy_violation')),
    rationale        TEXT NOT NULL DEFAULT '',
    student_feedback TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL,
    CHECK (outcome <> 'policy_violation' OR length(trim(rationale)) > 0)
);
CREATE INDEX IF NOT EXISTS teacher_decisions_report
    ON teacher_decisions(report_id, created_at);

CREATE TRIGGER IF NOT EXISTS attempts_succeeded_requires_report
BEFORE UPDATE OF status ON job_attempts
WHEN NEW.status = 'succeeded'
 AND NOT EXISTS (SELECT 1 FROM reports WHERE attempt_id = NEW.attempt_id)
BEGIN
    SELECT RAISE(ABORT, 'succeeded without report');
END;

CREATE TRIGGER IF NOT EXISTS jobs_succeeded_requires_report
BEFORE UPDATE OF status ON jobs
WHEN NEW.status = 'succeeded'
 AND NOT EXISTS (SELECT 1 FROM reports WHERE job_id = NEW.job_id)
BEGIN
    SELECT RAISE(ABORT, 'succeeded without report');
END;

CREATE TRIGGER IF NOT EXISTS submissions_no_update
BEFORE UPDATE ON submissions
BEGIN
    SELECT RAISE(ABORT, 'submission is immutable');
END;

CREATE TRIGGER IF NOT EXISTS submissions_no_delete
BEFORE DELETE ON submissions
BEGIN
    SELECT RAISE(ABORT, 'submission is immutable');
END;

CREATE TRIGGER IF NOT EXISTS reports_no_update
BEFORE UPDATE ON reports
BEGIN
    SELECT RAISE(ABORT, 'report is immutable');
END;

CREATE TRIGGER IF NOT EXISTS teacher_decisions_no_update
BEFORE UPDATE ON teacher_decisions
BEGIN
    SELECT RAISE(ABORT, 'teacher decision is immutable');
END;

CREATE TRIGGER IF NOT EXISTS teacher_decisions_no_delete
BEFORE DELETE ON teacher_decisions
BEGIN
    SELECT RAISE(ABORT, 'teacher decision is immutable');
END;
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _loads(text: object) -> object:
    if not isinstance(text, str):
        raise ValueError("Ожидается JSON-строка")
    return json.loads(text)


def _loads_mapping(text: object) -> Mapping[str, object]:
    value = _loads(text)
    if not isinstance(value, Mapping):
        raise ValueError("Ожидается JSON-объект")
    return value


def _row_str(row: Mapping[str, object], key: str) -> str:
    value = row[key]
    if not isinstance(value, str):
        raise ValueError(f"Колонка {key} должна быть строкой")
    return value


def _row_int(row: Mapping[str, object], key: str) -> int:
    value = row[key]
    if not isinstance(value, int):
        raise ValueError(f"Колонка {key} должна быть целым числом")
    return value


def _row_optional_int(row: Mapping[str, object], key: str) -> int | None:
    value = row[key]
    if value is None:
        return None
    if not isinstance(value, int):
        raise ValueError(f"Колонка {key} должна быть целым числом или null")
    return value


def _row_optional_float(row: Mapping[str, object], key: str) -> float | None:
    value = row[key]
    if value is None:
        return None
    if not isinstance(value, (int, float)):
        raise ValueError(f"Колонка {key} должна быть числом или null")
    return float(value)


def _row_optional_str(row: Mapping[str, object], key: str) -> str | None:
    value = row[key]
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"Колонка {key} должна быть строкой или null")
    return value


class SqliteDatabase:
    """Соединение и схема: один файл, один writer, короткие транзакции."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            str(self.path),
            check_same_thread=False,
            isolation_level=None,
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA foreign_keys=ON")
        self._connection.execute("PRAGMA busy_timeout=5000")
        self._connection.executescript(_META_SCHEMA)
        stored = self._connection.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()
        if stored is None:
            self._connection.executescript(_SCHEMA)
            self._connection.execute(
                "INSERT INTO meta(key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
        elif str(stored[0]) != str(SCHEMA_VERSION):
            self._connection.close()
            raise SchemaVersionError(
                f"Несовместимая версия схемы БД: {stored[0]}. "
                f"Поддерживается версия {SCHEMA_VERSION}; "
                "пересоздайте файл командой: school-lab init-db --reset"
            )
        else:
            self._connection.executescript(_SCHEMA)

    @property
    def connection(self) -> sqlite3.Connection:
        return self._connection

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """Транзакция писателя; при исключении — полный откат."""
        with self._lock:
            connection = self._connection
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            else:
                connection.execute("COMMIT")

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            connection = self._connection
            connection.execute("BEGIN")
            try:
                yield connection
            finally:
                connection.execute("COMMIT")

    def close(self) -> None:
        with self._lock:
            self._connection.close()


class SqliteSubmissionRepository:
    """`SubmissionRepository` поверх SQLite; принятая версия неизменна."""

    def __init__(self, database: SqliteDatabase) -> None:
        self.database = database

    def get(self, submission_id: str) -> Submission | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT payload_json FROM submissions WHERE submission_id = ?",
                (submission_id,),
            ).fetchone()
        if row is None:
            return None
        return submission_from_dict(_loads(row["payload_json"]))

    def add(self, submission: Submission) -> None:
        payload = submission_to_dict(submission)
        digest = submission_hash(submission)
        with self.database.write() as connection:
            row = connection.execute(
                "SELECT content_hash FROM submissions WHERE submission_id = ?",
                (submission.submission_id,),
            ).fetchone()
            if row is not None:
                raise SubmissionError(
                    "conflict",
                    "submission_id",
                    "Идентификатор уже сохранён",
                )
            connection.execute(
                """
                INSERT INTO submissions(
                    submission_id, student_id, assignment_id,
                    content_hash, payload_json, accepted_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    submission.submission_id,
                    submission.student_id,
                    submission.assignment_id,
                    digest,
                    _dumps(payload),
                    _now(),
                ),
            )

    def __len__(self) -> int:
        with self.database.read() as connection:
            row = connection.execute("SELECT COUNT(*) AS count FROM submissions").fetchone()
        return int(row["count"])

    # --- расширения для HTTP-слоя ---------------------------------------
    def save_assignment(self, assignment: Assignment) -> None:
        with self.database.write() as connection:
            connection.execute(
                """
                INSERT INTO assignments(assignment_id, payload_json) VALUES (?, ?)
                ON CONFLICT(assignment_id) DO NOTHING
                """,
                (assignment.assignment_id, _dumps(assignment_to_dict(assignment))),
            )

    def assignment(self, assignment_id: str) -> Assignment | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT payload_json FROM assignments WHERE assignment_id = ?",
                (assignment_id,),
            ).fetchone()
        if row is None:
            return None
        return assignment_from_dict(_loads(row["payload_json"]))


class SqliteJobStore:
    """Реализация порта `JobStore` на SQLite."""

    recovery_policy: RetryPolicy | None = None

    def __init__(self, database: SqliteDatabase) -> None:
        self.database = database
        self._rejected: list[RejectedJob] = []
        self._reserved: set[str] = set()
        self._cancels: set[str] = set()

    # --- постановка -----------------------------------------------------
    def enqueue(
        self,
        job: AnalysisJob,
        request: JobRequest,
        *,
        queue_limit: int,
        batch_size: int = 1,
        idempotency: IdempotencyPayload | None = None,
    ) -> EnqueueOutcome:
        for attempt in range(2):
            try:
                return self._enqueue_once(
                    job,
                    request,
                    queue_limit=queue_limit,
                    batch_size=batch_size,
                    idempotency=idempotency,
                )
            except sqlite3.IntegrityError:
                # Проиграли гонку на UNIQUE(idempotency_key): перечитываем.
                if idempotency is None or attempt == 1:
                    raise
                replayed = self._find_idempotent(idempotency)
                if replayed is not None:
                    return replayed
                raise
        raise AssertionError("недостижимо")

    def _enqueue_once(
        self,
        job: AnalysisJob,
        request: JobRequest,
        *,
        queue_limit: int,
        batch_size: int,
        idempotency: IdempotencyPayload | None,
    ) -> EnqueueOutcome:
        with self.database.write() as connection:
            if idempotency is not None:
                existing = self._read_idempotency(connection, idempotency.idempotency_key)
                if existing is not None:
                    if not _same_payload(existing, idempotency):
                        raise IdempotencyConflict(
                            idempotency.idempotency_key,
                            "Ключ уже использован с другой нагрузкой",
                        )
                    job_row = connection.execute(
                        "SELECT * FROM jobs WHERE job_id = ?", (existing["job_id"],)
                    ).fetchone()
                    attempt_row = connection.execute(
                        "SELECT * FROM job_attempts WHERE attempt_id = ?",
                        (existing["attempt_id"],),
                    ).fetchone()
                    return EnqueueOutcome(
                        job=_job_from_row(job_row),
                        attempt=_attempt_from_row(attempt_row),
                        replayed=True,
                    )
            queued = connection.execute(
                "SELECT COUNT(*) AS count FROM jobs WHERE status = 'queued'"
            ).fetchone()["count"]
            if int(queued) >= queue_limit:
                raise JobQueueFull(
                    f"Очередь заполнена ({queue_limit}); задание не создано, сдача сохранена"
                )
            job_row = connection.execute(
                "SELECT * FROM jobs "
                "WHERE submission_id = ? AND analyzer_id = ? AND config_hash = ?",
                (job.submission_id, job.analyzer_id, job.config_hash),
            ).fetchone()
            stamp = _now()
            if job_row is None:
                sequence = 1 + int(
                    connection.execute(
                        "SELECT COALESCE(MAX(sequence), 0) AS value FROM jobs"
                    ).fetchone()["value"]
                )
                batch_id = self._batch_id(connection, job, batch_size)
                job_id = job.job_id
                connection.execute(
                    """
                    INSERT INTO jobs(
                        job_id, submission_id, submission_hash, analyzer_id,
                        config_hash, mode, config_version, correlation_id,
                        status, attempt_no, attempt_id, batch_size, idempotency_key,
                        retry_after_s, cancel_requested, sequence, batch_id,
                        created_at, updated_at, started_at, finished_at,
                        duration_ms, error_code, error_message
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', 1, NULL, ?, NULL,
                              NULL, 0, ?, ?, ?, ?, NULL, NULL, NULL, NULL, NULL)
                    """,
                    (
                        job_id,
                        job.submission_id,
                        job.submission_hash,
                        job.analyzer_id,
                        job.config_hash,
                        request.context.mode.value,
                        request.context.config_version,
                        job.correlation_id,
                        batch_size,
                        sequence,
                        batch_id,
                        stamp,
                        stamp,
                    ),
                )
            else:
                job_id = job_row["job_id"]
                batch_id = job_row["batch_id"]
                canonical = connection.execute(
                    "SELECT 1 FROM reports WHERE job_id = ? AND is_canonical = 1 LIMIT 1",
                    (job_id,),
                ).fetchone()
                if canonical is not None:
                    # Канонический результат линии уже есть: повторный запуск
                    # идемпотентен и не создаёт новую попытку.
                    latest = connection.execute(
                        "SELECT * FROM job_attempts WHERE job_id = ? "
                        "ORDER BY attempt_no DESC LIMIT 1",
                        (job_id,),
                    ).fetchone()
                    return EnqueueOutcome(
                        job=self._projection(connection, job_id),
                        attempt=_attempt_from_row(latest),
                        replayed=True,
                    )
                active = connection.execute(
                    "SELECT * FROM job_attempts WHERE job_id = ? AND status = 'queued' "
                    "ORDER BY attempt_no DESC LIMIT 1",
                    (job_id,),
                ).fetchone()
                if active is not None:
                    projection = self._projection(connection, job_id)
                    return EnqueueOutcome(
                        job=projection,
                        attempt=_attempt_from_row(active),
                        replayed=True,
                    )
            attempt_no = 1 + int(
                connection.execute(
                    "SELECT COALESCE(MAX(attempt_no), 0) AS value "
                    "FROM job_attempts WHERE job_id = ?",
                    (job_id,),
                ).fetchone()["value"]
            )
            attempt = new_attempt(
                job_id,
                attempt_no=attempt_no,
                created_at=stamp,
                batch_size=batch_size,
                idempotency_key=idempotency.idempotency_key if idempotency else None,
            )
            connection.execute(
                """
                INSERT INTO job_attempts(
                    attempt_id, job_id, attempt_no, status, batch_size,
                    idempotency_key, not_before, retry_after_s, created_at,
                    started_at, finished_at, duration_ms, error_code, error_message
                ) VALUES (?, ?, ?, 'queued', ?, ?, NULL, NULL, ?, NULL, NULL, NULL, NULL, NULL)
                """,
                (
                    attempt.attempt_id,
                    job_id,
                    attempt_no,
                    batch_size,
                    attempt.idempotency_key,
                    stamp,
                ),
            )
            connection.execute(
                """
                UPDATE jobs
                   SET status = 'queued', attempt_no = ?, attempt_id = ?,
                       batch_size = ?, idempotency_key = ?, updated_at = ?,
                       finished_at = NULL, error_code = NULL, error_message = NULL
                 WHERE job_id = ?
                """,
                (
                    attempt_no,
                    attempt.attempt_id,
                    batch_size,
                    attempt.idempotency_key,
                    stamp,
                    job_id,
                ),
            )
            self._append_event(
                connection,
                job_id,
                attempt_no,
                None,
                JobStatus.QUEUED,
                "enqueued",
            )
            if idempotency is not None:
                connection.execute(
                    """
                    INSERT INTO idempotency(
                        idempotency_key, submission_id, submission_hash,
                        analyzer_id, config_hash, job_id, attempt_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        idempotency.idempotency_key,
                        idempotency.submission_id,
                        idempotency.submission_hash,
                        idempotency.analyzer_id,
                        idempotency.config_hash,
                        job_id,
                        attempt.attempt_id,
                        stamp,
                    ),
                )
            projection = self._projection(connection, job_id)
        return EnqueueOutcome(job=projection, attempt=attempt)

    @staticmethod
    def _batch_id(
        connection: sqlite3.Connection,
        job: AnalysisJob,
        batch_size: int,
    ) -> str | None:
        if batch_size <= 1:
            return None
        used = int(
            connection.execute(
                "SELECT COUNT(*) AS count FROM jobs WHERE submission_id = ?",
                (job.submission_id,),
            ).fetchone()["count"]
        )
        return f"{job.submission_id}:batch-{used // batch_size}"

    @staticmethod
    def _read_idempotency(
        connection: sqlite3.Connection,
        key: str,
    ) -> sqlite3.Row | None:
        row: sqlite3.Row | None = connection.execute(
            "SELECT * FROM idempotency WHERE idempotency_key = ?", (key,)
        ).fetchone()
        return row

    def _find_idempotent(self, payload: IdempotencyPayload) -> EnqueueOutcome | None:
        with self.database.read() as connection:
            row = self._read_idempotency(connection, payload.idempotency_key)
            if row is None:
                return None
            if not _same_payload(row, payload):
                raise IdempotencyConflict(
                    payload.idempotency_key,
                    "Ключ уже использован с другой нагрузкой",
                )
            job_row = connection.execute(
                "SELECT * FROM jobs WHERE job_id = ?", (row["job_id"],)
            ).fetchone()
            attempt_row = connection.execute(
                "SELECT * FROM job_attempts WHERE attempt_id = ?", (row["attempt_id"],)
            ).fetchone()
        if job_row is None or attempt_row is None:
            return None
        return EnqueueOutcome(
            job=_job_from_row(job_row),
            attempt=_attempt_from_row(attempt_row),
            replayed=True,
        )

    def record_rejected(self, item: RejectedJob) -> None:
        # Отклонённая постановка не создаёт job: журнал отказов ведётся
        # в памяти процесса.
        self._rejected.append(item)

    # --- очередь и исполнение -------------------------------------------
    def take(self, job_id: str) -> PendingJob | None:
        with self.database.read() as connection:
            row = connection.execute(
                """
                SELECT a.* FROM job_attempts a
                  JOIN jobs j ON j.job_id = a.job_id AND j.attempt_id = a.attempt_id
                 WHERE a.job_id = ? AND a.status = 'queued'
                """,
                (job_id,),
            ).fetchone()
        if row is None:
            return None
        attempt = _attempt_from_row(row)
        self._reserved.add(attempt.attempt_id)
        return PendingJob(
            job=self.get(job_id),
            attempt=attempt,
            request=self._request_for(job_id),
        )

    def take_all_pending(self) -> tuple[PendingJob, ...]:
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT a.* FROM job_attempts a
                  JOIN jobs j ON j.job_id = a.job_id AND j.attempt_id = a.attempt_id
                 WHERE a.status = 'queued' ORDER BY j.sequence
                """
            ).fetchall()
        items: list[PendingJob] = []
        for row in rows:
            attempt = _attempt_from_row(row)
            self._reserved.add(attempt.attempt_id)
            items.append(
                PendingJob(
                    job=self.get(attempt.job_id),
                    attempt=attempt,
                    request=self._request_for(attempt.job_id),
                )
            )
        return tuple(items)

    def take_due_pending(self, *, now: str | None = None) -> tuple[PendingJob, ...]:
        """Забрать попытки, чей backoff уже истёк."""
        stamp = now or _now()
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT a.attempt_id FROM job_attempts a
                  JOIN jobs j ON j.job_id = a.job_id AND j.attempt_id = a.attempt_id
                 WHERE a.status = 'queued'
                   AND (a.not_before IS NULL OR a.not_before <= ?)
                 ORDER BY j.sequence
                """,
                (stamp,),
            ).fetchall()
        items: list[PendingJob] = []
        for row in rows:
            attempt = self.attempt(row["attempt_id"])
            if attempt is None:
                continue
            self._reserved.add(attempt.attempt_id)
            items.append(
                PendingJob(
                    job=self.get(attempt.job_id),
                    attempt=attempt,
                    request=self._request_for(attempt.job_id),
                )
            )
        return tuple(items)

    def claim_next(self, *, now: str | None = None) -> PendingJob | None:
        stamp = now or _now()
        with self.database.read() as connection:
            row = connection.execute(
                """
                SELECT a.attempt_id FROM job_attempts a
                  JOIN jobs j ON j.job_id = a.job_id AND j.attempt_id = a.attempt_id
                 WHERE a.status = 'queued'
                   AND (a.not_before IS NULL OR a.not_before <= ?)
                 ORDER BY j.sequence
                 LIMIT 1
                """,
                (stamp,),
            ).fetchone()
        if row is None:
            return None
        job = self.claim_attempt(row["attempt_id"])
        if job is None:
            return None
        attempt = self.attempt(row["attempt_id"])
        if attempt is None:
            return None
        return PendingJob(job=job, attempt=attempt, request=self._request_for(job.job_id))

    def claim_attempt(self, attempt_id: str) -> AnalysisJob | None:
        with self.database.write() as connection:
            updated = connection.execute(
                """
                UPDATE job_attempts
                   SET status = 'running', started_at = COALESCE(started_at, ?)
                 WHERE attempt_id = ? AND status = 'queued'
                """,
                (_now(), attempt_id),
            )
            if updated.rowcount != 1:
                return None
            row = connection.execute(
                "SELECT job_id, attempt_no FROM job_attempts WHERE attempt_id = ?",
                (attempt_id,),
            ).fetchone()
            connection.execute(
                """
                UPDATE jobs
                   SET status = 'running', attempt_no = ?, attempt_id = ?,
                       started_at = COALESCE(started_at, ?), updated_at = ?
                 WHERE job_id = ?
                """,
                (
                    int(row["attempt_no"]),
                    attempt_id,
                    _now(),
                    _now(),
                    row["job_id"],
                ),
            )
            self._append_event(
                connection,
                row["job_id"],
                int(row["attempt_no"]),
                JobStatus.QUEUED,
                JobStatus.RUNNING,
                "claimed",
            )
            projection = self._projection(connection, row["job_id"])
        self._reserved.discard(attempt_id)
        self._cancels.discard(row["job_id"])
        return projection

    def claim(self, job_id: str) -> AnalysisJob | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT attempt_id FROM job_attempts WHERE job_id = ? AND status = 'queued' "
                "ORDER BY attempt_no LIMIT 1",
                (job_id,),
            ).fetchone()
        if row is None:
            return None
        return self.claim_attempt(row["attempt_id"])

    def finish(
        self,
        job_id: str,
        status: JobStatus,
        *,
        report: AnalysisReport | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> AnalysisJob:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT attempt_id FROM job_attempts WHERE job_id = ? "
                "ORDER BY attempt_no DESC LIMIT 1",
                (job_id,),
            ).fetchone()
        if row is None:
            raise KeyError(job_id)
        if status is JobStatus.SUCCEEDED:
            if report is None:
                raise ValueError("Готовый статус требует отчёта")
            self.save_report(row["attempt_id"], report, canonical=True)
            return self.confirm_attempt(row["attempt_id"])
        return self.finish_attempt(
            row["attempt_id"],
            status,
            error_code=error_code,
            error_message=error_message,
        )

    def save_report(
        self,
        attempt_id: str,
        report: AnalysisReport,
        *,
        canonical: bool,
    ) -> AnalysisReport:
        with self.database.write() as connection:
            attempt_row = connection.execute(
                "SELECT * FROM job_attempts WHERE attempt_id = ?", (attempt_id,)
            ).fetchone()
            if attempt_row is None:
                raise KeyError(attempt_id)
            existing = connection.execute(
                "SELECT content_json FROM reports WHERE attempt_id = ?", (attempt_id,)
            ).fetchone()
            if existing is not None:
                return report_from_dict(_loads_mapping(existing["content_json"]))
            job_row = connection.execute(
                "SELECT config_version, submission_id FROM jobs WHERE job_id = ?",
                (attempt_row["job_id"],),
            ).fetchone()
            if report.submission_id != job_row["submission_id"]:
                raise ValueError("Отчёт ссылается на другую сдачу")
            is_canonical = bool(canonical)
            if canonical:
                current = connection.execute(
                    """
                    SELECT attempt_id, content_json FROM reports
                     WHERE submission_id = ? AND analyzer_id = ? AND config_hash = ?
                       AND is_canonical = 1
                    """,
                    (report.submission_id, report.analyzer_id, report.config_hash),
                ).fetchone()
                if current is not None:
                    if current["attempt_id"] == attempt_id:
                        return report_from_dict(_loads_mapping(current["content_json"]))
                    # Канонический отчёт другой попытки этой линии уже есть:
                    # результат текущей сохраняется как диагностический.
                    is_canonical = False
            connection.execute(
                """
                INSERT INTO reports(
                    report_id, job_id, attempt_id, submission_id, content_json,
                    analyzer_id, analyzer_version, config_version, config_hash,
                    is_canonical, model_version, index_version, prompt_version,
                    mlflow_run_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, ?)
                """,
                (
                    report.report_id,
                    attempt_row["job_id"],
                    attempt_id,
                    report.submission_id,
                    _dumps(report_to_dict(report)),
                    report.analyzer_id,
                    report.analyzer_version,
                    job_row["config_version"],
                    report.config_hash,
                    1 if is_canonical else 0,
                    report.created_at,
                ),
            )
        return report

    def confirm_attempt(self, attempt_id: str, *, duration_ms: int | None = None) -> AnalysisJob:
        with self.database.write() as connection:
            attempt_row = connection.execute(
                "SELECT * FROM job_attempts WHERE attempt_id = ?", (attempt_id,)
            ).fetchone()
            if attempt_row is None:
                raise KeyError(attempt_id)
            if attempt_row["status"] == "succeeded":
                return self._projection(connection, attempt_row["job_id"])
            report_row = connection.execute(
                "SELECT 1 FROM reports WHERE attempt_id = ?", (attempt_id,)
            ).fetchone()
            if report_row is None:
                raise ValueError("Готовый статус требует отчёта")
            stamp = _now()
            connection.execute(
                """
                UPDATE job_attempts
                   SET status = 'succeeded', finished_at = ?,
                       duration_ms = COALESCE(?, duration_ms)
                 WHERE attempt_id = ?
                """,
                (stamp, duration_ms, attempt_id),
            )
            connection.execute(
                """
                UPDATE jobs
                   SET status = 'succeeded', finished_at = ?,
                       duration_ms = COALESCE(?, duration_ms), error_code = NULL,
                       error_message = NULL, retry_after_s = NULL,
                       cancel_requested = 0, updated_at = ?
                 WHERE job_id = ?
                """,
                (stamp, duration_ms, stamp, attempt_row["job_id"]),
            )
            projection = self._projection(connection, attempt_row["job_id"])
            self._append_event(
                connection,
                attempt_row["job_id"],
                int(attempt_row["attempt_no"]),
                JobStatus.RUNNING,
                JobStatus.SUCCEEDED,
                "report confirmed",
                duration_ms=projection.duration_ms,
            )
        self._reserved.discard(attempt_id)
        self._cancels.discard(attempt_row["job_id"])
        return projection

    def finish_attempt(
        self,
        attempt_id: str,
        status: JobStatus,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
        duration_ms: int | None = None,
    ) -> AnalysisJob:
        if status not in ATTEMPT_TERMINAL_STATUSES:
            raise ValueError("Финальный статус попытки ожидается")
        with self.database.write() as connection:
            attempt_row = connection.execute(
                "SELECT * FROM job_attempts WHERE attempt_id = ?", (attempt_id,)
            ).fetchone()
            if attempt_row is None:
                raise KeyError(attempt_id)
            current = JobStatus(attempt_row["status"])
            if attempt_is_terminal(current):
                return self._projection(connection, attempt_row["job_id"])
            stamp = _now()
            connection.execute(
                """
                UPDATE job_attempts
                   SET status = ?, finished_at = ?, error_code = ?, error_message = ?,
                       duration_ms = COALESCE(?, duration_ms)
                 WHERE attempt_id = ?
                """,
                (status.value, stamp, error_code, error_message, duration_ms, attempt_id),
            )
            connection.execute(
                "UPDATE jobs SET updated_at = ? WHERE job_id = ?",
                (stamp, attempt_row["job_id"]),
            )
            connection.execute(
                """
                UPDATE jobs
                   SET status = ?, finished_at = ?, error_code = ?, error_message = ?,
                       duration_ms = COALESCE(?, duration_ms), updated_at = ?
                 WHERE job_id = ? AND attempt_id = ?
                """,
                (
                    status.value,
                    stamp,
                    error_code,
                    error_message,
                    duration_ms,
                    stamp,
                    attempt_row["job_id"],
                    attempt_id,
                ),
            )
            self._append_event(
                connection,
                attempt_row["job_id"],
                int(attempt_row["attempt_no"]),
                current,
                status,
                _reason(status),
                error_code=error_code,
                duration_ms=duration_ms,
            )
            projection = self._projection(connection, attempt_row["job_id"])
        self._reserved.discard(attempt_id)
        return projection

    def schedule_retry(
        self,
        attempt_id: str,
        *,
        policy: RetryPolicy,
    ) -> JobAttempt:
        with self.database.write() as connection:
            attempt_row = connection.execute(
                "SELECT * FROM job_attempts WHERE attempt_id = ?", (attempt_id,)
            ).fetchone()
            if attempt_row is None:
                raise KeyError(attempt_id)
            if attempt_row["status"] in ("queued", "running"):
                raise ValueError("Повтор планируется только после завершённой попытки")
            attempt_no = int(attempt_row["attempt_no"]) + 1
            moment, delay = policy.not_before(int(attempt_row["attempt_no"]))
            retry = new_attempt(
                attempt_row["job_id"],
                attempt_no=attempt_no,
                created_at=_now(),
                batch_size=int(attempt_row["batch_size"]),
                not_before=moment.isoformat(),
            )
            retry = replace(retry, retry_after_s=delay)
            connection.execute(
                """
                INSERT INTO job_attempts(
                    attempt_id, job_id, attempt_no, status, batch_size,
                    idempotency_key, not_before, retry_after_s, created_at,
                    started_at, finished_at, duration_ms, error_code, error_message
                ) VALUES (?, ?, ?, 'queued', ?, NULL, ?, ?, ?, NULL, NULL, NULL, NULL, NULL)
                """,
                (
                    retry.attempt_id,
                    retry.job_id,
                    retry.attempt_no,
                    retry.batch_size,
                    retry.not_before,
                    delay,
                    retry.created_at,
                ),
            )
            connection.execute(
                """
                UPDATE jobs
                   SET status = 'queued', attempt_no = ?, attempt_id = ?,
                       retry_after_s = ?, updated_at = ?, finished_at = NULL,
                       error_code = NULL, error_message = NULL
                 WHERE job_id = ?
                """,
                (
                    retry.attempt_no,
                    retry.attempt_id,
                    delay,
                    _now(),
                    retry.job_id,
                ),
            )
            self._append_event(
                connection,
                retry.job_id,
                retry.attempt_no,
                None,
                JobStatus.QUEUED,
                "retry scheduled",
            )
        return retry

    def request_cancel(self, job_id: str) -> bool:
        job = self.find(job_id)
        if job is None or job.status in TERMINAL_STATUSES:
            return False
        if job.status is JobStatus.QUEUED:
            return self.cancel_pending(job_id)
        self._cancels.add(job_id)
        with self.database.write() as connection:
            connection.execute("UPDATE jobs SET cancel_requested = 1 WHERE job_id = ?", (job_id,))
        return True

    def consume_cancel_requests(self) -> tuple[str, ...]:
        if not self._cancels:
            with self.database.read() as connection:
                rows = connection.execute(
                    "SELECT job_id FROM jobs WHERE cancel_requested = 1"
                ).fetchall()
            self._cancels.update(row["job_id"] for row in rows)
        pending = tuple(self._cancels)
        self._cancels.clear()
        return pending

    def cancel_pending(self, job_id: str) -> bool:
        with self.database.write() as connection:
            row = connection.execute(
                """
                SELECT a.attempt_id, a.attempt_no FROM job_attempts a
                  JOIN jobs j ON j.job_id = a.job_id AND j.attempt_id = a.attempt_id
                 WHERE a.job_id = ? AND a.status = 'queued'
                """,
                (job_id,),
            ).fetchone()
            if row is None:
                return False
            stamp = _now()
            connection.execute(
                """
                UPDATE job_attempts
                   SET status = 'cancelled', finished_at = ?, error_code = ?, error_message = ?
                 WHERE attempt_id = ?
                """,
                (
                    stamp,
                    JobErrorCode.CANCELLED.value,
                    "Задание отменено до старта",
                    row["attempt_id"],
                ),
            )
            connection.execute(
                """
                UPDATE jobs
                   SET status = 'cancelled', finished_at = ?, error_code = ?,
                       error_message = ?, updated_at = ?, attempt_no = ?,
                       attempt_id = ?
                 WHERE job_id = ?
                """,
                (
                    stamp,
                    JobErrorCode.CANCELLED.value,
                    "Задание отменено до старта",
                    stamp,
                    int(row["attempt_no"]),
                    row["attempt_id"],
                    job_id,
                ),
            )
            self._append_event(
                connection,
                job_id,
                int(row["attempt_no"]),
                JobStatus.QUEUED,
                JobStatus.CANCELLED,
                "cancelled in queue",
                error_code=JobErrorCode.CANCELLED.value,
            )
        self._reserved.discard(row["attempt_id"])
        return True

    def cancel_all_pending(self) -> int:
        count = 0
        with self.database.read() as connection:
            rows = connection.execute(
                "SELECT DISTINCT job_id FROM job_attempts WHERE status = 'queued'"
            ).fetchall()
        for row in rows:
            if self.cancel_pending(row["job_id"]):
                count += 1
        return count

    # --- чтение ---------------------------------------------------------
    def find(self, job_id: str) -> AnalysisJob | None:
        with self.database.read() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            return self._projection(connection, job_id)

    def get(self, job_id: str) -> AnalysisJob:
        job = self.find(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    def snapshot(self) -> tuple[AnalysisJob, ...]:
        with self.database.read() as connection:
            rows = connection.execute("SELECT job_id FROM jobs ORDER BY sequence").fetchall()
            return tuple(self._projection(connection, row["job_id"]) for row in rows)

    def jobs_for_submission(self, submission_id: str) -> tuple[AnalysisJob, ...]:
        with self.database.read() as connection:
            rows = connection.execute(
                "SELECT job_id FROM jobs WHERE submission_id = ? ORDER BY sequence",
                (submission_id,),
            ).fetchall()
            return tuple(self._projection(connection, row["job_id"]) for row in rows)

    def attempts(self, job_id: str) -> tuple[JobAttempt, ...]:
        with self.database.read() as connection:
            rows = connection.execute(
                "SELECT * FROM job_attempts WHERE job_id = ? ORDER BY attempt_no",
                (job_id,),
            ).fetchall()
        return tuple(_attempt_from_row(row) for row in rows)

    def attempt(self, attempt_id: str) -> JobAttempt | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM job_attempts WHERE attempt_id = ?", (attempt_id,)
            ).fetchone()
        return _attempt_from_row(row) if row is not None else None

    def pending_count(self) -> int:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS count FROM jobs WHERE status = 'queued'"
            ).fetchone()
        return int(row["count"])

    def next_due_at(self) -> str | None:
        with self.database.read() as connection:
            row = connection.execute(
                """
                SELECT MIN(COALESCE(a.not_before, ?)) AS value
                  FROM job_attempts a
                  JOIN jobs j ON j.job_id = a.job_id AND j.attempt_id = a.attempt_id
                 WHERE a.status = 'queued'
                """,
                (_now(),),
            ).fetchone()
        value = row["value"]
        return value if isinstance(value, str) else None

    def rejected(self) -> tuple[RejectedJob, ...]:
        return tuple(self._rejected)

    def counts(self) -> dict[str, int]:
        counts = {status.value: 0 for status in JobStatus}
        with self.database.read() as connection:
            rows = connection.execute(
                "SELECT status, COUNT(*) AS count FROM jobs GROUP BY status"
            ).fetchall()
        for row in rows:
            counts[row["status"]] = int(row["count"])
        counts[JobStatus.REJECTED.value] = len(self._rejected)
        return counts

    def report(self, job_id: str) -> AnalysisReport | None:
        """Канонический отчёт задания; диагностические отчёты сюда не входят."""
        with self.database.read() as connection:
            row = connection.execute(
                """
                SELECT content_json FROM reports
                 WHERE job_id = ? AND is_canonical = 1
                 LIMIT 1
                """,
                (job_id,),
            ).fetchone()
        if row is None:
            return None
        return report_from_dict(_loads_mapping(row["content_json"]))

    def report_for_attempt(self, attempt_id: str) -> AnalysisReport | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT content_json FROM reports WHERE attempt_id = ?", (attempt_id,)
            ).fetchone()
        if row is None:
            return None
        return report_from_dict(_loads_mapping(row["content_json"]))

    def canonical_report(
        self,
        submission_id: str,
        analyzer_id: str,
        config_hash: str,
    ) -> AnalysisReport | None:
        with self.database.read() as connection:
            row = connection.execute(
                """
                SELECT content_json FROM reports
                 WHERE submission_id = ? AND analyzer_id = ? AND config_hash = ?
                   AND is_canonical = 1
                """,
                (submission_id, analyzer_id, config_hash),
            ).fetchone()
        if row is None:
            return None
        return report_from_dict(_loads_mapping(row["content_json"]))

    def report_for_submission(
        self, submission_id: str
    ) -> tuple[tuple[AnalysisReport, Mapping[str, object]], ...]:
        """Отчёты сдачи в порядке попыток вместе с метаданными."""
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT r.content_json, r.report_id, r.model_version, r.index_version,
                       r.prompt_version, r.mlflow_run_id, r.is_canonical,
                       j.analyzer_id, a.attempt_no, j.status, j.config_hash,
                       j.config_version, j.correlation_id
                  FROM reports r
                  JOIN job_attempts a ON a.attempt_id = r.attempt_id
                  JOIN jobs j ON j.job_id = r.job_id
                 WHERE r.submission_id = ?
                 ORDER BY j.sequence, a.attempt_no
                """,
                (submission_id,),
            ).fetchall()
        return tuple(
            (
                report_from_dict(_loads_mapping(row["content_json"])),
                {
                    "analyzer_id": row["analyzer_id"],
                    "attempt_no": int(row["attempt_no"]),
                    "status": row["status"],
                    "config_hash": row["config_hash"],
                    "config_version": row["config_version"],
                    "is_canonical": bool(row["is_canonical"]),
                    "correlation_id": row["correlation_id"],
                    "model_version": row["model_version"],
                    "index_version": row["index_version"],
                    "prompt_version": row["prompt_version"],
                    "mlflow_run_id": row["mlflow_run_id"],
                },
            )
            for row in rows
        )

    def report_meta(self, report_id: str) -> Mapping[str, object] | None:
        """Метаданные отчёта: сдача, задание и каноничность для доступа."""
        with self.database.read() as connection:
            row = connection.execute(
                """
                SELECT r.report_id, r.submission_id, r.job_id, r.attempt_id,
                       r.analyzer_id, r.is_canonical, a.attempt_no
                  FROM reports r
                  JOIN job_attempts a ON a.attempt_id = r.attempt_id
                 WHERE r.report_id = ?
                """,
                (report_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "report_id": row["report_id"],
            "submission_id": row["submission_id"],
            "job_id": row["job_id"],
            "attempt_id": row["attempt_id"],
            "analyzer_id": row["analyzer_id"],
            "attempt_no": int(row["attempt_no"]),
            "is_canonical": bool(row["is_canonical"]),
        }

    # --- решения преподавателя ------------------------------------------
    def save_decision(self, decision: TeacherDecision) -> TeacherDecision:
        with self.database.write() as connection:
            existing = connection.execute(
                "SELECT decision_id FROM teacher_decisions WHERE decision_id = ?",
                (decision.decision_id,),
            ).fetchone()
            if existing is not None:
                return self._decision_row(connection, decision.decision_id)
            report_row = connection.execute(
                "SELECT report_id FROM reports WHERE report_id = ?",
                (decision.report_id,),
            ).fetchone()
            if report_row is None:
                raise KeyError(decision.report_id)
            connection.execute(
                """
                INSERT INTO teacher_decisions(
                    decision_id, report_id, teacher_id, outcome, rationale,
                    student_feedback, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    decision.decision_id,
                    decision.report_id,
                    decision.teacher_id,
                    decision.outcome,
                    decision.rationale,
                    decision.student_feedback,
                    decision.created_at,
                ),
            )
        return decision

    def decision(self, decision_id: str) -> TeacherDecision | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM teacher_decisions WHERE decision_id = ?",
                (decision_id,),
            ).fetchone()
        return None if row is None else _decision_from_row(row)

    def decisions_for_report(self, report_id: str) -> tuple[TeacherDecision, ...]:
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT * FROM teacher_decisions
                 WHERE report_id = ?
                 ORDER BY created_at, decision_id
                """,
                (report_id,),
            ).fetchall()
        return tuple(_decision_from_row(row) for row in rows)

    def latest_decision(self, report_id: str) -> TeacherDecision | None:
        with self.database.read() as connection:
            row = connection.execute(
                """
                SELECT * FROM teacher_decisions
                 WHERE report_id = ?
                 ORDER BY created_at DESC, decision_id DESC
                 LIMIT 1
                """,
                (report_id,),
            ).fetchone()
        return None if row is None else _decision_from_row(row)

    def decisions_for_submission(self, submission_id: str) -> tuple[TeacherDecision, ...]:
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT d.* FROM teacher_decisions d
                  JOIN reports r ON r.report_id = d.report_id
                 WHERE r.submission_id = ?
                 ORDER BY d.created_at, d.decision_id
                """,
                (submission_id,),
            ).fetchall()
        return tuple(_decision_from_row(row) for row in rows)

    def _decision_row(self, connection: sqlite3.Connection, decision_id: str) -> TeacherDecision:
        row = connection.execute(
            "SELECT * FROM teacher_decisions WHERE decision_id = ?",
            (decision_id,),
        ).fetchone()
        if row is None:
            raise KeyError(decision_id)
        return _decision_from_row(row)

    def events(self, job_id: str) -> tuple[Mapping[str, object], ...]:
        with self.database.read() as connection:
            rows = connection.execute(
                "SELECT * FROM job_events WHERE job_id = ? ORDER BY event_id",
                (job_id,),
            ).fetchall()
        return tuple(
            {
                "attempt_no": row["attempt_no"],
                "from_status": row["from_status"],
                "to_status": row["to_status"],
                "at": row["at"],
                "reason": row["reason"],
                "error_code": row["error_code"],
                "duration_ms": row["duration_ms"],
            }
            for row in rows
        )

    def outcomes(self) -> tuple[JobOutcome, ...]:
        items: list[JobOutcome] = []
        for job in self.snapshot():
            attempts = self.attempts(job.job_id)
            report = None
            if attempts:
                report = self.report_for_attempt(attempts[-1].attempt_id)
                if report is None:
                    report = self.canonical_report(
                        job.submission_id, job.analyzer_id, job.config_hash
                    )
            items.append(JobOutcome(job=job, report=report, attempts=attempts))
        return tuple(items)

    def summary(self) -> dict[str, object]:
        with self.database.read() as connection:
            jobs = [
                self._projection(connection, row["job_id"])
                for row in connection.execute("SELECT job_id FROM jobs").fetchall()
            ]
            totals = connection.execute(
                """
                SELECT COUNT(*) AS attempts,
                       COALESCE(SUM(duration_ms), 0) AS total_duration,
                       COUNT(duration_ms) AS measured
                  FROM job_attempts
                """
            ).fetchone()
            by_job = connection.execute(
                "SELECT job_id, COUNT(*) AS count FROM job_attempts GROUP BY job_id"
            ).fetchall()
            error_rows = connection.execute(
                "SELECT error_code, COUNT(*) AS count FROM job_attempts "
                "WHERE error_code IS NOT NULL GROUP BY error_code"
            ).fetchall()
        total_jobs = len(jobs)
        retries = sum(max(int(row["count"]) - 1, 0) for row in by_job)
        measured = int(totals["measured"])
        total_duration = int(totals["total_duration"])
        return {
            "total_jobs": total_jobs,
            "total_attempts": int(totals["attempts"]),
            "retries": retries,
            "by_status": self.counts(),
            "total_duration_ms": total_duration,
            "avg_duration_ms": (total_duration / measured) if measured else 0,
            "failed_by_code": {row["error_code"]: int(row["count"]) for row in error_rows},
        }

    # --- восстановление --------------------------------------------------
    def recover(self, policy: RetryPolicy | None = None) -> RecoveryReport:
        """Подтвердить сохранённые отчёты и закрыть прерванные попытки."""
        effective = policy or self.recovery_policy or RetryPolicy()
        interrupted: list[str] = []
        cancelled: list[str] = []
        confirmed: list[str] = []
        retried: list[str] = []
        with self.database.read() as connection:
            rows = connection.execute(
                "SELECT * FROM job_attempts WHERE status = 'running' ORDER BY attempt_no"
            ).fetchall()
        for row in rows:
            attempt = _attempt_from_row(row)
            job = self.find(attempt.job_id)
            if job is None:
                continue
            if job.cancel_requested:
                self.finish_attempt(
                    attempt.attempt_id,
                    JobStatus.CANCELLED,
                    error_code=JobErrorCode.CANCELLED.value,
                    error_message="Отмена запрошена до остановки процесса",
                )
                cancelled.append(attempt.job_id)
                continue
            if self.report_for_attempt(attempt.attempt_id) is not None:
                self.confirm_attempt(attempt.attempt_id)
                confirmed.append(attempt.job_id)
                continue
            exhausted = effective.exhausts_retries(
                JobErrorCode.INTERRUPTED.value, attempt.attempt_no
            )
            self.finish_attempt(
                attempt.attempt_id,
                JobStatus.INTERRUPTED,
                error_code=(
                    JobErrorCode.RETRY_EXHAUSTED.value
                    if exhausted
                    else JobErrorCode.INTERRUPTED.value
                ),
                error_message=(
                    f"Повторы прерванных попыток исчерпаны: {attempt.attempt_no} "
                    f"из {effective.max_attempts}"
                    if exhausted
                    else "Процесс остановлен во время выполнения; попытка закрыта"
                ),
            )
            interrupted.append(attempt.job_id)
            if effective.should_retry(JobErrorCode.INTERRUPTED.value, attempt.attempt_no):
                self.schedule_retry(attempt.attempt_id, policy=effective)
                retried.append(attempt.job_id)
        self._reserved.clear()
        self._cancels.clear()
        return RecoveryReport(
            interrupted=tuple(interrupted),
            cancelled=tuple(cancelled),
            confirmed=tuple(confirmed),
            retried=tuple(retried),
        )

    def close(self) -> None:
        self.database.close()

    # --- служебное -------------------------------------------------------
    _rejected: list[RejectedJob]

    def _projection(self, connection: sqlite3.Connection, job_id: str) -> AnalysisJob:
        row = connection.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(job_id)
        return _job_from_row(row)

    def _append_event(
        self,
        connection: sqlite3.Connection,
        job_id: str,
        attempt_no: int | None,
        from_status: JobStatus | None,
        to_status: JobStatus,
        reason: str | None,
        *,
        error_code: str | None = None,
        duration_ms: int | None = None,
    ) -> None:
        connection.execute(
            """
            INSERT INTO job_events(
                job_id, attempt_no, from_status, to_status, at, reason,
                error_code, duration_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                attempt_no,
                from_status.value if from_status is not None else None,
                to_status.value,
                _now(),
                reason,
                error_code,
                duration_ms,
            ),
        )

    def _request_for(self, job_id: str) -> JobRequest:
        repository = SqliteSubmissionRepository(self.database)
        with self.database.read() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(job_id)
        job = _job_from_row(row)
        submission = repository.get(job.submission_id)
        if submission is None:
            raise KeyError(job.submission_id)
        assignment = repository.assignment(submission.assignment_id)
        if assignment is None:
            raise KeyError(submission.assignment_id)
        context = AnalysisContext(
            assignment=assignment,
            mode=AnalysisMode(row["mode"]),
            config_version=row["config_version"],
        )
        spec = JobSpec(
            submission_id=job.submission_id,
            submission_hash=job.submission_hash,
            analyzer_id=job.analyzer_id,
            config_hash=job.config_hash,
        )
        return JobRequest(spec=spec, submission=submission, context=context)


def _same_payload(left: object, right: IdempotencyPayload) -> bool:
    if isinstance(left, IdempotencyPayload):
        values: Mapping[str, object] = {
            "submission_id": left.submission_id,
            "submission_hash": left.submission_hash,
            "analyzer_id": left.analyzer_id,
            "config_hash": left.config_hash,
        }
    elif isinstance(left, sqlite3.Row):
        # `for key in row` перебирает значения, поэтому ключи берём явно.
        values = {key: left[key] for key in left.keys()}  # noqa: SIM118
    elif isinstance(left, Mapping):
        values = left
    else:
        return False
    return bool(
        values.get("submission_id") == right.submission_id
        and values.get("submission_hash") == right.submission_hash
        and values.get("analyzer_id") == right.analyzer_id
        and values.get("config_hash") == right.config_hash
    )


def _job_from_row(row: Mapping[str, object]) -> AnalysisJob:
    return AnalysisJob(
        job_id=_row_str(row, "job_id"),
        submission_id=_row_str(row, "submission_id"),
        submission_hash=_row_str(row, "submission_hash"),
        analyzer_id=_row_str(row, "analyzer_id"),
        config_hash=_row_str(row, "config_hash"),
        status=JobStatus(_row_str(row, "status")),
        attempt_no=_row_int(row, "attempt_no"),
        created_at=_row_str(row, "created_at"),
        sequence=_row_int(row, "sequence"),
        attempt_id=_row_optional_str(row, "attempt_id"),
        batch_id=_row_optional_str(row, "batch_id"),
        batch_size=_row_int(row, "batch_size"),
        started_at=_row_optional_str(row, "started_at"),
        finished_at=_row_optional_str(row, "finished_at"),
        error_code=_row_optional_str(row, "error_code"),
        error_message=_row_optional_str(row, "error_message"),
        idempotency_key=_row_optional_str(row, "idempotency_key"),
        correlation_id=_row_optional_str(row, "correlation_id"),
        duration_ms=_row_optional_int(row, "duration_ms"),
        retry_after_s=_row_optional_float(row, "retry_after_s"),
        cancel_requested=bool(row["cancel_requested"]),
    )


def _attempt_from_row(row: Mapping[str, object]) -> JobAttempt:
    return JobAttempt(
        attempt_id=_row_str(row, "attempt_id"),
        job_id=_row_str(row, "job_id"),
        attempt_no=_row_int(row, "attempt_no"),
        status=JobStatus(_row_str(row, "status")),
        created_at=_row_str(row, "created_at"),
        batch_size=_row_int(row, "batch_size"),
        idempotency_key=_row_optional_str(row, "idempotency_key"),
        not_before=_row_optional_str(row, "not_before"),
        retry_after_s=_row_optional_float(row, "retry_after_s"),
        started_at=_row_optional_str(row, "started_at"),
        finished_at=_row_optional_str(row, "finished_at"),
        duration_ms=_row_optional_int(row, "duration_ms"),
        error_code=_row_optional_str(row, "error_code"),
        error_message=_row_optional_str(row, "error_message"),
    )


def _decision_from_row(row: Mapping[str, object]) -> TeacherDecision:
    return TeacherDecision(
        decision_id=_row_str(row, "decision_id"),
        report_id=_row_str(row, "report_id"),
        teacher_id=_row_str(row, "teacher_id"),
        outcome=_row_str(row, "outcome"),  # type: ignore[arg-type]
        rationale=_row_str(row, "rationale"),
        created_at=_row_str(row, "created_at"),
        student_feedback=_row_str(row, "student_feedback"),
    )


def _reason(status: JobStatus) -> str:
    return {
        JobStatus.SUCCEEDED: "report stored",
        JobStatus.FAILED: "execution failed",
        JobStatus.TIMED_OUT: "timeout",
        JobStatus.CANCELLED: "cancelled",
        JobStatus.INTERRUPTED: "process restart",
    }.get(status, "transition")


__all__ = [
    "SCHEMA_VERSION",
    "SqliteDatabase",
    "SqliteJobStore",
    "SqliteSubmissionRepository",
]
