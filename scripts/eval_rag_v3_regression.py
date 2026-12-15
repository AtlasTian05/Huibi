"""Audit preserved first-test artifacts or replay EXPOSED data after policy fixes.

This cannot create independent scores. eval_rag_v3 --run must continue to reject
changed policy hashes; the original freeze, seal and first report stay unchanged.
"""
from __future__ import annotations

import argparse
import json

from scripts.eval_rag_v3 import (
    CONFIG,
    DATASETS,
    FIRST_REPORT,
    POLICY,
    SEAL,
    check_policy,
    dependencies,
    evaluate,
    policy_fingerprint,
    read_rows,
    save_new,
    test_fingerprint,
    validate_new,
)
from src.rag.corpus import ROOT, load_chunks
from src.rag.retrieval import get_retriever


def check_archive() -> tuple[list[dict], dict]:
    policy = json.loads(POLICY.read_text())
    seal = json.loads(SEAL.read_text())
    current = test_fingerprint()
    # Additive reference files do not rewrite the archived corpus. Every sealed
    # file and chunk must still match; only additional KB paths are permitted.
    same_files = all(current.get(name) == digest for name, digest in seal["fingerprint"].items())
    additions = set(current) - set(seal["fingerprint"])
    if not same_files or any(not name.startswith("data/kb/") for name in additions) or seal["config"] != CONFIG or seal["k"] != 6:
        raise ValueError("historical test corpus/data/protocol was modified")
    chunks, rows = load_chunks(), read_rows(DATASETS)
    if not set(seal["corpus_chunk_ids"]) <= {c.id for c in chunks} or len(rows) != seal["questions"]:
        raise ValueError("historical corpus/count mismatch")
    validate_new(rows, chunks, policy)
    return rows, policy


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check-archive", action="store_true")
    group.add_argument("--run-exposed", action="store_true")
    parser.add_argument("--output", type=str)
    args = parser.parse_args()
    try:
        rows, policy = check_archive()
        unchanged = policy["fingerprint"] == policy_fingerprint()
        if args.check_archive:
            print(f"Archived data valid: {len(rows)} questions; runtime matches historical policy: {unchanged}")
            return
        if not FIRST_REPORT.exists():
            raise ValueError("preserve first independent-test report before running post-test regression")
        from pathlib import Path

        target = Path(args.output) if args.output else ROOT / "reports/toefl-v3.1-exposed-regression.json"
        if target.exists():
            raise ValueError("report already exists; preserve previous measurements")
        report = evaluate(rows, get_retriever())
        report.update({"measurement": "EXPOSED regression after policy fix; NOT an independent test",
                       "runtime_policy": policy_fingerprint(), "historical_test": test_fingerprint(),
                       "dependencies": dependencies()})
        save_new(target, report)
        print(json.dumps({k: {m: s[m] for m in ("count", "precision", "recall", "f1")}
                          for k, s in report["summary"].items()}, indent=2))
        # A regression replay must never accidentally bless the old independent-test gate.
        if not unchanged:
            try:
                check_policy()
            except ValueError:
                pass
            else:
                raise AssertionError("changed policy unexpectedly accepted by original holdout gate")
    except (ValueError, FileNotFoundError, FileExistsError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
