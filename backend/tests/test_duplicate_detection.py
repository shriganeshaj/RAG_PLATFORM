"""
Tests for duplicate-upload detection and the fast-clone ingestion path.

Re-uploading a file that is already indexed re-runs the full parse -> vision
-> embed pipeline for byte-identical content — the dominant ingestion cost
for zero new information. This covers the four layers that make that
avoidable:

  - MetadataStore: content-hash lookups (find_active_document_by_hash,
    find_clone_source) and relation listing (list_relations)
  - Settings.ingestion_pipeline_version: the guard that stops a clone from
    ever reusing output produced under different ingestion settings
  - ChromaVectorStore.get_embeddings: fetching stored vectors by id
  - IngestionService.clone_from: copying an already-ingested document's
    nodes/vectors/assets/graph onto fresh ids
  - the upload endpoint's dedup/clone wiring in _save_and_schedule
"""
from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.core.config import Settings
from app.db.asset_store import AssetStore
from app.db.metadata_store import MetadataStore
from app.db.vector_store import ChromaVectorStore
from app.main import app
from app.models.schemas import Chunk, Document, DocumentStatus, NodeType
from app.services.ingestion.ingestion_service import IngestionService


# ─── MetadataStore.find_active_document_by_hash (same-collection dedup) ────

def _doc(id_, collection_id, status, content_hash="hash_a", pipeline_version="pv1", created_at=None):
    return Document(
        id=id_, collection_id=collection_id, filename="f.pdf", status=status,
        content_hash=content_hash, pipeline_version=pipeline_version,
        created_at=created_at if created_at is not None else time.time(),
    )


def test_find_active_document_by_hash_matches_same_collection(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_document(_doc("doc_1", "col_1", DocumentStatus.READY))

    found = store.find_active_document_by_hash("hash_a", "col_1")
    assert found is not None and found.id == "doc_1"


def test_find_active_document_by_hash_ignores_other_collections(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_document(_doc("doc_1", "col_1", DocumentStatus.READY))

    assert store.find_active_document_by_hash("hash_a", "col_2") is None


def test_find_active_document_by_hash_excludes_failed(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_document(_doc("doc_1", "col_1", DocumentStatus.FAILED))

    # A failed document must not trap a retry of the same file forever.
    assert store.find_active_document_by_hash("hash_a", "col_1") is None


def test_find_active_document_by_hash_matches_still_processing(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_document(_doc("doc_1", "col_1", DocumentStatus.PROCESSING))

    found = store.find_active_document_by_hash("hash_a", "col_1")
    assert found is not None and found.status == DocumentStatus.PROCESSING


def test_find_active_document_by_hash_empty_hash_returns_none(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    assert store.find_active_document_by_hash("", "col_1") is None


# ─── MetadataStore.find_clone_source (cross-collection clone source) ──────

def test_find_clone_source_matches_ready_document_anywhere(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_document(_doc("doc_1", "col_other", DocumentStatus.READY, pipeline_version="pv1"))

    found = store.find_clone_source("hash_a", "pv1")
    assert found is not None and found.id == "doc_1"


def test_find_clone_source_requires_matching_pipeline_version(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_document(_doc("doc_1", "col_1", DocumentStatus.READY, pipeline_version="pv1"))

    # Settings changed (e.g. embedding model swap) since the source was ingested.
    assert store.find_clone_source("hash_a", "pv2") is None


def test_find_clone_source_excludes_non_ready(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_document(_doc("doc_1", "col_1", DocumentStatus.PROCESSING, pipeline_version="pv1"))

    assert store.find_clone_source("hash_a", "pv1") is None


def test_find_clone_source_prefers_earliest_match(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_document(_doc("doc_new", "col_1", DocumentStatus.READY, created_at=200))
    store.create_document(_doc("doc_old", "col_2", DocumentStatus.READY, created_at=100))

    found = store.find_clone_source("hash_a", "pv1")
    assert found.id == "doc_old"


# ─── MetadataStore.list_relations ─────────────────────────────────────────

def test_list_relations_roundtrip(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.add_relations([
        ("n1", "n2", "caption_of", 1.0, "doc_1"),
        ("n2", "n3", "next", 0.5, "doc_1"),
    ])

    rels = store.list_relations("doc_1")
    assert set(rels) == {("n1", "n2", "caption_of", 1.0), ("n2", "n3", "next", 0.5)}


def test_list_relations_scoped_to_document(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.add_relations([("n1", "n2", "caption_of", 1.0, "doc_1")])
    store.add_relations([("m1", "m2", "caption_of", 1.0, "doc_2")])

    assert store.list_relations("doc_1") == [("n1", "n2", "caption_of", 1.0)]


# ─── Settings.ingestion_pipeline_version ──────────────────────────────────

def test_ingestion_pipeline_version_deterministic():
    assert Settings(chunk_size=800).ingestion_pipeline_version == Settings(chunk_size=800).ingestion_pipeline_version


def test_ingestion_pipeline_version_changes_with_chunk_size():
    s1 = Settings(chunk_size=800)
    s2 = Settings(chunk_size=500)
    assert s1.ingestion_pipeline_version != s2.ingestion_pipeline_version


def test_ingestion_pipeline_version_changes_with_embedding_model():
    s1 = Settings(embedding_model="model_a")
    s2 = Settings(embedding_model="model_b")
    assert s1.ingestion_pipeline_version != s2.ingestion_pipeline_version


def test_ingestion_pipeline_version_changes_with_multimodal_toggle():
    s1 = Settings(multimodal_enabled=True)
    s2 = Settings(multimodal_enabled=False)
    assert s1.ingestion_pipeline_version != s2.ingestion_pipeline_version


def test_ingestion_pipeline_version_unaffected_by_retrieval_time_settings():
    # Reranking / graph expansion / modality boost are QUERY-time settings —
    # they don't change what got stored, so they must not force a spurious
    # clone-vs-reprocess mismatch.
    s1 = Settings(reranking_enabled=True, graph_expansion_enabled=True, modality_boost=0.9)
    s2 = Settings(reranking_enabled=False, graph_expansion_enabled=False, modality_boost=0.0)
    assert s1.ingestion_pipeline_version == s2.ingestion_pipeline_version


# ─── ChromaVectorStore.get_embeddings ──────────────────────────────────────

def _chunk(cid, doc="d1"):
    return Chunk(chunk_id=cid, document_id=doc, collection_id="c1", page_number=1, text=cid)


def test_get_embeddings_returns_stored_vectors(tmp_path):
    vs = ChromaVectorStore(str(tmp_path / "chroma"))
    vs.add([_chunk("a"), _chunk("b")], [[1.0, 0.0], [0.0, 1.0]], embedding_version="test@2")

    out = vs.get_embeddings(["a", "b"])
    assert set(out.keys()) == {"a", "b"}
    assert len(out["a"]) == 2 and len(out["b"]) == 2


def test_get_embeddings_missing_ids_are_absent_not_raising(tmp_path):
    vs = ChromaVectorStore(str(tmp_path / "chroma"))
    vs.add([_chunk("a")], [[1.0, 0.0]], embedding_version="test@2")

    out = vs.get_embeddings(["a", "does_not_exist"])
    assert set(out.keys()) == {"a"}


def test_get_embeddings_empty_input_returns_empty(tmp_path):
    vs = ChromaVectorStore(str(tmp_path / "chroma"))
    assert vs.get_embeddings([]) == {}


# ─── IngestionService.clone_from ───────────────────────────────────────────

def _services(tmp_path):
    meta_store = MetadataStore(str(tmp_path / "meta.db"))
    vector_store = ChromaVectorStore(str(tmp_path / "chroma"))
    asset_store = AssetStore(root=str(tmp_path / "assets"))
    svc = IngestionService(meta_store, vector_store, asset_store=asset_store)
    svc.settings = SimpleNamespace(embedding_version="test@2", entity_extraction_enabled=False)
    return meta_store, vector_store, asset_store, svc


def _seed_source_document(meta_store, vector_store, asset_store):
    """A minimal READY 'source' document: two text nodes, one image node with
    a real asset on disk, and a caption_of edge linking two of them."""
    source = Document(
        id="src_doc", collection_id="col_source", filename="source.pdf",
        status=DocumentStatus.READY, page_count=2, chunk_count=3,
        text_count=2, table_count=0, image_count=1,
        content_hash="hash_a", pipeline_version="pv1",
    )
    meta_store.create_document(source)

    text1 = Chunk(chunk_id="n1", document_id="src_doc", collection_id="col_source",
                  page_number=1, text="intro paragraph", node_type=NodeType.TEXT, node_index=0)
    text2 = Chunk(chunk_id="n2", document_id="src_doc", collection_id="col_source",
                  page_number=1, text="a figure caption", node_type=NodeType.TEXT, node_index=1)
    image = Chunk(chunk_id="n3", document_id="src_doc", collection_id="col_source",
                  page_number=2, text="figure description", node_type=NodeType.IMAGE, node_index=2)
    image.asset_path = asset_store.save("src_doc", "n3", b"fake-png-bytes", "png")

    meta_store.add_nodes([text1, text2, image])
    meta_store.add_chunks_to_fts([text1, text2, image])
    vector_store.add(
        [text1, text2, image], [[1.0, 0.0], [0.0, 1.0], [0.5, 0.5]], embedding_version="test@2",
    )
    meta_store.add_relations([("n2", "n3", "caption_of", 1.0, "src_doc")])
    return source


def _precreate_target(meta_store, document_id, collection_id, filename):
    """Mirrors what _save_and_schedule does before queuing ingestion: the
    target row already exists (status=processing) by the time clone_from runs."""
    meta_store.create_document(Document(
        id=document_id, collection_id=collection_id, filename=filename,
        status=DocumentStatus.PROCESSING,
    ))


def test_clone_from_copies_nodes_vectors_and_graph(tmp_path):
    meta_store, vector_store, asset_store, svc = _services(tmp_path)
    source = _seed_source_document(meta_store, vector_store, asset_store)
    _precreate_target(meta_store, "new_doc", "col_target", "source.pdf")

    svc.clone_from(source, "new_doc", "col_target", "source.pdf")

    cloned_doc = meta_store.get_document("new_doc")
    assert cloned_doc is not None
    assert cloned_doc.status == DocumentStatus.READY
    assert cloned_doc.chunk_count == 3
    assert cloned_doc.text_count == 2 and cloned_doc.image_count == 1
    assert cloned_doc.page_count == source.page_count

    cloned_nodes = meta_store.list_nodes(document_id="new_doc")
    assert len(cloned_nodes) == 3
    assert all(n.document_id == "new_doc" and n.collection_id == "col_target" for n in cloned_nodes)
    # Fresh ids, not the source's.
    assert {n.chunk_id for n in cloned_nodes}.isdisjoint({"n1", "n2", "n3"})

    # Vectors were actually copied (not zeroed/missing) — search under the new
    # collection proves the embeddings exist under the new ids.
    hits = vector_store.search(
        query_embedding=[1.0, 0.0], top_k=5, collection_id="col_target", embedding_version="test@2",
    )
    assert len(hits) == 3

    # Relationship graph remapped onto the new node ids, not the old ones.
    old_relations = meta_store.list_relations("src_doc")
    new_relations = meta_store.list_relations("new_doc")
    assert len(new_relations) == len(old_relations) == 1
    new_src, new_dst, rel_type, weight = new_relations[0]
    assert new_src not in {"n1", "n2", "n3"} and new_dst not in {"n1", "n2", "n3"}
    assert rel_type == "caption_of" and weight == 1.0

    # The image asset was physically copied under the new document id, not
    # just referenced — so deleting the source later can't break the clone.
    image_node = next(n for n in cloned_nodes if n.node_type == NodeType.IMAGE)
    assert "new_doc" in image_node.asset_path
    assert asset_store.read(image_node.asset_path) == b"fake-png-bytes"


def test_clone_from_source_asset_missing_degrades_gracefully(tmp_path):
    meta_store, vector_store, asset_store, svc = _services(tmp_path)
    source = _seed_source_document(meta_store, vector_store, asset_store)
    _precreate_target(meta_store, "new_doc", "col_target", "source.pdf")

    # Simulate the source's asset file having been removed from disk.
    image_node = meta_store.get_nodes(["n3"])[0]
    Path(image_node.asset_path).unlink()

    svc.clone_from(source, "new_doc", "col_target", "source.pdf")

    cloned_doc = meta_store.get_document("new_doc")
    assert cloned_doc.status == DocumentStatus.READY  # still succeeds overall
    cloned_image = next(
        n for n in meta_store.list_nodes(document_id="new_doc") if n.node_type == NodeType.IMAGE
    )
    assert cloned_image.asset_path is None


def test_clone_from_no_source_nodes_marks_failed(tmp_path):
    meta_store, vector_store, asset_store, svc = _services(tmp_path)
    source = Document(
        id="empty_src", collection_id="col_source", filename="empty.pdf",
        status=DocumentStatus.READY, content_hash="hash_x", pipeline_version="pv1",
    )
    meta_store.create_document(source)
    _precreate_target(meta_store, "new_doc", "col_target", "empty.pdf")

    svc.clone_from(source, "new_doc", "col_target", "empty.pdf")

    cloned_doc = meta_store.get_document("new_doc")
    assert cloned_doc.status == DocumentStatus.FAILED


def test_clone_from_missing_vectors_marks_failed(tmp_path):
    meta_store, vector_store, asset_store, svc = _services(tmp_path)
    source = Document(
        id="src_doc", collection_id="col_source", filename="source.pdf",
        status=DocumentStatus.READY, chunk_count=1, text_count=1,
        content_hash="hash_a", pipeline_version="pv1",
    )
    meta_store.create_document(source)
    node = Chunk(chunk_id="n1", document_id="src_doc", collection_id="col_source",
                 page_number=1, text="orphaned node", node_type=NodeType.TEXT, node_index=0)
    meta_store.add_nodes([node])
    # Deliberately never add a vector for it to vector_store.
    _precreate_target(meta_store, "new_doc", "col_target", "source.pdf")

    svc.clone_from(source, "new_doc", "col_target", "source.pdf")

    cloned_doc = meta_store.get_document("new_doc")
    assert cloned_doc.status == DocumentStatus.FAILED


# ─── Upload endpoint: dedup + clone wiring ─────────────────────────────────

class _DedupFakeStore:
    def __init__(self, active_match=None, clone_match=None):
        self.active_match = active_match
        self.clone_match = clone_match
        self.created = []

    def get_collection(self, cid):
        return {"id": cid}

    def create_document(self, doc):
        self.created.append(doc)

    def find_active_document_by_hash(self, content_hash, collection_id):
        return self.active_match

    def find_clone_source(self, content_hash, pipeline_version):
        return self.clone_match


@pytest.fixture
def client():
    yield TestClient(app)
    app.dependency_overrides.clear()


def _wire_upload(monkeypatch, store, tmp_path, duplicate_detection_enabled=True):
    scheduled = []
    monkeypatch.setattr("app.api.upload.submit_ingestion", lambda fn, *a: scheduled.append((fn, a)))
    monkeypatch.setattr(
        "app.api.upload.get_settings",
        lambda: SimpleNamespace(
            upload_dir=str(tmp_path),
            duplicate_detection_enabled=duplicate_detection_enabled,
            ingestion_pipeline_version="pv1",
        ),
    )
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: store
    app.dependency_overrides[deps.get_ingestion_service] = lambda: SimpleNamespace(
        ingest=lambda *a: None, clone_from=lambda *a: None,
    )
    return scheduled


def test_upload_same_collection_duplicate_returns_existing_no_new_row(client, monkeypatch, tmp_path):
    existing = Document(
        id="doc_existing", collection_id="col_1", filename="old.pdf",
        status=DocumentStatus.READY, content_hash="whatever", pipeline_version="pv1",
    )
    store = _DedupFakeStore(active_match=existing)
    scheduled = _wire_upload(monkeypatch, store, tmp_path)

    resp = client.post(
        "/api/upload?collection_id=col_1",
        files={"file": ("dup.pdf", b"%PDF-1.4 same bytes", "application/pdf")},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == "doc_existing"
    assert store.created == []       # no new document row
    assert scheduled == []           # no ingestion queued


def test_upload_cross_collection_match_schedules_clone(client, monkeypatch, tmp_path):
    clone_source = Document(
        id="doc_source", collection_id="col_other", filename="src.pdf",
        status=DocumentStatus.READY, content_hash="whatever", pipeline_version="pv1",
    )
    store = _DedupFakeStore(active_match=None, clone_match=clone_source)
    scheduled = _wire_upload(monkeypatch, store, tmp_path)

    resp = client.post(
        "/api/upload?collection_id=col_1",
        files={"file": ("dup.pdf", b"%PDF-1.4 same bytes", "application/pdf")},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "processing"
    assert body["cloned_from"] == "doc_source"
    assert len(store.created) == 1
    assert len(scheduled) == 1
    _fn, args = scheduled[0]
    # clone_from(clone_source, document_id, collection_id, filename)
    assert args[0] is clone_source
    assert args[2] == "col_1"


def test_upload_no_match_ingests_normally(client, monkeypatch, tmp_path):
    store = _DedupFakeStore(active_match=None, clone_match=None)
    scheduled = _wire_upload(monkeypatch, store, tmp_path)

    resp = client.post(
        "/api/upload?collection_id=col_1",
        files={"file": ("new.pdf", b"%PDF-1.4 brand new bytes", "application/pdf")},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["cloned_from"] is None
    assert len(store.created) == 1
    assert len(scheduled) == 1
    _fn, args = scheduled[0]
    assert isinstance(args[0], str)  # ingest's first arg is a file path, not a Document


def test_upload_dedup_disabled_skips_all_lookups(client, monkeypatch, tmp_path):
    # Even with a match available, disabling the feature must ingest normally.
    existing = Document(
        id="doc_existing", collection_id="col_1", filename="old.pdf",
        status=DocumentStatus.READY, content_hash="whatever",
    )
    store = _DedupFakeStore(active_match=existing)
    scheduled = _wire_upload(monkeypatch, store, tmp_path, duplicate_detection_enabled=False)

    resp = client.post(
        "/api/upload?collection_id=col_1",
        files={"file": ("dup.pdf", b"%PDF-1.4 same bytes", "application/pdf")},
    )

    assert resp.status_code == 200
    assert len(store.created) == 1     # NOT short-circuited
    assert len(scheduled) == 1
