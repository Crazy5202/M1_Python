from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from .analysis import AnalysisContext, AnalysisFailure, report_to_dict
from .application import DEFAULT_ANALYZERS, build_application
from .config import AnalysisMode, Settings
from .errors import SubmissionError
from .importer import import_submissions, load_assignments
from .lab2_cli import register_subcommands
from .manifest import build_manifest, write_manifest
from .parser import decode_json, parse_submission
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
    application = build_application()
    selected = tuple(args.analyzer) if args.analyzer else DEFAULT_ANALYZERS

    reports: list[dict[str, object]] = []
    with JSONLSource(Path(args.source)).open() as records:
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
                config_version=args.config_version or settings.config_version_for(mode),
            )
            for report in application.analysis_service.run_all(
                submission.submission_id,
                context,
                selected,
            ):
                reports.append(report_to_dict(report))

    _print_json(reports)
    return 0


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
    analyze_parser.set_defaults(handler=_analyze)

    register_subcommands(subparsers)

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
