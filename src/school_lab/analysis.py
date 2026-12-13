from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol, runtime_checkable
from uuid import uuid4

from .config import AnalysisMode
from .hashing import stable_hash, submission_hash
from .models import Assignment, Submission

FindingKind = Literal["similarity", "rubric_feedback", "processing_error"]
EvidenceField = Literal["text", "code"]

FINDING_KINDS: frozenset[str] = frozenset({"similarity", "rubric_feedback", "processing_error"})
EVIDENCE_FIELDS: frozenset[str] = frozenset({"text", "code"})


class AnalysisFailure(Exception):
    """Наблюдение анализатора отклонено контрактом отчёта."""


@dataclass(frozen=True, slots=True)
class Evidence:
    submission_id: str
    field: EvidenceField
    start_line: int
    end_line: int


@dataclass(frozen=True, slots=True)
class Finding:
    kind: FindingKind
    score: float | None
    evidence: tuple[Evidence, ...]
    explanation: str


@dataclass(frozen=True, slots=True)
class AnalysisContext:
    assignment: Assignment
    mode: AnalysisMode = AnalysisMode.ML
    config_version: str = "1"

    def config_payload(self) -> dict[str, object]:
        return {
            "assignment": asdict(self.assignment),
            "mode": self.mode.value,
            "config_version": self.config_version,
        }

    def config_hash(self) -> str:
        return stable_hash(self.config_payload())


@dataclass(frozen=True, slots=True)
class AnalysisReport:
    report_id: str
    submission_id: str
    submission_hash: str
    analyzer_id: str
    analyzer_version: str
    config_hash: str
    findings: tuple[Finding, ...]
    created_at: str
    review_required: bool = False
    provenance: dict[str, object] | None = None

    def provenance_payload(self) -> dict[str, object]:
        """Происхождение результата: реальный анализатор, fallback, причина."""
        return dict(self.provenance or {})


@runtime_checkable
class Analyzer(Protocol):
    @property
    def analyzer_id(self) -> str: ...

    @property
    def analyzer_version(self) -> str: ...

    def analyze(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> AnalysisReport: ...


def _is_number(value: object) -> bool:
    return type(value) in (int, float)


def validate_report(
    report: AnalysisReport,
    submission: Submission,
    context: AnalysisContext,
) -> None:
    """Проверить результат плагина на границе приложения."""
    if not isinstance(report, AnalysisReport):
        raise AnalysisFailure("Ожидается AnalysisReport")
    if (
        report.submission_id != submission.submission_id
        or report.submission_hash != submission_hash(submission)
    ):
        raise AnalysisFailure("Отчёт ссылается на другую версию сдачи")
    if report.config_hash != context.config_hash():
        raise AnalysisFailure("Отчёт использует другую конфигурацию")
    if not report.report_id or not report.analyzer_id or not report.analyzer_version:
        raise AnalysisFailure("Идентификаторы отчёта и анализатора обязательны")
    if type(report.review_required) is not bool:
        raise AnalysisFailure("review_required должен быть bool")
    try:
        created = datetime.fromisoformat(report.created_at)
    except (TypeError, ValueError) as exc:
        raise AnalysisFailure("Время отчёта имеет неверный формат") from exc
    if created.tzinfo is None or created.utcoffset() is None:
        raise AnalysisFailure("Часовой пояс времени отчёта обязателен")

    for finding in report.findings:
        if not isinstance(finding, Finding):
            raise AnalysisFailure("Ожидается Finding")
        if finding.kind not in FINDING_KINDS:
            raise AnalysisFailure("Неизвестный kind наблюдения")
        if finding.score is not None and (
            not _is_number(finding.score)
            or not math.isfinite(float(finding.score))
            or not 0 <= float(finding.score) <= 1
        ):
            raise AnalysisFailure("score должен быть конечным числом 0–1 либо None")
        if not isinstance(finding.explanation, str) or not finding.explanation.strip():
            raise AnalysisFailure("Объяснение наблюдения обязательно")
        for evidence in finding.evidence:
            if not isinstance(evidence, Evidence):
                raise AnalysisFailure("Ожидается Evidence")
            if (
                evidence.submission_id != submission.submission_id
                or not isinstance(evidence.field, str)
                or evidence.field not in EVIDENCE_FIELDS
            ):
                raise AnalysisFailure("Evidence ссылается на неизвестный объект или поле")
            lines = getattr(submission, evidence.field).splitlines()
            if type(evidence.start_line) is not int or type(evidence.end_line) is not int:
                raise AnalysisFailure("Номер строки должен быть int")
            if not 1 <= evidence.start_line <= evidence.end_line <= len(lines):
                raise AnalysisFailure("Evidence выходит за границы исходного текста")


def make_report(
    submission: Submission,
    context: AnalysisContext,
    analyzer_id: str,
    analyzer_version: str,
    findings: tuple[Finding, ...],
    *,
    review_required: bool = False,
    report_id: str | None = None,
    created_at: str | None = None,
    provenance: dict[str, object] | None = None,
) -> AnalysisReport:
    report = AnalysisReport(
        report_id=report_id or str(uuid4()),
        submission_id=submission.submission_id,
        submission_hash=submission_hash(submission),
        analyzer_id=analyzer_id,
        analyzer_version=analyzer_version,
        config_hash=context.config_hash(),
        findings=findings,
        created_at=created_at or datetime.now(UTC).isoformat(),
        review_required=review_required,
        provenance=dict(provenance) if provenance else None,
    )
    validate_report(report, submission, context)
    return report


def report_to_dict(report: AnalysisReport) -> dict[str, object]:
    payload = asdict(report)
    payload["findings"] = [asdict(finding) for finding in report.findings]
    return payload
