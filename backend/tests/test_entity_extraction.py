"""
Tests for phase 1 of the knowledge-graph layer: entity/relation extraction
during ingestion, its storage layer, delete-cascade correctness, ingestion
wiring/isolation, and the read-only list API.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api import deps
import app.services.ingestion.entity_service as entity_mod
from app.db.metadata_store import MetadataStore
from app.main import app
from app.models.schemas import Chunk, Collection, Document, DocumentStatus, NodeType
from app.services.ingestion.document_model import DocumentNode, ParsedDocument
from app.services.ingestion.entity_service import (
    _batch,
    _parse_extraction,
    extract_entities_for_document,
)
from app.services.ingestion.ingestion_service import IngestionService


# ─── entity_service._batch ─────────────────────────────────────────────────

def _chunk(cid, text, node_type=NodeType.TEXT, index=0):
    return Chunk(
        chunk_id=cid, document_id="d1", collection_id="col_1", page_number=1,
        text=text, node_type=node_type, node_index=index,
    )


def test_batch_groups_by_char_budget():
    chunks = [_chunk(f"c{i}", "x" * 100, index=i) for i in range(5)]
    batches = _batch(chunks, budget=250)
    assert [len(b) for b in batches] == [2, 2, 1]
    assert sum(len(b) for b in batches) == 5


def test_batch_oversized_single_chunk_gets_its_own_batch():
    chunks = [_chunk("c0", "x" * 500)]
    batches = _batch(chunks, budget=250)
    assert len(batches) == 1 and len(batches[0]) == 1


# ─── entity_service._parse_extraction ──────────────────────────────────────

def test_parse_extraction_valid_json():
    raw = """{"entities": [{"name": "Acme", "type": "org", "passage": 1, "context": "Acme Corp"}],
              "relations": [{"subject": "Acme", "predicate": "owns", "object": "Widgets Inc", "passage": 1}]}"""
    entities, relations = _parse_extraction(raw)
    assert len(entities) == 1 and entities[0].name == "Acme" and entities[0].passage == 1
    assert len(relations) == 1 and relations[0].predicate == "owns"


def test_parse_extraction_tolerates_markdown_fences():
    raw = '```json\n{"entities": [], "relations": []}\n```'
    entities, relations = _parse_extraction(raw)
    assert entities == [] and relations == []


def test_parse_extraction_malformed_json_returns_empty():
    entities, relations = _parse_extraction("not json at all")
    assert entities == [] and relations == []


def test_parse_extraction_empty_string_returns_empty():
    assert _parse_extraction("") == ([], [])
    assert _parse_extraction(None) == ([], [])


def test_parse_extraction_drops_entity_with_empty_name():
    raw = '{"entities": [{"name": "", "type": "org", "passage": 1, "context": ""}], "relations": []}'
    entities, _ = _parse_extraction(raw)
    assert entities == []


def test_parse_extraction_drops_relation_missing_fields():
    raw = '{"entities": [], "relations": [{"subject": "A", "predicate": "", "object": "B", "passage": 1}]}'
    _, relations = _parse_extraction(raw)
    assert relations == []


def test_parse_extraction_non_numeric_passage_defaults_to_zero():
    raw = '{"entities": [{"name": "A", "type": "org", "passage": "one", "context": ""}], "relations": []}'
    entities, _ = _parse_extraction(raw)
    assert entities[0].passage == 0  # falls out of range in the caller, not a crash here


# ─── entity_service.extract_entities_for_document (end-to-end, real store) ─

def _settings(batch_chars=8000, concurrency=1):
    return SimpleNamespace(
        entity_extract_batch_chars=batch_chars,
        entity_extract_concurrency=concurrency,
        entity_extract_max_tokens=1200,
        entity_extract_type_list=["person", "org", "location", "date", "product", "event", "metric", "other"],
    )


def test_extract_entities_creates_entities_mentions_and_relations(tmp_path, monkeypatch):
    store = MetadataStore(str(tmp_path / "meta.db"))
    response = """{
      "entities": [
        {"name": "Acme Corp", "type": "org", "passage": 1, "context": "Acme Corp announced Q3 results."},
        {"name": "John Smith", "type": "person", "passage": 2, "context": "John Smith is the CEO of Acme Corp."},
        {"name": "Acme Corp", "type": "org", "passage": 2, "context": "CEO of Acme Corp."}
      ],
      "relations": [
        {"subject": "John Smith", "predicate": "is CEO of", "object": "Acme Corp", "passage": 2}
      ]
    }"""
    monkeypatch.setattr(entity_mod, "chat_completion", lambda **kw: response)

    chunks = [
        _chunk("n1", "Acme Corp announced Q3 results.", index=0),
        _chunk("n2", "John Smith is the CEO of Acme Corp.", index=1),
    ]
    node_chunks = [(None, chunks)]

    entity_count, relation_count = extract_entities_for_document(
        node_chunks, "doc_1", "col_1", store, _settings(),
    )

    assert entity_count == 2       # Acme Corp + John Smith, deduped within the batch
    assert relation_count == 1

    entities = store.list_entities("col_1")
    assert {e.canonical_name for e in entities} == {"Acme Corp", "John Smith"}
    acme = next(e for e in entities if e.canonical_name == "Acme Corp")
    assert acme.mention_count == 2   # mentioned in both passages
    assert acme.document_count == 1


def test_extract_entities_images_and_empty_document_are_skipped(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    image_only = [(None, [_chunk("n1", "a figure description", node_type=NodeType.IMAGE)])]
    assert extract_entities_for_document(image_only, "doc_1", "col_1", store, _settings()) == (0, 0)
    assert extract_entities_for_document([], "doc_1", "col_1", store, _settings()) == (0, 0)


def test_extract_entities_relation_only_resolves_within_same_batch(tmp_path, monkeypatch):
    """An entity extracted in one batch must not be resolvable by a relation
    emitted from a DIFFERENT batch's own LLM call — each batch only knows the
    entities its own response listed."""
    store = MetadataStore(str(tmp_path / "meta.db"))

    def fake_chat(**kwargs):
        prompt = kwargs["messages"][1]["content"]
        if "Foo passage" in prompt:
            return '{"entities": [{"name": "Foo", "type": "org", "passage": 1, "context": ""}], "relations": []}'
        return (
            '{"entities": [{"name": "Bar", "type": "org", "passage": 1, "context": ""}], '
            '"relations": [{"subject": "Foo", "predicate": "owns", "object": "Bar", "passage": 1}]}'
        )

    monkeypatch.setattr(entity_mod, "chat_completion", fake_chat)

    # Tiny budget forces each chunk into its own batch.
    chunks = [
        _chunk("n1", "Foo passage text here", index=0),
        _chunk("n2", "Bar passage text here", index=1),
    ]
    node_chunks = [(None, chunks)]

    entity_count, relation_count = extract_entities_for_document(
        node_chunks, "doc_1", "col_1", store, _settings(batch_chars=5, concurrency=1),
    )

    assert entity_count == 2          # Foo and Bar both created
    assert relation_count == 0        # the cross-batch "Foo owns Bar" relation could not resolve


def test_extract_entities_bad_batch_response_does_not_raise(tmp_path, monkeypatch):
    store = MetadataStore(str(tmp_path / "meta.db"))
    monkeypatch.setattr(entity_mod, "chat_completion", lambda **kw: "garbage, not json")
    chunks = [_chunk("n1", "Some text.", index=0)]
    result = extract_entities_for_document([(None, chunks)], "doc_1", "col_1", store, _settings())
    assert result == (0, 0)


def test_extract_entities_hallucinated_type_clamps_to_other(tmp_path, monkeypatch):
    store = MetadataStore(str(tmp_path / "meta.db"))
    response = '{"entities": [{"name": "Rex", "type": "animal", "passage": 1, "context": ""}], "relations": []}'
    monkeypatch.setattr(entity_mod, "chat_completion", lambda **kw: response)
    chunks = [_chunk("n1", "Rex is a dog.", index=0)]
    extract_entities_for_document([(None, chunks)], "doc_1", "col_1", store, _settings())
    entities = store.list_entities("col_1")
    assert entities[0].entity_type.value == "other"


# ─── MetadataStore entity methods ──────────────────────────────────────────

def test_get_or_create_entity_same_key_returns_same_id(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    e1, created1 = store.get_or_create_entity("col_1", "Acme Corp", "org")
    e2, created2 = store.get_or_create_entity("col_1", "  acme corp  ", "org")  # case/whitespace differ
    assert created1 is True
    assert created2 is False
    assert e1.entity_id == e2.entity_id


def test_get_or_create_entity_scoped_by_collection(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    e1, _ = store.get_or_create_entity("col_1", "Acme", "org")
    e2, _ = store.get_or_create_entity("col_2", "Acme", "org")
    assert e1.entity_id != e2.entity_id


def test_get_or_create_entity_scoped_by_type(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    e1, _ = store.get_or_create_entity("col_1", "Washington", "location")
    e2, _ = store.get_or_create_entity("col_1", "Washington", "person")
    assert e1.entity_id != e2.entity_id


def test_add_entity_relations_conflict_bumps_occurrence_and_caps_weight(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    e1, _ = store.get_or_create_entity("col_1", "A", "org")
    e2, _ = store.get_or_create_entity("col_1", "B", "org")
    for _ in range(6):
        store.add_entity_relations([(e1.entity_id, e2.entity_id, "owns", "doc_1", "n1", "col_1")])
    with store._lock_conn() as conn:
        row = conn.execute(
            "SELECT * FROM entity_relations WHERE src_entity_id=? AND dst_entity_id=?",
            (e1.entity_id, e2.entity_id),
        ).fetchone()
    assert row["occurrence_count"] == 6
    assert row["weight"] == pytest.approx(1.0)


def test_list_entities_filters_orders_and_searches(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    e1, _ = store.get_or_create_entity("col_1", "Popular Corp", "org")
    e2, _ = store.get_or_create_entity("col_1", "Rare Corp", "org")
    store.get_or_create_entity("col_1", "A Person", "person")
    store.add_entity_mentions([
        (e1.entity_id, "n1", "doc_1", "col_1", "Popular Corp", ""),
        (e1.entity_id, "n2", "doc_1", "col_1", "Popular Corp", ""),
        (e2.entity_id, "n3", "doc_1", "col_1", "Rare Corp", ""),
    ])

    orgs = store.list_entities("col_1", entity_type="org")
    assert [e.canonical_name for e in orgs] == ["Popular Corp", "Rare Corp"]
    assert orgs[0].mention_count == 2

    people = store.list_entities("col_1", entity_type="person")
    assert len(people) == 1

    searched = store.list_entities("col_1", q="Rare")
    assert len(searched) == 1 and searched[0].entity_id == e2.entity_id


def test_update_entity_stats(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_document(Document(id="doc_1", collection_id="col_1", filename="f.pdf", status=DocumentStatus.READY))
    store.update_entity_stats("doc_1", 5, 12345.0)
    assert store.get_document("doc_1").entity_count == 5


# ─── Delete cascade ─────────────────────────────────────────────────────────

def _seed_entity_data(store: MetadataStore, document_id="doc_1", collection_id="col_1"):
    e1, _ = store.get_or_create_entity(collection_id, "Acme", "org")
    e2, _ = store.get_or_create_entity(collection_id, "Bob", "person")
    store.add_entity_mentions([(e1.entity_id, "n1", document_id, collection_id, "Acme", "")])
    store.add_entity_relations([(e1.entity_id, e2.entity_id, "employs", document_id, "n1", collection_id)])
    return e1, e2


def _counts(store: MetadataStore):
    with store._lock_conn() as conn:
        mentions = conn.execute("SELECT COUNT(*) AS n FROM entity_mentions").fetchone()["n"]
        relations = conn.execute("SELECT COUNT(*) AS n FROM entity_relations").fetchone()["n"]
        entities = conn.execute("SELECT COUNT(*) AS n FROM entities").fetchone()["n"]
    return mentions, relations, entities


def test_delete_document_cascades_mentions_and_relations_but_keeps_entities(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_document(Document(id="doc_1", collection_id="col_1", filename="f.pdf", status=DocumentStatus.READY))
    _seed_entity_data(store)

    assert store.delete_document("doc_1") is True
    mentions, relations, entities = _counts(store)
    assert (mentions, relations) == (0, 0)
    assert entities == 2  # entities themselves are not cascade-deleted (embedding_cache precedent)


def test_delete_collection_cascades_mentions_relations_and_entities(tmp_path):
    """Unlike a single-document delete (where an entity may still be
    mentioned by other documents in the same collection and must survive),
    deleting the whole COLLECTION leaves nothing left that could ever
    reference these entities again, so entities are purged too here —
    the one case where they are NOT left as harmless orphans."""
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_collection(Collection(id="col_1", name="c"))
    store.create_document(Document(id="doc_1", collection_id="col_1", filename="f.pdf", status=DocumentStatus.READY))
    _seed_entity_data(store)

    assert store.delete_collection("col_1") is True
    mentions, relations, entities = _counts(store)
    assert (mentions, relations, entities) == (0, 0, 0)


def test_clear_document_content_cascades_mentions_and_relations(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_document(Document(id="doc_1", collection_id="col_1", filename="f.pdf", status=DocumentStatus.READY))
    _seed_entity_data(store)

    store.clear_document_content("doc_1")
    mentions, relations, entities = _counts(store)
    assert (mentions, relations) == (0, 0)
    assert entities == 2
    assert store.get_document("doc_1") is not None  # row itself kept


# ─── Ingestion wiring / failure isolation ──────────────────────────────────

class _IngestFakeStore:
    def __init__(self):
        self.statuses = []
        self.entity_stats = []

    def get_cached_embeddings(self, hashes, version):
        return {}

    def cache_embeddings(self, entries):
        pass

    def add_chunks_to_fts(self, chunks):
        pass

    def add_nodes(self, chunks):
        pass

    def add_relations(self, relations):
        pass

    def update_document_status(self, document_id, status, page_count=0,
                                chunk_count=0, error=None, modality_counts=None):
        self.statuses.append({"status": status, "error": error})

    def update_entity_stats(self, document_id, entity_count, extracted_at):
        self.entity_stats.append((document_id, entity_count))


class _NoOpVision:
    def describe_nodes(self, nodes, on_progress=None):
        pass


def _parsed_text_doc():
    doc = ParsedDocument(page_count=1)
    doc.add(DocumentNode(node_type=NodeType.TEXT, page_number=1, text="Acme Corp reported strong growth."))
    return doc.finalize()


def _ingestion_service(store, monkeypatch, entity_extraction_enabled):
    from app.services.ingestion import ingestion_service as module

    monkeypatch.setattr(module, "parse_document_structured", lambda *a, **k: _parsed_text_doc())
    monkeypatch.setattr(module, "embed_texts", lambda texts: [[0.1, 0.2]] * len(texts))
    service = module.IngestionService(store, _FakeVectors(), asset_store=_FakeAssets(), vision_service=_NoOpVision())
    service.settings = SimpleNamespace(
        chunk_size=800, chunk_overlap=100, chunk_strategy="recursive",
        embedding_version="v1", ingest_embed_concurrency=8,
        table_max_markdown_chars=4000, table_summarization_enabled=False,
        multimodal_enabled=True, entity_extraction_enabled=entity_extraction_enabled,
    )
    return service


class _FakeVectors:
    def add(self, chunks, embeddings, version):
        pass


class _FakeAssets:
    def save(self, document_id, node_id, data, ext="png"):
        return f"/assets/{node_id}.{ext}"


def test_ingest_skips_entity_extraction_when_disabled(monkeypatch):
    store = _IngestFakeStore()
    service = _ingestion_service(store, monkeypatch, entity_extraction_enabled=False)
    called = []
    monkeypatch.setattr(
        "app.services.ingestion.ingestion_service.extract_entities_for_document",
        lambda *a, **k: called.append(1) or (0, 0),
    )

    service.ingest("f.txt", "f.txt", "doc_1", "col_1")

    assert called == []
    assert store.entity_stats == []
    assert store.statuses[-1]["status"] == DocumentStatus.READY


def test_ingest_runs_entity_extraction_when_enabled(monkeypatch):
    store = _IngestFakeStore()
    service = _ingestion_service(store, monkeypatch, entity_extraction_enabled=True)
    monkeypatch.setattr(
        "app.services.ingestion.ingestion_service.extract_entities_for_document",
        lambda *a, **k: (3, 1),
    )

    service.ingest("f.txt", "f.txt", "doc_1", "col_1")

    assert store.entity_stats == [("doc_1", 3)]
    assert store.statuses[-1]["status"] == DocumentStatus.READY


def test_ingest_entity_extraction_failure_does_not_fail_the_document(monkeypatch):
    """A failure in the optional entity-extraction stage must never flip an
    otherwise fully-indexed document to FAILED — it is enrichment, not a hard
    requirement, per the isolation guarantee vision/tables already give."""
    store = _IngestFakeStore()
    service = _ingestion_service(store, monkeypatch, entity_extraction_enabled=True)

    def boom(*a, **k):
        raise RuntimeError("LLM endpoint unreachable")

    monkeypatch.setattr("app.services.ingestion.ingestion_service.extract_entities_for_document", boom)

    service.ingest("f.txt", "f.txt", "doc_1", "col_1")

    assert store.entity_stats == []  # never reached
    assert store.statuses[-1]["status"] == DocumentStatus.READY
    assert store.statuses[-1]["error"] is None


# ─── API: GET /api/entities ─────────────────────────────────────────────────

@pytest.fixture
def client():
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_list_entities_endpoint_returns_seeded_entities(client, tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_collection(Collection(id="col_1", name="c"))  # the endpoint authorizes the collection
    e1, _ = store.get_or_create_entity("col_1", "Acme Corp", "org")
    store.add_entity_mentions([(e1.entity_id, "n1", "doc_1", "col_1", "Acme Corp", "")])
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: store

    resp = client.get("/api/entities", params={"collection_id": "col_1"})

    assert resp.status_code == 200
    body = resp.json()
    assert len(body) == 1
    assert body[0]["canonical_name"] == "Acme Corp"
    assert body[0]["mention_count"] == 1


def test_list_entities_endpoint_empty_collection_returns_empty_list(client, tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_collection(Collection(id="col_empty", name="empty"))
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: store

    resp = client.get("/api/entities", params={"collection_id": "col_empty"})

    assert resp.status_code == 200
    assert resp.json() == []


def test_list_entities_endpoint_unknown_collection_is_404(client, tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: store

    assert client.get("/api/entities", params={"collection_id": "col_missing"}).status_code == 404
