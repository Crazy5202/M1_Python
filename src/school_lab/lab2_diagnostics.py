from __future__ import annotations

from .features import features
from .lab2_models import CorpusRecord
from .models import AIDeclaration, Assignment, Submission
from .retrieval import eligible, version_pairs
from .similarity import compare_pair, jaccard

TEMPLATE = "from typing import Iterable"
BASE = (
    TEMPLATE
    + "\n\ndef solve(values):\n    total = 0\n    for value in values:\n"
    + "        if value >= 0:\n            total += value * value\n    return total\n"
)
FORMATTED = (
    TEMPLATE
    + "\n# комментарий автора\ndef solve(values):\n    total=0\n"
    + "    for value in values:\n        if value>=0: total+=value*value\n    return total\n"
)
RENAMED = (
    TEMPLATE
    + "\n\ndef solve(items):\n    result = 0\n    for item in items:\n"
    + "        if item >= 0:\n            result += item * item\n    return result\n"
)
INDEPENDENT = (
    TEMPLATE + "\n\ndef solve(numbers):\n    return sum(x ** 2 for x in numbers if x >= 0)\n"
)
TEMPLATE_ONLY_A = TEMPLATE + "\nx = 1\n"
TEMPLATE_ONLY_B = TEMPLATE + "\ny = 2\n"
STANDARD = "def is_positive(x):\n    return x > 0\n"
EMPTY = "# только комментарий\n"
INVALID = "def broken(:\n"


def _record(
    code: str,
    submission_id: str,
    *,
    student_id: str,
    assignment_id: str,
    family_id: str,
    transformation: str = "base",
    parent_id: str | None = None,
) -> CorpusRecord:
    submission = Submission(
        schema_version=1,
        submission_id=submission_id,
        student_id=student_id,
        assignment_id=assignment_id,
        submitted_at="2026-12-01T10:00:00+00:00",
        text="Диагностический пример.",
        code=code,
        template_id=None,
        ai_declaration=AIDeclaration(False, None, None, True),
    )
    return CorpusRecord(
        submission=submission,
        family_id=family_id,
        parent_id=parent_id,
        transformation=transformation,
    )


def build_diagnostics() -> dict[str, object]:
    assignment = Assignment("diagnostic", TEMPLATE, ())
    assignments = {assignment.assignment_id: assignment}
    base = _record(
        BASE,
        "diag-base",
        student_id="diag-alice",
        assignment_id=assignment.assignment_id,
        family_id="diag-family-a",
    )
    formatted = _record(
        FORMATTED,
        "diag-formatted",
        student_id="diag-bob",
        assignment_id=assignment.assignment_id,
        family_id="diag-family-a",
        transformation="formatting",
        parent_id="diag-base",
    )
    renamed = _record(
        RENAMED,
        "diag-renamed",
        student_id="diag-carol",
        assignment_id=assignment.assignment_id,
        family_id="diag-family-a",
        transformation="rename",
        parent_id="diag-base",
    )
    independent = _record(
        INDEPENDENT,
        "diag-independent",
        student_id="diag-dave",
        assignment_id=assignment.assignment_id,
        family_id="diag-family-b",
        transformation="independent",
    )
    template_a = _record(
        TEMPLATE_ONLY_A,
        "diag-template-a",
        student_id="diag-erin",
        assignment_id=assignment.assignment_id,
        family_id="diag-family-c",
        transformation="independent",
    )
    template_b = _record(
        TEMPLATE_ONLY_B,
        "diag-template-b",
        student_id="diag-frank",
        assignment_id=assignment.assignment_id,
        family_id="diag-family-d",
        transformation="independent",
    )
    standard_a = _record(
        STANDARD,
        "diag-standard-a",
        student_id="diag-grace",
        assignment_id=assignment.assignment_id,
        family_id="diag-family-e",
        transformation="independent",
    )
    standard_b = _record(
        STANDARD,
        "diag-standard-b",
        student_id="diag-heidi",
        assignment_id=assignment.assignment_id,
        family_id="diag-family-f",
        transformation="independent",
    )
    empty = _record(
        EMPTY,
        "diag-empty",
        student_id="diag-ivan",
        assignment_id=assignment.assignment_id,
        family_id="diag-family-g",
        transformation="independent",
    )
    invalid = _record(
        INVALID,
        "diag-invalid",
        student_id="diag-judy",
        assignment_id=assignment.assignment_id,
        family_id="diag-family-h",
        transformation="independent",
    )
    repeat = _record(
        BASE + "\n# повторная версия\n",
        "diag-repeat",
        student_id="diag-alice",
        assignment_id=assignment.assignment_id,
        family_id="diag-family-a",
        transformation="repeat",
        parent_id="diag-base",
    )
    changed_operator = _record(
        BASE.replace("value >= 0", "value <= 0"),
        "diag-operator",
        student_id="diag-mallory",
        assignment_id=assignment.assignment_id,
        family_id="diag-family-i",
        transformation="independent",
    )

    base_score = jaccard(features(BASE, TEMPLATE), features(FORMATTED, TEMPLATE))
    renamed_score = compare_pair(base, renamed, assignments).score
    independent_score = compare_pair(base, independent, assignments).score
    standard_score = compare_pair(standard_a, standard_b, assignments).score
    operator_score = compare_pair(base, changed_operator, assignments).score
    template_without = jaccard(
        features(TEMPLATE_ONLY_A, TEMPLATE),
        features(TEMPLATE_ONLY_B, TEMPLATE),
    )
    template_with = jaccard(
        features(TEMPLATE_ONLY_A, TEMPLATE, exclude_template=False),
        features(TEMPLATE_ONLY_B, TEMPLATE, exclude_template=False),
    )
    empty_score = compare_pair(empty, empty, assignments)
    invalid_score = compare_pair(base, invalid, assignments)
    repeat_pairs = version_pairs([base, repeat])

    return {
        "seed": 42,
        "template": TEMPLATE,
        "cases": {
            "exact": {
                "left": base.submission_id,
                "right": base.submission_id,
                "score": 1.0,
                "note": "Точная копия даёт максимальный непустой Jaccard.",
            },
            "formatting": {
                "left": base.submission_id,
                "right": formatted.submission_id,
                "score": base_score,
                "note": "Комментарии и пробелы не меняют token-признаки.",
            },
            "rename": {
                "left": base.submission_id,
                "right": renamed.submission_id,
                "score": renamed_score,
                "note": "Переименование меняет token-score и может дать FN.",
            },
            "independent": {
                "left": base.submission_id,
                "right": independent.submission_id,
                "score": independent_score,
                "note": "Независимое решение не обязано иметь высокий score.",
            },
            "template": {
                "left": template_a.submission_id,
                "right": template_b.submission_id,
                "score_without_template": template_without,
                "score_with_template": template_with,
                "note": (
                    "Общий разрешённый шаблон повышает score; окна шаблона исключаются целиком."
                ),
            },
            "standard_solution": {
                "left": standard_a.submission_id,
                "right": standard_b.submission_id,
                "score": standard_score,
                "note": "Одинаковое короткое решение не доказывает происхождение.",
            },
            "operator_change": {
                "left": base.submission_id,
                "right": changed_operator.submission_id,
                "score": operator_score,
                "note": "Высокий score не проверяет корректность алгоритма.",
            },
            "empty": {
                "left": empty.submission_id,
                "right": empty.submission_id,
                "status": empty_score.status,
                "score": empty_score.score,
                "note": "Пустое объединение признаков даёт score=None.",
            },
            "invalid_source": {
                "left": base.submission_id,
                "right": invalid.submission_id,
                "status": invalid_score.status,
                "score": invalid_score.score,
                "note": "SyntaxError не исполняется и помечается invalid_source.",
            },
            "self_match": {
                "eligible": eligible(base, base),
                "note": "Самосопоставление исключено.",
            },
            "repeat_version": {
                "eligible": eligible(base, repeat),
                "version_pairs": [
                    [left.submission_id, right.submission_id] for left, right in repeat_pairs
                ],
                "note": "Повторная версия студента учитывается отдельно.",
            },
        },
    }
