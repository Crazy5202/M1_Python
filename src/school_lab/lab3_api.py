"""HTTP-интерфейс этапа Б: минимальный набор маршрутов и контроль доступа.

Маршруты (по `docs/lab_3_b_api.md`):

* ``POST /submissions`` — принять сдачу;
* ``POST /submissions/{id}/analysis`` — поставить анализ (идемпотентно);
* ``GET /jobs/{id}`` — состояние задания и журнал переходов;
* ``GET /submissions/{id}/reports`` — все отчёты сдачи;
* ``POST /jobs/{id}/cancel`` — отменить задание;
* ``GET /stats`` — сводка по заданиям (только преподаватель);
* ``GET /health`` — живость без авторизации.

Недоступный объект неотличим от несуществующего: и то и другое — 404.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from .analysis import AnalysisContext
from .config import Settings
from .job_manager import JobManager
from .lab3_auth import Forbidden, Principal, TokenAuthenticator, Unauthenticated
from .lab3_service import AnalysisLaunch, ApiError, Lab3Service
from .models import Assignment
from .registry import AnalyzerRegistry
from .sqlite_store import (
    SCHEMA_VERSION,
    SqliteDatabase,
    SqliteJobStore,
    SqliteSubmissionRepository,
)

FORBIDDEN_RESPONSE_KEYS = frozenset({"token", "secret", "api_key", "password", "env"})


class AnalysisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    analyzer_id: str


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: str
    rationale: str = ""
    student_feedback: str = ""


@dataclass(slots=True)
class Lab3Runtime:
    """Собранные зависимости приложения; удобно подменять в тестах."""

    database: SqliteDatabase
    store: SqliteJobStore
    repository: SqliteSubmissionRepository
    manager: JobManager
    service: Lab3Service
    authenticator: TokenAuthenticator


def build_runtime(
    *,
    db_path: str,
    assignments: Mapping[str, Assignment],
    registry: AnalyzerRegistry,
    authenticator: TokenAuthenticator,
    settings: Settings | None = None,
    manager: JobManager | None = None,
    provenance: dict[str, object] | None = None,
) -> Lab3Runtime:
    """Собрать SQLite-хранилище, менеджер и сервис для одного процесса."""
    from .executor import ExecutionConfig

    database = SqliteDatabase(db_path)
    repository = SqliteSubmissionRepository(database)
    for assignment in assignments.values():
        repository.save_assignment(assignment)
    store = SqliteJobStore(database)
    manager = manager or JobManager(
        config=ExecutionConfig(),
        registry=registry,
        store=store,
    )
    if isinstance(store, SqliteJobStore):
        store.recovery_policy = manager.policy
    service_settings = settings or Settings()
    service = Lab3Service(
        repository=repository,
        assignments=dict(assignments),
        manager=manager,
        registry=registry,
        settings=service_settings,
        provenance=provenance or {},
    )
    return Lab3Runtime(
        database=database,
        store=store,
        repository=repository,
        manager=manager,
        service=service,
        authenticator=authenticator,
    )


def _principal(runtime: Lab3Runtime, request: Request) -> Principal:
    try:
        return runtime.authenticator.authenticate(request.headers.get("authorization"))
    except Unauthenticated as exc:
        raise ApiError(401, "unauthenticated", "authorization", exc.message) from exc


async def _body(request: Request) -> object:
    try:
        return await request.json()
    except ValueError as exc:
        raise ApiError(422, "invalid_json", "body", "Ожидается JSON-объект") from exc


def _error(exc: ApiError) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else None
    return JSONResponse(exc.to_dict(), status_code=exc.status, headers=headers)


def create_app(runtime: Lab3Runtime) -> FastAPI:
    """Собрать FastAPI-приложение над готовым runtime.

    В `lifespan` выполняется восстановление незавершённых заданий и
    запускается фоновый цикл менеджера; при остановке он отменяется, а
    соединение с БД закрывается.
    """

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        runtime.store.recover()
        runner = asyncio.create_task(runtime.manager.run_forever())
        try:
            yield
        finally:
            runner.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await runner
            await runtime.manager.ashutdown()
            runtime.store.close()

    app = FastAPI(title="school-lab lab3", version="1.0", lifespan=lifespan)

    @app.exception_handler(ApiError)
    async def _api_error_handler(_: Request, exc: ApiError) -> JSONResponse:
        return _error(exc)

    @app.exception_handler(Forbidden)
    async def _forbidden_handler(_: Request, exc: Forbidden) -> JSONResponse:
        return _error(ApiError(403, "forbidden", "access", exc.message))

    @app.get("/health")
    async def health() -> dict[str, object]:
        return {"status": "ok", "schema_version": SCHEMA_VERSION}

    @app.get("/stats")
    async def stats(request: Request) -> dict[str, object]:
        principal = _principal(runtime, request)
        if not principal.is_teacher:
            raise ApiError(403, "forbidden", "access", "Сводка доступна преподавателю")
        return runtime.service.stats()

    @app.post("/submissions")
    async def post_submission(request: Request) -> JSONResponse:
        principal = _principal(runtime, request)
        raw = await _body(request)
        status, payload = runtime.service.accept(raw, principal)
        return JSONResponse(payload, status_code=status)

    @app.post("/submissions/{submission_id}/analysis")
    async def post_analysis(
        submission_id: str,
        request: Request,
    ) -> JSONResponse:
        principal = _principal(runtime, request)
        body: dict[str, object] = {}
        if await request.body():
            raw = await _body(request)
            if not isinstance(raw, dict):
                raise ApiError(422, "schema_error", "body", "Ожидается JSON-объект")
            body = raw
        analyzer_raw = body.get("analyzer_id")
        analyzer_id = analyzer_raw if isinstance(analyzer_raw, str) else None
        key = request.headers.get("idempotency-key")
        if key is None:
            raw_key = body.get("idempotency_key")
            key = raw_key if isinstance(raw_key, str) else None
        launch: AnalysisLaunch = runtime.service.start_analysis(
            submission_id,
            analyzer_id=analyzer_id,
            idempotency_key=key,
            principal=principal,
            correlation_id=request.headers.get("x-correlation-id"),
        )
        return JSONResponse(launch.to_dict(), status_code=launch.status)

    @app.get("/jobs/{job_id}")
    async def get_job(job_id: str, request: Request) -> dict[str, object]:
        principal = _principal(runtime, request)
        return runtime.service.job_view(job_id, principal)

    @app.get("/submissions/{submission_id}/reports")
    async def get_reports(submission_id: str, request: Request) -> dict[str, object]:
        principal = _principal(runtime, request)
        return runtime.service.report_view(submission_id, principal)

    @app.post("/jobs/{job_id}/cancel")
    async def post_cancel(job_id: str, request: Request) -> dict[str, object]:
        principal = _principal(runtime, request)
        return runtime.service.cancel(job_id, principal)

    @app.post("/reports/{report_id}/decisions")
    async def post_decision(report_id: str, request: Request) -> JSONResponse:
        principal = _principal(runtime, request)
        raw = await _body(request)
        if not isinstance(raw, dict):
            raise ApiError(422, "schema_error", "body", "Ожидается JSON-объект")
        extra = set(raw) - {"outcome", "rationale", "student_feedback"}
        if extra:
            raise ApiError(422, "schema_error", sorted(extra)[0], "Неизвестное поле решения")
        outcome = raw.get("outcome")
        if not isinstance(outcome, str):
            raise ApiError(422, "invalid_decision", "outcome", "Поле outcome обязательно")
        rationale = raw.get("rationale", "")
        student_feedback = raw.get("student_feedback", "")
        decision = runtime.service.decide(
            report_id,
            outcome=outcome,
            rationale=rationale,
            student_feedback=student_feedback,
            principal=principal,
        )
        return JSONResponse(decision.to_dict(), status_code=201)

    @app.get("/reports/{report_id}/decisions")
    async def get_decisions(report_id: str, request: Request) -> dict[str, object]:
        principal = _principal(runtime, request)
        return runtime.service.decisions(report_id, principal)

    return app


def build_context(
    assignment: Assignment,
    settings: Settings,
) -> AnalysisContext:
    """Контекст анализа для сервиса; вынесен для тестов и CLI."""
    return AnalysisContext(
        assignment=assignment,
        mode=settings.mode,
        config_version=settings.config_version(),
    )


__all__ = [
    "FORBIDDEN_RESPONSE_KEYS",
    "AnalysisRequest",
    "DecisionRequest",
    "Lab3Runtime",
    "build_context",
    "build_runtime",
    "create_app",
]
