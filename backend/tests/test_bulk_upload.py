"""Tests for bulk (async) document upload and parallel embedding order."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.core import llm_client
from app.core.llm_providers import BgeEmbeddingProvider
from app.main import app


# -- Parallel embeddings preserve input order ------------------------------

def test_embed_texts_parallel_preserves_order(monkeypatch):
    # Identity normalize + a stub _embed_one (patched on the provider class,
    # since embed_texts() now dispatches to BgeEmbeddingProvider.embed())
    # that encodes each text's length, so we can assert the concurrent path
    # returns vectors in input order.
    monkeypatch.setattr(llm_client, "_normalize", lambda v: v)
    monkeypatch.setattr(BgeEmbeddingProvider, "_embed_one", lambda self, t: [float(len(t))])
    monkeypatch.setattr(
        llm_client, "get_settings",
        lambda: SimpleNamespace(embedding_url="http://embed.test", ingest_embed_concurrency=4),
    )
    out = llm_client.embed_texts(["a", "bb", "ccc", "dddd"])
    assert out == [[1.0], [2.0], [3.0], [4.0]]


def test_embed_texts_empty_returns_empty(monkeypatch):
    monkeypatch.setattr(
        llm_client, "get_settings",
        lambda: SimpleNamespace(embedding_url="http://embed.test", ingest_embed_concurrency=4),
    )
    assert llm_client.embed_texts([]) == []


# -- Bulk upload endpoint --------------------------------------------------

class _FakeStore:
    def __init__(self, exists=True):
        self.exists = exists
        self.created = []

    def get_collection(self, cid):
        return {"id": cid} if self.exists else None

    def create_document(self, doc):
        self.created.append(doc)


@pytest.fixture
def client():
    yield TestClient(app)
    app.dependency_overrides.clear()


def _wire(monkeypatch, store, tmp_path):
    scheduled = []
    monkeypatch.setattr("app.api.upload.submit_ingestion", lambda fn, *a: scheduled.append(a))
    # Write uploaded files into a temp dir instead of ./data/uploads.
    # duplicate_detection_enabled=False keeps this fixture's minimal fake
    # store from needing find_active_document_by_hash/find_clone_source —
    # those are covered by their own dedup-specific tests.
    monkeypatch.setattr(
        "app.api.upload.get_settings",
        lambda: SimpleNamespace(
            upload_dir=str(tmp_path), duplicate_detection_enabled=False,
            ingestion_pipeline_version="test-pipeline-version",
        ),
    )
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: store
    app.dependency_overrides[deps.get_ingestion_service] = lambda: SimpleNamespace(
        ingest=lambda *a: None
    )
    return scheduled


def test_bulk_upload_creates_docs_and_queues_ingestion(client, monkeypatch, tmp_path):
    store = _FakeStore()
    scheduled = _wire(monkeypatch, store, tmp_path)

    files = [
        ("files", ("a.txt", b"hello world", "text/plain")),
        ("files", ("b.txt", b"second file", "text/plain")),
        ("files", ("c.txt", b"third file", "text/plain")),
    ]
    resp = client.post("/api/upload/bulk?collection_id=col_1", files=files)

    assert resp.status_code == 200
    body = resp.json()
    assert len(body) == 3
    assert all(d["status"] == "processing" for d in body)
    assert len(store.created) == 3           # all documents recorded
    assert len(scheduled) == 3               # one ingestion queued per file
    # Each queued job carries (path, filename, document_id, collection_id).
    assert scheduled[0][3] == "col_1"


def test_bulk_upload_unknown_collection_404(client, monkeypatch, tmp_path):
    store = _FakeStore(exists=False)
    _wire(monkeypatch, store, tmp_path)
    files = [("files", ("a.txt", b"x", "text/plain"))]
    resp = client.post("/api/upload/bulk?collection_id=missing", files=files)
    assert resp.status_code == 404
