from __future__ import annotations

import argparse
import json
from pathlib import Path

from .corpus import load_corpus, load_pairs, load_split
from .evaluation import (
    choose_threshold,
    error_examples,
    metrics,
    tfidf_rows,
    token_rows,
)
from .hashing import stable_hash
from .importer import load_assignments
from .lab2_experiments import (
    SimilarityConfig,
    corpus_hash,
    run_benchmark,
)
from .lab2_feedback import (
    build_retrieval_context,
    stub_feedback,
    validate_feedback,
)
from .lab2_models import CorpusRecord
from .models import Assignment
from .retrieval import all_eligible_pairs, build_feature_index, top_k
from .similarity import compare_pair
from .tfidf import TinyTfidf, build_vectors, compare_tfidf


def _print_json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))


def _load_context(
    path: str, assignment_path: str
) -> tuple[list[CorpusRecord], dict[str, Assignment]]:
    records = load_corpus(Path(path))
    assignments = load_assignments(Path(assignment_path))
    return records, assignments


def _write_jsonl(path: str | None, rows: list[dict[str, object]]) -> None:
    if path is None:
        print(json.dumps(rows, ensure_ascii=False, indent=2, allow_nan=False))
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")


def _score_all_pairs(
    records: list[CorpusRecord],
    assignments: dict[str, Assignment],
    *,
    method: str,
    n: int,
    evidence_limit: int,
    split_path: str | None,
) -> list[dict[str, object]]:
    pairs = all_eligible_pairs(records)
    vector_map: dict[str, dict[tuple[tuple[str, str], ...], float]] = {}
    if method == "tfidf":
        if split_path is None:
            raise ValueError("Для tfidf нужен --split: fit выполняется только на train")
        split = load_split(Path(split_path))
        train_records = [
            record for record in records if split.submissions.get(record.submission_id) == "train"
        ]
        model = TinyTfidf().fit(train_records, assignments, n=n)
        vector_map = build_vectors(model, records, assignments, n=n)
    rows: list[dict[str, object]] = []
    for left, right in pairs:
        score = (
            compare_pair(left, right, assignments, n=n, evidence_limit=evidence_limit)
            if method == "token"
            else compare_tfidf(
                left,
                right,
                vector_map,
                assignments,
                n=n,
                evidence_limit=evidence_limit,
            )
        )
        rows.append(score.to_dict())
    return rows


def _compare(args: argparse.Namespace) -> int:
    records, assignments = _load_context(args.corpus, args.assignments)
    if args.top_k is not None:
        feature_index = build_feature_index(records, assignments, n=args.n)
        rows: list[dict[str, object]] = []
        for record in records:
            hits = top_k(
                record,
                records,
                feature_index,
                assignments,
                k=args.top_k,
                n=args.n,
                evidence_limit=args.evidence_limit,
            )
            rows.append(
                {
                    "query": record.submission_id,
                    "method": "token",
                    "candidates": [hit.to_dict() for hit in hits],
                }
            )
    else:
        rows = _score_all_pairs(
            records,
            assignments,
            method=args.method,
            n=args.n,
            evidence_limit=args.evidence_limit,
            split_path=args.split,
        )
    _write_jsonl(args.output, rows)
    return 0


def _evaluate(args: argparse.Namespace) -> int:
    records, assignments = _load_context(args.corpus, args.assignments)
    split = load_split(Path(args.split))
    pairs = load_pairs(Path(args.pairs))
    records_by_id = {record.submission_id: record for record in records}
    if set(pair.left_id for pair in pairs) - records_by_id.keys():
        raise ValueError("pairs.jsonl ссылается на неизвестную сдачу")
    if set(pair.right_id for pair in pairs) - records_by_id.keys():
        raise ValueError("pairs.jsonl ссылается на неизвестную сдачу")

    train_records = [
        record for record in records if split.submissions.get(record.submission_id) == "train"
    ]
    validation_pairs = [pair for pair in pairs if pair.split == "validation"]
    test_pairs = [pair for pair in pairs if pair.split == "test"]

    token_validation = token_rows(
        validation_pairs,
        records_by_id,
        assignments,
        n=args.n,
        exclude_template=not args.include_template,
    )
    token_threshold, token_validation_metrics = choose_threshold(token_validation)
    token_test = token_rows(
        test_pairs,
        records_by_id,
        assignments,
        n=args.n,
        exclude_template=not args.include_template,
    )

    model = TinyTfidf().fit(
        train_records,
        assignments,
        n=args.n,
        exclude_template=not args.include_template,
    )
    vectors = build_vectors(
        model,
        records,
        assignments,
        n=args.n,
        exclude_template=not args.include_template,
    )
    tfidf_validation = tfidf_rows(validation_pairs, vectors)
    tfidf_threshold, tfidf_validation_metrics = choose_threshold(tfidf_validation)
    tfidf_test = tfidf_rows(test_pairs, vectors)

    config = SimilarityConfig(
        method="token+tfidf",
        n=args.n,
        seed=split.seed,
        exclude_template=not args.include_template,
    )
    experiment: dict[str, object] = {
        "seed": split.seed,
        "config": config.to_dict(),
        "config_hash": config.config_hash(),
        "corpus_hash": corpus_hash(records),
        "pairs_hash": stable_hash([pair.to_dict() for pair in pairs]),
        "split_hash": stable_hash(split.to_dict()),
        "split": {
            name: {
                "families": list(split.parts[name]),
                "submissions": sorted(
                    record.submission_id
                    for record in records
                    if split.submissions.get(record.submission_id) == name
                ),
            }
            for name in ("train", "validation", "test")
        },
        "corpus": {
            "submissions": len(records),
            "families": len(set(record.family_id for record in records)),
            "pairs": len(pairs),
            "derived_pairs": sum(pair.derivation_relation for pair in pairs),
            "template_only_pairs": sum(pair.template_only for pair in pairs),
        },
        "thresholds": {
            "token": token_threshold,
            "tfidf": tfidf_threshold,
        },
        "validation": {
            "token": token_validation_metrics,
            "tfidf": tfidf_validation_metrics,
        },
        "test": {
            "token": metrics(token_test, token_threshold),
            "tfidf": metrics(tfidf_test, tfidf_threshold),
        },
        "errors": {
            "token": error_examples(test_pairs, token_test, token_threshold),
            "tfidf": error_examples(test_pairs, tfidf_test, tfidf_threshold),
        },
        "limitations": [
            "Синтетический учебный корпус, не реальные студенты.",
            "Сходство представлений не доказывает плагиат.",
            "TF-IDF fit выполняется только на train.",
            "LLM проверяется через локальный stub, без сетевых вызовов.",
            "tracemalloc не равен полному RSS процесса.",
        ],
    }
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(experiment, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        _print_json(
            {
                "output": str(output),
                "thresholds": experiment["thresholds"],
                "test": experiment["test"],
                "corpus": experiment["corpus"],
            }
        )
    else:
        _print_json(experiment)
    return 0


def _benchmark(args: argparse.Namespace) -> int:
    sizes = tuple(int(item) for item in args.sizes.split(",") if item.strip())
    if not sizes or any(size < 1 for size in sizes):
        raise ValueError("Размеры должны быть положительными целыми")
    rows = run_benchmark(sizes=sizes, repeats=args.repeats)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(rows, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        _print_json({"output": str(output), "rows": rows})
    else:
        _print_json(rows)
    return 0


def _feedback(args: argparse.Namespace) -> int:
    records, assignments = _load_context(args.corpus, args.assignments)
    records_by_id = {record.submission_id: record for record in records}
    query = records_by_id.get(args.submission_id)
    if query is None:
        raise ValueError(f"Сдача не найдена: {args.submission_id}")
    feature_index = build_feature_index(records, assignments, n=args.n)
    hits = top_k(
        query,
        records,
        feature_index,
        assignments,
        k=args.k,
        n=args.n,
        evidence_limit=args.evidence_limit,
    )
    context = build_retrieval_context(query, hits)
    sources = {record.submission_id: record.source for record in records}
    feedback = stub_feedback(query, hits, sources)
    validate_feedback(feedback, sources)
    _print_json({"context": context, "feedback": feedback})
    return 0


def register_subcommands(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    compare_parser = subparsers.add_parser(
        "compare",
        help="Сравнить работы и сохранить пары/evidence",
    )
    compare_parser.add_argument("--corpus", default="data/lab2/corpus.jsonl")
    compare_parser.add_argument("--assignments", default="data/lab2/assignments.json")
    compare_parser.add_argument("--output", default=None)
    compare_parser.add_argument("--method", choices=("token", "tfidf"), default="token")
    compare_parser.add_argument("--split", default=None)
    compare_parser.add_argument("--top-k", type=int, default=None)
    compare_parser.add_argument("--n", type=int, default=3)
    compare_parser.add_argument("--evidence-limit", type=int, default=3)
    compare_parser.set_defaults(handler=_compare)

    evaluate_parser = subparsers.add_parser(
        "evaluate",
        help="Выбрать порог на validation и оценить test",
    )
    evaluate_parser.add_argument("--corpus", default="data/lab2/corpus.jsonl")
    evaluate_parser.add_argument("--assignments", default="data/lab2/assignments.json")
    evaluate_parser.add_argument("--pairs", default="data/lab2/pairs.jsonl")
    evaluate_parser.add_argument("--split", default="data/lab2/split.json")
    evaluate_parser.add_argument("--output", default="reports/lab2/experiment.json")
    evaluate_parser.add_argument("--n", type=int, default=3)
    evaluate_parser.add_argument("--include-template", action="store_true")
    evaluate_parser.set_defaults(handler=_evaluate)

    benchmark_parser = subparsers.add_parser(
        "benchmark",
        help="Измерить чтение, признаки и индекс",
    )
    benchmark_parser.add_argument("--sizes", default="100,1000,5000")
    benchmark_parser.add_argument("--repeats", type=int, default=3)
    benchmark_parser.add_argument("--output", default="reports/lab2/benchmark.json")
    benchmark_parser.set_defaults(handler=_benchmark)

    feedback_parser = subparsers.add_parser(
        "feedback",
        help="Retrieval-кандидаты и проверенный feedback stub",
    )
    feedback_parser.add_argument("--corpus", default="data/lab2/corpus.jsonl")
    feedback_parser.add_argument("--assignments", default="data/lab2/assignments.json")
    feedback_parser.add_argument("--submission-id", required=True)
    feedback_parser.add_argument("--k", type=int, default=3)
    feedback_parser.add_argument("--n", type=int, default=3)
    feedback_parser.add_argument("--evidence-limit", type=int, default=3)
    feedback_parser.set_defaults(handler=_feedback)
