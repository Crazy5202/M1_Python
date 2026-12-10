from __future__ import annotations

from dataclasses import FrozenInstanceError, replace

import pytest

from school_lab.analysis import (
    AnalysisContext,
    AnalysisFailure,
    AnalysisReport,
    Analyzer,
    Evidence,
    Finding,
    make_report,
    report_to_dict,
    validate_report,
)
from school_lab.config import AnalysisMode
from school_lab.hashing import stable_hash

FIXED_ID = "00000000-0000-4000-8000-000000000001"
FIXED_TIME = "2026-10-01T15:32:49+00:00"


class FakeAnalyzer:
    def __init__(self, analyzer_id: str = "fake") -> None:
        self._analyzer_id = analyzer_id

    @property
    def analyzer_id(self) -> str:
        return self._analyzer_id

    @property
    def analyzer_version(self) -> str:
        return "1.0"

    def analyze(
        self,
        submission,
        context: AnalysisContext,
    ) -> AnalysisReport:
        finding = Finding(
            kind="rubric_feedback",
            score=None,
            evidence=(Evidence(submission.submission_id, "text", 1, 1),),
            explanation="учебное наблюдение",
        )
        return make_report(
            submission,
            context,
            self.analyzer_id,
            self.analyzer_version,
            (finding,),
            report_id=FIXED_ID,
            created_at=FIXED_TIME,
        )


@pytest.fixture
def context(assignment) -> AnalysisContext:
    return AnalysisContext(assignment=assignment)


@pytest.fixture
def report(submission, context) -> AnalysisReport:
    return FakeAnalyzer().analyze(submission, context)


def test_context_uses_ml_by_default(assignment) -> None:
    context = AnalysisContext(assignment=assignment)

    assert context.mode is AnalysisMode.ML
    assert context.config_version == "1"


def test_config_hash_is_stable_and_sensitive(assignment) -> None:
    base = AnalysisContext(assignment=assignment)

    assert base.config_hash() == AnalysisContext(assignment).config_hash()
    assert base.config_hash() != replace(base, config_version="2").config_hash()
    assert base.config_hash() != replace(base, mode=AnalysisMode.LLM).config_hash()
    assert base.config_hash() == stable_hash(base.config_payload())


def test_report_is_frozen(report: AnalysisReport) -> None:
    with pytest.raises(FrozenInstanceError):
        report.analyzer_id = "other"  # type: ignore[misc]


def test_make_report_fills_contract_fields(report, submission, context) -> None:
    assert report.report_id == FIXED_ID
    assert report.submission_id == submission.submission_id
    assert report.config_hash == context.config_hash()
    assert report.created_at == FIXED_TIME
    assert report.review_required is False
    validate_report(report, submission, context)


def test_report_to_dict_is_json_ready(report) -> None:
    payload = report_to_dict(report)

    assert payload["analyzer_id"] == "fake"
    assert isinstance(payload["findings"], list)
    assert payload["findings"][0]["kind"] == "rubric_feedback"
    assert payload["findings"][0]["evidence"][0]["field"] == "text"


def test_fake_analyzer_satisfies_protocol() -> None:
    assert isinstance(FakeAnalyzer(), Analyzer)


def test_validate_rejects_foreign_submission(report, submission, context) -> None:
    broken = replace(report, submission_hash="incorrect")

    with pytest.raises(AnalysisFailure, match="другую версию"):
        validate_report(broken, submission, context)


def test_validate_rejects_foreign_config(report, submission, context) -> None:
    broken = replace(report, config_hash="incorrect")

    with pytest.raises(AnalysisFailure, match="конфигурацию"):
        validate_report(broken, submission, context)


def test_validate_rejects_blank_ids(report, submission, context) -> None:
    broken = replace(report, analyzer_id="")

    with pytest.raises(AnalysisFailure, match="Идентификаторы"):
        validate_report(broken, submission, context)


def test_validate_rejects_non_bool_review_flag(report, submission, context) -> None:
    broken = replace(report, review_required="yes")  # type: ignore[arg-type]

    with pytest.raises(AnalysisFailure, match="review_required"):
        validate_report(broken, submission, context)


def test_validate_rejects_naive_created_at(report, submission, context) -> None:
    broken = replace(report, created_at="2026-10-01T15:32:49")

    with pytest.raises(AnalysisFailure, match="Часовой пояс"):
        validate_report(broken, submission, context)


@pytest.mark.parametrize("score", [True, float("nan"), 1.5, -0.1])
def test_validate_rejects_invalid_score(report, submission, context, score) -> None:
    finding = replace(report.findings[0], score=score)
    broken = replace(report, findings=(finding,))

    with pytest.raises(AnalysisFailure, match="score"):
        validate_report(broken, submission, context)


@pytest.mark.parametrize("score", [None, 0, 0.5, 1])
def test_validate_accepts_score_in_range(report, submission, context, score) -> None:
    finding = replace(report.findings[0], score=score)
    valid = replace(report, findings=(finding,))

    validate_report(valid, submission, context)


def test_validate_rejects_blank_explanation(report, submission, context) -> None:
    finding = replace(report.findings[0], explanation="  ")
    broken = replace(report, findings=(finding,))

    with pytest.raises(AnalysisFailure, match="Объяснение"):
        validate_report(broken, submission, context)


def test_validate_rejects_unknown_kind(report, submission, context) -> None:
    finding = replace(report.findings[0], kind="verdict")  # type: ignore[arg-type]
    broken = replace(report, findings=(finding,))

    with pytest.raises(AnalysisFailure, match="kind"):
        validate_report(broken, submission, context)


@pytest.mark.parametrize("start_line", [0, 99])
def test_validate_rejects_evidence_out_of_range(
    report,
    submission,
    context,
    start_line,
) -> None:
    evidence = replace(report.findings[0].evidence[0], start_line=start_line)
    finding = replace(report.findings[0], evidence=(evidence,))
    broken = replace(report, findings=(finding,))

    with pytest.raises(AnalysisFailure, match="границы"):
        validate_report(broken, submission, context)


def test_validate_rejects_foreign_evidence_submission(
    report,
    submission,
    context,
) -> None:
    evidence = replace(report.findings[0].evidence[0], submission_id="sub-other")
    finding = replace(report.findings[0], evidence=(evidence,))
    broken = replace(report, findings=(finding,))

    with pytest.raises(AnalysisFailure, match="Evidence"):
        validate_report(broken, submission, context)
