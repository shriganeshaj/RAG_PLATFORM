"""
Re-ingest already-uploaded documents through the multimodal pipeline.

Documents ingested before multimodal support hold text chunks only: their
tables were flattened into garbled text and their figures were dropped
entirely. Those documents keep working — retrieval treats them as text, which
is what they are — but they will never return a table or a figure, and they
have no relationship graph.

This script re-parses them from the ORIGINAL uploaded file (still on disk in
UPLOAD_DIR), so no re-upload is needed. For each document it clears the old
chunks, vectors, nodes and edges, then runs the full pipeline: structure
extraction -> vision -> multimodal indexing -> relationship graph.

The document row itself is preserved, so ids, timestamps and collection
membership are unchanged and any saved trace still points at a real document.

Usage (from backend/):
    python scripts/reingest_multimodal.py --stats          # what needs it, no work
    python scripts/reingest_multimodal.py                  # only documents with no nodes
    python scripts/reingest_multimodal.py --all            # every document
    python scripts/reingest_multimodal.py --collection coll_xxx
    python scripts/reingest_multimodal.py --document doc_xxx
    python scripts/reingest_multimodal.py --dry-run

Cost note: every figure costs one vision call, so a large image-heavy corpus
is not free. Start with --collection on one collection to size it.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.api.upload import upload_file_path  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.db.asset_store import get_asset_store  # noqa: E402
from app.db.metadata_store import get_metadata_store  # noqa: E402
from app.db.vector_store import get_vector_store  # noqa: E402
from app.models.schemas import Document, DocumentStatus  # noqa: E402
from app.services.ingestion.ingestion_service import IngestionService  # noqa: E402


def _targets(store, args) -> list[Document]:
    if args.document:
        document = store.get_document(args.document)
        if not document:
            print(f"No such document: {args.document}")
            return []
        return [document]

    collections = store.list_collections()
    if args.collection:
        collections = [c for c in collections if c.id == args.collection]
        if not collections:
            print(f"No such collection: {args.collection}")
            return []

    documents: list[Document] = []
    for collection in collections:
        documents.extend(store.list_documents(collection.id))

    if not args.all:
        # Default: only documents that carry no node records, i.e. those
        # indexed before multimodal support existed.
        documents = [d for d in documents if not store.list_nodes(document_id=d.id, limit=1)]
    return documents


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Re-ingest uploaded documents through the multimodal pipeline."
    )
    parser.add_argument("--collection", help="Limit to one collection_id.")
    parser.add_argument("--document", help="Re-ingest a single document_id.")
    parser.add_argument(
        "--all", action="store_true",
        help="Re-ingest every document, not just those missing node records.",
    )
    parser.add_argument("--stats", action="store_true", help="Report status and exit.")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="List what would be re-ingested without changing anything.",
    )
    args = parser.parse_args()

    settings = get_settings()
    store = get_metadata_store()
    vector_store = get_vector_store()
    asset_store = get_asset_store()

    print(f"Multimodal enabled : {settings.multimodal_enabled}")
    print(f"Tables / images    : {settings.extract_tables} / {settings.extract_images}")
    print(f"Vision             : {settings.vision_enabled} ({settings.vision_model_name})")
    print(f"Node inventory     : {store.count_nodes_by_type() or '(none)'}\n")

    documents = _targets(store, args)
    if not documents:
        print("Nothing to re-ingest.")
        return 0

    print(f"{len(documents)} document(s) selected:")
    missing: list[Document] = []
    for document in documents:
        path = upload_file_path(document.id, document.filename)
        exists = path.is_file()
        if not exists:
            missing.append(document)
        print(f"  {'ok ' if exists else 'MISSING'} {document.id}  {document.filename}"
              f"  (chunks={document.chunk_count})")

    if missing:
        print(f"\n{len(missing)} document(s) have no source file in {settings.upload_dir} "
              f"and will be SKIPPED — re-upload them to index their tables and figures.")

    if args.stats or args.dry_run:
        return 0

    ingestion = IngestionService(store, vector_store)
    succeeded = failed = skipped = 0

    for document in documents:
        path = upload_file_path(document.id, document.filename)
        if not path.is_file():
            skipped += 1
            continue

        print(f"\n--- {document.filename} ({document.id}) ---")
        # Clear the previous indexing so re-parsing cannot orphan old chunks:
        # new chunks get fresh ids, so without this the old ones would linger
        # in search forever.
        store.clear_document_content(document.id)
        vector_store.delete_document(document.id)
        asset_store.delete_document(document.id)
        store.update_document_status(document.id, DocumentStatus.PROCESSING)

        ingestion.ingest(str(path), document.filename, document.id, document.collection_id)

        updated = store.get_document(document.id)
        if updated and updated.status == DocumentStatus.READY:
            succeeded += 1
            print(f"    ready: {updated.chunk_count} nodes "
                  f"(text={updated.text_count}, tables={updated.table_count}, "
                  f"images={updated.image_count})")
        else:
            failed += 1
            print(f"    FAILED: {updated.error if updated else 'document vanished'}")

    print(f"\nDone. {succeeded} re-ingested, {failed} failed, {skipped} skipped.")
    print(f"Node inventory now: {store.count_nodes_by_type()}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
