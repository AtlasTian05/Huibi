"""Frozen spelling-capability policy and fresh post-freeze retrieval tests.

Novel questions on exposed tool facts are NOT evidence-independent. New reference
facts are not blinded to this developer; report their shared knowledge clusters.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from scripts.benchmark_rag import aggregate, benchmark
from scripts.eval_rag_v3 import (
    CONFIG,
    PRIOR,
    dependencies,
    digests,
    evaluate,
    normalized_question,
    policy_fingerprint,
    read_rows,
    save_new,
)
from scripts.eval_rag_v3 import DATASETS as V3_DATASETS
from scripts.eval_rag_v3_regression import check_archive
from src.rag.corpus import ROOT, load_chunks
from src.rag.evaluation import resolve_relevant
from src.rag.retrieval import get_retriever

POLICY = ROOT / "data/eval/rag_v4_policy_final.lock.json"
SEAL = ROOT / "data/eval/rag_v4_test.lock.json"
RECEIPT = ROOT / "data/eval/rag_v4_first_receipt.json"
DATASETS = [ROOT / "data/eval/spelling_v4_queries.jsonl", ROOT / "data/eval/rag_v4_new_evidence.jsonl"]
DEV = ROOT / "data/eval/spelling_v4_dev.jsonl"
EXPOSED = PRIOR + V3_DATASETS + [DEV]
FIRST = ROOT / "reports/rag-v4-first.json"


def code_fingerprint():
    files = [ROOT / name for name in ("scripts/eval_rag_v4.py", "scripts/eval_rag_v3_regression.py")]
    return policy_fingerprint() | digests(files + V3_DATASETS + [DEV])


def corpus_files():
    return sorted(p for p in (ROOT / "data/kb").rglob("*.md") if not p.name.startswith("._"))


def freeze():
    if SEAL.exists() or any(p.exists() for p in DATASETS):
        raise ValueError("freeze must precede fresh question authoring")
    save_new(POLICY, {"frozen_at": datetime.now(timezone.utc).isoformat(), "code": code_fingerprint(),
                      "exposed_corpus": digests(corpus_files()), "exposed_chunk_ids": sorted(c.id for c in load_chunks()),
                      "exposed_questions": sorted({normalized_question(r['question']) for r in read_rows(EXPOSED)}),
                      "config": CONFIG, "k": 6, "dependencies": dependencies(),
                      "contract": "Developer-authored, post-freeze questions, NOT blinded or independently human reviewed. "
                                  "All prior tests and development questions remain exposed; new facts researched before freeze."})


def check_policy():
    policy = json.loads(POLICY.read_text())
    if policy["code"] != code_fingerprint() or policy["config"] != CONFIG or policy["k"] != 6:
        raise ValueError("policy/exposed data changed after freeze")
    for name, digest in policy["exposed_corpus"].items():
        if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != digest:
            raise ValueError("historical evidence changed")
    return policy


def validate(rows, chunks, policy):
    old_ids, prior = set(policy["exposed_chunk_ids"]), set(policy["exposed_questions"])
    ids, questions, evidence_groups, group_clusters = set(), set(), {}, {}
    for row in rows:
        q = normalized_question(row["question"])
        if row["id"] in ids or q in questions or q in prior:
            raise ValueError("duplicate or previously exposed question")
        ids.add(row["id"])
        questions.add(q)
        if row.get("exam") != "TOEFL" or not row.get("answerable") or not row.get("answers"):
            raise ValueError("positive labeled TOEFL evidence required")
        relevant = resolve_relevant(row, chunks)
        if len(relevant) > 6:
            raise ValueError("gold cannot require more than final k=6")
        if row["holdout_type"] == "new_query_old_evidence":
            if not relevant <= old_ids or row.get("evidence_previously_exposed") is not True:
                raise ValueError("old evidence exposure must be disclosed")
        elif row["holdout_type"] == "new_evidence":
            if relevant & old_ids or row.get("evidence_previously_exposed") is not False:
                raise ValueError("old evidence cannot become independent")
            if not row.get("novelty_note") or not row.get("provenance"):
                raise ValueError("novel facts require provenance and an exposure audit note")
            if not all(p.get("url", "").startswith("https://www.ets.org/") for p in row["provenance"]):
                raise ValueError("official ETS source required")
        else:
            raise ValueError("unknown exposure category")
        for cid in relevant:
            if cid in evidence_groups and evidence_groups[cid] != row["group"]:
                raise ValueError("shared evidence split across groups")
            evidence_groups[cid] = row["group"]
        if row["group"] in group_clusters and group_clusters[row["group"]] != row["cluster"]:
            raise ValueError("fact group split across knowledge clusters")
        group_clusters[row["group"]] = row["cluster"]
    novel = [r for r in rows if r["holdout_type"] == "new_evidence"]
    if len({r["group"] for r in novel}) < 8 or len({r["cluster"] for r in novel}) < 4:
        raise ValueError("require eight new fact groups across at least four knowledge clusters")


def data_fingerprint():
    return digests(DATASETS + [POLICY, ROOT / "scripts/build_rag_v4.py"] + corpus_files())


def seal():
    policy = check_policy()
    rows, chunks = read_rows(DATASETS), load_chunks()
    validate(rows, chunks, policy)
    save_new(SEAL, {"sealed_at": datetime.now(timezone.utc).isoformat(), "data": data_fingerprint(),
                    "chunk_ids": sorted(c.id for c in chunks), "count": len(rows), "dependencies": dependencies()})


def check():
    policy = check_policy()
    seal = json.loads(SEAL.read_text())
    if seal["data"] != data_fingerprint():
        raise ValueError("sealed data/corpus/builder changed")
    rows, chunks = read_rows(DATASETS), load_chunks()
    if seal["count"] != len(rows) or seal["chunk_ids"] != sorted(c.id for c in chunks):
        raise ValueError("sealed count/chunk mismatch")
    validate(rows, chunks, policy)
    return rows, seal


def measure(rows, engine):
    report = evaluate(rows, engine)
    labels = {r["id"]: r for r in rows}
    for result in report["cases"]:
        original = labels[result["id"]]
        result["cluster"] = original["cluster"]
    report["summary"] = {}
    for kind in sorted({r['holdout_type'] for r in report['cases']}):
        subset = [r for r in report["cases"] if r["holdout_type"] == kind]
        clustered = [{**r, "group": r["cluster"]} for r in subset]
        summary = aggregate(clustered)  # Correlated grammar facts share ONE cluster.
        summary["fact_groups"] = len({r["group"] for r in subset})
        summary["source_documents"] = len({p["url"] for r in rows if r["holdout_type"] == kind for p in r.get("provenance", [])})
        summary["by_fact"] = {g: aggregate([r for r in subset if r["group"] == g]) for g in sorted({r["group"] for r in subset})}
        report["summary"][kind] = summary
    report["independence"] = ("Fresh questions authored after policy freeze, no post-test tuning. Tool facts already exposed. "
                              "New reference facts researched before freeze, NOT blinded. Eight new facts share four knowledge "
                              "clusters and two source documents; no independent human review or production-recall guarantee.")
    return report


def regression(engine):
    archive, _ = check_archive()
    old = read_rows(PRIOR[:1])
    for row in old:
        row["split"] = "dev"
    return {"classification": "EXPOSED regression only", "code": code_fingerprint(),
            "original_330": benchmark(old, engine, "dev", {"capabilities_v4": CONFIG}),
            "previous_148": evaluate(archive, engine), "spelling_dev": evaluate(read_rows([DEV]), engine)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    for flag in ("freeze", "seal", "check", "run", "regression"):
        group.add_argument("--" + flag, action="store_true")
    parser.add_argument("--allow-test", action="store_true")
    parser.add_argument("--repeat", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        if args.freeze:
            freeze()
        elif args.seal:
            seal()
        elif args.check:
            rows, _ = check()
            print(f"Validated {len(rows)} sealed v4 cases; current policy matches freeze")
        elif args.regression:
            target = args.output or ROOT / "reports/rag-v4-regression.json"
            if target.exists():
                raise ValueError("never overwrite previous reports")
            report = regression(get_retriever())
            save_new(target, report)
            print(json.dumps({key: {name: s["recall"] for name, s in report[key]["summary"].items()}
                              for key in ("original_330", "previous_148", "spelling_dev")}, indent=2))
        else:
            if not args.allow_test:
                raise ValueError("first test requires --allow-test")
            rows, sealed = check()  # All guards run before optional models load.
            if sealed["dependencies"] != dependencies():
                raise ValueError("dependency versions changed")
            if RECEIPT.exists() and not args.repeat:
                raise ValueError("first measurement already recorded; repeat is reproduction, not independent")
            if args.repeat and (not RECEIPT.exists() or not args.output or args.output == FIRST):
                raise ValueError("repeat needs a previous receipt and separate output")
            target = (args.output or FIRST).resolve()
            if target.exists():
                raise ValueError("never overwrite previous reports")
            report = measure(rows, get_retriever())
            report.update({"measurement": "EXPOSED exact reproduction" if args.repeat else "first post-freeze measurement",
                           "policy": code_fingerprint(), "data": data_fingerprint(), "dependencies": dependencies()})
            save_new(target, report)
            if not args.repeat:
                save_new(RECEIPT, {"measured_at": datetime.now(timezone.utc).isoformat(), "report": str(target.relative_to(ROOT)) if target.is_relative_to(ROOT) else target.name,
                                   "report_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                                   "summary": report["summary"], "seal_sha256": hashlib.sha256(SEAL.read_bytes()).hexdigest()})
            print(json.dumps({kind: {k: v for k,v in s.items() if k != "by_fact"} for kind,s in report["summary"].items()}, indent=2))
    except (ValueError, FileNotFoundError, FileExistsError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
