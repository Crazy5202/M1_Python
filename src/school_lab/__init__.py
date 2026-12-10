from __future__ import annotations

from .ai import (
    FeatureInputPreparer,
    FeedbackBuilder,
    InputPreparer,
    LocalModelStub,
    ModelAdapter,
    ModelFeedback,
    PreparedInput,
    PromptInputPreparer,
    RequirementsAnalyzer,
    RubricFeedbackBuilder,
    StubFeedbackAnalyzer,
    parse_feedback,
)
from .analysis import (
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
from .analysis_service import AnalysisService
from .analyzers import (
    DeclarationAnalyzer,
    LengthAnalyzer,
    TemplateAnalyzer,
    nonempty_line_numbers,
    template_ranges,
)
from .application import DEFAULT_ANALYZERS, Application, build_application, build_registry
from .config import AnalysisMode, Settings
from .corpus import (
    iter_corpus,
    load_corpus,
    load_pairs,
    load_split,
    parse_corpus_record,
    write_pairs,
    write_split,
)
from .errors import ErrorCode, SubmissionError
from .evaluation import (
    build_pairs,
    choose_threshold,
    make_split,
    metrics,
)
from .features import (
    InvalidSource,
    features,
    ngram_occurrences,
    occurrences,
    source_tokens,
)
from .hashing import (
    canonical_json,
    code_hash,
    stable_hash,
    submission_hash,
)
from .importer import (
    ImportedSubmission,
    ImportIssue,
    ImportResult,
    import_source,
    import_submissions,
    load_assignments,
)
from .lab2_experiments import SimilarityConfig, corpus_hash, pair_cache_key, run_benchmark
from .lab2_feedback import InvalidFeedback, build_retrieval_context, validate_feedback
from .lab2_models import (
    CorpusRecord,
    LocatedToken,
    Occurrence,
    PairEvidence,
    PairLabel,
    PairScore,
    RankedCandidate,
    SplitManifest,
)
from .manifest import (
    Manifest,
    ManifestEntry,
    build_manifest,
    manifest_to_dict,
    read_manifest,
    write_manifest,
)
from .models import Acceptance, AIDeclaration, Assignment, Submission
from .parser import decode_json, parse_assignment, parse_submission
from .registry import AnalyzerRegistry
from .repository import (
    InMemorySubmissionRepository,
    SubmissionRepository,
)
from .retrieval import eligible, top_k
from .service import SubmissionService
from .similarity import compare_pair, jaccard
from .sources import (
    InMemorySource,
    JSONLSource,
    SourceRecord,
    SubmissionSource,
)
from .tfidf import TinyTfidf, cosine_sparse

__version__ = "0.1.0"

__all__ = [
    "AIDeclaration",
    "Acceptance",
    "AnalysisContext",
    "CorpusRecord",
    "AnalysisFailure",
    "AnalysisMode",
    "AnalysisReport",
    "AnalysisService",
    "Analyzer",
    "AnalyzerRegistry",
    "Application",
    "Assignment",
    "DEFAULT_ANALYZERS",
    "DeclarationAnalyzer",
    "ErrorCode",
    "Evidence",
    "FeatureInputPreparer",
    "FeedbackBuilder",
    "Finding",
    "ImportIssue",
    "ImportResult",
    "ImportedSubmission",
    "InMemorySource",
    "InMemorySubmissionRepository",
    "InputPreparer",
    "JSONLSource",
    "LengthAnalyzer",
    "LocalModelStub",
    "Manifest",
    "ManifestEntry",
    "ModelAdapter",
    "ModelFeedback",
    "PreparedInput",
    "PromptInputPreparer",
    "RequirementsAnalyzer",
    "RubricFeedbackBuilder",
    "Settings",
    "SourceRecord",
    "StubFeedbackAnalyzer",
    "Submission",
    "SubmissionError",
    "SubmissionRepository",
    "SubmissionService",
    "SubmissionSource",
    "TemplateAnalyzer",
    "build_application",
    "build_manifest",
    "build_registry",
    "canonical_json",
    "code_hash",
    "decode_json",
    "import_source",
    "import_submissions",
    "load_assignments",
    "make_report",
    "manifest_to_dict",
    "nonempty_line_numbers",
    "parse_assignment",
    "parse_corpus_record",
    "parse_feedback",
    "parse_submission",
    "read_manifest",
    "report_to_dict",
    "stable_hash",
    "submission_hash",
    "template_ranges",
    "validate_report",
    "write_manifest",
    "build_pairs",
    "choose_threshold",
    "corpus_hash",
    "cosine_sparse",
    "eligible",
    "features",
    "iter_corpus",
    "jaccard",
    "load_corpus",
    "load_pairs",
    "load_split",
    "make_split",
    "metrics",
    "ngram_occurrences",
    "occurrences",
    "pair_cache_key",
    "run_benchmark",
    "source_tokens",
    "top_k",
    "write_pairs",
    "write_split",
    "InvalidFeedback",
    "InvalidSource",
    "LocatedToken",
    "Occurrence",
    "PairEvidence",
    "PairLabel",
    "PairScore",
    "RankedCandidate",
    "SimilarityConfig",
    "SplitManifest",
    "TinyTfidf",
    "build_retrieval_context",
    "compare_pair",
    "validate_feedback",
]
