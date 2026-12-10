from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

import pytest

from school_lab.ai import (
    FeatureInputPreparer,
    FeedbackBuilder,
    InputPreparer,
    LocalModelStub,
    ModelAdapter,
    PreparedInput,
    PromptInputPreparer,
    RequirementsAnalyzer,
    RubricFeedbackBuilder,
    StubFeedbackAnalyzer,
    parse_feedback,
)
from school_lab.analysis import AnalysisContext, AnalysisFailure, validate_report
from school_lab.config import AnalysisMode
from school_lab.hashing import stable_hash


@pytest.fixture
def context(assignment) -> AnalysisContext:
    return AnalysisContext(assignment=assignment)


def test_feature_preparer_payload(submission, context) -> None:
    prepared = FeatureInputPreparer().prepare(submission, context)

    assert isinstance(prepared, PreparedInput)
    assert prepared.version == "features-1"
    assert prepared.submission_id == "sub-001"
    assert prepared.requirements == context.assignment.requirements
    payload = prepared.as_payload()
    assert payload["version"] == "features-1"
    assert payload["code"] == submission.code


def test_prompt_preparer_uses_prompt_version(submission, context) -> None:
    prepared = PromptInputPreparer().prepare(submission, context)

    assert prepared.version == "prompt-1"
    assert prepared.text == submission.text


def test_preparers_satisfy_protocol() -> None:
    assert isinstance(FeatureInputPreparer(), InputPreparer)
    assert isinstance(PromptInputPreparer(), InputPreparer)


def test_feedback_builder_satisfies_protocol() -> None:
    assert isinstance(RubricFeedbackBuilder(), FeedbackBuilder)


def test_stub_satisfies_model_adapter() -> None:
    assert isinstance(LocalModelStub(), ModelAdapter)


def test_local_model_stub_is_deterministic(submission, context) -> None:
    payload = FeatureInputPreparer().prepare(submission, context).as_payload()
    stub = LocalModelStub()

    assert stub.generate(payload) == stub.generate(payload)


def test_parse_feedback_accepts_contract_shape() -> None:
    feedback = parse_feedback(
        {
            "schema_version": 1,
            "explanation": "наблюдение",
            "review_required": True,
        }
    )

    assert feedback.explanation == "наблюдение"
    assert feedback.review_required is True


@pytest.mark.parametrize(
    "payload",
    [
        {"schema_version": 2, "explanation": "x", "review_required": True},
        {"schema_version": True, "explanation": "x", "review_required": True},
        {"schema_version": 1, "explanation": " ", "review_required": True},
        {"schema_version": 1, "explanation": "x", "review_required": "false"},
        {"schema_version": 1, "explanation": "x"},
        {"schema_version": 1, "explanation": "x", "review_required": True, "extra": 1},
        ["not", "an", "object"],
    ],
)
def test_parse_feedback_rejects_invalid_answers(payload) -> None:
    with pytest.raises(AnalysisFailure, match="Ответ модели отклонён"):
        parse_feedback(payload)


def test_requirements_analyzer_finds_solve(submission, context) -> None:
    report = RequirementsAnalyzer().analyze(submission, context)

    finding = report.findings[0]
    assert report.analyzer_id == "requirements"
    assert finding.kind == "rubric_feedback"
    assert finding.score is None
    assert finding.evidence[0].field == "code"
    assert finding.evidence[0].start_line == 3
    assert "не доказывает" in finding.explanation
    validate_report(report, submission, context)


def test_requirements_analyzer_reports_missing_solve(
    submission,
    context,
) -> None:
    changed = replace(submission, code="print('no function')\n")
    # Код без def solve, но исходная модель остаётся неизменной.
    report = RequirementsAnalyzer().analyze(changed, context)

    assert report.findings[0].evidence == ()
    assert "не найдено" in report.findings[0].explanation


def test_stub_feedback_analyzer_returns_contract_report(
    submission,
    context,
) -> None:
    analyzer = StubFeedbackAnalyzer(LocalModelStub())
    report = analyzer.analyze(submission, context)

    assert report.analyzer_id == "stub-feedback"
    assert report.analyzer_version == "1.0"
    assert report.review_required is True
    assert report.findings[0].kind == "rubric_feedback"
    assert "stub" in report.findings[0].explanation
    validate_report(report, submission, context)


class IncompleteModel:
    def generate(self, payload: Mapping[str, object]) -> object:
        return {"schema_version": 1, "explanation": "x"}


def test_stub_feedback_rejects_incomplete_model_answer(
    submission,
    context,
) -> None:
    analyzer = StubFeedbackAnalyzer(IncompleteModel())

    with pytest.raises(AnalysisFailure, match="review_required"):
        analyzer.analyze(submission, context)


def test_prompt_version_changes_config_hash(submission, context) -> None:
    llm_context = replace(context, mode=AnalysisMode.LLM, config_version="prompt-1")
    new_prompt = replace(llm_context, config_version="prompt-2")

    assert llm_context.config_hash() != new_prompt.config_hash()
    assert llm_context.config_hash() == stable_hash(llm_context.config_payload())
