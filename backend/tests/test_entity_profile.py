"""
Tests for phase 3 of the knowledge-graph layer: richer citations
(SourceAttribution.entities) and the entity profile endpoint (mentions +
one-hop related entities).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.db.metadata_store import MetadataStore
from app.main import app
from app.models.schemas import Chunk, Collection, Document, DocumentStatus, NodeType, RetrievedChunk
from app.services.generation.generation_service import GenerationService


# ─── MetadataStore.get_entities_for_nodes ──────────────────────────────────

def test_get_entities_for_nodes_batches_across_multiple_nodes(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    e1, _ = store.get_or_create_entity("col_1", "Acme", "org")
    e2, _ = store.get_or_create_entity("col_1", "Bob", "person")
    store.add_entity_mentions([
        (e1.entity_id, "n1", "doc_1", "col_1", "Acme", ""),
        (e2.entity_id, "n1", "doc_1", "col_1", "Bob", ""),
        (e1.entity_id, "n2", "doc_1", "col_1", "Acme", ""),
    ])

    out = store.get_entities_for_nodes(["n1", "n2", "n3_no_mentions"])

    assert {r.name for r in out["n1"]} == {"Acme", "Bob"}
    assert {r.name for r in out["n2"]} == {"Acme"}
    assert "n3_no_mentions" not in out


def test_get_entities_for_nodes_empty_input_returns_empty(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    assert store.get_entities_for_nodes([]) == {}


# ─── MetadataStore.entity_neighbors ─────────────────────────────────────────

def test_entity_neighbors_both_directions(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    e1, _ = store.get_or_create_entity("col_1", "A", "org")
    e2, _ = store.get_or_create_entity("col_1", "B", "org")
    e3, _ = store.get_or_create_entity("col_1", "C", "org")
    store.add_entity_relations([(e1.entity_id, e2.entity_id, "owns", "doc_1", "n1", "col_1")])
    store.add_entity_relations([(e3.entity_id, e1.entity_id, "supplies", "doc_1", "n1", "col_1")])

    neighbors = store.entity_neighbors([e1.entity_id])
    names = {n.canonical_name for n, _pred, _w, _occ in neighbors}
    assert names == {"B", "C"}  # both outgoing (A->B) and incoming (C->A) edges found


def test_entity_neighbors_excludes_self_and_dedupes(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    e1, _ = store.get_or_create_entity("col_1", "A", "org")
    e2, _ = store.get_or_create_entity("col_1", "B", "org")
    store.add_entity_relations([(e1.entity_id, e2.entity_id, "owns", "doc_1", "n1", "col_1")])
    store.add_entity_relations([(e1.entity_id, e2.entity_id, "controls", "doc_1", "n1", "col_1")])

    neighbors = store.entity_neighbors([e1.entity_id, e2.entity_id])
    ids = [n.entity_id for n, _pred, _w, _occ in neighbors]
    assert e1.entity_id not in ids and e2.entity_id not in ids  # self excluded from its own neighbor set


def test_entity_neighbors_empty_input_returns_empty(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    assert store.entity_neighbors([]) == []


# ─── MetadataStore.get_entity_profile ───────────────────────────────────────

def test_get_entity_profile_full_shape(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_document(Document(id="doc_1", collection_id="col_1", filename="report.pdf", status=DocumentStatus.READY))
    store.add_nodes([Chunk(chunk_id="n1", document_id="doc_1", collection_id="col_1", page_number=3, text="Acme Corp text.")])

    acme, _ = store.get_or_create_entity("col_1", "Acme Corp", "org")
    ceo, _ = store.get_or_create_entity("col_1", "Jane Doe", "person")
    store.add_entity_mentions([(acme.entity_id, "n1", "doc_1", "col_1", "Acme Corp", "Acme Corp reported...")])
    store.add_entity_relations([(ceo.entity_id, acme.entity_id, "is CEO of", "doc_1", "n1", "col_1")])

    profile = store.get_entity_profile(acme.entity_id)

    assert profile is not None
    assert profile.entity.canonical_name == "Acme Corp"
    assert profile.entity.mention_count == 1
    assert profile.entity.document_count == 1
    assert len(profile.mentions) == 1
    assert profile.mentions[0].filename == "report.pdf"
    assert profile.mentions[0].page_number == 3
    assert profile.mentions[0].surface_form == "Acme Corp"
    assert len(profile.related) == 1
    assert profile.related[0].entity.canonical_name == "Jane Doe"
    assert profile.related[0].predicate == "is CEO of"


def test_get_entity_profile_unknown_entity_returns_none(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    assert store.get_entity_profile("ent_does_not_exist") is None


# ─── GenerationService: entities on SourceAttribution ──────────────────────

class _StubAssets:
    def read(self, path):
        return None


def _chunk(cid="c1"):
    return RetrievedChunk(
        chunk_id=cid, document_id="doc_1", collection_id="col_1", page_number=1,
        text="Some grounded text.", node_type=NodeType.TEXT, score=1.0,
    )


def _gen_settings(entity_extraction_enabled):
    return SimpleNamespace(
        multimodal_enabled=False, multimodal_generation_enabled=False, max_images_in_context=2,
        generation_temperature=0.1, llm_context_tokens=16385, llm_context_safety_margin=512,
        llm_min_output_tokens=256, llm_token_estimate_headroom=1.12,
        entity_extraction_enabled=entity_extraction_enabled,
    )


def test_to_source_populates_entities_when_enabled(monkeypatch):
    from app.services.generation import generation_service as module

    monkeypatch.setattr(module, "chat_completion", lambda **kw: "An answer [1].")

    class _FakeStore:
        def __init__(self):
            self.calls = []

        def get_entities_for_nodes(self, node_ids):
            self.calls.append(list(node_ids))
            from app.models.schemas import EntityRef, EntityType
            return {"c1": [EntityRef(entity_id="ent_1", name="Acme", entity_type=EntityType.ORG)]}

    fake_store = _FakeStore()
    service = GenerationService(
        settings=_gen_settings(entity_extraction_enabled=True),
        asset_store=_StubAssets(), metadata_store=fake_store,
    )

    _answer, sources, _prompt = service.generate("q", [_chunk()])

    assert fake_store.calls == [["c1"]]
    assert len(sources) == 1
    assert sources[0].entities[0].name == "Acme"


def test_to_source_entities_empty_when_disabled(monkeypatch):
    from app.services.generation import generation_service as module

    monkeypatch.setattr(module, "chat_completion", lambda **kw: "An answer [1].")

    class _FailingStore:
        def get_entities_for_nodes(self, node_ids):
            raise AssertionError("must not be called when entity_extraction_enabled is False")

    service = GenerationService(
        settings=_gen_settings(entity_extraction_enabled=False),
        asset_store=_StubAssets(), metadata_store=_FailingStore(),
    )

    _answer, sources, _prompt = service.generate("q", [_chunk()])

    assert sources[0].entities == []


def test_to_source_entities_lookup_failure_degrades_gracefully(monkeypatch):
    """A broken entity lookup must not break generation — citations still
    render, just without entity references."""
    from app.services.generation import generation_service as module

    monkeypatch.setattr(module, "chat_completion", lambda **kw: "An answer [1].")

    class _BoomStore:
        def get_entities_for_nodes(self, node_ids):
            raise RuntimeError("db unavailable")

    service = GenerationService(
        settings=_gen_settings(entity_extraction_enabled=True),
        asset_store=_StubAssets(), metadata_store=_BoomStore(),
    )

    answer, sources, _prompt = service.generate("q", [_chunk()])

    assert answer  # generation still succeeded
    assert sources[0].entities == []


# ─── API: GET /api/entities/{entity_id} ─────────────────────────────────────

@pytest.fixture
def client():
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_entity_profile_endpoint_returns_full_profile(client, tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_collection(Collection(id="col_1", name="c"))  # the endpoint authorizes the collection
    store.create_document(Document(id="doc_1", collection_id="col_1", filename="f.pdf", status=DocumentStatus.READY))
    store.add_nodes([Chunk(chunk_id="n1", document_id="doc_1", collection_id="col_1", page_number=1, text="x")])
    acme, _ = store.get_or_create_entity("col_1", "Acme Corp", "org")
    store.add_entity_mentions([(acme.entity_id, "n1", "doc_1", "col_1", "Acme Corp", "")])
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: store

    resp = client.get(f"/api/entities/{acme.entity_id}")

    assert resp.status_code == 200
    body = resp.json()
    assert body["entity"]["canonical_name"] == "Acme Corp"
    assert len(body["mentions"]) == 1
    assert body["related"] == []


def test_entity_profile_endpoint_404_for_unknown_entity(client, tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: store

    resp = client.get("/api/entities/ent_does_not_exist")

    assert resp.status_code == 404
