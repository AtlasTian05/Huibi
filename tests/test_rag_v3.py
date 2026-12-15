"""Offline v3 metadata, scope and protocol contracts (no embedding/network calls)."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import eval_rag_v3 as protocol
from src.rag.corpus import Chunk, chunk_id, load_chunks
from src.rag.ranking import heading_candidates, metadata_kind, parse_intent, section_intent
from src.rag.retrieval import HybridRetriever
from src.rag.scope import expand_scope, matches_source, source_exam


@pytest.mark.parametrize("question", [
    "What output keys are used for IELTS Task 1 versus Task 2?",
    "雅思Task 1是不是至少150词，是否应该给个人建议？",
    "系统对雅思Task 1的词数、overview和个人观点有哪些要求？",
    "IELTS Task 1 JSON schema and mapping fields",
])
def test_metadata_without_score_recalls_both_mapping_windows(question):
    chunks = load_chunks()
    gold = {c.id for c in chunks if c.source == "exam_rubrics/ielts.md" and c.section.endswith("本系统评分映射")}
    assert len(gold) == 2  # Do not discard the low-overlap tail or change original labels.
    assert parse_intent(question).metadata
    assert gold <= {c.id for c in heading_candidates(question, chunks, "exam_rubrics/ielts.md")}
    hits = HybridRetriever(chunks).retrieve([question], mode="bm25", optimized=True, candidate_k=24)
    assert gold <= {h.chunk.id for h in hits}
    assert len(hits) == 6


@pytest.mark.parametrize("question", ["TOEFL Email 7分钟包括读题吗？", "托福学术讨论十分钟如何分配？", "TOEFL Email 7 minutes total"])
def test_timing_is_not_a_rubric_score(question):
    assert not parse_intent(question).levels
    assert metadata_kind(question) == "format"


def test_scope_extends_exam_selector_but_keeps_auxiliary_source_exact():
    sources = ["exam_rubrics/toefl.md", "exam_rubrics/toefl_reference.md", "exam_rubrics/ielts.md"]
    assert expand_scope(sources[0], sources) == tuple(sources[:2])
    assert expand_scope(sources[1], sources) == sources[1]
    assert matches_source(sources[1], tuple(sources[:2]))
    assert not matches_source(sources[2], tuple(sources[:2]))
    assert source_exam("exam_rubrics/toeflish.md") is None
    assert section_intent(Chunk("x", "x", sources[1], "TOEFL > Email 时间")).exam == "TOEFL"


def test_multi_source_dense_filter_and_postcheck_agree_with_bm25():
    def c(source):
        text = "TOEFL Email timing directions"
        return Chunk(chunk_id(source, text), text, source, "TOEFL > Email directions")
    old, new, other = [c(s) for s in ("exam_rubrics/toefl.md", "exam_rubrics/toefl_reference.md", "exam_rubrics/ielts.md")]
    dense = Mock()
    dense.similarity_search.return_value = [SimpleNamespace(page_content=x.text, metadata={"source": x.source, "section": x.section, "chunk_id": x.id})
                                           for x in (old, new, other)]
    engine = HybridRetriever([old, new, other], dense)
    hits = engine.retrieve(["TOEFL Email timing"], source=old.source, optimized=True, candidate_k=24)
    assert {h.chunk.id for h in hits} == {old.id, new.id}
    assert dense.similarity_search.call_args.kwargs["filter"] == {"source": {"$in": [old.source, new.source]}}
    hits = engine.retrieve(["TOEFL Email timing"], source=new.source, mode="bm25", optimized=True, candidate_k=24)
    assert [h.chunk.id for h in hits] == [new.id]


def test_protocol_freeze_is_exclusive(tmp_path):
    target = tmp_path / "lock.json"
    protocol.save_new(target, {"first": True})
    with pytest.raises(FileExistsError):
        protocol.save_new(target, {"first": False})
    assert json.loads(target.read_text()) == {"first": True}


def test_new_test_gate_rejects_before_loading_models(monkeypatch, tmp_path):
    import sys

    model = Mock(side_effect=AssertionError("models must remain unloaded"))
    monkeypatch.setattr(protocol, "get_retriever", model)
    monkeypatch.setattr(protocol, "POLICY", tmp_path / "absent")
    monkeypatch.setattr(sys, "argv", ["eval_rag_v3", "--run"])
    with pytest.raises(SystemExit) as exc:
        protocol.main()
    assert exc.value.code == 2
    model.assert_not_called()


def test_concrete_score_and_quoted_evidence_override_incidental_metadata_words():
    chunks = load_chunks()
    queries = [
        "For TOEFL Email, explain the complete Score 4 descriptor in the stored rubric.",
        "托福邮件写作量表中的‘Adequate elaboration to support the communicative purpose’应该如何理解？",
    ]
    for question in queries:
        assert not parse_intent(question).metadata
        hits = HybridRetriever(chunks).retrieve([question], mode="bm25", optimized=True, candidate_k=24)
        assert hits[0].chunk.source == "exam_rubrics/toefl.md"
        assert "Score 4" in hits[0].chunk.section


def test_system_support_is_not_the_current_official_exam_format():
    question = "Which TOEFL writing tasks does this system support?"
    assert metadata_kind(question) == "system"
    hits = HybridRetriever(load_chunks()).retrieve([question], mode="bm25", optimized=True, candidate_k=24)
    assert any(h.chunk.source == "exam_rubrics/toefl.md" and " > " not in h.chunk.section for h in hits)


def test_archived_toefl_labels_cover_all_levels_and_disclose_independence():
    from scripts.eval_rag_v3_regression import check_archive

    rows, policy = check_archive()
    score_rows = [r for r in rows if r["holdout_type"] == "new_query_old_evidence"]
    new_rows = [r for r in rows if r["holdout_type"] == "new_evidence"]
    assert (len(score_rows), len(new_rows)) == (108, 40)
    assert len({r["group"] for r in score_rows}) == 6
    assert len({r["group"] for r in new_rows}) == 8
    assert all(r["evidence_previously_exposed"] for r in score_rows)
    assert not any(r["evidence_previously_exposed"] for r in new_rows)
    assert len(policy["exposed_chunk_ids"]) == 73
    protocol.validate_new(rows, load_chunks(), policy)


def test_old_evidence_cannot_be_laundered_into_independent_labels():
    from scripts.eval_rag_v3_regression import check_archive

    rows, policy = check_archive()
    rows[0].update({"holdout_type": "new_evidence", "evidence_previously_exposed": False,
                    "provenance": [{"url": "https://www.ets.org/"}]})
    with pytest.raises(ValueError, match="old evidence cannot"):
        protocol.validate_new(rows, load_chunks(), policy)


def test_toefl_validation_rejects_prior_questions_missing_coverage_and_group_leaks():
    import copy

    from scripts.eval_rag_v3_regression import check_archive

    rows, policy = check_archive()
    duplicate = copy.deepcopy(rows)
    duplicate[0]["question"] = protocol.read_rows(protocol.PRIOR)[0]["question"]
    with pytest.raises(ValueError, match="exposed question"):
        protocol.validate_new(duplicate, load_chunks(), policy)
    missing = [r for r in rows if not (r["task"] == "Email" and r.get("score") == 0)]
    with pytest.raises(ValueError, match="coverage"):
        protocol.validate_new(missing, load_chunks(), policy)
    leaked = copy.deepcopy(rows)
    leaked[0]["group"] = "different-group-for-the-same-evidence"
    with pytest.raises(ValueError, match="leakage"):
        protocol.validate_new(leaked, load_chunks(), policy)


def test_archive_detects_modified_data_or_seal(monkeypatch):
    from scripts import eval_rag_v3_regression as archive

    monkeypatch.setattr(archive, "test_fingerprint", lambda: {"tampered": "hash"})
    with pytest.raises(ValueError, match="modified"):
        archive.check_archive()


def test_changed_policy_still_blocks_the_original_independent_test_gate(monkeypatch):
    import sys

    model = Mock(side_effect=AssertionError("must reject changed policy before model loading"))
    monkeypatch.setattr(protocol, "get_retriever", model)
    monkeypatch.setattr(protocol, "policy_fingerprint", lambda: {"changed": "hash"})
    monkeypatch.setattr(sys, "argv", ["eval_rag_v3", "--run", "--allow-test"])
    with pytest.raises(SystemExit) as exc:
        protocol.main()
    assert exc.value.code == 2
    model.assert_not_called()


def test_real_evaluation_rejects_a_stale_index_before_queries():
    engine = Mock(chunks=[], dense=object())
    with pytest.raises(ValueError, match="vector index"):
        protocol.evaluate([], engine)
    engine.retrieve.assert_not_called()
