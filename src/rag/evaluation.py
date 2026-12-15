"""Deterministic retrieval metrics and bilingual answer Token-F1; no LLM judge."""
from __future__ import annotations

import re
from collections import Counter

from src.rag.corpus import Chunk


def retrieval_metrics(predicted: list[str], relevant: set[str], k: int) -> dict[str, float]:
    if k < 1:
        raise ValueError("k must be positive")
    # Deduplicate before cutting off: repeated IDs are never multiple true positives.
    selected = set(list(dict.fromkeys(predicted))[:k])
    tp = len(selected & relevant)
    precision = tp / len(selected) if selected else 0.0
    recall = tp / len(relevant) if relevant else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1}


def answer_tokens(text: str) -> list[str]:
    text = text.split("\n\n检索来源：", 1)[0]
    text = re.sub(r"\[[0-9a-f]{20}\]", "", text.lower())
    return re.findall(r"[㐀-鿿]|[a-z0-9]+", text)


def answer_f1(prediction: str, references: list[str]) -> float:
    if not references:
        raise ValueError("answer references are required")
    pred = Counter(answer_tokens(prediction))
    best = 0.0
    for reference in references:
        gold = Counter(answer_tokens(reference))
        if not pred or not gold:
            score = float(pred == gold)
        else:
            common = sum((pred & gold).values())
            score = 2 * common / (sum(pred.values()) + sum(gold.values()))
        best = max(best, score)
    return best


def resolve_relevant(case: dict, chunks: list[Chunk]) -> set[str]:
    """Exact evidence quote + section + source anchors; fail closed on stale labels."""
    identities = set()
    if not case.get("evidence"):
        raise ValueError(f"{case.get('id')}: no relevance labels")
    for evidence in case["evidence"]:
        matched = {c.id for c in chunks if c.source == evidence["source"]
                   and evidence["quote"] in c.text
                   and ("section_exact" not in evidence or c.section == evidence["section_exact"])
                   and all(term in c.section for term in evidence.get("section_contains", []))}
        if not matched:
            raise ValueError(f"{case['id']}: evidence anchor not found: {evidence['quote']!r}")
        identities.update(matched)
    return identities
