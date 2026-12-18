"""Parse -> clean -> chunk a document and report what ingestion WOULD produce.

No embeddings, no database writes, no LLM calls. Use it to check cleanup and
structure detection on a real file before committing to a re-ingest.

    python scripts/ingest_dryrun.py data/uploads/doc_ba772ef1cae8.pdf --pages 150
    python scripts/ingest_dryrun.py book.pdf --show 6      # print 6 sample chunks
"""
from __future__ import annotations

import argparse
import collections
import statistics
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.core.tokens import count_tokens  # noqa: E402
from app.models.schemas import NodeType  # noqa: E402
from app.services.ingestion.chunker import chunk_text  # noqa: E402
from app.services.ingestion.parsers import parse_document_structured  # noqa: E402
from app.services.ingestion.structure import (  # noqa: E402
    PrepStats, finalize_chunks, pages_for_chunk, prepare_document,
)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("--pages", type=int, help="only N pages (fast iteration)")
    ap.add_argument("--start", type=int, default=1, help="first page of the slice (1-based)")
    ap.add_argument("--show", type=int, default=0, help="print N sample chunks")
    ap.add_argument("--no-clean", action="store_true", help="skip cleanup (the 'before' picture)")
    args = ap.parse_args()

    settings = get_settings().model_copy(update={
        "multimodal_enabled": False,           # text only: this is about structure, not figures
        "ingest_clean_enabled": not args.no_clean,
    })

    path = args.pdf
    if args.pages:
        from pypdf import PdfReader, PdfWriter

        reader, writer = PdfReader(path), PdfWriter()
        for p in reader.pages[args.start - 1: args.start - 1 + args.pages]:
            writer.add_page(p)
        tmp = Path(tempfile.mkdtemp()) / "slice.pdf"
        with tmp.open("wb") as fh:
            writer.write(fh)
        path = str(tmp)

    t0 = time.time()
    parsed = parse_document_structured(path, Path(args.pdf).name, settings)
    t_parse = time.time() - t0
    raw_nodes = sum(1 for n in parsed.nodes if n.node_type == NodeType.TEXT)

    t0 = time.time()
    stats = prepare_document(parsed, settings)
    t_prep = time.time() - t0

    chunks = []  # (node, text, page_start, page_end)
    for node in parsed.nodes:
        if node.node_type != NodeType.TEXT:
            continue
        texts = finalize_chunks(
            chunk_text(node.text, settings.chunk_size, settings.chunk_overlap,
                       strategy=settings.chunk_strategy),
            settings.chunk_size, settings.chunk_min_tokens, stats,
        )
        for t in texts:
            ps, pe = pages_for_chunk(node, t) if node.page_marks else (node.page_number, node.page_end)
            chunks.append((node, t, ps, pe))

    sizes = [count_tokens(t) for _, t, _, _ in chunks]
    print(f"parse {t_parse:.1f}s  clean {t_prep:.1f}s  pages={stats.pages or parsed.page_count}")
    print(f"text nodes: {raw_nodes} raw -> {sum(1 for n in parsed.nodes if n.node_type == NodeType.TEXT)} after cleanup")
    print(f"chunks: {len(chunks)}  tokens min/median/max = {min(sizes)}/{int(statistics.median(sizes))}/{max(sizes)}"
          f"   <120: {sum(s < 120 for s in sizes)}   >1000: {sum(s > 1000 for s in sizes)}")
    print("cleanup:", {k: v for k, v in vars(stats).items() if k != 'running_line_samples'})
    print("running lines removed (samples):", stats.running_line_samples[:8])
    with_meta = sum(1 for n, *_ in chunks if n.section_no)
    multi = sum(1 for _, _, ps, pe in chunks if pe and pe != ps)
    print(f"chunks with section_no: {with_meta}/{len(chunks)}   spanning >1 page: {multi}")
    parvas = collections.Counter(n.part for n, *_ in chunks)
    print("parvas:", dict(parvas.most_common(20)))
    import re
    allt = "\n".join(t for _, t, _, _ in chunks)
    print("residuals in final chunk text ->",
          "soft-hyphen breaks:", len(re.findall(r"[a-z]-\n[a-z]", allt)),
          "| bare page-number lines:", len(re.findall(r"(?m)^\s*\d{1,4}\s*$", allt)),
          "| '(... Parva continued)' lines:", len(re.findall(r"(?m)^\(.*Parva continued\)\s*$", allt)),
          "| 'The Mahabharata' header lines:", len(re.findall(r"(?m)^The Mahabharata\s*$", allt)))
    for i, (n, t, ps, pe) in enumerate(chunks[: args.show]):
        print(f"\n--- chunk {i}  pages {ps}-{pe}  path={n.section_path!r}  parva={n.part!r}  sec={n.section_no!r}")
        print(t[:420].replace("\n", " | "))


if __name__ == "__main__":
    main()
