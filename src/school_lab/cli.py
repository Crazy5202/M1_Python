from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import AsyncIterator, Sequence
from dataclasses import asdict
from pathlib import Path

from .ai import BatchConfig, LimitedModelAdapter, LocalModelStub
from .analysis import AnalysisContext, AnalysisFailure, report_to_dict
from .application import DEFAULT_ANALYZERS, Application, build_application
from .config import AnalysisMode, Settings
from .errors import SchemaVersionError, SubmissionError
from .executor import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_CONCURRENCY,
    DEFAULT_QUEUE_LIMIT,
    DEFAULT_TIMEOUT_S,
    ExecutionConfig,
)
from .importer import import_submissions, load_assignments
from .job_manager import JobManager
from .jobs import JobError, JobStatus
from .lab2_cli import register_subcommands
from .manifest import build_manifest, write_manifest
from .models import Assignment, Submission
from .observability import configure_logging
from .parser import decode_json, parse_submission
from .retry import (
    DEFAULT_BACKOFF_FACTOR,
    DEFAULT_BASE_DELAY_S,
    DEFAULT_JITTER_RATIO,
    DEFAULT_MAX_ATTEMPTS,
    DEFAULT_MAX_DELAY_S,
)
from .sources import JSONLSource


def _print_json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _accept(args: argparse.Namespace) -> int:
    path = Path(args.input)
    raw = decode_json(path.read_text(encoding="utf-8"))
    application = build_application()
    acceptance = application.submission_service.accept(raw)
    _print_json(asdict(acceptance))
    return 0


def _import(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    processing_version = args.processing_version or settings.processing_version
    source = Path(args.source)
    application = build_application()
    result = import_submissions(source, application.submission_service)

    manifest_path = None
    if args.manifest:
        manifest = build_manifest(
            ((item.source_line, item.submission) for item in result.accepted),
            processing_version=processing_version,
            source=str(source),
        )
        path = Path(args.manifest)
        write_manifest(path, manifest)
        manifest_path = str(path)

    _print_json(
        {
            "accepted": result.accepted_count,
            "duplicates": result.duplicate_count,
            "issues": [issue.to_dict() for issue in result.issues],
            "manifest": manifest_path,
        }
    )
    return 0


def _analyze(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    mode = AnalysisMode(args.mode) if args.mode else settings.mode
    assignment_map = load_assignments(Path(args.assignment))
    selected = tuple(args.analyzer) if args.analyzer else DEFAULT_ANALYZERS
    adapter = LimitedModelAdapter(
        LocalModelStub(),
        batch=BatchConfig(
            batch_size=args.batch_size,
            model_concurrency_limit=args.model_concurrency,
        ),
    )
    application = build_application(adapter, settings=settings)

    if args.log_file:
        configure_logging(log_file=args.log_file)

    config = ExecutionConfig(
        executor=args.executor,
        concurrency_limit=args.concurrency,
        queue_limit=args.queue_limit,
        timeout_s=args.timeout,
        batch_size=args.batch_size,
        model_concurrency_limit=args.model_concurrency,
        fail_fast=args.fail_fast,
        max_attempts=args.max_attempts,
        backoff_base_s=args.backoff_base,
        backoff_factor=args.backoff_factor,
        backoff_max_s=args.backoff_max,
        jitter_ratio=args.jitter,
        retry_seed=args.retry_seed,
        retry_job_timeout=args.retry_job_timeout,
        retry_internal_error=args.retry_internal_error,
        retry_interrupted=args.retry_interrupted,
    )

    manager = JobManager(
        config=config,
        registry=application.registry,
        correlation_id=args.correlation_id,
    )
    jobs = _iter_jobs(
        Path(args.source),
        application,
        assignment_map,
        mode=mode,
        config_version=args.config_version or settings.config_version_for(mode),
        selected=selected,
    )
    return asyncio.run(_analyze_jobs(manager, jobs, show_jobs=args.show_jobs))


async def _iter_jobs(
    source: Path,
    application: Application,
    assignment_map: dict[str, Assignment],
    *,
    mode: AnalysisMode,
    config_version: str,
    selected: Sequence[str],
) -> AsyncIterator[tuple[Submission, AnalysisContext, str]]:
    """Ленивый источник заданий: сдача принимается по мере обработки."""
    with JSONLSource(source).open() as records:
        for record in records:
            if record.error is not None:
                raise record.error
            submission = parse_submission(record.raw)
            application.submission_service.accept_submission(submission)
            assignment = assignment_map.get(submission.assignment_id)
            if assignment is None:
                raise SubmissionError(
                    "schema_error",
                    "assignment_id",
                    "Задание не найдено",
                )
            context = AnalysisContext(
                assignment=assignment,
                mode=mode,
                config_version=config_version,
            )
            for analyzer_id in selected:
                yield submission, context, analyzer_id


async def _analyze_jobs(
    manager: JobManager,
    jobs: AsyncIterator[tuple[Submission, AnalysisContext, str]],
    *,
    show_jobs: bool,
) -> int:
    try:
        outcomes = await manager.run_stream(jobs)
    finally:
        await manager.ashutdown()

    reports = [report_to_dict(outcome.report) for outcome in outcomes if outcome.report]
    rejected = [item.to_dict() for item in manager.rejected()]
    if show_jobs:
        _print_json(
            {
                "reports": reports,
                "jobs": [outcome.job.to_dict() for outcome in outcomes],
                "attempts": [
                    attempt.to_dict() for outcome in outcomes for attempt in outcome.attempts
                ],
                "rejected": rejected,
                "counts": manager.counts(),
                "summary": manager.summary(),
                "execution_config": manager.config.to_dict(),
                "execution_config_hash": manager.config.config_hash(),
                "max_in_flight": manager.max_in_flight,
            }
        )
    else:
        _print_json(reports)

    failures = any(outcome.job.status is not JobStatus.SUCCEEDED for outcome in outcomes)
    return 1 if failures or rejected else 0


def _init_db(args: argparse.Namespace) -> int:
    """Создать схему и загрузить сдачи/задания в SQLite (идемпотентно)."""
    from .sqlite_store import SqliteDatabase, SqliteSubmissionRepository

    db_path = Path(args.db)
    if args.reset and db_path.exists():
        db_path.unlink()
    database = SqliteDatabase(db_path)
    repository = SqliteSubmissionRepository(database)
    accepted = duplicates = 0
    for assignment in _load_assignments(Path(args.assignments)):
        repository.save_assignment(assignment)
    for submission in _load_submissions(Path(args.source)):
        existing = repository.get(submission.submission_id)
        if existing is not None:
            duplicates += 1
            continue
        repository.add(submission)
        accepted += 1
    database.close()
    _print_json(
        {
            "db": str(args.db),
            "accepted": accepted,
            "duplicates": duplicates,
        }
    )
    return 0


def _load_assignments(path: Path) -> list[Assignment]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Файл заданий должен содержать массив")
    from .parser import parse_assignment

    return [parse_assignment(item) for item in raw]


def _load_submissions(path: Path) -> list[Submission]:
    result: list[Submission] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        result.append(parse_submission(decode_json(line)))
    return result


def _summary(args: argparse.Namespace) -> int:
    """Сводка по заданиям: статусы, время обработки, число повторов."""
    from .sqlite_store import SqliteDatabase, SqliteJobStore

    database = SqliteDatabase(args.db)
    store = SqliteJobStore(database)
    try:
        summary = store.summary()
    finally:
        store.close()
    correlation_id = args.correlation_id
    if correlation_id:
        summary["correlation_id"] = correlation_id
    _print_json(summary)
    return 0


def _recover(args: argparse.Namespace) -> int:
    """Восстановить незавершённые попытки в SQLite после остановки процесса."""
    from .sqlite_store import SqliteDatabase, SqliteJobStore

    config = ExecutionConfig(
        max_attempts=args.max_attempts,
        backoff_base_s=args.backoff_base,
        backoff_factor=args.backoff_factor,
        backoff_max_s=args.backoff_max,
        jitter_ratio=args.jitter,
        retry_seed=args.retry_seed,
        retry_job_timeout=args.retry_job_timeout,
        retry_internal_error=args.retry_internal_error,
        retry_interrupted=args.retry_interrupted,
    )
    database = SqliteDatabase(args.db)
    store = SqliteJobStore(database)
    try:
        report = store.recover(config.retry_policy())
    finally:
        store.close()
    _print_json(report.to_dict())
    return 0


def _add_user(args: argparse.Namespace) -> int:
    """Выпустить непрозрачный токен и записать его в локальный конфиг."""
    from .lab3_auth import Principal, issue_token, load_tokens, write_auth_config

    assignment_ids = tuple(args.assignment or ())
    principal = Principal(
        user_id=args.user_id,
        role=args.role,
        student_id=args.student_id,
        assignment_ids=assignment_ids,
    )
    config = Path(args.auth_config)
    tokens = load_tokens(config) if config.exists() else {}
    token = issue_token()
    tokens[token] = principal
    write_auth_config(config, tokens.items())
    # Токен выводится один раз в stdout; в БД и логи он не попадает.
    _print_json(
        {
            "user_id": principal.user_id,
            "role": principal.role,
            "token": token,
            "auth_config": str(config),
        }
    )
    return 0


def _decide(args: argparse.Namespace) -> int:
    """Ядро-сценарий: преподаватель сохраняет решение по отчёту."""
    from .decisions import InvalidDecision, new_decision
    from .sqlite_store import SqliteDatabase, SqliteJobStore

    assignments = {item.assignment_id: item for item in _load_assignments(Path(args.assignments))}
    database = SqliteDatabase(args.db)
    store = SqliteJobStore(database)
    try:
        meta = store.report_meta(args.report_id)
        if meta is None:
            raise ValueError(f"Отчёт не найден: {args.report_id}")
        meta = dict(meta)
        submission = _repository_submission(database, str(meta["submission_id"]))
        assignment = assignments.get(submission.assignment_id)
        if assignment is None:
            raise ValueError(f"Задание не найдено: {submission.assignment_id}")
        if not args.teacher_id.strip():
            raise ValueError("teacher_id обязателен")
        try:
            decision = new_decision(
                report_id=args.report_id,
                teacher_id=args.teacher_id,
                outcome=args.outcome,
                rationale=args.rationale or "",
                student_feedback=args.student_feedback or "",
            )
        except InvalidDecision as exc:
            raise ValueError(f"{exc.field}: {exc.message}") from exc
        store.save_decision(decision)
        result = decision.to_dict()
    finally:
        store.close()
    _print_json(result)
    return 0


def _decisions(args: argparse.Namespace) -> int:
    """История решений по отчёту или по всей сдаче."""
    from .sqlite_store import SqliteDatabase, SqliteJobStore

    database = SqliteDatabase(args.db)
    store = SqliteJobStore(database)
    try:
        if args.report_id:
            items = store.decisions_for_report(args.report_id)
        elif args.submission_id:
            items = store.decisions_for_submission(args.submission_id)
        else:
            raise ValueError("Укажите --report-id или --submission-id")
        payload: dict[str, object] = {
            "report_id": args.report_id,
            "submission_id": args.submission_id,
            "decisions": [decision.to_dict() for decision in items],
        }
    finally:
        store.close()
    _print_json(payload)
    return 0


def _repository_submission(database, submission_id: str):  # type: ignore[no-untyped-def]
    from .sqlite_store import SqliteSubmissionRepository

    submission = SqliteSubmissionRepository(database).get(submission_id)
    if submission is None:
        raise ValueError(f"Сдача не найдена: {submission_id}")
    return submission


def _serve(args: argparse.Namespace) -> int:
    """Запустить HTTP API; uvicorn импортируется лениво как extra-зависимость."""
    try:
        import uvicorn
    except ImportError as exc:
        raise ValueError("Установите extra-группу api: uv sync --extra api") from exc

    app = _build_app(args)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def _build_app(args: argparse.Namespace):  # type: ignore[no-untyped-def]
    from .application import build_registry_with_limits
    from .config import Settings
    from .lab3_api import build_runtime, create_app
    from .lab3_auth import TokenAuthenticator

    settings = Settings.from_env()
    assignments = {item.assignment_id: item for item in _load_assignments(Path(args.assignments))}
    registry = build_registry_with_limits(
        model_concurrency_limit=args.concurrency,
        batch_size=args.batch_size,
        settings=settings,
    )
    authenticator = TokenAuthenticator.from_file(args.auth_config)
    runtime = build_runtime(
        db_path=args.db,
        assignments=assignments,
        registry=registry,
        authenticator=authenticator,
        settings=settings,
        provenance={"mode": settings.mode.value},
    )
    return create_app(runtime)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="school-lab")
    subparsers = parser.add_subparsers(
        dest="command",
        required=True,
    )

    accept_parser = subparsers.add_parser(
        "accept",
        help="Принять одну сдачу из JSON-файла",
    )
    accept_parser.add_argument(
        "--input",
        required=True,
        help="Путь к JSON-файлу со сдачей",
    )
    accept_parser.set_defaults(handler=_accept)

    import_parser = subparsers.add_parser(
        "import",
        help="Импортировать JSONL-корпус сдач",
    )
    import_parser.add_argument(
        "--source",
        default="data/submissions.jsonl",
        help="Путь к JSONL-файлу",
    )
    import_parser.add_argument(
        "--manifest",
        default=None,
        help="Путь для записи manifest.json",
    )
    import_parser.add_argument(
        "--processing-version",
        default=None,
        help="Версия обработки для manifest",
    )
    import_parser.set_defaults(handler=_import)

    analyze_parser = subparsers.add_parser(
        "analyze",
        help="Запустить анализаторы через реестр",
    )
    analyze_parser.add_argument(
        "--source",
        default="data/submissions.jsonl",
        help="Путь к JSONL-файлу",
    )
    analyze_parser.add_argument(
        "--assignment",
        default="data/assignments.json",
        help="Путь к JSON-файлу заданий",
    )
    analyze_parser.add_argument(
        "--mode",
        choices=[mode.value for mode in AnalysisMode],
        default=None,
        help="Режим анализа",
    )
    analyze_parser.add_argument(
        "--config-version",
        default=None,
        help="Версия конфигурации анализа",
    )
    analyze_parser.add_argument(
        "--analyzer",
        action="append",
        default=None,
        help="Имя анализатора из реестра; можно указать несколько раз",
    )
    analyze_parser.add_argument(
        "--executor",
        choices=["thread", "process"],
        default="thread",
        help="Исполнитель синхронных анализаторов",
    )
    analyze_parser.add_argument(
        "--concurrency",
        type=int,
        default=DEFAULT_CONCURRENCY,
        help="Лимит одновременно работающих анализаторов",
    )
    analyze_parser.add_argument(
        "--queue-limit",
        type=int,
        default=DEFAULT_QUEUE_LIMIT,
        help="Максимальный размер очереди заданий",
    )
    analyze_parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_S,
        help="Тайм-аут задания в секундах",
    )
    analyze_parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help="Размер пакета заданий модельного адаптера",
    )
    analyze_parser.add_argument(
        "--model-concurrency",
        type=int,
        default=DEFAULT_CONCURRENCY,
        help="Лимит конкурентных обращений к модельному адаптеру",
    )
    analyze_parser.add_argument(
        "--fail-fast",
        action="store_true",
        help="Остановиться на первой ошибке вместо сбора всех результатов",
    )
    analyze_parser.add_argument(
        "--show-jobs",
        action="store_true",
        help="Добавить к отчётам сводку заданий и параметров исполнения",
    )
    analyze_parser.add_argument(
        "--max-attempts",
        type=int,
        default=DEFAULT_MAX_ATTEMPTS,
        help="Максимальное число попыток для временных ошибок",
    )
    analyze_parser.add_argument(
        "--backoff-base",
        type=float,
        default=DEFAULT_BASE_DELAY_S,
        help="Базовая задержка перед повтором, секунды",
    )
    analyze_parser.add_argument(
        "--backoff-factor",
        type=float,
        default=DEFAULT_BACKOFF_FACTOR,
        help="Множитель экспоненциального backoff",
    )
    analyze_parser.add_argument(
        "--backoff-max",
        type=float,
        default=DEFAULT_MAX_DELAY_S,
        help="Максимальная задержка перед повтором, секунды",
    )
    analyze_parser.add_argument(
        "--jitter",
        type=float,
        default=DEFAULT_JITTER_RATIO,
        help="Доля jitter в задержке (0 — без jitter)",
    )
    analyze_parser.add_argument(
        "--retry-seed",
        type=int,
        default=None,
        help="Зерно генератора jitter для воспроизводимых прогонов",
    )
    analyze_parser.add_argument(
        "--retry-job-timeout",
        action="store_true",
        help="Повторять задания, завершившиеся тайм-аутом",
    )
    analyze_parser.add_argument(
        "--retry-internal-error",
        action="store_true",
        help="Повторять задания с внутренней ошибкой",
    )
    analyze_parser.add_argument(
        "--retry-interrupted",
        action="store_true",
        help="При восстановлении повторять прерванные попытки",
    )
    analyze_parser.add_argument(
        "--correlation-id",
        default=None,
        help="Идентификатор корреляции для структурированных журналов",
    )
    analyze_parser.add_argument(
        "--log-file",
        default=None,
        help="Путь к JSON-журналу заданий",
    )
    analyze_parser.set_defaults(handler=_analyze)

    register_subcommands(subparsers)

    init_db_parser = subparsers.add_parser(
        "init-db",
        help="Создать SQLite-схему и загрузить сдачи и задания",
    )
    init_db_parser.add_argument("--db", default="data/lab3/app.db", help="Путь к файлу SQLite")
    init_db_parser.add_argument(
        "--source", default="data/submissions.jsonl", help="JSONL со сдачами"
    )
    init_db_parser.add_argument(
        "--assignments", default="data/assignments.json", help="JSON с заданиями"
    )
    init_db_parser.add_argument(
        "--reset",
        action="store_true",
        help="Удалить существующий файл БД перед созданием схемы v3",
    )
    init_db_parser.set_defaults(handler=_init_db)

    summary_parser = subparsers.add_parser(
        "summary",
        help="Показать сводку по заданиям из SQLite",
    )
    summary_parser.add_argument("--db", default="data/lab3/app.db", help="Путь к файлу SQLite")
    summary_parser.add_argument("--correlation-id", default=None)
    summary_parser.set_defaults(handler=_summary)

    recover_parser = subparsers.add_parser(
        "recover",
        help="Восстановить незавершённые попытки в SQLite после остановки",
    )
    recover_parser.add_argument("--db", default="data/lab3/app.db", help="Путь к файлу SQLite")
    recover_parser.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    recover_parser.add_argument("--backoff-base", type=float, default=DEFAULT_BASE_DELAY_S)
    recover_parser.add_argument("--backoff-factor", type=float, default=DEFAULT_BACKOFF_FACTOR)
    recover_parser.add_argument("--backoff-max", type=float, default=DEFAULT_MAX_DELAY_S)
    recover_parser.add_argument("--jitter", type=float, default=DEFAULT_JITTER_RATIO)
    recover_parser.add_argument("--retry-seed", type=int, default=None)
    recover_parser.add_argument("--retry-job-timeout", action="store_true")
    recover_parser.add_argument("--retry-internal-error", action="store_true")
    recover_parser.add_argument("--retry-interrupted", action="store_true")
    recover_parser.set_defaults(handler=_recover)

    add_user_parser = subparsers.add_parser(
        "add-user",
        help="Выпустить токен и записать его в локальный auth-конфиг",
    )
    add_user_parser.add_argument("--role", choices=["student", "teacher"], required=True)
    add_user_parser.add_argument("--user-id", required=True, help="Идентификатор пользователя")
    add_user_parser.add_argument("--student-id", default=None, help="student_id для роли student")
    add_user_parser.add_argument(
        "--assignment",
        action="append",
        default=None,
        help="assignment_id для роли teacher; можно указать несколько раз",
    )
    add_user_parser.add_argument(
        "--auth-config",
        default="data/lab3/auth.json",
        help="Путь к локальному конфигу токенов",
    )
    add_user_parser.set_defaults(handler=_add_user)

    decide_parser = subparsers.add_parser(
        "decide",
        help="Сохранить решение преподавателя по отчёту (ядро-сценарий ЛР 4)",
    )
    decide_parser.add_argument("--db", default="data/lab3/app.db", help="Путь к SQLite")
    decide_parser.add_argument(
        "--assignments", default="data/assignments.json", help="JSON с заданиями"
    )
    decide_parser.add_argument("--report-id", required=True)
    decide_parser.add_argument("--teacher-id", required=True)
    decide_parser.add_argument(
        "--outcome",
        required=True,
        choices=["no_issue", "needs_clarification", "policy_violation"],
    )
    decide_parser.add_argument("--rationale", default="", help="Внутреннее обоснование")
    decide_parser.add_argument(
        "--student-feedback", default="", help="Публичная обратная связь студенту"
    )
    decide_parser.set_defaults(handler=_decide)

    decisions_parser = subparsers.add_parser(
        "decisions",
        help="Показать историю решений преподавателя",
    )
    decisions_parser.add_argument("--db", default="data/lab3/app.db", help="Путь к SQLite")
    decisions_parser.add_argument("--report-id", default=None)
    decisions_parser.add_argument("--submission-id", default=None)
    decisions_parser.set_defaults(handler=_decisions)

    serve_parser = subparsers.add_parser("serve", help="Запустить HTTP API этапа Б")
    serve_parser.add_argument("--db", default="data/lab3/app.db", help="Путь к SQLite")
    serve_parser.add_argument(
        "--assignments", default="data/assignments.json", help="JSON с заданиями"
    )
    serve_parser.add_argument(
        "--auth-config", default="data/lab3/auth.json", help="Локальный конфиг токенов"
    )
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8000)
    serve_parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)
    serve_parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    serve_parser.set_defaults(handler=_serve)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        handler = args.handler
        if not callable(handler):
            raise TypeError("Не задан обработчик команды")
        result = handler(args)
        if not isinstance(result, int):
            raise TypeError("Обработчик команды должен вернуть int")
        return result
    except SubmissionError as exc:
        print(
            json.dumps(exc.to_dict(), ensure_ascii=False),
            file=sys.stderr,
        )
        return 1
    except AnalysisFailure as exc:
        print(
            json.dumps(
                {
                    "code": "analysis_error",
                    "field": "analysis",
                    "message": str(exc),
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    except JobError as exc:
        print(
            json.dumps(
                {
                    "code": exc.code.value,
                    "field": "job",
                    "message": exc.message,
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    except SchemaVersionError as exc:
        print(
            json.dumps(
                {
                    "code": "schema_version",
                    "field": "db",
                    "message": str(exc),
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    except (ValueError, OSError) as exc:
        print(
            json.dumps(
                {
                    "code": "cli_error",
                    "field": "cli",
                    "message": str(exc),
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
