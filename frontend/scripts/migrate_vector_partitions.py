"""
CLI: migrate the legacy shared Chroma index into per-knowledge-base partitions.

Why this exists: a metadata-filtered Chroma query scans its matched set instead
of traversing HNSW, so a single shared index makes every query cost grow with
the whole corpus. Partitioning moves the collection_id + embedding_version
filters into the index NAME, leaving the hot path unfiltered. See
app/db/vector_store.py for the measurements.

Safety properties (§37):
  * Non-destructive. Legacy vectors are COPIED, never moved or deleted, so
    setting VECTOR_INDEX_PARTITIONED back to false restores the previous
    behaviour with no data loss. `--prune-legacy` is opt-in and separate.
  * Idempotent. Re-running upserts the same ids into the same partitions.
  * Offline-safe. Stored embeddings are reused verbatim; the embedding
    endpoint is never called, so a migration costs no tokens and no network.

Usage (from backend/):
    python scripts/migrate_vector_partitions.py --dry-run
    python scripts/migrate_vector_partitions.py
    python scripts/migrate_vector_partitions.py --collection coll_abc123
    python scripts/migrate_vector_partitions.py --verify
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.db.metadata_store import get_metadata_store  # noqa: E402
from app.db.vector_store import (  # noqa: E402
    ChromaVectorStore,
    hnsw_metadata,
    partition_name,
)


def build_store(settings) -> ChromaVectorStore:
    """A partition-capable store regardless of VECTOR_INDEX_PARTITIONED.

    The migration must be runnable BEFORE the flag is flipped — that is the
    whole point of a migration — so it constructs its own store with
    partitioning forced on rather than reading the app singleton.
    """
    return ChromaVectorStore(
        settings.chroma_db_dir,
        hnsw_metadata(settings),
        partitioned=True,
        default_embedding_version=settings.embedding_version,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate vectors into per-collection partitions.")
    parser.add_argument("--collection", action="append", default=None,
                        help="Only migrate this collection id (repeatable). Default: all.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Report what would be copied without writing.")
    parser.add_argument("--verify", action="store_true",
                        help="Only report current partition inventory and exit.")
    parser.add_argument("--prune-legacy", action="store_true",
                        help="After a successful migration, delete the migrated rows from the "
                             "legacy shared index. Destructive and irreversible — take a copy "
                             "of the chroma_db directory first.")
    args = parser.parse_args()

    settings = get_settings()
    store = build_store(settings)
    version = settings.embedding_version

    if args.verify:
        _print_inventory(store)
        return 0

    metadata = get_metadata_store()
    collection_ids = args.collection or [c.id for c in metadata.list_collections()]
    if not collection_ids:
        print("No collections found; nothing to migrate.")
        return 0

    print(f"Embedding version: {version}")
    print(f"Collections to migrate: {len(collection_ids)}\n")

    total = 0
    for collection_id in collection_ids:
        target = partition_name(collection_id, version)
        if args.dry_run:
            pending = _legacy_count(store, collection_id, version)
            print(f"  {collection_id} -> {target}: {pending} vector(s) would be copied")
            total += pending
            continue
        written = store.migrate_collection_to_partition(collection_id, version)
        print(f"  {collection_id} -> {target}: {written} vector(s) copied")
        total += written

    print(f"\n{'Would copy' if args.dry_run else 'Copied'} {total} vector(s) in total.")

    if args.prune_legacy and not args.dry_run:
        _prune(store, collection_ids, version)

    if not args.dry_run:
        print("\nNext step: set VECTOR_INDEX_PARTITIONED=true and restart the API.")
        _print_inventory(store)
    return 0


def _legacy_count(store: ChromaVectorStore, collection_id: str, version: str) -> int:
    from app.db.vector_store import build_where

    where = build_where(collection_id, None, version, None)
    result = store.collection.get(where=where, include=[])
    return len(result.get("ids") or [])


def _prune(store: ChromaVectorStore, collection_ids: list[str], version: str) -> None:
    """Delete migrated rows from the legacy index, but only after confirming
    the partition actually holds them — a prune that runs against a failed
    migration would destroy the only copy."""
    from app.db.vector_store import build_where

    inventory = {p["collection_id"]: p["count"] for p in store.list_partitions()}
    for collection_id in collection_ids:
        legacy = _legacy_count(store, collection_id, version)
        migrated = inventory.get(collection_id, 0)
        if migrated < legacy:
            print(
                f"  REFUSING to prune {collection_id}: partition holds {migrated} of "
                f"{legacy} legacy vector(s)."
            )
            continue
        store.collection.delete(where=build_where(collection_id, None, version, None))
        print(f"  Pruned {legacy} legacy vector(s) for {collection_id}.")


def _print_inventory(store: ChromaVectorStore) -> None:
    partitions = store.list_partitions()
    print("\nPartition inventory:")
    if not partitions:
        print("  (none — all vectors are still in the legacy shared index)")
    for partition in partitions:
        print(
            f"  {partition['name']}  collection={partition['collection_id'] or '?'}  "
            f"version={partition['embedding_version'] or '?'}  vectors={partition['count']}"
        )
    print(f"  legacy shared index: {store.collection.count()} vector(s)")


if __name__ == "__main__":
    raise SystemExit(main())
