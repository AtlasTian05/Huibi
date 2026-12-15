"""Shared, dependency-free Markdown chunking with stable, source-aware identities."""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KB_DIR = ROOT / "data/kb"
PERSIST_DIR = Path(os.environ.get("RAG_PERSIST_DIR", str(ROOT / "data/processed/chroma_kb"))).expanduser().resolve()
EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"


@dataclass(frozen=True)
class Chunk:
    id: str
    text: str
    source: str
    section: str = ""

    def render(self) -> str:
        return f"[{self.id}] {self.source} | {self.section}\n{self.text}"


def chunk_id(source: str, text: str) -> str:
    return hashlib.sha256(f"{source}\0{text}".encode()).hexdigest()[:20]


def load_chunks(kb_dir: Path = KB_DIR, chunk_size: int = 500, overlap: int = 50) -> list[Chunk]:
    """Keep heading ancestry (Task 1 vs Task 2, Email vs Discussion) in each chunk.

    Sizes are characters, not tokens. Section bodies are windowed without dropping text.
    Content hashes make repeated builds idempotent and identify changed passages.
    """
    if not 0 <= overlap < chunk_size:
        raise ValueError("require 0 <= overlap < chunk_size")
    chunks: dict[str, Chunk] = {}
    for path in sorted(kb_dir.rglob("*.md")):
        if path.name.startswith("._"):
            continue
        source = path.relative_to(kb_dir).as_posix()
        headings: list[tuple[int, str]] = []
        body: list[str] = []

        def flush() -> None:
            content = "\n".join(body).strip()
            if not content:
                return
            section = " > ".join(title for _, title in headings)
            for start in range(0, len(content), chunk_size - overlap):
                window = content[start:start + chunk_size]
                text = f"{section}\n{window}" if section else window
                identity = chunk_id(source, text)
                chunks[identity] = Chunk(identity, text, source, section)
                if start + chunk_size >= len(content):
                    break

        for line in path.read_text(encoding="utf-8").splitlines():
            heading = re.match(r"^(#{1,6})\s+(.+)$", line)
            if heading:
                flush()
                body.clear()
                level, title = len(heading[1]), heading[2].strip()
                headings = [(depth, text) for depth, text in headings if depth < level]
                headings.append((level, title))
            else:
                body.append(line)
        flush()
    return list(chunks.values())
