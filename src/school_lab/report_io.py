"""Сериализация `AnalysisReport` для durable-хранилища.

`report_to_dict` уже живёт в `analysis.py`, здесь добавляется обратная
операция: отчёт, прочитанный из БД, обязан оставаться тем же доменным
объектом, который проверял `validate_report`.
"""

from __future__ import annotations

from collections.abc import Mapping

from .analysis import AnalysisReport, Evidence, Finding, report_to_dict

__all__ = ["report_from_dict", "report_to_dict"]


def _require_mapping(value: object, name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"Ожидается объект {name}")
    return value


def _require_str(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"Поле {name} должно быть строкой")
    return value


def _require_int(raw: Mapping[str, object], field: str) -> int:
    value = raw.get(field)
    if type(value) is not int:
        raise ValueError(f"Поле {field} должно быть целым числом")
    return value


def evidence_from_dict(raw: Mapping[str, object]) -> Evidence:
    field = _require_str(raw.get("field"), "field")
    if field not in ("text", "code"):
        raise ValueError("Неизвестное поле evidence")
    return Evidence(
        submission_id=_require_str(raw.get("submission_id"), "submission_id"),
        field=field,  # type: ignore[arg-type]
        start_line=_require_int(raw, "start_line"),
        end_line=_require_int(raw, "end_line"),
    )


def finding_from_dict(raw: Mapping[str, object]) -> Finding:
    kind = _require_str(raw.get("kind"), "kind")
    score = raw.get("score")
    evidence_raw = raw.get("evidence", [])
    if not isinstance(evidence_raw, (list, tuple)):
        raise ValueError("evidence должен быть списком")
    return Finding(
        kind=kind,  # type: ignore[arg-type]
        score=None if score is None else float(score),  # type: ignore[arg-type]
        evidence=tuple(
            evidence_from_dict(_require_mapping(item, "evidence")) for item in evidence_raw
        ),
        explanation=_require_str(raw.get("explanation"), "explanation"),
    )


def report_from_dict(raw: Mapping[str, object]) -> AnalysisReport:
    """Восстановить отчёт из JSON-представления без потери полей."""
    findings_raw = raw.get("findings", [])
    if not isinstance(findings_raw, (list, tuple)):
        raise ValueError("findings должен быть списком")
    review_required = raw.get("review_required", False)
    if type(review_required) is not bool:
        raise ValueError("review_required должен быть bool")
    provenance = raw.get("provenance")
    if provenance is not None and not isinstance(provenance, Mapping):
        raise ValueError("provenance должен быть объектом")
    return AnalysisReport(
        report_id=_require_str(raw.get("report_id"), "report_id"),
        submission_id=_require_str(raw.get("submission_id"), "submission_id"),
        submission_hash=_require_str(raw.get("submission_hash"), "submission_hash"),
        analyzer_id=_require_str(raw.get("analyzer_id"), "analyzer_id"),
        analyzer_version=_require_str(raw.get("analyzer_version"), "analyzer_version"),
        config_hash=_require_str(raw.get("config_hash"), "config_hash"),
        findings=tuple(
            finding_from_dict(_require_mapping(item, "finding")) for item in findings_raw
        ),
        created_at=_require_str(raw.get("created_at"), "created_at"),
        review_required=review_required,
        provenance=dict(provenance) if provenance is not None else None,
    )
