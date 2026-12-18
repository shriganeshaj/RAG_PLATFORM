"""
Deleting a document/collection must free ALL the storage it used: metadata
rows, vector-store entries, and the raw uploaded file. Before this fix,
delete only removed SQLite rows, leaking vectors and files indefinitely.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.api.upload import delete_uploaded_file, upload_file_path
from app.db.vector_store import ChromaVectorStore, hnsw_metadata
from app.main import app
from app.models.schemas import Chunk, Collection, Document, DocumentStatus


def _hnsw_settings():
    return SimpleNamespace(hnsw_space="ip", hnsw_construction_ef=200, hnsw_m=32, hnsw_search_ef=100)


def _chunk(cid, document_id, collection_id):
    return Chunk(chunk_id=cid, document_id=document_id, collection_id=collection_id, page_number=1, text=cid)


# -- ChromaVectorStore.delete_document / delete_collection (real Chroma) ---

def test_vector_store_delete_document_removes_only_that_documents_vectors(tmp_path):
    vs = ChromaVectorStore(str(tmp_path / "chroma"), hnsw_metadata(_hnsw_settings()))
    vs.add(
        [_chunk("c1", "doc_a", "col_1"), _chunk("c2", "doc_b", "col_1")],
        [[1.0, 0.0], [0.0, 1.0]], embedding_version="v1",
    )
    assert vs.count() == 2

    vs.delete_document("doc_a")

    assert vs.count() == 1
    remaining = vs.search(query_embedding=[0.0, 1.0], top_k=5, collection_id="col_1")
    assert [r.chunk_id for r in remaining] == ["c2"]


def test_vector_store_delete_collection_removes_all_its_vectors(tmp_path):
    vs = ChromaVectorStore(str(tmp_path / "chroma"), hnsw_metadata(_hnsw_settings()))
    vs.add(
        [_chunk("c1", "doc_a", "col_1"), _chunk("c2", "doc_b", "col_1"), _chunk("c3", "doc_c", "col_2")],
        [[1.0, 0.0], [0.0, 1.0], [1.0, 1.0]], embedding_version="v1",
    )
    assert vs.count() == 3

    vs.delete_collection("col_1")

    assert vs.count() == 1  # only col_2's vector survives
    remaining = vs.search(query_embedding=[1.0, 1.0], top_k=5, collection_id="col_2")
    assert [r.chunk_id for r in remaining] == ["c3"]


# -- upload_file_path / delete_uploaded_file (pure path logic) -------------

def test_upload_file_path_uses_document_id_and_original_suffix(monkeypatch, tmp_path):
    monkeypatch.setattr("app.api.upload.get_settings", lambda: SimpleNamespace(upload_dir=str(tmp_path)))
    path = upload_file_path("doc_abc123", "My Resume.pdf")
    assert path == tmp_path / "doc_abc123.pdf"


def test_delete_uploaded_file_removes_existing_file(monkeypatch, tmp_path):
    monkeypatch.setattr("app.api.upload.get_settings", lambda: SimpleNamespace(upload_dir=str(tmp_path)))
    f = tmp_path / "doc_1.pdf"
    f.write_bytes(b"content")
    assert f.exists()
    delete_uploaded_file("doc_1", "resume.pdf")
    assert not f.exists()


def test_delete_uploaded_file_missing_file_is_noop(monkeypatch, tmp_path):
    # Must not raise even though the file was never there.
    monkeypatch.setattr("app.api.upload.get_settings", lambda: SimpleNamespace(upload_dir=str(tmp_path)))
    delete_uploaded_file("doc_never_existed", "x.pdf")


# -- Endpoint-level: document delete ----------------------------------------

def _doc(doc_id, collection_id="col_1", filename="resume.pdf"):
    return Document(id=doc_id, collection_id=collection_id, filename=filename, status=DocumentStatus.READY)


class _FakeStore:
    def __init__(self, documents=None, collection_exists=True):
        self._documents = {d.id: d for d in (documents or [])}
        self.collection_exists = collection_exists
        self.deleted_document_ids = []
        self.deleted_collection_ids = []

    def get_collection(self, collection_id):
        # The delete endpoints authorize before they delete, so the fake has to
        # answer the same question the real store does. Returning a Collection
        # (not a bare truthy value) matters: authorization reads its tenant and
        # visibility.
        if not self.collection_exists:
            return None
        return Collection(id=collection_id, name=collection_id)

    def restricted_documents_in_collection(self, collection_id):
        return set()

    def collection_grants_for_principals(self, collection_id, principals):
        return []

    def get_document(self, document_id):
        return self._documents.get(document_id)

    def list_documents(self, collection_id):
        return [d for d in self._documents.values() if d.collection_id == collection_id]

    def delete_document(self, document_id):
        existed = document_id in self._documents
        self._documents.pop(document_id, None)
        self.deleted_document_ids.append(document_id)
        return existed

    def delete_collection(self, collection_id):
        if not self.collection_exists:
            return False
        self.deleted_collection_ids.append(collection_id)
        return True


class _FakeVectorStore:
    def __init__(self):
        self.deleted_document_ids = []
        self.deleted_collection_ids = []
        self.deleted_entity_embedding_collection_ids = []

    def delete_document(self, document_id):
        self.deleted_document_ids.append(document_id)

    def delete_collection(self, collection_id):
        self.deleted_collection_ids.append(collection_id)

    def delete_entity_embeddings_for_collection(self, collection_id):
        self.deleted_entity_embedding_collection_ids.append(collection_id)


@pytest.fixture
def client():
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_delete_document_cleans_up_vectors_and_file(client, monkeypatch, tmp_path):
    monkeypatch.setattr("app.api.upload.get_settings", lambda: SimpleNamespace(upload_dir=str(tmp_path)))
    (tmp_path / "doc_1.pdf").write_bytes(b"pdf bytes")

    store = _FakeStore(documents=[_doc("doc_1")])
    vector_store = _FakeVectorStore()
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: store
    app.dependency_overrides[deps.get_vector_store_dep] = lambda: vector_store

    resp = client.delete("/api/documents/doc_1")

    assert resp.status_code == 204
    assert store.deleted_document_ids == ["doc_1"]
    assert vector_store.deleted_document_ids == ["doc_1"]
    assert not (tmp_path / "doc_1.pdf").exists()


def test_delete_document_not_found_404_and_no_cleanup_attempted(client, monkeypatch, tmp_path):
    monkeypatch.setattr("app.api.upload.get_settings", lambda: SimpleNamespace(upload_dir=str(tmp_path)))
    store = _FakeStore(documents=[])
    vector_store = _FakeVectorStore()
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: store
    app.dependency_overrides[deps.get_vector_store_dep] = lambda: vector_store

    resp = client.delete("/api/documents/doc_missing")

    assert resp.status_code == 404
    assert store.deleted_document_ids == []
    assert vector_store.deleted_document_ids == []


# -- Endpoint-level: collection cascade delete -------------------------------

def test_delete_collection_cleans_up_all_documents_vectors_and_files(client, monkeypatch, tmp_path):
    monkeypatch.setattr("app.api.upload.get_settings", lambda: SimpleNamespace(upload_dir=str(tmp_path)))
    (tmp_path / "doc_a.pdf").write_bytes(b"a")
    (tmp_path / "doc_b.txt").write_bytes(b"b")

    store = _FakeStore(documents=[
        _doc("doc_a", collection_id="col_1", filename="a.pdf"),
        _doc("doc_b", collection_id="col_1", filename="b.txt"),
    ])
    vector_store = _FakeVectorStore()
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: store
    app.dependency_overrides[deps.get_vector_store_dep] = lambda: vector_store

    resp = client.delete("/api/collections/col_1")

    assert resp.status_code == 204
    assert store.deleted_collection_ids == ["col_1"]
    assert vector_store.deleted_collection_ids == ["col_1"]
    assert vector_store.deleted_entity_embedding_collection_ids == ["col_1"]
    assert not (tmp_path / "doc_a.pdf").exists()
    assert not (tmp_path / "doc_b.txt").exists()


def test_delete_collection_not_found_404(client, monkeypatch, tmp_path):
    monkeypatch.setattr("app.api.upload.get_settings", lambda: SimpleNamespace(upload_dir=str(tmp_path)))
    store = _FakeStore(documents=[], collection_exists=False)
    vector_store = _FakeVectorStore()
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: store
    app.dependency_overrides[deps.get_vector_store_dep] = lambda: vector_store

    resp = client.delete("/api/collections/missing")

    assert resp.status_code == 404
    assert vector_store.deleted_collection_ids == []
