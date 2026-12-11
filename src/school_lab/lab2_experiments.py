from __future__ import annotations

from dataclasses import dataclass

from .hashing import code_hash, stable_hash
from .lab2_models import CorpusRecord


@dataclass(frozen=True, slots=True)
class SimilarityConfig:
    method: str = "token"
    n: int = 3
    template_policy: str = "exact-block-line-overlap-v1"
    implementation_version: str = "lab2-v1"
    seed: int = 42
    exclude_template: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "method": self.method,
            "n": self.n,
            "template_policy": self.template_policy,
            "implementation_version": self.implementation_version,
            "seed": self.seed,
            "exclude_template": self.exclude_template,
        }

    def config_hash(self) -> str:
        return stable_hash(self.to_dict())


def corpus_hash(records: list[CorpusRecord]) -> str:
    return stable_hash([record.to_dict() for record in records])


def pair_cache_key(
    left: CorpusRecord,
    right: CorpusRecord,
    config: SimilarityConfig,
) -> str:
    return stable_hash(
        {
            "sources": sorted((code_hash(left.source), code_hash(right.source))),
            "config": config.to_dict(),
        }
    )
