"""BM25 + dense multi-query recall, fused by reciprocal ranks (no score mixing)."""
from __future__ import annotations

import math
import re
import warnings
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from src.rag.corpus import EMBEDDING_MODEL, KB_DIR, PERSIST_DIR, Chunk, chunk_id, load_chunks
from src.rag.scope import expand_scope, matches_source

_STOPWORDS = set("a an the is are of for to in and or with what how does do can i my writing".split())


def tokenize(text: str) -> list[str]:
    """English words + Han unigrams/bigrams, without a mandatory tokenizer model."""
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOPWORDS]
    for run in re.findall(r"[㐀-鿿]+", text):
        words.extend(run)
        words.extend(run[i:i + 2] for i in range(len(run) - 1))
    return words


def _vector_call(operation, *args, **kwargs):
    """Translate Chroma's non-RuntimeError failures at the optional dependency boundary."""
    try:
        from chromadb.errors import ChromaError
    except ImportError:
        ChromaError = RuntimeError
    try:
        return operation(*args, **kwargs)
    except ChromaError as exc:
        raise RuntimeError(f"Chroma unavailable ({type(exc).__name__})") from exc


class DenseStore(Protocol):
    def similarity_search(self, query: str, **kwargs) -> list: ...


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float
    routes: tuple[str, ...]


class BM25:
    def __init__(self, chunks: list[Chunk]):
        self.chunks = chunks
        self.frequencies = [Counter(tokenize(c.text)) for c in chunks]
        self.lengths = [sum(f.values()) for f in self.frequencies]
        self.average = sum(self.lengths) / max(len(chunks), 1) or 1
        self.df = Counter(term for freq in self.frequencies for term in freq)

    def search(self, query: str, k: int, source: str | tuple[str, ...] | None = None) -> list[Chunk]:
        terms = set(tokenize(query))
        scores = []
        for chunk, freq, length in zip(self.chunks, self.frequencies, self.lengths):
            if not matches_source(chunk.source, source):
                continue
            score = 0.0
            for term in terms:
                tf = freq[term]
                if tf:
                    idf = math.log(1 + (len(self.chunks) - self.df[term] + 0.5) / (self.df[term] + 0.5))
                    score += idf * tf * 2.5 / (tf + 1.5 * (0.25 + 0.75 * length / self.average))
            if score > 0:
                scores.append((score, chunk))
        return [chunk for _, chunk in sorted(scores, key=lambda row: (-row[0], row[1].id))[:k]]


def fuse(rankings: list[tuple[str, list[Chunk]]], k: int, rrf_k: int = 60) -> list[Hit]:
    if k < 1 or rrf_k < 1:
        raise ValueError("k and rrf_k must be positive")
    scores: Counter = Counter()
    chunks, routes = {}, {}
    for name, ranking in rankings:
        seen = set()
        for rank, chunk in enumerate(ranking, 1):
            if chunk.id in seen:
                continue
            seen.add(chunk.id)
            scores[chunk.id] += 1 / (rrf_k + rank)
            chunks[chunk.id] = chunk
            routes.setdefault(chunk.id, []).append(name)
    return [Hit(chunks[cid], score, tuple(routes[cid]))
            for cid, score in sorted(scores.items(), key=lambda row: (-row[1], row[0]))[:k]]


class HybridRetriever:
    def __init__(self, chunks: list[Chunk], dense: DenseStore | None = None):
        self.chunks = chunks
        self.bm25 = BM25(chunks)
        self.dense = dense

    def _dense(self, query: str, k: int, source: str | tuple[str, ...] | None) -> list[Chunk]:
        kwargs = {"k": k}
        if source:
            kwargs["filter"] = {"source": {"$in": list(source)}} if isinstance(source, tuple) else {"source": source}
        docs = _vector_call(self.dense.similarity_search, query, **kwargs)
        return [Chunk(d.metadata.get("chunk_id") or chunk_id(d.metadata.get("source", "unknown"), d.page_content),
                      d.page_content, d.metadata.get("source", "unknown"), d.metadata.get("section", ""))
                for d in docs if matches_source(d.metadata.get("source"), source)]

    def retrieve(self, queries: list[str], *, k: int = 6, candidate_k: int = 12,
                 source: str | tuple[str, ...] | None = None, mode: str = "hybrid", fallback: bool = True, optimized: bool = False) -> list[Hit]:
        if mode not in {"dense", "bm25", "hybrid"}:
            raise ValueError("unknown retrieval mode")
        if k < 1 or candidate_k < k:
            raise ValueError("require candidate_k >= k >= 1")
        if mode == "dense" and self.dense is None:
            raise RuntimeError("Dense baseline requires a built vector index and cached embeddings")
        if optimized and queries and source is None and fallback:
            from src.rag.ranking import parse_intent

            exam = parse_intent(queries[0]).exam
            source = {"IELTS": "exam_rubrics/ielts.md", "TOEFL": "exam_rubrics/toefl.md",
                      "GENERAL": "exam_rubrics/general.md"}.get(exam)
        source = expand_scope(source, [c.source for c in self.chunks])
        rankings = []
        for i, query in enumerate(dict.fromkeys(q.strip() for q in queries if q.strip())):
            if mode != "dense":
                rankings.append((f"bm25:{i}", self.bm25.search(query, candidate_k, source)))
            if mode != "bm25" and self.dense is not None:
                try:
                    rankings.append((f"dense:{i}", self._dense(query, candidate_k, source)))
                except (ValueError, RuntimeError, OSError) as exc:
                    if mode == "dense":
                        raise
                    warnings.warn(f"向量召回失败，仅使用词法召回（{type(exc).__name__}）。", RuntimeWarning)
        if optimized and queries:
            from src.rag.ranking import heading_candidates, rerank

            headings = heading_candidates(queries[0], self.chunks, source)
            if headings:
                rankings.append(("heading:original", headings[:candidate_k]))
            pool_size = len({c.id for _, ranking in rankings for c in ranking})
            pool = fuse(rankings, max(pool_size, k))
            lexical = self.bm25.search("\n".join(queries), candidate_k, source)
            hits = rerank(queries[0], pool, lexical)[:k]
        else:
            hits = fuse(rankings, k)
        if not hits and source and fallback:
            return self.retrieve(queries, k=k, candidate_k=candidate_k, mode=mode, fallback=False, optimized=optimized)
        return hits


def open_dense(persist_dir: Path = PERSIST_DIR):
    """Never download a model in a request thread. Optional imports remain lazy."""
    if not persist_dir.exists():
        raise FileNotFoundError("RAG 向量库未构建")
    from chromadb.config import Settings
    from langchain_community.embeddings import HuggingFaceEmbeddings
    from langchain_community.vectorstores import Chroma

    embeddings = HuggingFaceEmbeddings(model_name=EMBEDDING_MODEL, model_kwargs={"local_files_only": True, "device": "cpu"})
    return _vector_call(Chroma, persist_directory=str(persist_dir), embedding_function=embeddings,
                        client_settings=Settings(anonymized_telemetry=False, is_persistent=True))


@lru_cache(maxsize=4)
def get_retriever(kb_dir: Path = KB_DIR, persist_dir: Path = PERSIST_DIR) -> HybridRetriever:
    chunks = load_chunks(kb_dir)
    dense = None
    try:
        dense = open_dense(persist_dir)
        # Use precisely the vector index corpus; do not fuse stale IDs with fresh Markdown.
        stored = _vector_call(dense.get)
        chunks = [Chunk(meta.get("chunk_id") or chunk_id(meta.get("source", "unknown"), text),
                        text, meta.get("source", "unknown"), meta.get("section", ""))
                  for text, meta in zip(stored["documents"], stored["metadatas"]) if text and meta]
        if not chunks:
            raise ValueError("empty vector corpus")
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        dense = None
        chunks = load_chunks(kb_dir)
        warnings.warn(f"RAG 向量库不可用，仅对本地 Markdown 做 BM25 检索（{type(exc).__name__}）。", RuntimeWarning)
    return HybridRetriever(chunks, dense)
