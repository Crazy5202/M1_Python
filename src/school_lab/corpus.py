from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

from .errors import SubmissionError
from .lab2_models import CorpusRecord, PairLabel, SplitManifest
from .parser import parse_submission, require_string
from .sources import JSONLSource

PROVENANCE_FIELDS = frozenset({"family_id", "parent_id", "transformation"})
PAIR_FIELDS = frozenset(
    {"pair_id", "left", "right", "derivation_relation", "template_only", "relation", "split"}
)
SPLIT_NAMES = ("train", "validation", "test")


def parse_corpus_record(raw: object) -> CorpusRecord:
    if not isinstance(raw, dict) or any(not isinstance(key, str) for key in raw):
        raise SubmissionError("schema_error", "corpus", "Ожидается JSON-объект")
    missing = (PROVENANCE_FIELDS | {"schema_version"}) - raw.keys()
    if missing:
        name = sorted(missing)[0]
        raise SubmissionError("schema_error", name, "Обязательное поле отсутствует")
    family_id = require_string(raw["family_id"], "family_id")
    transformation = require_string(raw["transformation"], "transformation")
    parent = raw["parent_id"]
    if parent is not None and not isinstance(parent, str):
        raise SubmissionError(
            "schema_error",
            "parent_id",
            "Ожидается строка или null",
        )
    parent_id = None if parent is None else require_string(parent, "parent_id")
    payload = {key: value for key, value in raw.items() if key not in PROVENANCE_FIELDS}
    submission = parse_submission(payload)
    return CorpusRecord(
        submission=submission,
        family_id=family_id,
        parent_id=parent_id,
        transformation=transformation,
    )


def iter_corpus(path: Path) -> Iterator[CorpusRecord]:
    """Ленивый поток записей корпуса; файл закрывается вместе с итератором."""
    with JSONLSource(path).open() as records:
        for record in records:
            if record.error is not None:
                raise record.error
            yield parse_corpus_record(record.raw)


def load_corpus(path: Path) -> list[CorpusRecord]:
    return list(iter_corpus(path))


def load_pairs(path: Path) -> list[PairLabel]:
    result: list[PairLabel] = []
    with path.open(encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
            except json.JSONDecodeError as exc:
                raise SubmissionError(
                    "invalid_json",
                    "pairs",
                    f"Ошибка JSON в строке {line_no}: {exc.msg}",
                ) from exc
            if not isinstance(raw, dict) or set(raw) != PAIR_FIELDS:
                raise SubmissionError(
                    "schema_error",
                    "pairs",
                    f"Неверный набор полей в строке {line_no}",
                )
            relation = raw["relation"]
            split = raw["split"]
            if relation not in {"derived", "independent", "version", "edge"}:
                raise SubmissionError("schema_error", "relation", "Неизвестное отношение")
            if split not in SPLIT_NAMES:
                raise SubmissionError("schema_error", "split", "Неизвестная часть split")
            if type(raw["derivation_relation"]) is not bool:
                raise SubmissionError(
                    "schema_error",
                    "derivation_relation",
                    "Ожидается bool",
                )
            if type(raw["template_only"]) is not bool:
                raise SubmissionError("schema_error", "template_only", "Ожидается bool")
            result.append(
                PairLabel(
                    pair_id=require_string(raw["pair_id"], "pair_id"),
                    left_id=require_string(raw["left"], "left"),
                    right_id=require_string(raw["right"], "right"),
                    derivation_relation=raw["derivation_relation"],
                    template_only=raw["template_only"],
                    relation=relation,
                    split=split,
                )
            )
    return result


def write_pairs(path: Path, pairs: list[PairLabel]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as stream:
        for pair in pairs:
            stream.write(json.dumps(pair.to_dict(), ensure_ascii=False) + "\n")


def load_split(path: Path) -> SplitManifest:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Split-файл должен быть JSON-объектом")
    seed = raw.get("seed")
    parts = raw.get("parts")
    submissions = raw.get("submissions")
    if type(seed) is not int or not isinstance(parts, dict) or not isinstance(submissions, dict):
        raise ValueError("Неверные поля split-файла")
    typed_parts: dict[str, tuple[str, ...]] = {}
    for name in SPLIT_NAMES:
        values = parts.get(name)
        if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
            raise ValueError(f"Неверная часть split: {name}")
        typed_parts[name] = tuple(values)
    typed_submissions: dict[str, str] = {}
    for submission_id, split_name in submissions.items():
        if not isinstance(submission_id, str) or split_name not in SPLIT_NAMES:
            raise ValueError("Неверная карта split сдач")
        typed_submissions[submission_id] = split_name
    return SplitManifest(seed=seed, parts=typed_parts, submissions=typed_submissions)


def write_split(path: Path, manifest: SplitManifest) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
