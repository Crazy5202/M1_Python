from __future__ import annotations

import json
from pathlib import Path

import pytest

from school_lab.parser import parse_assignment, parse_submission
from school_lab.repository import InMemorySubmissionRepository
from school_lab.service import SubmissionService

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"


@pytest.fixture
def data_dir() -> Path:
    return DATA_DIR


@pytest.fixture
def lab2_dir() -> Path:
    return DATA_DIR / "lab2"


@pytest.fixture
def raw_submission() -> dict[str, object]:
    line = (DATA_DIR / "submissions.jsonl").read_text(encoding="utf-8").splitlines()[0]
    return json.loads(line)


@pytest.fixture
def submission(raw_submission: dict[str, object]):
    return parse_submission(raw_submission)


@pytest.fixture
def assignment():
    raw = json.loads((DATA_DIR / "assignments.json").read_text(encoding="utf-8"))[0]
    return parse_assignment(raw)


@pytest.fixture
def repository() -> InMemorySubmissionRepository:
    return InMemorySubmissionRepository()


@pytest.fixture
def service(repository: InMemorySubmissionRepository) -> SubmissionService:
    return SubmissionService(repository)
