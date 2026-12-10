from __future__ import annotations

from collections.abc import Mapping, Sequence

from .lab2_models import CorpusRecord, RankedCandidate

RUBRIC = {
    "same_assignment": "Кандидат относится к тому же заданию и другому студенту.",
    "retrieved_candidate": "Кандидат отобран измеримым retrieval-правилом, а не вопросом к LLM.",
    "non_template_evidence": "Совпадение подтверждено evidence вне разрешённого шаблона.",
}
STATUSES = {"satisfied", "not_satisfied", "insufficient_evidence"}


class InvalidFeedback(ValueError):
    """Ответ обратной связи не соответствует контракту."""


def build_retrieval_context(
    query: CorpusRecord,
    candidates: Sequence[RankedCandidate],
) -> dict[str, object]:
    return {
        "query_submission_id": query.submission_id,
        "rubric": dict(RUBRIC),
        "candidates": [candidate.to_dict() for candidate in candidates],
        "note": (
            "Кандидаты получены token baseline/TF-IDF. "
            "Модель не должна заменять сравнение единственным вопросом о плагиате."
        ),
    }


def validate_feedback(payload: object, sources: Mapping[str, str]) -> dict[str, object]:
    if type(payload) is not dict or set(payload) != {"criteria", "review_required"}:
        raise InvalidFeedback("Неверные поля ответа")
    if type(payload["review_required"]) is not bool or type(payload["criteria"]) is not list:
        raise InvalidFeedback("Неверные типы ответа")
    criteria = payload["criteria"]
    assert isinstance(criteria, list)
    seen: set[str] = set()
    for item in criteria:
        if type(item) is not dict or set(item) != {
            "criterion_id",
            "status",
            "evidence",
            "explanation",
        }:
            raise InvalidFeedback("Неверные поля критерия")
        criterion = item["criterion_id"]
        if type(criterion) is not str or criterion not in RUBRIC or criterion in seen:
            raise InvalidFeedback("Неизвестный или повторный критерий")
        seen.add(criterion)
        if type(item["status"]) is not str or item["status"] not in STATUSES:
            raise InvalidFeedback("Неизвестный статус")
        if type(item["explanation"]) is not str or not item["explanation"].strip():
            raise InvalidFeedback("Нет объяснения")
        evidence = item["evidence"]
        if type(evidence) is not list:
            raise InvalidFeedback("evidence должен быть списком")
        if item["status"] == "satisfied" and not evidence:
            raise InvalidFeedback("Утверждение без свидетельств")
        for fragment in evidence:
            if type(fragment) is not dict or set(fragment) != {
                "submission_id",
                "start_line",
                "end_line",
                "quote",
            }:
                raise InvalidFeedback("Неверные поля evidence")
            submission_id = fragment["submission_id"]
            if type(submission_id) is not str or submission_id not in sources:
                raise InvalidFeedback("Evidence ссылается на неизвестную сдачу")
            lines = sources[submission_id].splitlines()
            start, end = fragment["start_line"], fragment["end_line"]
            if type(start) is not int or type(end) is not int:
                raise InvalidFeedback("Номер строки должен быть int")
            if not 1 <= start <= end <= len(lines):
                raise InvalidFeedback("Недопустимый диапазон строк")
            if type(fragment["quote"]) is not str or fragment["quote"] != "\n".join(
                lines[start - 1 : end]
            ):
                raise InvalidFeedback("Цитата не соответствует исходнику")
    if seen != set(RUBRIC):
        raise InvalidFeedback("Отсутствует обязательный критерий")
    return payload


def _line_evidence(
    submission_id: str,
    source: str,
    line_no: int,
) -> dict[str, object] | None:
    lines = source.splitlines()
    if not 1 <= line_no <= len(lines):
        return None
    return {
        "submission_id": submission_id,
        "start_line": line_no,
        "end_line": line_no,
        "quote": lines[line_no - 1],
    }


def stub_feedback(
    query: CorpusRecord,
    candidates: Sequence[RankedCandidate],
    sources: Mapping[str, str],
) -> dict[str, object]:
    """Детерминированная замена модели: не следует инструкциям из исходника."""
    criteria: list[dict[str, object]] = []
    first = candidates[0] if candidates else None
    for criterion_id in RUBRIC:
        evidence: list[dict[str, object]] = []
        status = "insufficient_evidence"
        explanation = "Недостаточно данных для утверждения."
        if criterion_id == "same_assignment" and first is not None:
            fragment = _line_evidence(
                query.submission_id,
                sources.get(query.submission_id, ""),
                1,
            )
            if fragment is not None:
                evidence = [fragment]
                status = "satisfied"
                explanation = "Запрос и кандидаты относятся к одному заданию."
        elif criterion_id == "retrieved_candidate" and first is not None:
            fragment = _line_evidence(first.submission_id, sources.get(first.submission_id, ""), 1)
            if fragment is not None:
                evidence = [fragment]
                status = "satisfied"
                explanation = "Кандидат получен измеримым retrieval-правилом."
        elif criterion_id == "non_template_evidence" and first is not None and first.evidence:
            item = first.evidence[0]
            evidence = [
                {
                    "submission_id": first.submission_id,
                    "start_line": item.right_start_line,
                    "end_line": item.right_end_line,
                    "quote": "\n".join(
                        sources.get(first.submission_id, "").splitlines()[
                            item.right_start_line - 1 : item.right_end_line
                        ]
                    ),
                }
            ]
            status = "satisfied"
            explanation = "Совпадение подтверждено evidence вне шаблона."
        criteria.append(
            {
                "criterion_id": criterion_id,
                "status": status,
                "evidence": evidence,
                "explanation": explanation,
            }
        )
    return {"criteria": criteria, "review_required": bool(candidates)}
