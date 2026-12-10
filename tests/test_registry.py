from __future__ import annotations

import pytest

from school_lab.analysis import (
    AnalysisContext,
    AnalysisFailure,
    AnalysisReport,
    Evidence,
    Finding,
    make_report,
)
from school_lab.analysis_service import AnalysisService
from school_lab.analyzers import LengthAnalyzer, TemplateAnalyzer
from school_lab.registry import AnalyzerRegistry


class FakeAnalyzer:
    analyzer_id = "fake"
    analyzer_version = "1.0"

    def analyze(self, submission, context: AnalysisContext) -> AnalysisReport:
        finding = Finding(
            kind="rubric_feedback",
            score=None,
            evidence=(Evidence(submission.submission_id, "text", 1, 1),),
            explanation="наблюдение fake",
        )
        return make_report(
            submission,
            context,
            self.analyzer_id,
            self.analyzer_version,
            (finding,),
        )


class BrokenAnalyzer:
    analyzer_id = "broken"
    analyzer_version = "1.0"

    def analyze(self, submission, context: AnalysisContext) -> AnalysisReport:
        good = FakeAnalyzer().analyze(submission, context)
        return AnalysisReport(
            report_id="broken",
            submission_id=submission.submission_id,
            submission_hash="incorrect",
            analyzer_id=self.analyzer_id,
            analyzer_version=self.analyzer_version,
            config_hash=context.config_hash(),
            findings=good.findings,
            created_at="2026-10-01T15:32:49+00:00",
        )


class MisnamedAnalyzer(FakeAnalyzer):
    analyzer_id = "other"


def test_register_and_create_new_instance() -> None:
    registry = AnalyzerRegistry()
    registry.register("fake", FakeAnalyzer)

    first = registry.create("fake")
    second = registry.create("fake")

    assert first is not second
    assert registry.names == ("fake",)
    assert len(registry) == 1


def test_rejects_duplicate_registration() -> None:
    registry = AnalyzerRegistry()
    registry.register("fake", FakeAnalyzer)

    with pytest.raises(AnalysisFailure, match="уникальное"):
        registry.register("fake", FakeAnalyzer)


def test_rejects_blank_registration_name() -> None:
    registry = AnalyzerRegistry()

    with pytest.raises(AnalysisFailure, match="уникальное"):
        registry.register("  ", FakeAnalyzer)


def test_rejects_unknown_analyzer() -> None:
    registry = AnalyzerRegistry()

    with pytest.raises(AnalysisFailure, match="Неизвестный"):
        registry.create("missing")


def test_rejects_name_mismatch() -> None:
    registry = AnalyzerRegistry()
    registry.register("fake", MisnamedAnalyzer)

    with pytest.raises(AnalysisFailure, match="analyzer_id"):
        registry.create("fake")


def test_service_runs_registered_analyzer(
    repository,
    service,
    raw_submission,
    assignment,
) -> None:
    service.accept(raw_submission)
    registry = AnalyzerRegistry()
    registry.register("fake", FakeAnalyzer)
    analysis_service = AnalysisService(repository, registry)

    report = analysis_service.run(
        "sub-001",
        "fake",
        AnalysisContext(assignment=assignment),
    )

    assert report.analyzer_id == "fake"
    assert report.findings[0].explanation == "наблюдение fake"


def test_service_requires_accepted_submission(
    repository,
    assignment,
) -> None:
    registry = AnalyzerRegistry()
    registry.register("fake", FakeAnalyzer)
    analysis_service = AnalysisService(repository, registry)

    with pytest.raises(AnalysisFailure, match="после приёма"):
        analysis_service.run(
            "sub-001",
            "fake",
            AnalysisContext(assignment=assignment),
        )


def test_service_requires_matching_assignment(
    repository,
    service,
    raw_submission,
    assignment,
) -> None:
    service.accept(raw_submission)
    registry = AnalyzerRegistry()
    registry.register("fake", FakeAnalyzer)
    analysis_service = AnalysisService(repository, registry)
    other = AnalysisContext(
        assignment=type(assignment)(
            assignment_id="assignment-other",
            allowed_template="",
            requirements=(),
        )
    )

    with pytest.raises(AnalysisFailure, match="соответствующего задания"):
        analysis_service.run("sub-001", "fake", other)


def test_service_rejects_broken_report(
    repository,
    service,
    raw_submission,
    assignment,
) -> None:
    service.accept(raw_submission)
    registry = AnalyzerRegistry()
    registry.register("broken", BrokenAnalyzer)
    analysis_service = AnalysisService(repository, registry)

    with pytest.raises(AnalysisFailure, match="другую версию"):
        analysis_service.run(
            "sub-001",
            "broken",
            AnalysisContext(assignment=assignment),
        )


def test_third_analyzer_extends_without_service_change(
    repository,
    service,
    raw_submission,
    assignment,
) -> None:
    service.accept(raw_submission)
    registry = AnalyzerRegistry()
    registry.register("length", LengthAnalyzer)
    registry.register("template", TemplateAnalyzer)
    registry.register("fake", FakeAnalyzer)
    analysis_service = AnalysisService(repository, registry)

    reports = analysis_service.run_all(
        "sub-001",
        AnalysisContext(assignment=assignment),
    )

    assert [report.analyzer_id for report in reports] == [
        "fake",
        "length",
        "template",
    ]
