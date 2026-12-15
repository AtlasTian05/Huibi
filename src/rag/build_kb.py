"""Build an idempotent local Chroma corpus: python -m src.rag.build_kb.

Models must already be cached. Upsert first, prune stale IDs only after success.
Restart the API after rebuilding so its in-process lexical cache is refreshed.
"""
from __future__ import annotations

from src.rag.corpus import EMBEDDING_MODEL, KB_DIR, PERSIST_DIR, load_chunks


def load_kb_documents() -> list[dict]:
    return [{"id": c.id, "content": c.text,
             "metadata": {"source": c.source, "section": c.section, "chunk_id": c.id}}
            for c in load_chunks(KB_DIR)]


def main():
    from chromadb.config import Settings
    from langchain_community.embeddings import HuggingFaceEmbeddings
    from langchain_community.vectorstores import Chroma

    docs = load_kb_documents()
    if not docs:
        raise FileNotFoundError(f"{KB_DIR} 下没有 Markdown 知识库素材")
    embeddings = HuggingFaceEmbeddings(model_name=EMBEDDING_MODEL, model_kwargs={"local_files_only": True, "device": "cpu"})
    store = Chroma(persist_directory=str(PERSIST_DIR), embedding_function=embeddings,
                   client_settings=Settings(anonymized_telemetry=False, is_persistent=True))
    previous = set(store.get()["ids"])
    identities = [d["id"] for d in docs]
    store.add_texts(texts=[d["content"] for d in docs], metadatas=[d["metadata"] for d in docs], ids=identities)
    stale = previous - set(identities)
    if stale:
        store.delete(ids=sorted(stale))
    print(f"已构建向量库，共 {len(docs)} 个唯一 chunk，清理 {len(stale)} 个旧 chunk：{PERSIST_DIR}")


if __name__ == "__main__":
    main()
