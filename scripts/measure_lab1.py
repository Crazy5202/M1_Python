#!/usr/bin/env python3
"""Измерения ЛР 1: сводные показатели корпуса и время основных сценариев.

Запуск из корня проекта:

    uv run python scripts/measure_lab1.py

Скрипт не изменяет данные: manifest не записывается, репозиторий in-memory.
"""

from __future__ import annotations

import json
import platform
import statistics
import sys
import time
from collections.abc import Callable
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from school_lab.analysis import AnalysisContext
from school_lab.application import DEFAULT_ANALYZERS, build_application
from school_lab.cli import main as cli_main
from school_lab.config import AnalysisMode
from school_lab.hashing import submission_hash
from school_lab.importer import import_source, load_assignments
from school_lab.parser import decode_json, parse_submission
from school_lab.repository import InMemorySubmissionRepository
from school_lab.service import SubmissionService
from school_lab.sources import InMemorySource, JSONLSource

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
SUBMISSIONS = DATA / "submissions.jsonl"
ASSIGNMENTS = DATA / "assignments.json"


def load_corpus() -> list[dict[str, object]]:
    return [
        json.loads(line)
        for line in SUBMISSIONS.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def measure(operation: Callable[[], object], repeat: int) -> dict[str, float | int]:
    operation()  # прогрев
    samples: list[float] = []
    for _ in range(repeat):
        started = time.perf_counter()
        operation()
        samples.append((time.perf_counter() - started) * 1000)
    ordered = sorted(samples)
    p95_index = min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))
    return {
        "repeat": repeat,
        "min_ms": round(ordered[0], 4),
        "median_ms": round(statistics.median(ordered), 4),
        "mean_ms": round(statistics.fmean(ordered), 4),
        "p95_ms": round(ordered[p95_index], 4),
        "max_ms": round(ordered[-1], 4),
    }


def collect_metrics() -> dict[str, object]:
    corpus = load_corpus()
    assignments = load_assignments(ASSIGNMENTS)
    app = build_application()

    first = import_source(InMemorySource(corpus), app.submission_service)
    second = import_source(InMemorySource(corpus), app.submission_service)

    reports = []
    evidence_count = 0
    kinds: set[str] = set()
    for imported in first.accepted:
        context = AnalysisContext(assignment=assignments[imported.submission.assignment_id])
        for report in app.analysis_service.run_all(
            imported.submission.submission_id,
            context,
            DEFAULT_ANALYZERS,
        ):
            reports.append(report)
            for finding in report.findings:
                kinds.add(finding.kind)
                evidence_count += len(finding.evidence)

    first_submission = first.accepted[0].submission
    assignment = assignments[first_submission.assignment_id]
    ml_context = AnalysisContext(
        assignment=assignment,
        mode=AnalysisMode.ML,
        config_version="features-1",
    )
    llm_context = AnalysisContext(
        assignment=assignment,
        mode=AnalysisMode.LLM,
        config_version="prompt-1",
    )

    return {
        "corpus_submissions": len(corpus),
        "first_accepted": first.accepted_count,
        "first_issues": first.issue_count,
        "second_duplicates": second.duplicate_count,
        "second_accepted": second.accepted_count,
        "reports_length_template": len(reports),
        "evidence_in_reports": evidence_count,
        "finding_kinds": sorted(kinds),
        "config_hash_ml": ml_context.config_hash(),
        "config_hash_llm": llm_context.config_hash(),
        "content_hash_first": submission_hash(first_submission),
    }


def run_benchmarks() -> list[dict[str, object]]:
    corpus = load_corpus()
    line = SUBMISSIONS.read_text(encoding="utf-8").splitlines()[0]
    raw = decode_json(line)
    submission = parse_submission(raw)
    assignments = load_assignments(ASSIGNMENTS)

    app = build_application()
    imported = import_source(InMemorySource(corpus), app.submission_service)

    def decode_one() -> object:
        return decode_json(line)

    def parse_one() -> object:
        return parse_submission(raw)

    def hash_one() -> object:
        return submission_hash(submission)

    def accept_one() -> object:
        service = SubmissionService(InMemorySubmissionRepository())
        return service.accept(raw)

    def import_in_memory() -> object:
        service = SubmissionService(InMemorySubmissionRepository())
        return import_source(InMemorySource(corpus), service)

    def import_jsonl() -> object:
        service = SubmissionService(InMemorySubmissionRepository())
        return import_source(JSONLSource(SUBMISSIONS), service)

    def analyze_default() -> object:
        return tuple(
            app.analysis_service.run_all(
                item.submission.submission_id,
                AnalysisContext(assignment=assignments[item.submission.assignment_id]),
                DEFAULT_ANALYZERS,
            )
            for item in imported.accepted
        )

    def analyze_all() -> object:
        return tuple(
            app.analysis_service.run_all(
                item.submission.submission_id,
                AnalysisContext(assignment=assignments[item.submission.assignment_id]),
                app.registry.names,
            )
            for item in imported.accepted
        )

    def full_cycle() -> object:
        cycle_app = build_application()
        result = import_source(InMemorySource(corpus), cycle_app.submission_service)
        for item in result.accepted:
            cycle_context = AnalysisContext(
                assignment=assignments[item.submission.assignment_id],
            )
            cycle_app.analysis_service.run_all(
                item.submission.submission_id,
                cycle_context,
                DEFAULT_ANALYZERS,
            )
        return result

    def cli_import() -> object:
        with redirect_stdout(StringIO()):
            code = cli_main(["import", "--source", str(SUBMISSIONS)])
        if code != 0:
            raise RuntimeError(f"CLI import завершился с кодом {code}")
        return code

    def cli_analyze() -> object:
        with redirect_stdout(StringIO()):
            code = cli_main(
                [
                    "analyze",
                    "--source",
                    str(SUBMISSIONS),
                    "--assignment",
                    str(ASSIGNMENTS),
                    "--analyzer",
                    "length",
                    "--analyzer",
                    "template",
                ]
            )
        if code != 0:
            raise RuntimeError(f"CLI analyze завершился с кодом {code}")
        return code

    plan: list[tuple[str, Callable[[], object], int]] = [
        ("decode_json, одна запись", decode_one, 2000),
        ("parse_submission, одна запись", parse_one, 2000),
        ("submission_hash, одна сдача", hash_one, 2000),
        ("SubmissionService.accept, одна новая сдача", accept_one, 1000),
        ("import_source(InMemorySource), 18 сдач", import_in_memory, 300),
        ("import_source(JSONLSource), 18 сдач", import_jsonl, 300),
        ("AnalysisService: length+template, 18 сдач", analyze_default, 300),
        ("AnalysisService: все 5 анализаторов, 18 сдач", analyze_all, 200),
        ("Полный цикл: сборка + импорт + анализ", full_cycle, 150),
        ("CLI import, 18 сдач", cli_import, 50),
        ("CLI analyze, 18 сдач × 2 анализатора", cli_analyze, 50),
    ]
    return [{"name": name, **measure(operation, repeat)} for name, operation, repeat in plan]


def main() -> int:
    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "metrics": collect_metrics(),
        "timings": run_benchmarks(),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
