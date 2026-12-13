"""Durable-хранилище этапа Б: SQLite для сдач, заданий и отчётов.

Схема и триггеры закрепляют требования задания на уровне БД:

* ``jobs_succeeded_requires_report`` — статус ``succeeded`` невозможен без
  строки в ``reports``; отчёт и финальный статус пишутся одной транзакцией;
* ``submissions_no_update`` / ``submissions_no_delete`` — принятая версия
  сдачи неизменна, поэтому ``submission_hash`` всегда соответствует
  сохранённому ``payload_json``;
* ``idempotency`` с первичным ключом по ключу клиента делает гонку двух
  постановок разрешимой: проигравший откатывается и читает прежнее задание.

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
from .errors import SubmissionError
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
    TERMINAL_STATUSES,
    AnalysisJob,
    JobErrorCode,
    JobOutcome,
    JobQueueFull,
    JobRequest,
    JobSpec,
    JobStatus,
    RejectedJob,
)
from .models import Assignment, Submission
from .report_io import report_from_dict, report_to_dict

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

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
    status          TEXT NOT NULL,
    attempt_no      INTEGER NOT NULL CHECK (attempt_no >= 1),
    mode            TEXT NOT NULL,
    config_version  TEXT NOT NULL,
    idempotency_key TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    sequence        INTEGER NOT NULL,
    batch_id        TEXT,
    batch_size      INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    started_at      TEXT,
    finished_at     TEXT,
    error_code      TEXT,
    error_message   TEXT,
    UNIQUE (submission_id, analyzer_id, config_hash, attempt_no)
);
CREATE INDEX IF NOT EXISTS jobs_status_sequence ON jobs(status, sequence);
CREATE INDEX IF NOT EXISTS jobs_submission ON jobs(submission_id);

CREATE TABLE IF NOT EXISTS idempotency (
    idempotency_key TEXT PRIMARY KEY,
    submission_id   TEXT NOT NULL,
    submission_hash TEXT NOT NULL,
    analyzer_id     TEXT NOT NULL,
    config_hash     TEXT NOT NULL,
    job_id          TEXT NOT NULL UNIQUE REFERENCES jobs(job_id),
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reports (
    report_id         TEXT PRIMARY KEY,
    job_id            TEXT NOT NULL UNIQUE REFERENCES jobs(job_id),
    submission_id     TEXT NOT NULL,
    content_json      TEXT NOT NULL,
    analyzer_id       TEXT NOT NULL,
    analyzer_version  TEXT NOT NULL,
    config_version    TEXT NOT NULL,
    config_hash       TEXT NOT NULL,
    model_version     TEXT,
    index_version     TEXT,
    prompt_version    TEXT,
    mlflow_run_id     TEXT,
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reports_submission ON reports(submission_id);

CREATE TABLE IF NOT EXISTS job_events (
    event_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      TEXT NOT NULL REFERENCES jobs(job_id),
    from_status TEXT,
    to_status   TEXT NOT NULL,
    at          TEXT NOT NULL,
    reason      TEXT
);
CREATE INDEX IF NOT EXISTS job_events_job ON job_events(job_id, event_id);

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
        self._connection.executescript(_SCHEMA)
        self._connection.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )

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
                    return EnqueueOutcome(job=replayed, replayed=True)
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
                    row = connection.execute(
                        "SELECT * FROM jobs WHERE job_id = ?",
                        (existing["job_id"],),
                    ).fetchone()
                    return EnqueueOutcome(job=_job_from_row(row), replayed=True)
            queued = connection.execute(
                "SELECT COUNT(*) AS count FROM jobs WHERE status = 'queued'"
            ).fetchone()["count"]
            if int(queued) >= queue_limit:
                raise JobQueueFull(
                    f"Очередь заполнена ({queue_limit}); задание не создано, сдача сохранена"
                )
            attempt_no = 1 + int(
                connection.execute(
                    """
                    SELECT COALESCE(MAX(attempt_no), 0) AS value FROM jobs
                    WHERE submission_id = ? AND analyzer_id = ? AND config_hash = ?
                    """,
                    (job.submission_id, job.analyzer_id, job.config_hash),
                ).fetchone()["value"]
            )
            sequence = 1 + int(
                connection.execute(
                    "SELECT COALESCE(MAX(sequence), 0) AS value FROM jobs"
                ).fetchone()["value"]
            )
            batch_id = self._batch_id(connection, job, batch_size)
            created = replace(
                job,
                sequence=sequence,
                attempt_no=attempt_no,
                batch_id=batch_id,
                batch_size=batch_size,
                idempotency_key=idempotency.idempotency_key if idempotency else None,
            )
            connection.execute(
                """
                INSERT INTO jobs(
                    job_id, submission_id, submission_hash, analyzer_id,
                    config_hash, status, attempt_no, mode, config_version,
                    idempotency_key, cancel_requested, sequence, batch_id,
                    batch_size, created_at, started_at, finished_at,
                    error_code, error_message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, NULL, NULL, NULL, NULL)
                """,
                (
                    created.job_id,
                    created.submission_id,
                    created.submission_hash,
                    created.analyzer_id,
                    created.config_hash,
                    created.status.value,
                    created.attempt_no,
                    request.context.mode.value,
                    request.context.config_version,
                    created.idempotency_key,
                    created.sequence,
                    created.batch_id,
                    created.batch_size,
                    created.created_at,
                ),
            )
            self._append_event(connection, created.job_id, None, JobStatus.QUEUED, "enqueued")
            if idempotency is not None:
                connection.execute(
                    """
                    INSERT INTO idempotency(
                        idempotency_key, submission_id, submission_hash,
                        analyzer_id, config_hash, job_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        idempotency.idempotency_key,
                        idempotency.submission_id,
                        idempotency.submission_hash,
                        idempotency.analyzer_id,
                        idempotency.config_hash,
                        created.job_id,
                        _now(),
                    ),
                )
        return EnqueueOutcome(job=created)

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

    def _find_idempotent(self, payload: IdempotencyPayload) -> AnalysisJob | None:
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
        return _job_from_row(job_row) if job_row is not None else None

    def record_rejected(self, item: RejectedJob) -> None:
        # Отклонённая постановка не создаёт job: состояние хранилища не
        # меняется, поэтому журнал отказов ведётся в памяти процесса.
        self._rejected.append(item)

    # --- очередь и исполнение -------------------------------------------
    def take(self, job_id: str) -> PendingJob | None:
        job = self.find(job_id)
        if job is None or job.status is not JobStatus.QUEUED:
            return None
        self._reserved.add(job_id)
        return PendingJob(job=job, request=self._request_for(job))

    def take_all_pending(self) -> tuple[PendingJob, ...]:
        with self.database.read() as connection:
            rows = connection.execute(
                "SELECT * FROM jobs WHERE status = 'queued' ORDER BY sequence"
            ).fetchall()
        items: list[PendingJob] = []
        for row in rows:
            job = _job_from_row(row)
            self._reserved.add(job.job_id)
            items.append(PendingJob(job=job, request=self._request_for(job)))
        return tuple(items)

    def claim_next(self) -> PendingJob | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT job_id FROM jobs WHERE status = 'queued' ORDER BY sequence LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        job = self._claim_row(row["job_id"])
        if job is None:
            return None
        return PendingJob(job=job, request=self._request_for(job))

    def claim(self, job_id: str) -> AnalysisJob | None:
        claimed = self._claim_row(job_id)
        return claimed

    def _claim_row(self, job_id: str) -> AnalysisJob | None:
        with self.database.write() as connection:
            updated = connection.execute(
                """
                UPDATE jobs
                   SET status = 'running',
                       started_at = COALESCE(started_at, ?),
                       cancel_requested = 0
                 WHERE job_id = ? AND status = 'queued'
                """,
                (_now(), job_id),
            )
            if updated.rowcount != 1:
                return None
            self._append_event(connection, job_id, JobStatus.QUEUED, JobStatus.RUNNING, "claimed")
            row = connection.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        job = _job_from_row(row)
        self._reserved.discard(job_id)
        self._cancels.discard(job_id)
        return job

    def finish(
        self,
        job_id: str,
        status: JobStatus,
        *,
        report: AnalysisReport | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> AnalysisJob:
        if status is JobStatus.SUCCEEDED and report is None:
            raise ValueError("Готовый статус требует отчёта")
        with self.database.write() as connection:
            current_row = connection.execute(
                "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if current_row is None:
                raise KeyError(job_id)
            current = _job_from_row(current_row)
            if current.status in TERMINAL_STATUSES:
                raise ValueError(f"Задание уже завершено: {current.status.value}")
            if report is not None:
                if report.submission_id != current.submission_id:
                    raise ValueError("Отчёт ссылается на другую сдачу")
                connection.execute(
                    """
                    INSERT INTO reports(
                        report_id, job_id, submission_id, content_json,
                        analyzer_id, analyzer_version, config_version, config_hash,
                        model_version, index_version, prompt_version,
                        mlflow_run_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, ?)
                    """,
                    (
                        report.report_id,
                        job_id,
                        report.submission_id,
                        _dumps(report_to_dict(report)),
                        report.analyzer_id,
                        report.analyzer_version,
                        current_row["config_version"],
                        report.config_hash,
                        report.created_at,
                    ),
                )
            stamp = _now()
            connection.execute(
                """
                UPDATE jobs
                   SET status = ?, finished_at = ?, error_code = ?, error_message = ?,
                       started_at = COALESCE(started_at, ?)
                 WHERE job_id = ?
                """,
                (status.value, stamp, error_code, error_message, stamp, job_id),
            )
            self._append_event(connection, job_id, current.status, status, _reason(status))
            row = connection.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        self._reserved.discard(job_id)
        self._cancels.discard(job_id)
        return _job_from_row(row)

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
                    "SELECT job_id FROM jobs WHERE cancel_requested = 1 AND status = 'running'"
                ).fetchall()
            self._cancels.update(row["job_id"] for row in rows)
        pending = tuple(self._cancels)
        self._cancels.clear()
        return pending

    def cancel_pending(self, job_id: str) -> bool:
        with self.database.write() as connection:
            updated = connection.execute(
                """
                UPDATE jobs
                   SET status = 'cancelled', finished_at = ?,
                       error_code = ?, error_message = ?
                 WHERE job_id = ? AND status = 'queued'
                """,
                (
                    _now(),
                    JobErrorCode.CANCELLED.value,
                    "Задание отменено до старта",
                    job_id,
                ),
            )
            if updated.rowcount != 1:
                return False
            self._append_event(
                connection, job_id, JobStatus.QUEUED, JobStatus.CANCELLED, "cancelled in queue"
            )
        self._reserved.discard(job_id)
        return True

    def cancel_all_pending(self) -> int:
        count = 0
        with self.database.read() as connection:
            rows = connection.execute("SELECT job_id FROM jobs WHERE status = 'queued'").fetchall()
        for row in rows:
            if self.cancel_pending(row["job_id"]):
                count += 1
        return count

    # --- чтение ---------------------------------------------------------
    def find(self, job_id: str) -> AnalysisJob | None:
        with self.database.read() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return _job_from_row(row) if row is not None else None

    def get(self, job_id: str) -> AnalysisJob:
        job = self.find(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    def snapshot(self) -> tuple[AnalysisJob, ...]:
        with self.database.read() as connection:
            rows = connection.execute("SELECT * FROM jobs ORDER BY sequence").fetchall()
        return tuple(_job_from_row(row) for row in rows)

    def jobs_for_submission(self, submission_id: str) -> tuple[AnalysisJob, ...]:
        with self.database.read() as connection:
            rows = connection.execute(
                "SELECT * FROM jobs WHERE submission_id = ? ORDER BY sequence",
                (submission_id,),
            ).fetchall()
        return tuple(_job_from_row(row) for row in rows)

    def pending_count(self) -> int:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS count FROM jobs WHERE status = 'queued'"
            ).fetchone()
        return int(row["count"])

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
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT content_json FROM reports WHERE job_id = ?", (job_id,)
            ).fetchone()
        if row is None:
            return None
        return report_from_dict(_loads_mapping(row["content_json"]))

    def report_for_submission(
        self, submission_id: str
    ) -> tuple[tuple[AnalysisReport, Mapping[str, object]], ...]:
        """Отчёты сдачи в порядке попыток вместе с метаданными задания."""
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT r.content_json, r.report_id, r.model_version, r.index_version,
                       r.prompt_version, r.mlflow_run_id, j.analyzer_id, j.attempt_no,
                       j.status, j.config_hash, j.config_version
                  FROM reports r JOIN jobs j ON j.job_id = r.job_id
                 WHERE r.submission_id = ?
                 ORDER BY j.sequence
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
                    "model_version": row["model_version"],
                    "index_version": row["index_version"],
                    "prompt_version": row["prompt_version"],
                    "mlflow_run_id": row["mlflow_run_id"],
                },
            )
            for row in rows
        )

    def events(self, job_id: str) -> tuple[Mapping[str, object], ...]:
        with self.database.read() as connection:
            rows = connection.execute(
                "SELECT * FROM job_events WHERE job_id = ? ORDER BY event_id",
                (job_id,),
            ).fetchall()
        return tuple(
            {
                "from_status": row["from_status"],
                "to_status": row["to_status"],
                "at": row["at"],
                "reason": row["reason"],
            }
            for row in rows
        )

    def outcomes(self) -> tuple[JobOutcome, ...]:
        return tuple(JobOutcome(job=job, report=self.report(job.job_id)) for job in self.snapshot())

    # --- восстановление --------------------------------------------------
    def recover(self) -> RecoveryReport:
        """Закрыть задания, которые не пережили остановку процесса."""
        interrupted: list[str] = []
        cancelled: list[str] = []
        with self.database.read() as connection:
            rows = connection.execute(
                "SELECT job_id, status, cancel_requested FROM jobs "
                "WHERE status IN ('running', 'queued') AND cancel_requested = 1"
            ).fetchall()
        for row in rows:
            self.finish(
                row["job_id"],
                JobStatus.CANCELLED,
                error_code=JobErrorCode.CANCELLED.value,
                error_message="Отмена запрошена до остановки процесса",
            )
            cancelled.append(row["job_id"])
        with self.database.read() as connection:
            rows = connection.execute("SELECT job_id FROM jobs WHERE status = 'running'").fetchall()
        for row in rows:
            self.finish(
                row["job_id"],
                JobStatus.INTERRUPTED,
                error_code=JobErrorCode.INTERRUPTED.value,
                error_message="Процесс остановлен во время выполнения; попытка закрыта",
            )
            interrupted.append(row["job_id"])
        self._reserved.clear()
        self._cancels.clear()
        return RecoveryReport(interrupted=tuple(interrupted), cancelled=tuple(cancelled))

    def close(self) -> None:
        self.database.close()

    # --- служебное -------------------------------------------------------
    _rejected: list[RejectedJob]

    def _append_event(
        self,
        connection: sqlite3.Connection,
        job_id: str,
        from_status: JobStatus | None,
        to_status: JobStatus,
        reason: str | None,
    ) -> None:
        connection.execute(
            """
            INSERT INTO job_events(job_id, from_status, to_status, at, reason)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                job_id,
                from_status.value if from_status is not None else None,
                to_status.value,
                _now(),
                reason,
            ),
        )

    def _request_for(self, job: AnalysisJob) -> JobRequest:
        repository = SqliteSubmissionRepository(self.database)
        submission = repository.get(job.submission_id)
        if submission is None:
            raise KeyError(job.submission_id)
        assignment = repository.assignment(submission.assignment_id)
        if assignment is None:
            raise KeyError(submission.assignment_id)
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT mode, config_version FROM jobs WHERE job_id = ?", (job.job_id,)
            ).fetchone()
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
        batch_id=_row_optional_str(row, "batch_id"),
        batch_size=_row_int(row, "batch_size"),
        started_at=_row_optional_str(row, "started_at"),
        finished_at=_row_optional_str(row, "finished_at"),
        error_code=_row_optional_str(row, "error_code"),
        error_message=_row_optional_str(row, "error_message"),
        idempotency_key=_row_optional_str(row, "idempotency_key"),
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
