from __future__ import annotations

import json

import pytest

from school_lab.ai import FeatureInputPreparer
from school_lab.analysis import AnalysisContext, AnalysisFailure, validate_report
from school_lab.application import DEFAULT_ANALYZERS, build_application
from school_lab.importer import import_source, load_assignments
from school_lab.sources import InMemorySource


def corpus(data_dir) -> list[dict[str, object]]:
    return [
        json.loads(line)
        for line in (data_dir / "submissions.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_full_ingestion_and_analysis_cycle(data_dir) -> None:
    app = build_application()
    values = corpus(data_dir)
    assignments = load_assignments(data_dir / "assignments.json")

    first = import_source(InMemorySource(values), app.submission_service)
    second = import_source(InMemorySource(values), app.submission_service)

    assert first.accepted_count == len(values)
    assert first.issue_count == 0
    assert first.duplicate_count == 0
    assert second.accepted_count == 0
    assert second.duplicate_count == len(values)
    assert second.issue_count == 0
    assert len(app.repository) == len(values)

    report_count = 0
    for imported in first.accepted:
        stored = app.repository.get(imported.submission.submission_id)
        assert stored is imported.submission
        context = AnalysisContext(
            assignment=assignments[imported.submission.assignment_id],
        )
        for report in app.analysis_service.run_all(
            imported.submission.submission_id,
            context,
            DEFAULT_ANALYZERS,
        ):
            validate_report(report, imported.submission, context)
            report_count += 1
        assert app.repository.get(imported.submission.submission_id) == stored

    assert report_count == len(values) * len(DEFAULT_ANALYZERS)


def test_ai_analyzers_share_report_contract(data_dir) -> None:
    app = build_application()
    imported = import_source(
        InMemorySource(corpus(data_dir)[:1]),
        app.submission_service,
    )
    submission = imported.accepted[0].submission
    assignment = load_assignments(data_dir / "assignments.json")[submission.assignment_id]
    context = AnalysisContext(assignment=assignment)

    requirements = app.analysis_service.run("sub-001", "requirements", context)
    stub = app.analysis_service.run("sub-001", "stub-feedback", context)

    for report in (requirements, stub):
        validate_report(report, submission, context)
        assert report.findings[0].kind == "rubric_feedback"
        assert report.findings[0].score is None


def test_registry_lists_all_supported_analyzers() -> None:
    app = build_application()

    assert app.registry.names == (
        "declaration",
        "length",
        "requirements",
        "stub-feedback",
        "template",
    )


def test_unknown_analyzer_fails_before_report(data_dir) -> None:
    app = build_application()
    imported = import_source(
        InMemorySource(corpus(data_dir)[:1]),
        app.submission_service,
    )
    submission = imported.accepted[0].submission
    assignment = load_assignments(data_dir / "assignments.json")[submission.assignment_id]

    with pytest.raises(AnalysisFailure, match="Неизвестный анализатор"):
        app.analysis_service.run(
            submission.submission_id,
            "missing",
            AnalysisContext(assignment=assignment),
        )


def test_preparer_does_not_modify_submission(data_dir) -> None:
    app = build_application()
    imported = import_source(
        InMemorySource(corpus(data_dir)[:1]),
        app.submission_service,
    )
    submission = imported.accepted[0].submission
    assignment = load_assignments(data_dir / "assignments.json")[submission.assignment_id]
    context = AnalysisContext(assignment=assignment)

    before = submission
    FeatureInputPreparer().prepare(submission, context)

    assert submission == before
