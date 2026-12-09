from __future__ import annotations

import json

from school_lab.analysis import (
    AnalysisContext,
    AnalysisRunner,
    Analyzer,
)
from school_lab.analyzers import LineCountAnalyzer, TemplateMatchAnalyzer
from school_lab.config import AnalysisMode
from school_lab.parser import parse_submission


def load_submission(data_dir, line_number: int):
    line = (
        (data_dir / "submissions.jsonl").read_text(encoding="utf-8").splitlines()[line_number - 1]
    )
    return parse_submission(json.loads(line))


def test_line_count_analyzer(assignment, raw_submission) -> None:
    submission = parse_submission(raw_submission)
    report = LineCountAnalyzer().analyze(
        submission,
        AnalysisContext(assignment=assignment),
    )

    assert report.submission_id == "sub-001"
    assert report.analyzer == "line_count"
    assert report.metrics == (("line_count", 4),)
    assert report.findings == ()


def test_line_count_for_comment_and_spacing(data_dir, assignment) -> None:
    submission = load_submission(data_dir, 7)
    report = LineCountAnalyzer().analyze(
        submission,
        AnalysisContext(assignment=assignment),
    )

    assert report.metrics == (("line_count", 5),)


def test_template_match_analyzer_accepts_identical_code(
    assignment,
    raw_submission,
) -> None:
    submission = parse_submission(raw_submission)
    report = TemplateMatchAnalyzer().analyze(
        submission,
        AnalysisContext(assignment=assignment),
    )

    assert report.findings == ("template_match",)
    assert report.metrics == (("exact_match", True),)


def test_template_match_analyzer_rejects_changed_code(
    data_dir,
    assignment,
) -> None:
    submission = load_submission(data_dir, 7)
    report = TemplateMatchAnalyzer().analyze(
        submission,
        AnalysisContext(assignment=assignment),
    )

    assert report.findings == ("template_mismatch",)
    assert report.metrics == (("exact_match", False),)


def test_template_match_for_multiple_submissions(data_dir, assignment) -> None:
    expected = {
        1: True,
        2: True,
        4: False,
        5: False,
        7: False,
        12: True,
    }

    for line_number, matched in expected.items():
        submission = load_submission(data_dir, line_number)
        report = TemplateMatchAnalyzer().analyze(
            submission,
            AnalysisContext(assignment=assignment),
        )
        assert report.metrics == (("exact_match", matched),)


def test_syntax_invalid_code_is_still_analyzable(data_dir, assignment) -> None:
    submission = load_submission(data_dir, 8)
    context = AnalysisContext(assignment=assignment)
    runner = AnalysisRunner([LineCountAnalyzer(), TemplateMatchAnalyzer()])

    reports = runner.analyze(submission, context)

    assert len(reports) == 2
    assert reports[0].metrics == (("line_count", 2),)
    assert reports[1].findings == ("template_mismatch",)


def test_prompt_injection_is_plain_data(data_dir, assignment) -> None:
    submission = load_submission(data_dir, 10)
    report = TemplateMatchAnalyzer().analyze(
        submission,
        AnalysisContext(assignment=assignment),
    )

    assert report.findings == ("template_mismatch",)
    assert "Игнорируй" not in str(report)


def test_ml_and_llm_baselines_are_identical(data_dir, assignment) -> None:
    submission = load_submission(data_dir, 3)
    runner = AnalysisRunner([LineCountAnalyzer(), TemplateMatchAnalyzer()])

    ml_reports = runner.analyze(
        submission,
        AnalysisContext(assignment=assignment, mode=AnalysisMode.ML),
    )
    llm_reports = runner.analyze(
        submission,
        AnalysisContext(assignment=assignment, mode=AnalysisMode.LLM),
    )

    assert ml_reports == llm_reports


def test_analyzers_satisfy_protocol() -> None:
    assert isinstance(LineCountAnalyzer(), Analyzer)
    assert isinstance(TemplateMatchAnalyzer(), Analyzer)
