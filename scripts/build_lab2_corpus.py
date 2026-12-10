#!/usr/bin/env python3
"""Детерминированная сборка учебного корпуса ЛР 2.

Запуск из корня проекта:

    uv run python scripts/build_lab2_corpus.py

Скрипт создаёт data/lab2/assignments.json, corpus.jsonl, pairs.jsonl и
split.json. Все записи синтетические; происхождение вариантов задаётся
явно полями family_id, parent_id и transformation.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "lab2"
TEMPLATE = "from typing import Iterable"
SEED = 42

ASSIGNMENTS = [
    {
        "assignment_id": "assignment-squares",
        "allowed_template": TEMPLATE,
        "requirements": [
            "Функция solve принимает iterable целых чисел.",
            "Отрицательные значения не учитываются.",
            "Возвращается сумма квадратов неотрицательных значений.",
        ],
    },
    {
        "assignment_id": "assignment-max",
        "allowed_template": TEMPLATE,
        "requirements": [
            "Функция solve принимает iterable целых чисел.",
            "Для пустого iterable возвращается None.",
            "Возвращается максимальное значение.",
        ],
    },
    {
        "assignment_id": "assignment-edge",
        "allowed_template": "# edge",
        "requirements": [
            "Проверка обработки пустого и некорректного исходника.",
        ],
    },
]


def submission(
    *,
    submission_id: str,
    student_id: str,
    assignment_id: str,
    family_id: str,
    transformation: str,
    code: str,
    parent_id: str | None = None,
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "submission_id": submission_id,
        "student_id": student_id,
        "assignment_id": assignment_id,
        "submitted_at": "2026-12-01T10:00:00+03:00",
        "text": "Синтетическая учебная сдача для проверки сходства.",
        "code": code,
        "template_id": "template-shared",
        "ai_declaration": {
            "used": False,
            "tool": None,
            "purpose": None,
            "verified_by_student": True,
        },
        "family_id": family_id,
        "parent_id": parent_id,
        "transformation": transformation,
    }


def squares_base(family: int) -> str:
    return (
        f"{TEMPLATE}\n\n"
        f"def solve(values_{family}):\n"
        f"    total_{family} = 0\n"
        f"    for value_{family} in values_{family}:\n"
        f"        if value_{family} >= 0:\n"
        f"            total_{family} += value_{family} * value_{family}\n"
        f"    return total_{family}\n"
    )


def max_base(family: int) -> str:
    return (
        f"{TEMPLATE}\n\n"
        f"def solve(values_{family}):\n"
        f"    best_{family} = None\n"
        f"    for value_{family} in values_{family}:\n"
        f"        if best_{family} is None or value_{family} > best_{family}:\n"
        f"            best_{family} = value_{family}\n"
        f"    return best_{family}\n"
    )


def add_family(
    records: list[dict[str, object]],
    *,
    number: int,
    assignment_id: str,
    prefix: str,
    base_code: str,
) -> None:
    family_id = f"family-{prefix}-{number:02d}"
    base_id = f"lab2-{prefix}-{number:02d}-base"
    records.append(
        submission(
            submission_id=base_id,
            student_id=f"student-{prefix}-{number:02d}-base",
            assignment_id=assignment_id,
            family_id=family_id,
            transformation="base",
            code=base_code,
        )
    )
    if prefix == "sq":
        formatting = (
            f"{TEMPLATE}\n"
            f"# форматирование и комментарий\n"
            f"def solve(values_{number}):\n"
            f"    total_{number}=0\n"
            f"    for value_{number} in values_{number}:\n"
            f"        if value_{number}>=0: total_{number}+=value_{number}*value_{number}\n"
            f"    return total_{number}\n"
        )
        renamed = (
            f"{TEMPLATE}\n\n"
            f"def solve(items_{number}):\n"
            f"    result_{number} = 0\n"
            f"    for item_{number} in items_{number}:\n"
            f"        if item_{number} >= 0:\n"
            f"            result_{number} += item_{number} * item_{number}\n"
            f"    return result_{number}\n"
        )
        alternative = (
            f"{TEMPLATE}\n\n"
            f"def solve(values_{number}):\n"
            f"    return sum(value_{number} * value_{number} "
            f"for value_{number} in values_{number} if value_{number} >= 0)\n"
        )
    else:
        formatting = (
            f"{TEMPLATE}\n"
            f"# форматирование и комментарий\n"
            f"def solve(values_{number}):\n"
            f"    best_{number}=None\n"
            f"    for value_{number} in values_{number}:\n"
            f"        if best_{number} is None or value_{number} > best_{number}:\n"
            f"            best_{number} = value_{number}\n"
            f"    return best_{number}\n"
        )
        renamed = (
            f"{TEMPLATE}\n\n"
            f"def solve(items_{number}):\n"
            f"    answer_{number} = None\n"
            f"    for item_{number} in items_{number}:\n"
            f"        if answer_{number} is None or item_{number} > answer_{number}:\n"
            f"            answer_{number} = item_{number}\n"
            f"    return answer_{number}\n"
        )
        alternative = (
            f"{TEMPLATE}\n\n"
            f"def solve(values_{number}):\n"
            f"    return max(values_{number}, default=None)\n"
        )
    for suffix, transformation, code in (
        ("formatting", "formatting", formatting),
        ("rename", "rename", renamed),
        ("alternative", "alternative", alternative),
    ):
        records.append(
            submission(
                submission_id=f"lab2-{prefix}-{number:02d}-{suffix}",
                student_id=f"student-{prefix}-{number:02d}-{suffix}",
                assignment_id=assignment_id,
                family_id=family_id,
                transformation=transformation,
                code=code,
                parent_id=base_id,
            )
        )


def template_only_records() -> list[dict[str, object]]:
    squares = [
        (
            f"{TEMPLATE}\n\ndef solve(data):\n"
            "    positive = [n for n in data if n >= 0]\n"
            "    return sum(n ** 2 for n in positive)\n"
        ),
        (f"{TEMPLATE}\n\ndef solve(data):\n    return sum(n * n for n in data if n > -1)\n"),
        (
            f"{TEMPLATE}\n\ndef solve(data):\n"
            "    total = 0\n"
            "    for n in data:\n"
            "        if n >= 0:\n"
            "            total += n ** 2\n"
            "    return total\n"
        ),
    ]
    maximums = [
        (f"{TEMPLATE}\n\ndef solve(data):\n    return max(data) if data else None\n"),
        (
            f"{TEMPLATE}\n\ndef solve(data):\n"
            "    best = None\n"
            "    for n in data:\n"
            "        best = n if best is None or n > best else best\n"
            "    return best\n"
        ),
        (
            f"{TEMPLATE}\n\ndef solve(data):\n"
            "    ordered = sorted(data)\n"
            "    return ordered[-1] if ordered else None\n"
        ),
    ]
    result: list[dict[str, object]] = []
    for index, code in enumerate(squares, 1):
        result.append(
            submission(
                submission_id=f"lab2-tpl-sq-{index:02d}",
                student_id=f"student-tpl-sq-{index:02d}",
                assignment_id="assignment-squares",
                family_id=f"family-tpl-sq-{index:02d}",
                transformation="independent",
                code=code,
            )
        )
    for index, code in enumerate(maximums, 1):
        result.append(
            submission(
                submission_id=f"lab2-tpl-max-{index:02d}",
                student_id=f"student-tpl-max-{index:02d}",
                assignment_id="assignment-max",
                family_id=f"family-tpl-max-{index:02d}",
                transformation="independent",
                code=code,
            )
        )
    return result


def build_records() -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for number in range(1, 5):
        add_family(
            records,
            number=number,
            assignment_id="assignment-squares",
            prefix="sq",
            base_code=squares_base(number),
        )
    for number in range(1, 5):
        add_family(
            records,
            number=number,
            assignment_id="assignment-max",
            prefix="max",
            base_code=max_base(number),
        )
    records.extend(template_only_records())

    base_id = "lab2-sq-01-base"
    records.append(
        submission(
            submission_id="lab2-sq-01-repeat",
            student_id="student-sq-01-base",
            assignment_id="assignment-squares",
            family_id="family-sq-01",
            transformation="repeat",
            code=squares_base(1) + "\n# повторная версия того же автора\n",
            parent_id=base_id,
        )
    )
    records.append(
        submission(
            submission_id="lab2-edge-comment",
            student_id="student-edge-comment",
            assignment_id="assignment-edge",
            family_id="family-edge-comment",
            transformation="edge",
            code="# только комментарий\n",
        )
    )
    records.append(
        submission(
            submission_id="lab2-edge-invalid",
            student_id="student-edge-invalid",
            assignment_id="assignment-edge",
            family_id="family-edge-invalid",
            transformation="edge",
            code="def solve(values)\n    return 0\n",
        )
    )
    return records


def main() -> int:
    from school_lab.corpus import parse_corpus_record, write_pairs, write_split
    from school_lab.evaluation import build_pairs, make_split
    from school_lab.models import Assignment
    from school_lab.parser import parse_assignment

    DATA.mkdir(parents=True, exist_ok=True)
    assignments = [parse_assignment(item) for item in ASSIGNMENTS]
    assignment_map: dict[str, Assignment] = {
        assignment.assignment_id: assignment for assignment in assignments
    }
    raw_records = build_records()
    records = [parse_corpus_record(item) for item in raw_records]

    (DATA / "assignments.json").write_text(
        json.dumps(ASSIGNMENTS, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    with (DATA / "corpus.jsonl").open("w", encoding="utf-8") as stream:
        for record in records:
            stream.write(json.dumps(record.to_dict(), ensure_ascii=False) + "\n")

    split = make_split(records, seed=SEED)
    write_split(DATA / "split.json", split)
    pairs = build_pairs(records, assignment_map, split)
    write_pairs(DATA / "pairs.jsonl", pairs)

    families = {record.family_id for record in records}
    split_families = {name: set(values) for name, values in split.parts.items()}
    if sum(len(values) for values in split_families.values()) != len(families):
        raise AssertionError("Семейства split не совпадают с корпусом")
    if len(records) < 30 or len(pairs) < 40:
        raise AssertionError("Корпус или разметка меньше требуемого объёма")
    if sum(pair.template_only for pair in pairs) < 5:
        raise AssertionError("Меньше пяти пар с разрешённым шаблоном")
    if any(not values for values in split_families.values()):
        raise AssertionError("Пустая часть split")

    print(f"Сдач: {len(records)}")
    print(f"Семейств: {len(families)}")
    print(f"Пар: {len(pairs)}")
    print(f"Положительных пар: {sum(pair.derivation_relation for pair in pairs)}")
    print(f"Пар template_only: {sum(pair.template_only for pair in pairs)}")
    print(
        "Split:",
        {name: len(values) for name, values in split.parts.items()},
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
