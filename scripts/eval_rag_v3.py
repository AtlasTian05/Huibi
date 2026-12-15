"""Versioned post-freeze TOEFL question/evidence holdouts; local retrieval only.

Old IELTS/330-question results are regression, never a new independent test.
Freeze policy BEFORE authoring new questions, then seal data/corpus before running.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import warnings
from collections import defaultdict
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from scripts.benchmark_rag import aggregate, benchmark
from src.rag.corpus import ROOT, load_chunks
from src.rag.evaluation import resolve_relevant, retrieval_metrics
from src.rag.retrieval import get_retriever
from src.rag.rewrite import query_variants

POLICY = ROOT / "data/eval/rag_v3_policy.lock.json"
SEAL = ROOT / "data/eval/toefl_v3_test.lock.json"
DATASETS = [ROOT / "data/eval/toefl_v3_score_queries.jsonl", ROOT / "data/eval/toefl_v3_new_evidence.jsonl"]
PRIOR = [ROOT / "data/eval/rag_benchmark.jsonl", ROOT / "data/eval/rag_cases.jsonl"]
CONFIG = {"mode": "hybrid", "expand": True, "optimized": True, "candidate_k": 24}
FIRST_REPORT = ROOT / "reports/toefl-v3-first.json"
PACKAGES = ("chromadb", "sentence-transformers", "transformers", "torch", "langchain-community")


def read_rows(paths) -> list[dict]:
    return [json.loads(line) for path in paths for line in path.read_text().splitlines() if line.strip()]


def digests(paths) -> dict:
    return {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


def policy_fingerprint() -> dict:
    files = sorted(p for p in (ROOT / "src/rag").glob("*.py") if not p.name.startswith("._"))
    files += [ROOT / name for name in ("src/exam_types.py", "scripts/eval_rag_v3.py",
                                      "scripts/benchmark_rag.py", "scripts/build_rag_benchmark.py")]
    return digests(files + PRIOR)


def dependencies() -> dict:
    result = {}
    for package in PACKAGES:
        try:
            result[package] = version(package)
        except PackageNotFoundError:
            result[package] = None
    return result


def save_new(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive create prevents silently replacing first results or frozen protocols.
    with path.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def freeze_policy() -> None:
    if any(p.exists() for p in DATASETS) or SEAL.exists():
        raise ValueError("new holdout already exists; policy must be frozen before question authoring")
    chunks = load_chunks()
    save_new(POLICY, {"frozen_at": datetime.now(timezone.utc).isoformat(), "fingerprint": policy_fingerprint(),
                      "config": CONFIG, "k": 6, "exposed_chunk_ids": sorted(c.id for c in chunks),
                      "exposed_corpus": digests(sorted(p for p in (ROOT / 'data/kb').rglob('*.md')
                                                       if not p.name.startswith('._'))),
                      "dependencies": dependencies(),
                      "contract": "Developer-authored post-freeze tests; NOT blinded or independently human reviewed. "
                                  "Old score evidence is exposed; new evidence means new facts/chunks, not a new examiner."})


def check_policy() -> dict:
    policy = json.loads(POLICY.read_text())
    if policy["fingerprint"] != policy_fingerprint() or policy["config"] != CONFIG or policy["k"] != 6:
        raise ValueError("retrieval policy or prior data changed after freeze")
    for name, digest in policy["exposed_corpus"].items():
        if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != digest:
            raise ValueError("exposed corpus changed after freeze; preserve historical evidence")
    return policy


def normalized_question(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.casefold())


def validate_new(rows: list[dict], chunks: list, policy: dict) -> None:
    prior = {normalized_question(r["question"]) for r in read_rows(PRIOR)}
    old_ids = set(policy["exposed_chunk_ids"])
    ids, questions = set(), set()
    group_types, evidence_groups = defaultdict(set), defaultdict(set)
    for row in rows:
        q = normalized_question(row["question"])
        if row["id"] in ids or q in questions or q in prior:
            raise ValueError("duplicate/exposed question")
        ids.add(row["id"])
        questions.add(q)
        if not row.get("answerable") or not row.get("answers") or row.get("exam") != "TOEFL":
            raise ValueError("positive TOEFL labels required")
        relevant = resolve_relevant(row, chunks)
        exposure = row["holdout_type"]
        if exposure == "new_query_old_evidence":
            if not relevant <= old_ids or not row.get("evidence_previously_exposed"):
                raise ValueError("question-only holdout must disclose old evidence")
        elif exposure == "new_evidence":
            if relevant & old_ids or row.get("evidence_previously_exposed"):
                raise ValueError("old evidence cannot be relabeled independent")
            if not row.get("provenance") or not all(p.get("url", "").startswith("https://www.ets.org/") for p in row["provenance"]):
                raise ValueError("new evidence requires official source provenance")
        else:
            raise ValueError("unknown holdout type")
        group_types[row["group"]].add(exposure)
        for cid in relevant:
            evidence_groups[cid].add(row["group"])
    if any(len(s) != 1 for s in group_types.values()) or any(len(s) != 1 for s in evidence_groups.values()):
        raise ValueError("group/evidence leakage")
    # Full score coverage is checked independently of the total number of paraphrases.
    coverage = {(r["task"], r["score"]) for r in rows if r["holdout_type"] == "new_query_old_evidence"}
    expected = {(task, score) for task in ("Email", "Discussion", "Integrated (reference only)") for score in range(6)}
    if coverage != expected:
        raise ValueError("missing TOEFL task/score coverage")
    if len({r["group"] for r in rows if r["holdout_type"] == "new_evidence"}) < 8:
        raise ValueError("require at least eight distinct new-evidence fact groups")


def test_fingerprint() -> dict:
    paths = DATASETS + [POLICY, ROOT / "scripts/build_toefl_v3.py"]
    paths += sorted(p for p in (ROOT / "data/kb").rglob("*.md") if not p.name.startswith("._"))
    return digests(paths)


def seal_tests() -> None:
    policy = check_policy()
    chunks = load_chunks()
    rows = read_rows(DATASETS)
    validate_new(rows, chunks, policy)
    save_new(SEAL, {"sealed_at": datetime.now(timezone.utc).isoformat(), "fingerprint": test_fingerprint(),
                    "config": CONFIG, "k": 6, "questions": len(rows),
                    "corpus_chunk_ids": sorted(c.id for c in chunks), "dependencies": dependencies()})


def check_tests() -> tuple[list[dict], dict]:
    policy = check_policy()
    seal = json.loads(SEAL.read_text())
    if seal["fingerprint"] != test_fingerprint() or seal["config"] != CONFIG or seal["k"] != 6:
        raise ValueError("sealed test data/corpus/config changed")
    chunks, rows = load_chunks(), read_rows(DATASETS)
    if seal["corpus_chunk_ids"] != sorted(c.id for c in chunks) or seal["questions"] != len(rows):
        raise ValueError("corpus or sample count mismatch")
    validate_new(rows, chunks, policy)
    return rows, seal


def evaluate(rows: list[dict], engine) -> dict:
    if engine.dense is None:
        raise RuntimeError("real local dense index required, no BM25 fallback")
    expected = sorted(c.id for c in load_chunks())
    if expected != sorted(c.id for c in engine.chunks):
        raise ValueError("vector index does not match the sealed Markdown corpus; rebuild first")
    results = []
    for case in rows:
        relevant = resolve_relevant(case, engine.chunks)
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            hits = engine.retrieve(query_variants(case["question"]), k=6, candidate_k=24,
                                   source="exam_rubrics/toefl.md", mode="hybrid", optimized=True)
        retrieved = [hit.chunk.id for hit in hits]
        results.append({"id": case["id"], "group": case["group"], "holdout_type": case["holdout_type"],
                        "task": case["task"], "score": case.get("score"),
                        "metrics": retrieval_metrics(retrieved, relevant, 6), "hits": len(set(retrieved) & relevant),
                        "retrieved_ids": retrieved, "relevant_ids": sorted(relevant)})
    summaries = {}
    for kind in sorted({r["holdout_type"] for r in results}):
        subset = [r for r in results if r["holdout_type"] == kind]
        summaries[kind] = aggregate(subset)
        summaries[kind]["by_task"] = {task: aggregate([r for r in subset if r["task"] == task])
                                      for task in sorted({r["task"] for r in subset})}
    return {"k": 6, "config": CONFIG, "corpus_chunks": len(engine.chunks), "answer_token_f1": None,
            "independence": "New questions after policy freeze. Old score facts remain exposed. "
                            "New reference facts were researched before freeze; questions were authored afterward. "
                            "Developer-authored synthetic labels, not blinded, not human reviewed, not real user traffic. "
                            "Eight fact groups share two ETS sources; fact clusters are not independent documents.",
            "summary": summaries, "cases": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    for flag in ("freeze-policy", "seal-tests", "check", "run", "regression"):
        action.add_argument("--" + flag, action="store_true")
    parser.add_argument("--allow-test", action="store_true")
    parser.add_argument("--repeat", action="store_true", help="exact-protocol reproduction, NOT another independent test")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        if args.freeze_policy:
            freeze_policy()
        elif args.seal_tests:
            seal_tests()
        elif args.check:
            rows, _ = check_tests()
            print(f"Validated {len(rows)} TOEFL questions; policy/data/corpus unchanged")
        elif args.regression:
            rows = read_rows(PRIOR[:1])
            for row in rows:
                row["split"] = "dev"  # All original splits are exposed regression now.
            report = benchmark(rows, get_retriever(), "dev", {"metadata_v3": CONFIG})
            report["split"] = "exposed-regression-NOT-independent"
            target = args.output or ROOT / "reports/rag-v3-regression-expanded-corpus.json"
            save_new(target, report)
            print(json.dumps({k: v["recall"] for k, v in report["summary"].items()}))
        else:
            if not args.allow_test:
                raise ValueError("first holdout run requires --allow-test")
            rows, seal = check_tests()  # Gate BEFORE loading optional models.
            if dependencies() != seal["dependencies"]:
                raise ValueError("retrieval dependency versions changed since seal")
            target = args.output or FIRST_REPORT
            if FIRST_REPORT.exists() and not args.repeat:
                raise ValueError("test already exposed; use --repeat with a new --output for exact reproduction only")
            if args.repeat and (not FIRST_REPORT.exists() or not args.output or target == FIRST_REPORT):
                raise ValueError("repeat requires a preserved first report and a separate output")
            if target.exists():
                raise ValueError("report already exists; do not overwrite measured results")
            report = evaluate(rows, get_retriever())
            report.update({"test_fingerprint": test_fingerprint(), "dependencies": dependencies(),
                           "measurement": "exact reproduction, already exposed" if args.repeat else "first measurement"})
            save_new(target, report)
            print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    except (ValueError, FileNotFoundError, FileExistsError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
