"""Does the current chunker produce the SAME chunks as the original algorithm?

The production-readiness pass changed how the chunker counts tokens (linear-time windows for
very long text, and an incremental upper bound instead of re-tokenizing the whole growing
chunk for every line). Those changes must not move a single chunk boundary on real documents,
because chunk boundaries decide what is retrievable. This parses every file of a corpus with
the CURRENT parser, then chunks each text node twice - with a verbatim copy of the original
algorithm over plain tiktoken, and with app.services.ingestion.chunker - and compares.

    python scripts/check_chunking_equivalence.py [corpus_dir ...]
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.core.config import get_settings  # noqa: E402
from app.core.tokens import _get_encoding  # noqa: E402
from app.services.ingestion import chunker  # noqa: E402
from app.services.ingestion.parsers import parse_document_structured  # noqa: E402
from app.services.ingestion.structure import prepare_document  # noqa: E402

ENC = _get_encoding()


def n_tokens(text: str) -> int:
    return len(ENC.encode(text, disallowed_special=())) if text else 0


def original_recursive(text: str, chunk_size: int, chunk_overlap: int) -> list[str]:
    """The pre-change _chunk_recursive, verbatim, over plain (unwindowed) tiktoken."""
    if not text.strip():
        return []
    paragraphs = [p.strip() for p in text.split("\n") if p.strip()]
    chunks: list[str] = []
    current = ""
    for para in paragraphs:
        candidate = f"{current}\n{para}" if current else para
        if n_tokens(candidate) <= chunk_size:
            current = candidate
            continue
        if current:
            chunks.append(current)
        if n_tokens(para) > chunk_size:
            tokens = ENC.encode(para, disallowed_special=())
            chunks.extend(ENC.decode(tokens[i:i + chunk_size]) for i in range(0, len(tokens), chunk_size))
            current = ""
        else:
            current = para
    if current:
        chunks.append(current)
    if chunk_overlap > 0 and len(chunks) > 1:
        out = [chunks[0]]
        for prev, curr in zip(chunks, chunks[1:]):
            prev_tokens = ENC.encode(prev, disallowed_special=())
            tail = prev_tokens[-chunk_overlap:] if len(prev_tokens) > chunk_overlap else prev_tokens
            out.append(f"{ENC.decode(tail)}\n{curr}")
        chunks = out
    return chunks


def main() -> int:
    settings = get_settings()
    dirs = [Path(a) for a in sys.argv[1:]] or [BACKEND / "benchmarks" / "quality" / "corpus"]
    files = sorted(p for d in dirs for p in d.rglob("*") if p.suffix.lower() in {".pdf", ".docx", ".txt", ".md", ".csv", ".xlsx"})
    total_nodes = total_chunks = mismatched = 0
    for path in files:
        doc = parse_document_structured(str(path), path.name, settings)
        prepare_document(doc, settings)
        for node in doc.nodes:
            text = getattr(node, "text", "") or ""
            if not text.strip():
                continue
            total_nodes += 1
            old = original_recursive(text, settings.chunk_size, settings.chunk_overlap)
            new = chunker._chunk_recursive(text, settings.chunk_size, settings.chunk_overlap)
            total_chunks += len(new)
            if old != new:
                mismatched += 1
                print(f"MISMATCH {path.name} node {getattr(node, 'order', '?')}: {len(old)} vs {len(new)} chunks")
    print(f"{len(files)} files, {total_nodes} text nodes, {total_chunks} chunks: "
          f"{'IDENTICAL' if not mismatched else f'{mismatched} node(s) differ'}")
    return 1 if mismatched else 0


if __name__ == "__main__":
    sys.exit(main())
