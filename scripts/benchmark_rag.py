"""Grouped development/held-out retrieval benchmark. No paid/model-generation calls.

Default is dev. Test requires a frozen configuration and explicit --allow-test.
Changing retrieval code/data invalidates the lock, preventing accidental test tuning.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import statistics
import warnings
from collections import defaultdict
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from src.exam_types import GENERAL, IELTS, TOEFL, rubric_file_for_exam_type
from src.rag.corpus import ROOT
from src.rag.evaluation import resolve_relevant, retrieval_metrics
from src.rag.retrieval import get_retriever
from src.rag.rewrite import query_variants

DATASET = ROOT / "data/eval/rag_benchmark.jsonl"
LOCK = ROOT / "data/eval/rag_benchmark.lock.json"
METHODS = {
    "dense_v1": {"mode": "dense", "expand": False, "optimized": False, "candidate_k": 12},
    "bm25_expanded_v1": {"mode": "bm25", "expand": True, "optimized": False, "candidate_k": 12},
    "hybrid_expanded_v1": {"mode": "hybrid", "expand": True, "optimized": False, "candidate_k": 12},
    "structured_v2": {"mode": "hybrid", "expand": True, "optimized": True, "candidate_k": 24},
}
EXAMS = {"GENERAL": GENERAL, "IELTS": IELTS, "TOEFL": TOEFL}


def fingerprint() -> dict:
    files = ["src/rag/corpus.py", "src/rag/retrieval.py", "src/rag/ranking.py", "src/rag/rewrite.py",
             "src/rag/evaluation.py", "scripts/benchmark_rag.py", "scripts/build_rag_benchmark.py",
             "data/eval/rag_benchmark.jsonl", "data/eval/rag_cases.jsonl"]
    files += [p.relative_to(ROOT).as_posix() for p in sorted((ROOT / "data/kb").rglob("*.md")) if not p.name.startswith("._")]
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in files}


def validate(rows: list[dict], chunks: list) -> None:
    if len({r["id"] for r in rows}) != len(rows) or len({r["question"] for r in rows}) != len(rows):
        raise ValueError("duplicate question or ID")
    group_splits = defaultdict(set)
    evidence_splits = defaultdict(set)
    for row in rows:
        if row["split"] not in {"dev", "test"}:
            raise ValueError("unknown split")
        if row.get("historically_exposed") and row["split"] == "test":
            raise ValueError("historically exposed knowledge group in test")
        group_splits[row["group"]].add(row["split"])
        if row["answerable"]:
            for cid in resolve_relevant(row, chunks):
                evidence_splits[cid].add(row["split"])
        elif row["evidence"] or row["answers"]:
            raise ValueError("unanswerable case contains positive labels")
    if any(len(s) != 1 for s in group_splits.values()) or any(len(s) != 1 for s in evidence_splits.values()):
        raise ValueError("group/evidence leakage across dev and test")


def cluster_interval(rows: list[dict], metric: str = "recall", repetitions: int = 2000) -> list[float]:
    groups = defaultdict(list)
    for row in rows:
        groups[row["group"]].append(row["metrics"][metric])
    keys = sorted(groups)
    if not keys:
        return []
    rng = random.Random(20261214)
    means = []
    for _ in range(repetitions):
        draw = rng.choices(keys, k=len(keys))
        means.append(statistics.mean(value for key in draw for value in groups[key]))
    means.sort()
    return [means[int(repetitions * 0.025)], means[min(repetitions - 1, int(repetitions * 0.975))]]


def aggregate(rows: list[dict]) -> dict:
    answerable = [r for r in rows if r["metrics"] is not None]
    metrics = {key: statistics.mean(r["metrics"][key] for r in answerable) for key in ("precision", "recall", "f1")}
    groups = defaultdict(list)
    for row in answerable:
        groups[row["group"]].append(row["metrics"]["recall"])
    n = len(groups)
    p = sum(all(value == 1 for value in values) for values in groups.values()) / n
    z = 1.959963984540054
    center = (p + z*z/(2*n)) / (1 + z*z/n)
    radius = z * math.sqrt(p*(1-p)/n + z*z/(4*n*n)) / (1 + z*z/n)
    interval = cluster_interval(answerable)
    return {"count": len(answerable), "knowledge_groups": n,
            **metrics, "hit_rate": statistics.mean(bool(r["hits"]) for r in answerable),
            "recall_cluster_bootstrap_95": interval,
            "bootstrap_warning": "degenerate interval; not population certainty" if interval[0] == interval[1] else None,
            "complete_group_success_rate": p,
            "complete_group_success_wilson_95": [max(0, center-radius), min(1, center+radius)]}


def benchmark(rows: list[dict], engine, split: str, methods: dict = METHODS) -> dict:
    validate(rows, engine.chunks)
    if engine.dense is None:
        raise RuntimeError("Real dense index is required; no silent BM25 substitute")
    selected = [r for r in rows if r["split"] == split]
    results = []
    for n, case in enumerate(selected, 1):
        relevant = resolve_relevant(case, engine.chunks) if case["answerable"] else set()
        source = rubric_file_for_exam_type(EXAMS[case["exam"]]) if case.get("exam") else None
        for name, config in methods.items():
            queries = query_variants(case["question"]) if config["expand"] else [case["question"]]
            with warnings.catch_warnings():
                warnings.simplefilter("error", RuntimeWarning)
                hits = engine.retrieve(queries, k=6, candidate_k=config["candidate_k"], source=source,
                                       mode=config["mode"], optimized=config["optimized"])
            ids = [hit.chunk.id for hit in hits]
            metrics = retrieval_metrics(ids, relevant, 6) if relevant else None
            results.append({"id": case["id"], "group": case["group"], "category": case["category"],
                            "style": case["style"], "method": name, "metrics": metrics,
                            "hits": len(set(ids) & relevant), "retrieved_ids": ids, "relevant_ids": sorted(relevant)})
        if n % 25 == 0:
            print(f"{split}: {n}/{len(selected)} questions processed", flush=True)
    summary = {}
    for name in methods:
        method_rows = [r for r in results if r["method"] == name]
        summary[name] = aggregate(method_rows)
        for dimension in ("category", "style"):
            labels = sorted({r[dimension] for r in method_rows if r["metrics"] is not None})
            summary[name][f"by_{dimension}"] = {
                label: aggregate([r for r in method_rows if r[dimension] == label]) for label in labels}
    deps = {}
    for package in ("chromadb", "sentence-transformers", "transformers", "torch", "langchain-community"):
        try:
            deps[package] = version(package)
        except PackageNotFoundError:
            deps[package] = None
    return {"split": split, "k": 6, "case_count": len(selected),
            "answerable_count": sum(r["answerable"] for r in selected),
            "unanswerable_count": sum(not r["answerable"] for r in selected),
            "corpus_chunks": len(engine.chunks), "methods": methods, "dependencies": deps,
            "label_status": "developer-authored synthetic grouped holdout; NOT independently human reviewed",
            "negative_contract": "No-answer cases are NOT averaged into positive recall. Retrieval does not establish "
                                 "generation abstention; abstention quality is unmeasured without real generation.",
            "confidence_contract": "Seeded 2000-resample bootstrap by knowledge group, not by paraphrase; "
                                   "few independent groups and synthetic labels limit generalization.",
            "summary": summary, "cases": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("dev", "test"), default="dev")
    parser.add_argument("--freeze", action="store_true", help="Freeze current code/data/methods after dev")
    parser.add_argument("--allow-test", action="store_true", help="Explicitly evaluate previously held-out split")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.freeze:
        if args.split != "dev" or args.allow_test:
            parser.error("freeze must happen before test")
        if LOCK.exists():
            parser.error("lock already exists; do not silently overwrite a test protocol")
        LOCK.write_text(json.dumps({"fingerprint": fingerprint(), "methods": METHODS, "k": 6,
                                    "target_recall": 0.9}, indent=2) + "\n")
        print(f"Frozen: {LOCK}")
        return
    if args.split == "test":
        if not args.allow_test or not LOCK.exists():
            parser.error("test requires --allow-test and a previously --freeze'd protocol")
        lock = json.loads(LOCK.read_text())
        if lock["fingerprint"] != fingerprint() or lock["methods"] != METHODS:
            parser.error("code/data changed since freeze: test is no longer untouched under this protocol")
    rows = [json.loads(line) for line in DATASET.read_text().splitlines() if line.strip()]
    report = benchmark(rows, get_retriever(), args.split)
    report["fingerprint"] = fingerprint()
    target = args.output or ROOT / f"reports/rag-benchmark-{args.split}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({name: {k: value for k, value in summary.items() if not k.startswith("by_")}
                      for name, summary in report["summary"].items()}, indent=2))
    print(f"Report: {target}")


if __name__ == "__main__":
    main()
