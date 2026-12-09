from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from .analysis import AnalysisContext, AnalysisReport, AnalysisRunner
from .analyzers import LineCountAnalyzer, TemplateMatchAnalyzer
from .config import AnalysisMode, Settings
from .errors import SubmissionError
from .importer import import_submissions, iter_jsonl, load_assignments
from .manifest import build_manifest, write_manifest
from .parser import decode_json, parse_submission
from .repository import InMemorySubmissionRepository
from .service import SubmissionService


def _print_json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _report_to_dict(report: AnalysisReport) -> dict[str, object]:
    return {
        "submission_id": report.submission_id,
        "analyzer": report.analyzer,
        "findings": list(report.findings),
        "metrics": dict(report.metrics),
    }


def _accept(args: argparse.Namespace) -> int:
    path = Path(args.input)
    raw = decode_json(path.read_text(encoding="utf-8"))
    service = SubmissionService(InMemorySubmissionRepository())
    acceptance = service.accept(raw)
    _print_json(asdict(acceptance))
    return 0


def _import(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    processing_version = args.processing_version or settings.processing_version
    source = Path(args.source)
    service = SubmissionService(InMemorySubmissionRepository())
    result = import_submissions(source, service)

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
            "issues": [issue.to_dict() for issue in result.issues],
            "manifest": manifest_path,
        }
    )
    return 0


def _analyze(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    mode = AnalysisMode(args.mode) if args.mode else settings.mode
    assignments = load_assignments(Path(args.assignment))
    runner = AnalysisRunner([LineCountAnalyzer(), TemplateMatchAnalyzer()])

    reports: list[dict[str, object]] = []
    for _, line in iter_jsonl(Path(args.source)):
        submission = parse_submission(decode_json(line))
        assignment = assignments.get(submission.assignment_id)
        if assignment is None:
            raise SubmissionError(
                "schema_error",
                "assignment_id",
                "Задание не найдено",
            )
        context = AnalysisContext(
            assignment=assignment,
            mode=mode,
        )
        for report in runner.analyze(submission, context):
            reports.append(_report_to_dict(report))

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
        help="Запустить базовые анализаторы",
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
    analyze_parser.set_defaults(handler=_analyze)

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
