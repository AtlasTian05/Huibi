"""RAG contracts are offline; fake dense/LLM boundaries do not prove model quality."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.eval_rag import evaluate
from src.rag.corpus import ROOT, Chunk, chunk_id, load_chunks
from src.rag.evaluation import answer_f1, resolve_relevant, retrieval_metrics
from src.rag.retrieval import BM25, HybridRetriever, fuse, get_retriever, tokenize
from src.rag.rewrite import query_variants, review_query
from src.rag.synthesis import SynthesisError, tree_answer, tree_context


def chunk(text, source="exam_rubrics/general.md", section=""):
    return Chunk(chunk_id(source, text), text, source, section)


def test_corpus_stable_and_heading_aware(tmp_path):
    (tmp_path / "rubric.md").write_text("# IELTS\nIntro\n## Task 1\n### Band 7\nOverview\n## Task 2\n### Band 7\nPosition\n")
    (tmp_path / "._rubric.md").write_text("hidden metadata")
    first = load_chunks(tmp_path)
    assert first == load_chunks(tmp_path)
    assert len(first) == 3
    assert first[1].section == "IELTS > Task 1 > Band 7"
    assert first[2].section == "IELTS > Task 2 > Band 7"
    assert first[1].id != first[2].id
    with pytest.raises(ValueError):
        load_chunks(tmp_path, overlap=500)


def test_chunking_never_drops_body(tmp_path):
    text = "".join(f"{i:04d}" for i in range(301))
    (tmp_path / "x.md").write_text(text)
    chunks = load_chunks(tmp_path, chunk_size=500, overlap=50)
    assert chunks[0].text + chunks[1].text[50:] + chunks[2].text[50:] == text


def test_bm25_bilingual_and_filter():
    a, b = chunk("语法主谓一致 Grammar"), chunk("IELTS lexical vocabulary", "exam_rubrics/ielts.md")
    index = BM25([a, b])
    assert index.search("主谓一致", 3) == [a]
    assert index.search("vocabulary", 3, a.source) == []
    assert index.search("vocabulary", 3) == [b]
    assert index.search("", 3) == []
    assert BM25([]).search("grammar", 3) == []
    assert "主谓" in tokenize("主谓一致")


def test_rrf_deduplicates_with_stable_ties():
    a, b = chunk("a"), chunk("b")
    hits = fuse([("dense", [a, a, b]), ("bm25", [b, a])], 3)
    assert len(hits) == 2
    assert next(h for h in hits if h.chunk == a).score == pytest.approx(1 / 61 + 1 / 62)
    assert all(len(h.routes) == 2 for h in hits)


def test_dense_and_bm25_recall_and_source_guard():
    a, b = chunk("主谓一致 grammar"), chunk("irrelevant", "other.md")
    store = Mock()
    store.similarity_search.return_value = [SimpleNamespace(page_content=b.text, metadata={"source": b.source})]
    engine = HybridRetriever([a, b], store)
    hits = engine.retrieve(["主谓一致"], k=2, candidate_k=2)
    assert {h.chunk.id for h in hits} == {a.id, b.id}
    filtered = engine.retrieve(["主谓一致"], k=2, candidate_k=2, source=a.source)
    assert [h.chunk.id for h in filtered] == [a.id]
    store.similarity_search.assert_called_with("主谓一致", k=2, filter={"source": a.source})


def test_source_fallback_only_on_total_miss():
    a = chunk("grammar", "other.md")
    engine = HybridRetriever([a])
    assert engine.retrieve(["grammar"], source="missing.md")[0].chunk == a
    assert engine.retrieve(["grammar"], source="missing.md", fallback=False) == []


def test_dense_unavailable_is_not_a_dense_benchmark():
    engine = HybridRetriever([chunk("grammar")])
    with pytest.raises(RuntimeError):
        engine.retrieve(["grammar"], mode="dense")
    with pytest.raises(RuntimeError):
        evaluate([{"id": "x"}], engine, mode="local")


def test_hybrid_failure_is_explicit_but_sparse_still_works():
    a = chunk("grammar")
    store = Mock()
    store.similarity_search.side_effect = OSError("unavailable")
    engine = HybridRetriever([a], store)
    with pytest.warns(RuntimeWarning, match="仅使用词法召回"):
        assert engine.retrieve(["grammar"])[0].chunk == a
    with pytest.raises(OSError):
        engine.retrieve(["grammar"], mode="dense")


def test_missing_index_uses_real_markdown_without_rag_dependencies(tmp_path):
    (tmp_path / "sample.md").write_text("# Grammar\nsubject verb agreement 主谓一致")
    with pytest.warns(RuntimeWarning, match="BM25"):
        engine = get_retriever(tmp_path, tmp_path / "not-built")
    assert engine.dense is None
    assert engine.retrieve(["主谓一致"])[0].chunk.source == "sample.md"
    get_retriever.cache_clear()


def test_rewrite_preserves_original_constraints_and_caps_queries():
    original = "雅思 Task 1 Band 7 不是 Task 2，词汇错误能否偶发？"
    model = Mock(return_value='{"queries":["IELTS vocabulary", "another query", "ignored"]}')
    queries = query_variants(original, complete=model)
    assert queries[0] == original
    assert len(queries) == 3
    assert all(q.startswith(original) for q in queries)
    assert "Lexical Resource" in queries[1]
    assert query_variants("  ") == []


@pytest.mark.parametrize("raw", ["not json", '[]', '{"queries":"bad"}'])
def test_invalid_rewrite_does_not_break_retrieval(raw):
    with pytest.warns(RuntimeWarning):
        assert query_variants("grammar", complete=lambda _: raw) == ["grammar"]


def test_rewrite_failure_and_invalid_candidates():
    with pytest.warns(RuntimeWarning):
        assert query_variants("grammar", complete=Mock(side_effect=RuntimeError("timeout"))) == ["grammar"]
    assert query_variants("grammar", complete=lambda _: '{"queries":[null, 4]}') == ["grammar"]
    assert query_variants("grammar", max_queries=1) == ["grammar"]
    with pytest.raises(ValueError):
        query_variants("grammar", max_queries=0)
    assert "Task 1" in review_query({"exam_subtype": "Task 1", "essay_topic": None})


def test_short_tree_uses_one_answer_call_and_deduplicates():
    a = chunk("A fact")
    model = Mock(return_value=f"事实 [{a.id}]")
    assert tree_answer("问题", [a, a], model) == f"事实 [{a.id}]"
    model.assert_called_once()
    assert model.call_args.args[0].count("A fact") == 1


def test_tree_reduces_all_evidence_with_bounded_groups():
    chunks = [chunk(f"fact-{i} " + "x" * 150) for i in range(12)]
    calls = []

    def summarize(prompt):
        calls.append(prompt)
        return "保留证据"

    context = tree_context("问题", chunks, summarize, context_budget=800, summary_chars=100)
    assert len(context) <= 800
    assert len(calls) > 1
    for c in chunks:
        assert any(c.id in prompt for prompt in calls)
        assert c.id in context
    assert all(len(prompt.split("参考材料：\n", 1)[1]) <= 800 for prompt in calls)


def test_tree_empty_oversized_nonconvergent_and_depth_guard():
    model = Mock()
    assert tree_answer("问题", [], model) == "知识库里没有找到相关内容"
    model.assert_not_called()
    with pytest.raises(SynthesisError, match="单个证据"):
        tree_context("q", [chunk("x" * 1000)], lambda _: "short", context_budget=800, summary_chars=100)
    with pytest.raises(SynthesisError, match="超出预算"):
        tree_context("q", [chunk(str(i) + "x" * 150) for i in range(12)], lambda _: "x" * 101,
                     context_budget=800, summary_chars=100)
    with pytest.raises(SynthesisError):
        tree_context("q", [chunk(str(i) + "x" * 150) for i in range(50)], lambda _: "summary",
                     context_budget=800, summary_chars=100, max_depth=1)


def test_tree_rejects_unknown_source():
    bad_id = "f" * 20
    with pytest.raises(SynthesisError, match="未知来源"):
        tree_context("q", [chunk(str(i) + "x" * 150) for i in range(12)], lambda _: f"[{bad_id}]",
                     context_budget=800, summary_chars=100)


def test_retrieval_metrics_hand_computed():
    scores = retrieval_metrics(["a", "a", "c", "b"], {"a", "b", "d"}, 2)
    assert scores == {"precision": 0.5, "recall": 1 / 3, "f1": 0.4}
    assert retrieval_metrics([], {"a"}, 3) == {"precision": 0, "recall": 0, "f1": 0}
    assert retrieval_metrics(["a"], {"a"}, 6) == {"precision": 1, "recall": 1, "f1": 1}
    assert retrieval_metrics(["a"], set(), 3)["recall"] == 0
    with pytest.raises(ValueError):
        retrieval_metrics([], set(), 0)


def test_answer_f1_bilingual_multiplicity_citations_and_references():
    assert answer_f1("主谓一致 Grammar", ["主谓一致 grammar"]) == 1
    assert answer_f1("a a b", ["a b b"]) == pytest.approx(2 / 3)
    assert answer_f1("wrong", ["right", "wrong"]) == 1
    assert answer_f1("", ["right"]) == 0
    assert answer_f1("", [""]) == 1
    assert answer_f1("grammar [0123456789abcdef0123]\n\n检索来源：ignored", ["Grammar"]) == 1


def test_all_smoke_labels_resolve_and_offline_ablation_is_reproducible():
    cases = [json.loads(line) for line in (ROOT / "data/eval/rag_cases.jsonl").read_text().splitlines()]
    engine = HybridRetriever(load_chunks())
    assert all(resolve_relevant(case, engine.chunks) for case in cases)
    report = evaluate(cases, engine)
    assert report == evaluate(cases, engine)
    assert report["case_count"] == 14
    assert set(report["summary"]) == {"bm25_original", "bm25_expanded"}
    assert all(row["answer_f1"] is None for row in report["cases"])
    assert report["summary"]["bm25_original"]["answer_f1"] is None
    with pytest.raises(ValueError, match="anchor not found"):
        resolve_relevant({"id": "stale", "evidence": [{"source": "missing", "quote": "bad"}]}, engine.chunks)


def test_live_evaluation_tracks_answers_without_claiming_mock_quality():
    a = chunk("grammar")
    store = Mock()
    store.similarity_search.return_value = [SimpleNamespace(page_content=a.text,
                                                           metadata={"source": a.source, "chunk_id": a.id})]
    engine = HybridRetriever([a], store)
    case = {"id": "fake-boundary", "question": "grammar", "exam": "GENERAL",
            "evidence": [{"source": a.source, "quote": "grammar"}], "answers": ["grammar"]}
    complete = lambda prompt: '{"queries":[]}' if '"queries"' in prompt else "grammar"  # noqa: E731
    report = evaluate([case], engine, mode="live", complete=complete)
    assert report["summary"]["hybrid_llm_rewrite_tree"]["answer_f1"] == 1


def test_node_and_qa_use_new_service(monkeypatch):
    from src.agents import nodes
    from src.rag import service
    from src.rag.retrieval import Hit

    a = chunk("真实知识库规则")
    monkeypatch.setattr(service, "retrieve", lambda *args, **kwargs: [Hit(a, 0.1, ("bm25:0",))])
    state = nodes.retrieval_agent_node({"essay_text": "essay", "exam_subtype": "Task 1"})
    assert a.id in state["retrieved_context"][0]
    assert state["retrieved_sources"][0]["routes"] == ["bm25:0"]
    model = Mock(return_value=f"规则 [{a.id}]")
    answer = service.answer_question("规则？", complete=model)
    assert a.source in answer
    assert "检索来源" in answer
    monkeypatch.setattr(service, "answer_question", lambda q, e: "new RAG")
    assert nodes.answer_kb_question("question") == "new RAG"


def test_qa_missing_evidence_is_explicit_general_advice(monkeypatch):
    from src.rag import service

    monkeypatch.setattr(service, "retrieve", lambda *args, **kwargs: [])
    answer = service.answer_question("question", complete=lambda _: "general advice")
    assert answer.startswith("以下为通用英语写作建议（非知识库原文）")
    assert "检索来源" not in answer


def test_paths_are_independent_of_current_directory(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert load_chunks()
    assert Path(ROOT / "data/eval/rag_cases.jsonl").is_file()


def test_final_answer_rejects_unknown_source():
    a = chunk("fact")
    with pytest.raises(SynthesisError, match="回答包含未知来源"):
        tree_answer("q", [a], lambda _: "made up [ffffffffffffffffffff]")


def test_model_adapter_rejects_truncated_or_empty_response(monkeypatch):
    from src.agents import llm
    from src.rag.service import model_complete

    model = Mock()
    monkeypatch.setattr(llm, "get_chat_model_with_fallback", lambda: model)
    model.invoke.return_value = SimpleNamespace(content="partial", response_metadata={"finish_reason": "length"})
    with pytest.raises(RuntimeError, match="截断"):
        model_complete("q")
    model.invoke.return_value = SimpleNamespace(content="", response_metadata={})
    with pytest.raises(RuntimeError, match="空文本"):
        model_complete("q")


def test_live_evaluation_does_not_hide_rewrite_failure():
    a = chunk("grammar")
    store = Mock()
    store.similarity_search.return_value = [SimpleNamespace(page_content=a.text, metadata={"source": a.source})]
    case = {"id": "fake-boundary", "question": "grammar", "exam": "GENERAL",
            "evidence": [{"source": a.source, "quote": "grammar"}], "answers": ["grammar"]}
    with pytest.raises(RuntimeWarning, match="问题改写不可用"):
        evaluate([case], HybridRetriever([a], store), mode="live", complete=lambda _: "not JSON")


def test_build_upserts_before_pruning_and_persists_with_telemetry_off(monkeypatch, tmp_path):
    import sys

    from src.rag import build_kb, retrieval

    events = []
    settings = []
    a = chunk("a fact")

    def config(**kwargs):
        settings.append(kwargs)
        return SimpleNamespace(**kwargs)

    store = Mock()
    store.get.return_value = {"ids": ["old-id", a.id]}
    store.add_texts.side_effect = lambda **kwargs: events.append(("upsert", kwargs))
    store.delete.side_effect = lambda **kwargs: events.append(("delete", kwargs))
    factory = Mock(return_value=store)
    monkeypatch.setitem(sys.modules, "chromadb.config", SimpleNamespace(Settings=config))
    monkeypatch.setitem(sys.modules, "langchain_community.embeddings", SimpleNamespace(HuggingFaceEmbeddings=Mock()))
    monkeypatch.setitem(sys.modules, "langchain_community.vectorstores", SimpleNamespace(Chroma=factory))
    monkeypatch.setattr(build_kb, "load_kb_documents", lambda: [
        {"id": a.id, "content": a.text, "metadata": {"source": a.source, "chunk_id": a.id}}])
    monkeypatch.setattr(build_kb, "PERSIST_DIR", tmp_path)
    build_kb.main()
    assert events[0][0] == "upsert"
    assert events[0][1]["ids"] == [a.id]
    assert events[1] == ("delete", {"ids": ["old-id"]})
    assert retrieval.open_dense(tmp_path) is store
    assert settings == [{"anonymized_telemetry": False, "is_persistent": True}] * 2
    events.clear()
    store.add_texts.side_effect = OSError("embedding failed")
    with pytest.raises(OSError):
        build_kb.main()
    assert not events  # failed upsert must never prune a previously usable index


def test_chroma_database_errors_are_translated_for_safe_fallback(monkeypatch):
    import sys

    from src.rag.retrieval import _vector_call

    class FakeChromaError(Exception):
        pass

    monkeypatch.setitem(sys.modules, "chromadb.errors", SimpleNamespace(ChromaError=FakeChromaError))
    with pytest.raises(RuntimeError, match="Chroma unavailable"):
        _vector_call(Mock(side_effect=FakeChromaError("readonly database")))
