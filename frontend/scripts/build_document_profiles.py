"""
CLI: build (or rebuild) document-level routing profiles.

New documents get a profile at ingestion time. This script exists for the
documents that were ingested before routing existed, and for rebuilding after a
re-index.

It reuses the ALREADY-STORED chunk embeddings, so it costs no tokens and makes
no call to the embedding endpoint — a profile is just the normalized mean of
vectors the index already holds.

Usage (from backend/):
    python scripts/build_document_profiles.py                 # every collection
    python scripts/build_document_profiles.py --collection coll_abc
    python scripts/build_document_profiles.py --rebuild       # overwrite existing
    python scripts/build_document_profiles.py --verify
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.db.metadata_store import get_metadata_store  # noqa: E402
from app.db.vector_store import get_vector_store  # noqa: E402
from app.services.retrieval.document_router import build_profile_from_embeddings  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Build document routing profiles.")
    parser.add_argument("--collection", action="append", help="Limit to these collection ids.")
    parser.add_argument("--rebuild", action="store_true", help="Overwrite existing profiles.")
    parser.add_argument("--verify", action="store_true", help="Report coverage and exit.")
    args = parser.parse_args()

    settings = get_settings()
    store = get_metadata_store()
    vectors = get_vector_store()
    version = settings.embedding_version

    collections = [
        c for c in store.list_collections()
        if not args.collection or c.id in args.collection
    ]

    if args.verify:
        for collection in collections:
            documents = store.list_documents(collection.id)
            profiles = store.count_document_profiles(collection.id)
            print(
                f"  {collection.id}: {profiles}/{len(documents)} document(s) profiled"
                + ("" if profiles >= len(documents) else "   <- incomplete")
            )
        return 0

    built = skipped = empty = 0
    for collection in collections:
        existing = {
            p["document_id"] for p in store.list_document_profiles(collection.id, version)
        }
        for document in store.list_documents(collection.id):
            if document.id in existing and not args.rebuild:
                skipped += 1
                continue
            nodes = store.list_nodes(document_id=document.id)
            if not nodes:
                empty += 1
                continue
            stored = vectors.get_embeddings([n.chunk_id for n in nodes])
            profile = build_profile_from_embeddings(
                document_id=document.id,
                collection_id=collection.id,
                embeddings=[v for v in stored.values() if v],
                embedding_version=version,
                tenant_id=document.tenant_id,
                title=document.filename,
                section_paths=[n.section_path for n in nodes],
            )
            if profile is None:
                # No stored vectors under the CURRENT embedding version. That is
                # a real finding, not a no-op: this document cannot be retrieved
                # by the dense path either, and needs a re-index.
                print(f"  ! {document.id} ({document.filename}): no vectors under {version}")
                empty += 1
                continue
            store.upsert_document_profile(**profile)
            built += 1
            print(
                f"  {document.id} ({document.filename}): profiled from "
                f"{profile['chunk_count']} chunk vector(s)"
            )

    print(f"\nBuilt {built}, skipped {skipped} (already profiled), {empty} without vectors.")
    if built:
        print("Enable routing with DOCUMENT_ROUTING_ENABLED=true (see ROUTING_MIN_DOCUMENTS).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
