"""
Re-embed and re-index all stored chunks with the CURRENT embedding model.

Run this after changing EMBEDDING_MODEL / EMBEDDING_DIM. Existing vectors were
produced by the previous model and are filtered out of search by the embedding
version guard, so retrieval returns nothing for them until you re-index.

Chunk text is read back from the FTS index (metadata store), so the original
source files are NOT needed. Vectors are re-upserted under the same chunk_id,
which overwrites the stale vector in place (no orphans).

Usage (from backend/):
    python scripts/reindex_embeddings.py                 # all collections
    python scripts/reindex_embeddings.py --collection col_xxx
    python scripts/reindex_embeddings.py --stats         # show version counts, no work
    python scripts/reindex_embeddings.py --batch-size 64
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.core.llm_client import embed_texts  # noqa: E402
from app.db.metadata_store import get_metadata_store  # noqa: E402
from app.db.vector_store import get_vector_store  # noqa: E402


def _print_stats(vector_store) -> None:
    stats = vector_store.version_stats()
    if not stats:
        print("  (vector store is empty)")
        return
    for version, count in sorted(stats.items()):
        print(f"  {version}: {count} vectors")


def main() -> int:
    parser = argparse.ArgumentParser(description="Re-index embeddings with the current model.")
    parser.add_argument("--collection", help="Limit re-indexing to one collection_id.")
    parser.add_argument("--batch-size", type=int, default=64, help="Embedding batch size.")
    parser.add_argument("--stats", action="store_true", help="Print version counts and exit.")
    parser.add_argument(
        "--recreate-index", action="store_true",
        help="Drop and rebuild the vector index with the configured HNSW build "
             "params (M, construction_ef). Re-embeds ALL chunks. Cannot be scoped "
             "to one collection.",
    )
    args = parser.parse_args()

    settings = get_settings()
    store = get_metadata_store()
    vector_store = get_vector_store()
    target_version = settings.embedding_version

    print("Embedding version stats (before):")
    _print_stats(vector_store)
    print(f"\nTarget (current) embedding version: {target_version}")

    if args.stats:
        return 0

    if args.recreate_index:
        from app.db.vector_store import hnsw_metadata
        print(f"\nRebuilding vector index with HNSW params: {hnsw_metadata(settings)}")
        vector_store.recreate_collection()
        args.collection = None  # a rebuilt index must be fully repopulated

    chunks = store.list_all_chunks(collection_id=args.collection)
    if not chunks:
        print("No chunks found to re-index.")
        return 0

    print(f"Re-embedding {len(chunks)} chunks in batches of {args.batch_size}...")
    done = 0
    for start in range(0, len(chunks), args.batch_size):
        batch = chunks[start : start + args.batch_size]
        embeddings = embed_texts([c.text for c in batch])
        vector_store.add(batch, embeddings, target_version)
        done += len(batch)
        print(f"  re-indexed {done}/{len(chunks)}")

    print("\nEmbedding version stats (after):")
    _print_stats(vector_store)
    print("\nDone.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
