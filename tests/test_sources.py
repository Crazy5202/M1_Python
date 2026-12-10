from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from school_lab.sources import (
    InMemorySource,
    JSONLSource,
    SourceRecord,
    SubmissionSource,
)


def corpus(path: Path) -> list[dict[str, object]]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def collect(source: SubmissionSource) -> list[SourceRecord]:
    with source.open() as records:
        return list(records)


def test_in_memory_source_contract(data_dir) -> None:
    values = corpus(data_dir / "submissions.jsonl")
    source = InMemorySource(values)

    records = collect(source)

    assert [record.line_no for record in records] == list(range(1, len(values) + 1))
    assert [record.raw for record in records] == values
    assert all(record.error is None for record in records)


def test_in_memory_source_returns_copies(data_dir) -> None:
    values = corpus(data_dir / "submissions.jsonl")
    source = InMemorySource(values)

    first = collect(source)[0]
    assert isinstance(first.raw, dict)
    first.raw["student_id"] = "changed"

    second = collect(source)[0]
    assert second.raw == values[0]


def test_jsonl_source_contract(data_dir) -> None:
    values = corpus(data_dir / "submissions.jsonl")
    source = JSONLSource(data_dir / "submissions.jsonl")

    records = collect(source)

    assert [record.line_no for record in records] == list(range(1, len(values) + 1))
    assert [record.raw for record in records] == values
    assert all(record.error is None for record in records)
    assert source.last_closed is True


def test_sources_agree_on_shared_corpus(data_dir) -> None:
    path = data_dir / "submissions.jsonl"

    memory_records = collect(InMemorySource(corpus(path)))
    file_records = collect(JSONLSource(path))

    assert [record.raw for record in memory_records] == [record.raw for record in file_records]


@pytest.mark.parametrize("kind", ["memory", "jsonl"])
def test_common_source_contract(kind, data_dir) -> None:
    path = data_dir / "submissions.jsonl"
    values = corpus(path)
    source: SubmissionSource = InMemorySource(values) if kind == "memory" else JSONLSource(path)

    records = collect(source)

    assert [record.line_no for record in records] == list(range(1, len(values) + 1))
    assert [record.raw for record in records] == values
    assert all(record.error is None for record in records)


def test_jsonl_source_reports_malformed_line_and_continues(tmp_path) -> None:
    path = tmp_path / "mixed.jsonl"
    path.write_text(
        '{"student_id":"a"}\n{broken\n{"student_id":"b"}\n',
        encoding="utf-8",
    )

    records = collect(JSONLSource(path))

    assert [record.line_no for record in records] == [1, 2, 3]
    assert records[0].error is None
    assert records[1].error is not None
    assert records[1].error.code == "invalid_json"
    assert records[2].error is None


def test_jsonl_source_skips_blank_lines(tmp_path) -> None:
    path = tmp_path / "blank.jsonl"
    path.write_text('\n{"student_id":"a"}\n\n', encoding="utf-8")

    records = collect(JSONLSource(path))

    assert [record.line_no for record in records] == [2]


def test_jsonl_source_closes_file_on_early_exit(data_dir) -> None:
    source = JSONLSource(data_dir / "submissions.jsonl")

    with source.open() as records:
        next(records)

    assert source.last_closed is True


def test_jsonl_source_closes_file_on_consumer_error(data_dir) -> None:
    source = JSONLSource(data_dir / "submissions.jsonl")

    with pytest.raises(RuntimeError), source.open() as records:
        next(records)
        raise RuntimeError("consumer failed")

    assert source.last_closed is True


def test_jsonl_source_missing_file_raises_at_open(tmp_path) -> None:
    source = JSONLSource(tmp_path / "missing.jsonl")

    with pytest.raises(FileNotFoundError), source.open():
        pass


def test_in_memory_source_closes_context(data_dir) -> None:
    source = InMemorySource(corpus(data_dir / "submissions.jsonl"))

    with source.open() as records:
        next(records)
        assert source.last_closed is False

    assert source.last_closed is True


def test_sources_satisfy_protocol(data_dir) -> None:
    assert isinstance(InMemorySource([]), SubmissionSource)
    assert isinstance(JSONLSource(data_dir / "submissions.jsonl"), SubmissionSource)


def test_values_are_not_modified_by_collection(data_dir) -> None:
    values = corpus(data_dir / "submissions.jsonl")
    before = copy.deepcopy(values)

    collect(InMemorySource(values))

    assert values == before
