from __future__ import annotations

import json
from dataclasses import replace

import pytest

from school_lab.analysis import (
    AnalysisContext,
    AnalysisFailure,
    Analyzer,
    Evidence,
    validate_report,
)
from school_lab.analyzers import (
    DeclarationAnalyzer,
    LengthAnalyzer,
    TemplateAnalyzer,
    nonempty_line_numbers,
    template_ranges,
)
from school_lab.parser import parse_submission


def load_submission(data_dir, line_number: int):
    line = (
        (data_dir / "submissions.jsonl").read_text(encoding="utf-8").splitlines()[line_number - 1]
    )
    return parse_submission(json.loads(line))


@pytest.fixture
def context(assignment) -> AnalysisContext:
    return AnalysisContext(assignment=assignment)


def test_nonempty_line_numbers_keeps_original_positions() -> None:
    assert nonempty_line_numbers("\n a \n\n b\n") == (2, 4)
    assert nonempty_line_numbers("") == ()


def test_length_analyzer_counts_and_links_source_lines(
    submission,
    context,
) -> None:
    report = LengthAnalyzer().analyze(submission, context)

    finding = report.findings[0]
    assert report.analyzer_id == "length"
    assert report.analyzer_version == "1.0"
    assert finding.kind == "rubric_feedback"
    assert finding.score is None
    assert "text=1, code=3" in finding.explanation
    assert finding.evidence == (
        Evidence("sub-001", "text", 1, 1),
        Evidence("sub-001", "code", 1, 1),
        Evidence("sub-001", "code", 3, 3),
        Evidence("sub-001", "code", 4, 4),
    )


def test_length_analyzer_ignores_blank_and_comment_only_lines(
    data_dir,
    assignment,
) -> None:
    submission = load_submission(data_dir, 7)
    report = LengthAnalyzer().analyze(
        submission,
        AnalysisContext(assignment=assignment),
    )

    # Текст из одной строки; в коде четыре непустые строки, включая комментарий.
    assert "text=1, code=4" in report.findings[0].explanation


def test_template_ranges_finds_exact_blocks() -> None:
    assert template_ranges("a\nb\na\nb\n", "a\nb\n") == ((1, 2), (3, 4))


def test_template_ranges_rejects_blank_template() -> None:
    assert template_ranges("a\n", " \n") == ()
    assert template_ranges("a\n", "") == ()


def test_template_ranges_is_whitespace_exact() -> None:
    assert template_ranges("a  b\n", "a b\n") == ()


def test_template_analyzer_marks_allowed_match(submission, context) -> None:
    report = TemplateAnalyzer().analyze(submission, context)

    finding = report.findings[0]
    assert report.analyzer_id == "template"
    assert finding.kind == "similarity"
    assert finding.score is None
    assert finding.evidence == (Evidence("sub-001", "code", 1, 4),)
    assert "разрешённ" in finding.explanation.lower()


def test_template_analyzer_reports_no_match(data_dir, assignment) -> None:
    submission = load_submission(data_dir, 7)
    report = TemplateAnalyzer().analyze(
        submission,
        AnalysisContext(assignment=assignment),
    )

    finding = report.findings[0]
    assert finding.evidence == ()
    assert "не найдено" in finding.explanation


def test_template_analyzer_rejects_foreign_assignment(data_dir, assignment) -> None:
    submission = load_submission(data_dir, 13)

    with pytest.raises(AnalysisFailure, match="другому заданию"):
        TemplateAnalyzer().analyze(
            submission,
            AnalysisContext(assignment=assignment),
        )


def test_declaration_analyzer_requires_review_when_not_verified(
    submission,
    context,
) -> None:
    declaration = replace(
        submission.ai_declaration,
        used=True,
        tool="учебный помощник",
        purpose="обсуждение",
        verified_by_student=False,
    )
    report = DeclarationAnalyzer().analyze(
        replace(submission, ai_declaration=declaration),
        context,
    )

    assert report.review_required is True
    assert "Использование ИИ заявлено" in report.findings[0].explanation


def test_declaration_analyzer_does_not_claim_authorship(
    submission,
    context,
) -> None:
    report = DeclarationAnalyzer().analyze(submission, context)

    assert report.review_required is False
    assert "Авторство" in report.findings[0].explanation


def test_all_analyzers_keep_evidence_inside_original_text(
    data_dir,
    assignment,
) -> None:
    submission = load_submission(data_dir, 1)
    context = AnalysisContext(assignment=assignment)

    for analyzer in (LengthAnalyzer(), TemplateAnalyzer()):
        report = analyzer.analyze(submission, context)
        for finding in report.findings:
            for evidence in finding.evidence:
                lines = getattr(submission, evidence.field).splitlines()
                assert 1 <= evidence.start_line <= evidence.end_line <= len(lines)


@pytest.mark.parametrize("analyzer", [LengthAnalyzer(), TemplateAnalyzer()])
def test_common_analyzer_contract(analyzer, submission, context) -> None:
    report = analyzer.analyze(submission, context)

    validate_report(report, submission, context)
    assert report.submission_id == submission.submission_id
    assert report.analyzer_id == analyzer.analyzer_id
    assert report.analyzer_version == analyzer.analyzer_version
    assert report.config_hash == context.config_hash()
    assert report.findings
    for finding in report.findings:
        assert finding.score is None
        assert finding.explanation.strip()
        for evidence in finding.evidence:
            assert evidence.submission_id == submission.submission_id
            lines = getattr(submission, evidence.field).splitlines()
            assert 1 <= evidence.start_line <= evidence.end_line <= len(lines)


def test_analyzers_satisfy_protocol() -> None:
    assert isinstance(LengthAnalyzer(), Analyzer)
    assert isinstance(TemplateAnalyzer(), Analyzer)
    assert isinstance(DeclarationAnalyzer(), Analyzer)
