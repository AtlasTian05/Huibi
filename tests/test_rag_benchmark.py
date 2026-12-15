"""No model/network calls: label/split integrity and constraint-ranking contracts."""
from __future__ import annotations

import json
from collections import defaultdict
from unittest.mock import Mock

import pytest

from scripts.benchmark_rag import DATASET, aggregate, cluster_interval, validate
from scripts.build_rag_benchmark import records
from src.rag.corpus import Chunk, chunk_id, load_chunks
from src.rag.ranking import heading_candidates, parse_intent, rerank
from src.rag.retrieval import Hit, HybridRetriever


def chunk(text, section, source="exam_rubrics/ielts.md"):
    return Chunk(chunk_id(source, text + section), section + "\n" + text, source, section)


def test_expanded_dataset_is_traceable_deduplicated_and_rebuildable():
    rows = [json.loads(line) for line in DATASET.read_text().splitlines()]
    assert len(rows) == 330
    assert sum(r["answerable"] for r in rows) == 306
    assert rows == records()
    validate(rows, load_chunks())
    assert {r["style"] for r in rows} >= {"negation", "multi_aspect", "out_of_scope"}
    # Parallel tasks' repeated descriptors must not appear in opposing splits.
    levels = defaultdict(set)
    for row in rows:
        if "levels" in row.get("split_stratum", ""):
            levels[row["group"]].add(row["split"])
    assert all(len(value) == 1 for value in levels.values())


def test_split_validation_detects_leakage_and_stale_labels():
    rows = records()
    target = next(row for row in rows if row["answerable"])
    duplicate = {**target, "id": "new-id", "question": "new-question", "split": "test" if target["split"] == "dev" else "dev"}
    with pytest.raises(ValueError, match="leakage"):
        validate(rows + [duplicate], load_chunks())
    target["evidence"][0]["quote"] = "a quote absent from this corpus"
    with pytest.raises(ValueError, match="anchor not found"):
        validate(rows, load_chunks())


def test_original_constraints_and_negation_are_not_expansion_constraints():
    intent = parse_intent("雅思Task 2 Band 7，不是Task 1，词汇有哪些要求？")
    assert intent.exam == "IELTS"
    assert intent.tasks == frozenset({"Task 2"})
    assert intent.levels == frozenset({7})
    assert "lexical" in intent.dimensions
    assert parse_intent("雅思议论文七分的语法").levels == frozenset({7})
    assert parse_intent("雅思Band 7和Band 8区别").levels == frozenset({7, 8})
    assert parse_intent("Task 1和Task 2的区别").tasks == frozenset({"Task 1", "Task 2"})
    assert parse_intent("IELTS Band 7.5").levels == frozenset()
    assert parse_intent("TOEFL Email 4分").tasks == frozenset({"Email"})


def test_heading_route_does_not_read_answer_labels_and_keeps_subtasks():
    right = chunk("Lexical Resource: precise vocabulary", "IELTS > Task 2 > Band 7")
    wrong_task = chunk("Lexical Resource: precise vocabulary", "IELTS > Task 1 > Band 7")
    wrong_score = chunk("Lexical Resource: precise vocabulary", "IELTS > Task 2 > Band 8")
    assert heading_candidates("IELTS Task 2 Band 7 vocabulary", [right, wrong_task, wrong_score], None) == [right]
    assert heading_candidates("vocabulary", [right], None) == []
    assert heading_candidates("IELTS Task 2 Band 7", [right], "other.md") == []


def test_reranking_honors_explicit_level_over_generic_semantic_similarity():
    right = chunk("Task Response: a clear position", "IELTS > Task 2 > Band 7")
    wrong = chunk("Task Response: a developed position", "IELTS > Task 2 > Band 9")
    hits = [Hit(wrong, 0.09, ("dense",)), Hit(right, 0.03, ("bm25",))]
    assert rerank("IELTS Task 2 Band 7", hits, [wrong, right])[0].chunk == right


def test_optimized_retrieval_keeps_top6_but_adds_metadata_recall():
    chunks = [chunk(f"Lexical Resource vocabulary {i}", f"IELTS > Task 2 > Band {i}") for i in range(10)]
    engine = HybridRetriever(chunks)
    hits = engine.retrieve(["IELTS Task 2 Band 7 vocabulary"], optimized=True, mode="bm25", candidate_k=24)
    assert len(hits) == 6
    assert hits[0].chunk.section.endswith("Band 7")
    assert any("heading:original" in h.routes for h in hits)
    engine.dense = Mock()
    engine.dense.similarity_search.side_effect = OSError("failed")
    with pytest.warns(RuntimeWarning):
        assert engine.retrieve(["IELTS Task 2 Band 7"], optimized=True)[0].chunk.section.endswith("Band 7")


def test_metrics_keep_macro_recall_separate_from_hit_rate_and_cluster_ci():
    rows = [{"group": "a", "metrics": {"precision": 1, "recall": 0.5, "f1": 2/3}, "hits": 1},
            {"group": "b", "metrics": {"precision": 0, "recall": 0, "f1": 0}, "hits": 0},
            {"group": "negative", "metrics": None, "hits": 0}]
    summary = aggregate(rows)
    assert summary["recall"] == 0.25
    assert summary["hit_rate"] == 0.5
    assert summary["count"] == 2
    assert cluster_interval(rows[:2]) == cluster_interval(rows[:2])
    assert summary["recall_cluster_bootstrap_95"] == [0, 0.5]


def test_global_explicit_exam_and_metadata_questions_do_not_prefer_bands():
    intro = chunk("Academic version stored here", "IELTS official rubric")
    band = chunk("Task Achievement requirements", "IELTS > Task 1 > Band 7")
    ranked = rerank("What version of IELTS Task 1 is stored here?",
                    [Hit(band, 0.07, ("dense",)), Hit(intro, 0.04, ("bm25",))], [intro, band])
    assert ranked[0].chunk == intro
    general = chunk("Grammar errors", "GENERAL > Grammar", "exam_rubrics/general.md")
    hits = HybridRetriever([intro, band, general]).retrieve(["GENERAL grammar errors"], optimized=True)
    assert [h.chunk.id for h in hits] == [general.id]


def test_quoted_evidence_recall_does_not_require_a_score_number():
    a = chunk("Task Response: presents an overview with selected information", "IELTS > Task 1 > Band 6")
    b = chunk("Task Response: presents a clear overview of main trends", "IELTS > Task 1 > Band 7")
    query = "IELTS Task 1中‘presents an overview with selected information’是什么意思？"
    assert heading_candidates(query, [a, b], None) == [a]


def test_heldout_gate_blocks_before_loading_models(monkeypatch, tmp_path):
    import sys

    from scripts import benchmark_rag

    monkeypatch.setattr(benchmark_rag, "LOCK", tmp_path / "absent.lock")
    model = Mock(side_effect=AssertionError("must not load models before approval"))
    monkeypatch.setattr(benchmark_rag, "get_retriever", model)
    monkeypatch.setattr(sys, "argv", ["benchmark_rag", "--split", "test"])
    with pytest.raises(SystemExit) as exc:
        benchmark_rag.main()
    assert exc.value.code == 2
    model.assert_not_called()


def test_question_answers_only_reference_the_requested_evidence():
    rows = records()
    for row in rows:
        if row["answerable"] and len(row["evidence"]) == 1 and row["category"] in {"Task 1", "Task 2"}:
            assert row["evidence"][0]["quote"] in row["answers"][0]


def test_previous_smoke_knowledge_is_never_promoted_to_heldout():
    rows = records()
    assert all(r["split"] == "dev" for r in rows if r["historically_exposed"])
    positives = [r for r in rows if r["answerable"] and r["split"] == "test"]
    assert len(positives) == 60
    assert len({r["group"] for r in positives}) == 7


def test_perfect_synthetic_samples_do_not_claim_statistical_certainty():
    rows = [{"group": str(i), "metrics": {"precision": 1, "recall": 1, "f1": 1}, "hits": 1}
            for i in range(7)]
    summary = aggregate(rows)
    assert summary["bootstrap_warning"]
    assert summary["complete_group_success_wilson_95"][0] < 0.9
