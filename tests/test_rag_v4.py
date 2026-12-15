"""Spelling interface retrieval regressions; never substitute for held-out metrics."""
from __future__ import annotations

import pytest

from src.rag.corpus import load_chunks
from src.rag.ranking import interface_topics, metadata_kind, parse_intent
from src.rag.retrieval import HybridRetriever
from src.rag.rewrite import query_variants

DEV_SPELLING = [
    "托福写邮件或学术讨论，输入界面会替我自动检查拼写吗？",
    "Can I rely on a spelling checker when writing a TOEFL Discussion reply?",
    "TOEFL Email 有没有 spellcheck 功能？",
    "托福编辑器会给拼错的单词标红吗？",
    "Does the TOEFL writing editor flag misspelled words?",
    "TOEFL Discussion supports spell-checking in its interface?",
    "托福写作输入时有自动拼写校对工具吗？",
    "Can the TOEFL Email editor automatically correct typos?",
]
DEV_COUNT = [
    "托福Email输入界面能查看词数统计吗？",
    "Does TOEFL Discussion provide a word counter?",
    "托福邮件和讨论题有字数统计功能吗？",
]
DEV_BOTH = [
    "托福输入界面的词数统计和拼写检查各有什么功能？",
    "Does the TOEFL word counter also provide spell-check?",
]


@pytest.mark.parametrize("question", DEV_SPELLING)
def test_spelling_interface_route_outweighs_incidental_subtask_bonus(question):
    assert interface_topics(question) == {"spelling"}
    assert metadata_kind(question) == "tools"
    hits = HybridRetriever(load_chunks()).retrieve(query_variants(question), mode="bm25", optimized=True, candidate_k=24)
    assert hits[0].chunk.section.endswith("Writing 拼写检查")
    assert len(hits) == 6


@pytest.mark.parametrize("question", DEV_COUNT + DEV_BOTH)
def test_word_counter_and_spelling_remain_distinct(question):
    hits = HybridRetriever(load_chunks()).retrieve(query_variants(question), mode="bm25", optimized=True, candidate_k=24)
    sections = {h.chunk.section.split(" > ")[-1] for h in hits}
    assert "Email 与 Discussion 词数统计" in sections
    if question in DEV_BOTH:
        assert "Writing 拼写检查" in sections


@pytest.mark.parametrize("question", [
    "TOEFL Email Score 4 lexical and grammatical errors",
    "托福写作拼写错误如何扣分？",
    "Does spelling affect the TOEFL writing rubric?",
])
def test_assessment_is_not_automatically_an_interface_question(question):
    assert not interface_topics(question)


def test_explicit_score_still_wins_over_a_tool_mention():
    assert not parse_intent("TOEFL Email Score 4 spelling checker").metadata
    hits = HybridRetriever(load_chunks()).retrieve(["TOEFL Email Score 4 spelling checker"], mode="bm25", optimized=True, candidate_k=24)
    assert hits[0].chunk.section.endswith("Score 4 — A generally successful response")
