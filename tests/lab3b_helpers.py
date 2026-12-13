"""Общие помощники тестов этапа Б: сборка runtime и ожидание состояний."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from school_lab.analysis import (
    AnalysisContext,
    AnalysisFailure,
    AnalysisReport,
    Evidence,
    Finding,
    make_report,
)
from school_lab.application import build_registry
from school_lab.config import Settings
from school_lab.executor import ExecutionConfig
from school_lab.job_manager import JobManager
from school_lab.jobs import JobStatus
from school_lab.lab3_api import Lab3Runtime
from school_lab.lab3_auth import Principal, TokenAuthenticator
from school_lab.models import Assignment, Submission
from school_lab.parser import parse_assignment

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"

STUDENT_TOKEN = "student-token-1"
OTHER_STUDENT_TOKEN = "student-token-2"
TEACHER_TOKEN = "teacher-token-1"
OTHER_TEACHER_TOKEN = "teacher-token-2"

STUDENT_ID = "student-001"
OTHER_STUDENT_ID = "student-002"
ASSIGNMENT_ID = "assignment-01"
OTHER_ASSIGNMENT_ID = "assignment-02"


def default_assignments() -> dict[str, Assignment]:
    raw = json.loads((DATA_DIR / "assignments.json").read_text(encoding="utf-8"))
    return {item["assignment_id"]: parse_assignment(item) for item in raw}  # type: ignore[index]


def default_tokens() -> dict[str, Principal]:
    return {
        STUDENT_TOKEN: Principal(user_id="user-student-1", role="student", student_id=STUDENT_ID),
        OTHER_STUDENT_TOKEN: Principal(
            user_id="user-student-2", role="student", student_id=OTHER_STUDENT_ID
        ),
        TEACHER_TOKEN: Principal(
            user_id="user-teacher-1", role="teacher", assignment_ids=(ASSIGNMENT_ID,)
        ),
        OTHER_TEACHER_TOKEN: Principal(
            user_id="user-teacher-2", role="teacher", assignment_ids=(OTHER_ASSIGNMENT_ID,)
        ),
    }


def make_runtime(
    tmp_path: Path,
    *,
    registry=None,  # type: ignore[no-untyped-def]
    tokens: Mapping[str, Principal] | None = None,
    config: ExecutionConfig | None = None,
    db_name: str = "app.db",
    settings: Settings | None = None,
) -> Lab3Runtime:
    """Runtime с реестром по умолчанию и лимитами по умолчанию."""
    return make_runtime_with_config(
        tmp_path,
        config=config or ExecutionConfig(concurrency_limit=2, queue_limit=16),
        registry=registry or build_registry(),
        tokens=tokens,
        db_name=db_name,
        settings=settings,
    )


def make_runtime_with_config(
    tmp_path: Path,
    *,
    config: ExecutionConfig,
    registry,  # type: ignore[no-untyped-def]
    tokens: Mapping[str, Principal] | None = None,
    db_name: str = "app.db",
    settings: Settings | None = None,
) -> Lab3Runtime:
    """Runtime с явным исполнительным конфигом и реестром."""
    from school_lab.lab3_service import Lab3Service
    from school_lab.sqlite_store import SqliteDatabase, SqliteJobStore, SqliteSubmissionRepository

    database = SqliteDatabase(tmp_path / db_name)
    repository = SqliteSubmissionRepository(database)
    assignments = default_assignments()
    for assignment in assignments.values():
        repository.save_assignment(assignment)
    store = SqliteJobStore(database)
    manager = JobManager(config=config, registry=registry, store=store)
    store.recovery_policy = manager.policy
    service = Lab3Service(
        repository=repository,
        assignments=assignments,
        manager=manager,
        registry=registry,
        settings=settings or Settings(),
        provenance={"model_version": "stub-1", "index_version": "index-1"},
    )
    return Lab3Runtime(
        database=database,
        store=store,
        repository=repository,
        manager=manager,
        service=service,
        authenticator=TokenAuthenticator(dict(tokens or default_tokens())),
    )


def wait_until(
    predicate: Callable[[], bool],
    *,
    timeout: float = 5.0,
    interval: float = 0.005,
    message: str = "условие не выполнено",
) -> None:
    """Ждать состояния по условию, а не по фиксированной паузе."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    if predicate():
        return
    raise AssertionError(message)


def wait_for_status(
    store,  # type: ignore[no-untyped-def]
    job_id: str,
    statuses: Iterable[JobStatus],
    *,
    timeout: float = 5.0,
) -> JobStatus:
    expected = tuple(statuses)
    wait_until(
        lambda: store.find(job_id) is not None and store.find(job_id).status in expected,
        timeout=timeout,
        message=f"задание {job_id} не пришло к {expected}",
    )
    return store.get(job_id).status


async def await_status(
    store,  # type: ignore[no-untyped-def]
    job_id: str,
    statuses: Iterable[JobStatus],
    *,
    timeout: float = 5.0,
) -> JobStatus:
    """Asyncio-версия ожидания: не блокирует event loop раннера."""
    expected = tuple(statuses)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = store.find(job_id)
        if job is not None and job.status in expected:
            return job.status
        await asyncio.sleep(0.005)
    job = store.find(job_id)
    if job is not None and job.status in expected:
        return job.status
    raise AssertionError(f"задание {job_id} не пришло к {expected}")


class GateAnalyzer:
    """Синхронизирует первые `parties` вызовов, дальше работает свободно.

    Даёт детерминированную проверку лимита: три задания одновременно
    встречаются на барьере, а остальные не ждут друг друга.
    """

    analyzer_id = "gate"
    analyzer_version = "1.0"

    def __init__(self, parties: int, timeout: float = 5.0) -> None:
        self.parties = parties
        self.timeout = timeout
        self._condition = threading.Condition()
        self.active = 0
        self.max_active = 0
        self.calls = 0
        self.synced = 0

    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        with self._condition:
            self.active += 1
            self.calls += 1
            self.max_active = max(self.max_active, self.active)
            join_barrier = self.calls <= self.parties
            if join_barrier:
                self._condition.wait_for(lambda: self.calls >= self.parties, timeout=self.timeout)
                self.synced += 1
                self._condition.notify_all()
        try:
            finding = Finding(
                kind="rubric_feedback",
                score=None,
                evidence=(Evidence(submission.submission_id, "code", 1, 1),),
                explanation="Барьерный анализатор.",
            )
            return make_report(
                submission,
                context,
                self.analyzer_id,
                self.analyzer_version,
                (finding,),
            )
        finally:
            with self._condition:
                self.active -= 1
                self._condition.notify_all()


class BlockingAnalyzer:
    """Стоит, пока тест не отпустит событие; для отмены и тайм-аута."""

    analyzer_id = "blocking"
    analyzer_version = "1.0"

    def __init__(self, release: threading.Event | None = None) -> None:
        self.release = release or threading.Event()
        self.started = threading.Event()
        self.calls = 0

    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        self.calls += 1
        self.started.set()
        self.release.wait(timeout=10)
        finding = Finding(
            kind="rubric_feedback",
            score=None,
            evidence=(Evidence(submission.submission_id, "code", 1, 1),),
            explanation="Блокирующий анализатор.",
        )
        return make_report(
            submission,
            context,
            self.analyzer_id,
            self.analyzer_version,
            (finding,),
        )


class FailingAnalyzer:
    """Всегда падает с `AnalysisFailure`; проверяет код ошибки задания."""

    analyzer_id = "failing"
    analyzer_version = "1.0"

    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        raise AnalysisFailure("Управляемый сбой адаптера")


def one_submission_raw(student_id: str = STUDENT_ID) -> dict[str, object]:
    line = (DATA_DIR / "submissions.jsonl").read_text(encoding="utf-8").splitlines()[0]
    payload = json.loads(line)
    payload["student_id"] = student_id
    return payload


def submission_variant(index: int, student_id: str = STUDENT_ID) -> dict[str, object]:
    """Сдача с уникальным `submission_id`: отдельная линия анализа.

    В модели ЛР 4 задание — устойчивая единица работы по линии
    ``(submission_id, analyzer_id, config_hash)``, поэтому несколько заданий
    для одного анализатора требуют разных сдач.
    """
    payload = one_submission_raw(student_id)
    payload["submission_id"] = f"{payload['submission_id']}-{index}"
    payload["code"] = f"# вариант {index}\n" + str(payload["code"])
    return payload


__all__ = [
    "ASSIGNMENT_ID",
    "BlockingAnalyzer",
    "DATA_DIR",
    "FailingAnalyzer",
    "GateAnalyzer",
    "OTHER_ASSIGNMENT_ID",
    "OTHER_STUDENT_ID",
    "OTHER_STUDENT_TOKEN",
    "OTHER_TEACHER_TOKEN",
    "STUDENT_ID",
    "STUDENT_TOKEN",
    "TEACHER_TOKEN",
    "default_assignments",
    "default_tokens",
    "make_runtime",
    "make_runtime_with_config",
    "one_submission_raw",
    "submission_variant",
    "wait_for_status",
    "wait_until",
]
