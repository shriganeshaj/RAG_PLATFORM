"""
Tests for phase 5 of the knowledge-graph layer: entity portability across
IngestionService.clone_from — a cloned document must carry its source's
entities forward WITHOUT re-running LLM extraction, correctly re-resolved
against the (possibly different) target collection.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.db.asset_store import AssetStore
from app.db.metadata_store import MetadataStore
from app.db.vector_store import ChromaVectorStore
from app.models.schemas import Chunk, Document, DocumentStatus, NodeType
from app.services.ingestion.entity_service import clone_entities_for_document
from app.services.ingestion.ingestion_service import IngestionService


def _settings(**overrides):
    base = dict(
        entity_extract_batch_chars=8000, entity_extract_concurrency=1,
        entity_extract_max_tokens=1200,
        entity_extract_type_list=["person", "org", "location", "date", "product", "event", "metric", "other"],
        entity_merge_name_similarity_threshold=0.85, entity_merge_context_similarity_floor=0.65,
        entity_merge_context_chars=200,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


# ─── entity_service.clone_entities_for_document ────────────────────────────

def _seed_source_entities(store: MetadataStore):
    """src_doc has two nodes; n1 mentions Acme (org), n2 mentions Bob
    (person), and there's an 'employs' relation between them."""
    store.create_document(Document(id="src_doc", collection_id="col_source", filename="f.pdf", status=DocumentStatus.READY))
    store.add_nodes([
        Chunk(chunk_id="n1", document_id="src_doc", collection_id="col_source", page_number=1, text="Acme text", node_type=NodeType.TEXT),
        Chunk(chunk_id="n2", document_id="src_doc", collection_id="col_source", page_number=1, text="Bob text", node_type=NodeType.TEXT),
    ])
    acme, _ = store.get_or_create_entity("col_source", "Acme Corp", "org")
    bob, _ = store.get_or_create_entity("col_source", "Bob Smith", "person")
    store.add_entity_mentions([
        (acme.entity_id, "n1", "src_doc", "col_source", "Acme Corp", "Acme announced results"),
        (bob.entity_id, "n2", "src_doc", "col_source", "Bob Smith", "Bob Smith is the CEO"),
    ])
    store.add_entity_relations([(bob.entity_id, acme.entity_id, "is CEO of", "src_doc", "n2", "col_source")])
    return acme, bob


def test_clone_entities_reresolves_into_target_collection(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    _seed_source_entities(store)
    id_map = {"n1": "new_n1", "n2": "new_n2"}

    entity_count, relation_count = clone_entities_for_document(
        "src_doc", "new_doc", "col_target", id_map, store, _settings(), vector_store=None,
    )

    assert entity_count == 2
    assert relation_count == 1

    target_entities = store.list_entities("col_target")
    assert {e.canonical_name for e in target_entities} == {"Acme Corp", "Bob Smith"}
    # Genuinely NEW entity rows in the target collection, not the source's ids.
    source_ids = {e.entity_id for e in store.list_entities("col_source")}
    assert all(e.entity_id not in source_ids for e in target_entities)

    mentions = store.get_entities_for_nodes(["new_n1", "new_n2"])
    assert {r.name for r in mentions["new_n1"]} == {"Acme Corp"}
    assert {r.name for r in mentions["new_n2"]} == {"Bob Smith"}


def test_clone_entities_merges_into_existing_target_entity(tmp_path):
    """If the TARGET collection already has an entity with the exact same
    normalized name/type, cloning must reuse it (Tier 1) rather than
    creating a duplicate — the clone path goes through the same resolution
    logic as fresh extraction."""
    store = MetadataStore(str(tmp_path / "meta.db"))
    _seed_source_entities(store)
    existing_target_acme, _ = store.get_or_create_entity("col_target", "Acme Corp", "org")

    clone_entities_for_document(
        "src_doc", "new_doc", "col_target", {"n1": "new_n1", "n2": "new_n2"}, store, _settings(),
    )

    target_entities = store.list_entities("col_target")
    acme_rows = [e for e in target_entities if e.canonical_name == "Acme Corp"]
    assert len(acme_rows) == 1
    assert acme_rows[0].entity_id == existing_target_acme.entity_id
    assert acme_rows[0].document_count == 1  # only new_doc: this collection never had src_doc


def test_clone_entities_no_source_entities_is_noop(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_document(Document(id="empty_src", collection_id="col_source", filename="f.pdf", status=DocumentStatus.READY))
    result = clone_entities_for_document("empty_src", "new_doc", "col_target", {}, store, _settings())
    assert result == (0, 0)


def test_clone_entities_skips_mention_on_unmapped_node(tmp_path):
    """A mention pointing at a node missing from id_map (shouldn't normally
    happen — every source node is cloned) degrades gracefully rather than
    raising or crashing the whole clone."""
    store = MetadataStore(str(tmp_path / "meta.db"))
    _seed_source_entities(store)

    # id_map only covers n1, not n2 -- simulates a partial/inconsistent map.
    entity_count, relation_count = clone_entities_for_document(
        "src_doc", "new_doc", "col_target", {"n1": "new_n1"}, store, _settings(),
    )

    assert entity_count == 2  # both entities still resolved...
    mentions = store.get_entities_for_nodes(["new_n1"])
    assert "new_n1" in mentions  # ...but only n1's mention was actually persisted
    assert relation_count == 0  # relation needs n2's mapped node id too; dropped


# ─── IngestionService.clone_from wiring ─────────────────────────────────────

def _services(tmp_path):
    meta_store = MetadataStore(str(tmp_path / "meta.db"))
    vector_store = ChromaVectorStore(str(tmp_path / "chroma"))
    asset_store = AssetStore(root=str(tmp_path / "assets"))
    svc = IngestionService(meta_store, vector_store, asset_store=asset_store)
    return meta_store, vector_store, asset_store, svc


def _seed_full_source_document(meta_store, vector_store):
    source = Document(
        id="src_doc", collection_id="col_source", filename="source.pdf",
        status=DocumentStatus.READY, page_count=1, chunk_count=1,
        text_count=1, table_count=0, image_count=0, entity_count=1,
        content_hash="hash_a", pipeline_version="pv1",
    )
    meta_store.create_document(source)
    node = Chunk(chunk_id="n1", document_id="src_doc", collection_id="col_source",
                 page_number=1, text="Acme Corp reported results.", node_type=NodeType.TEXT, node_index=0)
    meta_store.add_nodes([node])
    meta_store.add_chunks_to_fts([node])
    vector_store.add([node], [[1.0, 0.0]], embedding_version="test@2")

    acme, _ = meta_store.get_or_create_entity("col_source", "Acme Corp", "org")
    meta_store.add_entity_mentions([(acme.entity_id, "n1", "src_doc", "col_source", "Acme Corp", "Acme reported")])
    return source


def test_clone_from_carries_entities_when_enabled(tmp_path):
    meta_store, vector_store, asset_store, svc = _services(tmp_path)
    source = _seed_full_source_document(meta_store, vector_store)
    meta_store.create_document(Document(id="new_doc", collection_id="col_target", filename="source.pdf", status=DocumentStatus.PROCESSING))
    svc.settings = _settings(embedding_version="test@2", entity_extraction_enabled=True)

    svc.clone_from(source, "new_doc", "col_target", "source.pdf")

    cloned_doc = meta_store.get_document("new_doc")
    assert cloned_doc.status == DocumentStatus.READY
    assert cloned_doc.entity_count == 1
    target_entities = meta_store.list_entities("col_target")
    assert len(target_entities) == 1 and target_entities[0].canonical_name == "Acme Corp"


def test_clone_from_skips_entities_when_disabled(tmp_path):
    meta_store, vector_store, asset_store, svc = _services(tmp_path)
    source = _seed_full_source_document(meta_store, vector_store)
    meta_store.create_document(Document(id="new_doc", collection_id="col_target", filename="source.pdf", status=DocumentStatus.PROCESSING))
    svc.settings = _settings(embedding_version="test@2", entity_extraction_enabled=False)

    svc.clone_from(source, "new_doc", "col_target", "source.pdf")

    cloned_doc = meta_store.get_document("new_doc")
    assert cloned_doc.status == DocumentStatus.READY
    assert cloned_doc.entity_count == 0
    assert meta_store.list_entities("col_target") == []


def test_clone_from_entity_failure_does_not_fail_the_clone(tmp_path, monkeypatch):
    meta_store, vector_store, asset_store, svc = _services(tmp_path)
    source = _seed_full_source_document(meta_store, vector_store)
    meta_store.create_document(Document(id="new_doc", collection_id="col_target", filename="source.pdf", status=DocumentStatus.PROCESSING))
    svc.settings = _settings(embedding_version="test@2", entity_extraction_enabled=True)

    def boom(*a, **k):
        raise RuntimeError("entity resolution exploded")
    monkeypatch.setattr(
        "app.services.ingestion.ingestion_service.clone_entities_for_document", boom,
    )

    svc.clone_from(source, "new_doc", "col_target", "source.pdf")

    cloned_doc = meta_store.get_document("new_doc")
    assert cloned_doc.status == DocumentStatus.READY  # node/vector clone still succeeded
    assert cloned_doc.entity_count == 0  # entity stats never updated, but that's fine


# ─── ingestion_pipeline_version now covers entity-affecting settings ───────

def test_ingestion_pipeline_version_changes_with_entity_extraction_toggle():
    s1 = Settings(entity_extraction_enabled=True)
    s2 = Settings(entity_extraction_enabled=False)
    assert s1.ingestion_pipeline_version != s2.ingestion_pipeline_version


def test_ingestion_pipeline_version_unaffected_by_entity_merge_settings():
    # Merge thresholds/context are applied fresh at resolution time regardless
    # of source, so they must NOT force a spurious clone-vs-reprocess mismatch.
    s1 = Settings(
        entity_merge_name_similarity_threshold=0.95, entity_merge_context_similarity_floor=0.80,
        entity_merge_context_chars=50,
    )
    s2 = Settings(
        entity_merge_name_similarity_threshold=0.70, entity_merge_context_similarity_floor=0.40,
        entity_merge_context_chars=400,
    )
    assert s1.ingestion_pipeline_version == s2.ingestion_pipeline_version


def test_ingestion_pipeline_version_unaffected_by_entity_extract_concurrency():
    s1 = Settings(entity_extract_concurrency=1)
    s2 = Settings(entity_extract_concurrency=16)
    assert s1.ingestion_pipeline_version == s2.ingestion_pipeline_version
