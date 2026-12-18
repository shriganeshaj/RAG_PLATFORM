"""
Tests for the embedding cache: re-ingesting content whose text has already
been embedded (e.g. re-uploading the same document) must reuse the stored
vector instead of re-calling the embedding endpoint.
"""
from __future__ import annotations

from types import SimpleNamespace

from app.db.metadata_store import MetadataStore
from app.models.schemas import Chunk
from app.services.ingestion import ingestion_service as ingest_mod
from app.services.ingestion.ingestion_service import IngestionService, _text_hash


# -- MetadataStore.get_cached_embeddings / cache_embeddings (real SQLite) --

def test_cache_roundtrip(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.cache_embeddings([("hash_a", "model@4", [1.0, 2.0, 3.0, 4.0])])

    out = store.get_cached_embeddings(["hash_a", "hash_missing"], "model@4")
    assert out == {"hash_a": [1.0, 2.0, 3.0, 4.0]}


def test_cache_is_scoped_by_embedding_version(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.cache_embeddings([("hash_a", "model_v1@4", [1.0, 2.0, 3.0, 4.0])])

    # A different embedding_version (e.g. after a model swap) must NOT hit —
    # reusing a vector from a different model/dimension would be wrong.
    out = store.get_cached_embeddings(["hash_a"], "model_v2@8")
    assert out == {}


def test_cache_upsert_overwrites_existing_entry(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.cache_embeddings([("hash_a", "model@4", [1.0, 1.0, 1.0, 1.0])])
    store.cache_embeddings([("hash_a", "model@4", [9.0, 9.0, 9.0, 9.0])])

    out = store.get_cached_embeddings(["hash_a"], "model@4")
    assert out == {"hash_a": [9.0, 9.0, 9.0, 9.0]}


def test_get_cached_embeddings_empty_input_returns_empty(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    assert store.get_cached_embeddings([], "model@4") == {}


def test_cache_embeddings_empty_input_is_noop(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.cache_embeddings([])  # must not raise


# -- IngestionService._embed_with_cache (cache hits skip embed_texts) ------

def _chunk(cid, text):
    return Chunk(chunk_id=cid, document_id="d1", collection_id="col_1", page_number=1, text=text)


def _settings():
    return SimpleNamespace(embedding_version="model@4")


def test_embed_with_cache_reuses_previously_cached_chunk_text(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(ingest_mod, "embed_texts", lambda texts: calls.append(texts) or [[9.0] for _ in texts])

    store = MetadataStore(str(tmp_path / "meta.db"))
    svc = IngestionService(store, vector_store=None)
    svc.settings = _settings()

    # First ingestion of "hello": no cache hit yet, one embedding call.
    out1 = svc._embed_with_cache([_chunk("c1", "hello")])
    assert out1 == [[9.0]]
    assert calls == [["hello"]]

    # Second time the SAME text is embedded (e.g. the document is re-uploaded):
    # must come straight from the cache, with NO new call to embed_texts.
    out2 = svc._embed_with_cache([_chunk("c2", "hello")])
    assert out2 == [[9.0]]
    assert calls == [["hello"]]  # still only the one call from before


def test_embed_with_cache_only_embeds_the_uncached_chunks(tmp_path, monkeypatch):
    calls = []

    def fake_embed(texts):
        calls.append(list(texts))
        return [[float(len(t))] for t in texts]

    monkeypatch.setattr(ingest_mod, "embed_texts", fake_embed)

    store = MetadataStore(str(tmp_path / "meta.db"))
    svc = IngestionService(store, vector_store=None)
    svc.settings = _settings()

    svc._embed_with_cache([_chunk("c1", "alpha")])  # primes the cache for "alpha"

    # A batch with one already-cached chunk ("alpha") and one new one ("beta")
    # must only call embed_texts for "beta".
    out = svc._embed_with_cache([_chunk("c2", "alpha"), _chunk("c3", "beta")])
    assert out == [[5.0], [4.0]]  # alpha's cached vector, beta's freshly-embedded vector
    assert calls == [["alpha"], ["beta"]]  # second call has only the uncached text


def test_embed_with_cache_respects_embedding_version_change(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(ingest_mod, "embed_texts", lambda texts: calls.append(texts) or [[1.0] for _ in texts])

    store = MetadataStore(str(tmp_path / "meta.db"))
    svc = IngestionService(store, vector_store=None)
    svc.settings = SimpleNamespace(embedding_version="model_v1@4")
    svc._embed_with_cache([_chunk("c1", "hello")])

    # Same text, but the configured model/version changed -> must re-embed,
    # not reuse a vector computed under a different (possibly wrong-dim) model.
    svc.settings = SimpleNamespace(embedding_version="model_v2@8")
    svc._embed_with_cache([_chunk("c2", "hello")])

    assert calls == [["hello"], ["hello"]]  # embedded under BOTH versions


def test_text_hash_is_deterministic_and_content_sensitive():
    assert _text_hash("hello") == _text_hash("hello")
    assert _text_hash("hello") != _text_hash("hellO")
