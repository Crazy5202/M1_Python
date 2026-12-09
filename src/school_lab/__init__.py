from __future__ import annotations

from .analysis import (
    AnalysisContext,
    AnalysisReport,
    AnalysisRunner,
    Analyzer,
)
from .analyzers import LineCountAnalyzer, TemplateMatchAnalyzer
from .config import AnalysisMode, Settings
from .errors import ErrorCode, SubmissionError
from .hashing import (
    canonical_json,
    code_hash,
    stable_hash,
    submission_hash,
)
from .importer import (
    ImportIssue,
    ImportResult,
    ImportedSubmission,
    import_submissions,
    iter_jsonl,
    load_assignments,
)
from .manifest import (
    Manifest,
    ManifestEntry,
    build_manifest,
    manifest_to_dict,
    read_manifest,
    write_manifest,
)
from .models import AIDeclaration, Acceptance, Assignment, Submission
from .parser import decode_json, parse_assignment, parse_submission
from .repository import (
    InMemorySubmissionRepository,
    SubmissionRepository,
)
from .service import SubmissionService

__version__ = "0.1.0"

__all__ = [
    "AIDeclaration",
    "Acceptance",
    "AnalysisContext",
    "AnalysisMode",
    "AnalysisReport",
    "AnalysisRunner",
    "Analyzer",
    "Assignment",
    "ErrorCode",
    "ImportIssue",
    "ImportResult",
    "ImportedSubmission",
    "InMemorySubmissionRepository",
    "LineCountAnalyzer",
    "Manifest",
    "ManifestEntry",
    "Settings",
    "Submission",
    "SubmissionError",
    "SubmissionRepository",
    "SubmissionService",
    "TemplateMatchAnalyzer",
    "build_manifest",
    "canonical_json",
    "code_hash",
    "decode_json",
    "import_submissions",
    "iter_jsonl",
    "load_assignments",
    "manifest_to_dict",
    "parse_assignment",
    "parse_submission",
    "read_manifest",
    "stable_hash",
    "submission_hash",
    "write_manifest",
]
