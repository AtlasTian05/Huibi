"""Reproducible RAG ablations. Offline is strictly model/network free.

python -m scripts.eval_rag --mode offline --output reports/rag-offline.json
python -m scripts.eval_rag --mode local --output reports/rag-local.json
python -m scripts.eval_rag --mode live --run-live --output reports/rag-live.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import warnings
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from src.exam_types import GENERAL, IELTS, TOEFL, rubric_file_for_exam_type
from src.rag.corpus import EMBEDDING_MODEL, KB_DIR, ROOT, load_chunks
from src.rag.evaluation import answer_f1, resolve_relevant, retrieval_metrics
from src.rag.retrieval import HybridRetriever, get_retriever
from src.rag.rewrite import query_variants
from src.rag.synthesis import ANSWER_PROMPT, tree_answer

EXAMS = {"GENERAL": GENERAL, "IELTS": IELTS, "TOEFL": TOEFL}


def evaluate(cases: list[dict], retriever: HybridRetriever, *, mode: str = "offline",
             ks: tuple[int, ...] = (3, 6), complete=None) -> dict:
    if mode not in {"offline", "local", "live"} or not cases or not ks or min(ks) < 1:
        raise ValueError("invalid evaluation configuration")
    if mode != "offline" and retriever.dense is None:
        raise RuntimeError("Local/live evaluation requires a real dense index; refusing a fake hybrid benchmark")
    if mode == "live" and complete is None:
        raise ValueError("live evaluation requires an explicitly supplied model")
    settings = [("bm25_original", "bm25", False, False), ("bm25_expanded", "bm25", True, False)]
    if mode != "offline":
        settings += [("dense_original", "dense", False, False),
                     ("hybrid_original", "hybrid", False, False),
                     ("hybrid_expanded", "hybrid", True, False)]
    if mode == "live":
        settings += [("hybrid_llm_rewrite_tree", "hybrid", True, True)]
    rows = []
    for case in cases:
        relevant = resolve_relevant(case, retriever.chunks)
        source = rubric_file_for_exam_type(EXAMS[case["exam"]]) if case.get("exam") else None
        for name, retrieval_mode, rewrite, llm_rewrite in settings:
            # Fail rather than hiding a dense/model/rewrite failure inside a live benchmark.
            with warnings.catch_warnings():
                warnings.simplefilter("error", RuntimeWarning)
                queries = (query_variants(case["question"], complete=complete if llm_rewrite else None)
                           if rewrite else [case["question"]])
                hits = retriever.retrieve(queries, k=max(ks), candidate_k=max(12, max(ks)), source=source,
                                          mode=retrieval_mode)
            ids = [h.chunk.id for h in hits]
            row = {"id": case["id"], "variant": name, "queries": queries,
                   "retrieved_ids": ids, "relevant_ids": sorted(relevant),
                   "metrics": {str(k): retrieval_metrics(ids, relevant, k) for k in ks},
                   "answer_f1": None}
            if mode == "live" and name in {"dense_original", "hybrid_expanded", "hybrid_llm_rewrite_tree"}:
                evidence = [h.chunk for h in hits]
                flat = complete(ANSWER_PROMPT.format(question=case["question"],
                                                      context="\n\n".join(c.render() for c in evidence)))
                tree = tree_answer(case["question"], evidence, complete)
                row.update(answer=tree, flat_answer=flat, answer_f1=answer_f1(tree, case["answers"]),
                           flat_answer_f1=answer_f1(flat, case["answers"]))
            rows.append(row)
    summary = {}
    for name, *_ in settings:
        subset = [r for r in rows if r["variant"] == name]
        summary[name] = {"retrieval": {str(k): {metric: statistics.mean(r["metrics"][str(k)][metric] for r in subset)
                                                     for metric in ("precision", "recall", "f1")} for k in ks},
                         "answer_f1": statistics.mean(r["answer_f1"] for r in subset if r["answer_f1"] is not None)
                         if any(r["answer_f1"] is not None for r in subset) else None,
                         "flat_answer_f1": statistics.mean(r["flat_answer_f1"] for r in subset if "flat_answer_f1" in r)
                         if any("flat_answer_f1" in r for r in subset) else None}
    digest = hashlib.sha256("\n".join(sorted(c.id for c in retriever.chunks)).encode()).hexdigest()
    return {"mode": mode, "case_count": len(cases), "chunk_count": len(retriever.chunks),
            "corpus_sha256": digest,
            "retrieval_config": {"embedding_model": EMBEDDING_MODEL if mode != "offline" else None,
                                 "embedding_device": "cpu" if mode != "offline" else None,
                                 "candidate_k": max(12, max(ks)), "rrf_k": 60, "query_cap": 3,
                                 "cutoffs": list(ks), "source_filter": "exam rubric, global on total miss"},
            "label_status": "developer-authored smoke set; not human-reviewed or held-out",
            "metric_contract": "macro averages; precision denominator = actual unique returned IDs up to k; "
                               "answer Token-F1 = max reference overlap (Han characters + English words); "
                               "null means not measured, not zero",
            "limitations": ["All variants share the same heading-aware chunks; dense_original is a retrieval ablation, "
                             "not an exact historical end-to-end baseline.",
                             "Tiny bilingual rubric corpus; English-only BGE embeddings may miss Chinese semantics.",
                             "Generated summaries/answers require manual factuality and citation review.",
                             "Tree reduction only runs above the context budget; short contexts use a single answer call."],
            "summary": summary, "cases": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("offline", "local", "live"), default="offline")
    parser.add_argument("--dataset", type=Path, default=ROOT / "data/eval/rag_cases.jsonl")
    parser.add_argument("--output", type=Path, default=ROOT / "reports/rag-offline.json")
    parser.add_argument("--k", type=int, nargs="+", default=[3, 6])
    parser.add_argument("--run-live", action="store_true", help="Explicitly permit paid DeepSeek calls")
    args = parser.parse_args()
    if args.mode == "live" and not args.run_live:
        parser.error("--mode live requires --run-live; it sends the evaluation questions/evidence to DeepSeek and incurs cost")
    if min(args.k) < 1:
        parser.error("--k must be positive")
    raw = args.dataset.read_bytes()
    cases = [json.loads(line) for line in raw.decode().splitlines() if line.strip()]
    if len({c["id"] for c in cases}) != len(cases):
        parser.error("duplicate case IDs")
    retriever = HybridRetriever(load_chunks(KB_DIR)) if args.mode == "offline" else get_retriever()
    complete = None
    if args.mode == "live":
        from src.rag.service import model_complete
        complete = model_complete
    report = evaluate(cases, retriever, mode=args.mode, ks=tuple(args.k), complete=complete)
    report["dataset_sha256"] = hashlib.sha256(raw).hexdigest()
    report["dependency_versions"] = {}
    for package in ("chromadb", "sentence-transformers", "transformers", "torch", "langchain-community", "langchain-openai"):
        try:
            report["dependency_versions"][package] = version(package)
        except PackageNotFoundError:
            report["dependency_versions"][package] = None
    if args.mode == "live":
        from src.agents.llm import get_chat_model_with_fallback
        report["model"] = get_chat_model_with_fallback().model_name
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "cases"}, ensure_ascii=False, indent=2))
    print(f"Report: {args.output}")


if __name__ == "__main__":
    main()
