from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from school_lab.analysis import (
    AnalysisContext,
    AnalysisReport,
    AnalysisRunner,
    Analyzer,
)
from school_lab.config import AnalysisMode


class FakeAnalyzer:
    def __init__(self, name: str, finding: str) -> None:
        self.name = name
        self.finding = finding

    def analyze(self, submission, context: AnalysisContext) -> AnalysisReport:
        return AnalysisReport(
            submission_id=submission.submission_id,
            analyzer=self.name,
            findings=(self.finding,),
            metrics=(("mode", context.mode.value),),
        )


def test_context_uses_ml_by_default(assignment) -> None:
    context = AnalysisContext(assignment=assignment)

    assert context.mode is AnalysisMode.ML


def test_report_is_frozen() -> None:
    report = AnalysisReport(
        submission_id="sub-001",
        analyzer="example",
        findings=("ok",),
        metrics=(("count", 1),),
    )

    with pytest.raises(FrozenInstanceError):
        report.analyzer = "other"  # type: ignore[misc]


def test_runner_returns_reports_in_order(assignment, submission) -> None:
    runner = AnalysisRunner(
        [
            FakeAnalyzer("first", "a"),
            FakeAnalyzer("second", "b"),
        ]
    )
    context = AnalysisContext(assignment=assignment)

    reports = runner.analyze(submission, context)

    assert [report.analyzer for report in reports] == [
        "first",
        "second",
    ]
    assert [report.findings for report in reports] == [
        ("a",),
        ("b",),
    ]


def test_runner_passes_mode_to_analyzers(assignment, submission) -> None:
    runner = AnalysisRunner([FakeAnalyzer("mode", "x")])
    context = AnalysisContext(
        assignment=assignment,
        mode=AnalysisMode.LLM,
    )

    reports = runner.analyze(submission, context)

    assert reports[0].metrics == (("mode", "llm"),)


def test_empty_runner_returns_no_reports(assignment, submission) -> None:
    runner = AnalysisRunner([])

    reports = runner.analyze(
        submission,
        AnalysisContext(assignment=assignment),
    )

    assert reports == ()


def test_fake_analyzer_satisfies_protocol() -> None:
    assert isinstance(FakeAnalyzer("x", "y"), Analyzer)
