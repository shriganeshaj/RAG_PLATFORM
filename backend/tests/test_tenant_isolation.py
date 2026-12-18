"""
Cross-tenant / cross-document / cross-user isolation, end to end through the real
app (real routers, real auth, real SQLite metadata store; fakes only for the
vector index, the LLM and the evaluator, so nothing touches the network).

Each section pins down one way data could cross a boundary:

  1. retrieval     - tenant, collection, per-document grants, entity expansion,
                     the summary shortcut, /api/summarize, /api/evaluate/compare
  2. traces / feedback / history
  3. documents, nodes, figures, entities, grants
  4. caches        - keyed by scope, and emptied when content is deleted/ingested
  5. background    - progress list / get / cancel, in-flight answers
  6. input bounds
  7. vertical      - a lower role cannot act as a higher one
  8. anonymous     - no credentials, no data

The fixture world:

    tenant_a   coll_a        doc_a1 (open), doc_a2 (RESTRICTED: granted to nobody
                             but admins until a test grants it), img_a1/img_a2
               coll_a_priv   private, owned by a_user;        doc_ap
               coll_s        doc_s (RESTRICTED) with a stored summary
    tenant_b   coll_b        doc_b1, img_b1
"""
from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.auth.authorization import (
    AccessScope, Identity, can_manage_job, may_grant_role,
)
from app.auth.models import User
from app.auth.rbac import Permission, Role
from app.core.config import get_settings
from app.core.prompts import SUMMARIZE_PROMPT_VERSION
from app.db import metadata_store as metadata_store_module
from app.db.asset_store import AssetStore
from app.db.metadata_store import MetadataStore
from app.db.sql import reset_for_tests, session_scope
from app.main import app
from app.models.schemas import (
    Chunk, Collection, Document, DocumentStatus, EvaluationMetrics, ExecutionMode,
    NodeType, RetrievalStrategy, RetrievedChunk, SourceAttribution, Trace,
)
from app.services import cancellation
from app.services import progress as progress_module
from app.services.observability import observability_service as obs_module
from app.services.observability.observability_service import ObservabilityService
from app.services.reranking.reranker_service import LLMReranker
from app.services.retrieval import retrieval_cache
from app.services.retrieval.retrieval_cache import (
    TTLCache, get_caches, rerank_cache_key, reset_caches, retrieval_cache_key,
)
from app.services.retrieval.retrieval_service import RetrievalService
from app.services.summarization.summary_cache import get_summary_cache

PASSWORD = "correct-horse-battery-1"

OPEN_A1 = "OPEN-A1-TEXT"
RESTRICTED_A2 = "RESTRICTED-A2-TEXT"
PRIVATE_AP = "PRIVATE-AP-TEXT"
TENANT_B_SECRET = "TENANT-B-SECRET-TEXT"
SECRET_SUMMARY = "SECRET-SUMMARY-OF-DOC-S"


# ─── Fakes ──────────────────────────────────────────────────────────────────

class PartitionedVectorStore:
    """One chunk list per collection, like the per-collection Chroma partition.

    It deliberately does NOT know about per-document grants: the real vector
    query cannot take a document set cheaply, so the dense side relies on the
    service's backstop. Faking it dumb is what makes these tests prove the
    backstop works rather than assume the store does."""

    def __init__(self) -> None:
        self.chunks: dict[str, list[RetrievedChunk]] = {}

    def add(self, chunk: RetrievedChunk) -> None:
        self.chunks.setdefault(chunk.collection_id, []).append(chunk)

    def search(self, query_embedding, top_k, collection_id, document_id=None,
               embedding_version=None, node_types=None):
        rows = self.chunks.get(collection_id, [])
        if document_id:
            rows = [c for c in rows if c.document_id == document_id]
        return [c.model_copy(deep=True) for c in rows[:top_k]]

    def delete_document(self, document_id: str) -> None:
        for rows in self.chunks.values():
            rows[:] = [c for c in rows if c.document_id != document_id]

    def delete_collection(self, collection_id: str) -> None:
        self.chunks.pop(collection_id, None)

    def delete_entity_embeddings_for_collection(self, collection_id: str) -> None:
        pass


class EchoGeneration:
    """'Generates' by echoing every context chunk, so what the model was SHOWN is
    exactly what the response contains."""

    def __init__(self) -> None:
        self.last_chunks: list = []

    def generate(self, query, chunks, **kwargs):
        self.last_chunks = list(chunks)
        sources = [
            SourceAttribution(
                document_id=c.document_id, page_number=c.page_number,
                chunk_id=c.chunk_id, snippet=c.text[:60],
            )
            for c in chunks
        ]
        return "ANSWER: " + " || ".join(c.text for c in chunks), sources, "PROMPT"

    def generate_fallback(self, query):
        return "fallback"


class PassingEvaluation:
    def evaluate(self, query, chunks, answer, ground_truth=None, evidence=None):
        return EvaluationMetrics(
            context_precision=1.0, context_recall=1.0, faithfulness=1.0,
            answer_relevance=1.0, hit_rate=1.0, mrr=1.0, ndcg=1.0,
        )


class IdentityReranker:
    def rerank(self, query, chunks, top_k=None):
        return chunks if top_k is None else chunks[:top_k]


class IdentityText:
    def correct(self, query, known_word=None):
        return query

    def rewrite(self, query):
        return query


class EchoSummarizer:
    """Stands in for the map-reduce summarizer; records what it was handed."""

    settings = SimpleNamespace()
    _complete = None

    def __init__(self) -> None:
        self.seen_document_ids: set[str] = set()

    def summarize_hierarchical(self, chunks, job_id=None):
        self.seen_document_ids = {c.document_id for c in chunks}
        return "SUMMARY: " + " || ".join(c.text for c in chunks)


class Actor:
    def __init__(self, headers: dict, user_id: str) -> None:
        self.headers = headers
        self.user_id = user_id


# ─── World ──────────────────────────────────────────────────────────────────

@pytest.fixture
def env(monkeypatch, tmp_path):
    reset_for_tests(f"sqlite:///{tmp_path / 'iso.db'}")
    settings = get_settings()
    for name, value in {
        "jwt_secret": "test-secret-tenant-isolation-0123456789",
        "auth_enabled": True,
        "analytics_admin_token": "",
        "register_max_per_ip_per_hour": 10_000,
        # Keep the pipeline deterministic and offline: every optional LLM stage off.
        "cache_enabled": True,
        "reranking_enabled": False,
        "spell_correction_enabled": False,
        "query_rewriting_enabled": False,
        "retrieval_routing_enabled": False,
        "query_classification_enabled": False,
        "claim_verification_enabled": False,
        "followup_suggestions_enabled": False,
        "graph_expansion_enabled": False,
        "parent_expansion_enabled": False,
        "entity_expansion_enabled": False,
        "dedup_enabled": False,
        "upload_dir": str(tmp_path / "uploads"),
        "assets_dir": str(tmp_path / "assets"),
        "summary_cache_path": str(tmp_path / "summaries.db"),
        "trace_log_path": str(tmp_path / "traces.jsonl"),
    }.items():
        monkeypatch.setattr(settings, name, value, raising=False)
    reset_caches()
    cancellation._requested.clear()

    store = MetadataStore(str(tmp_path / "meta.db"))
    monkeypatch.setattr(metadata_store_module, "_store", store)
    obs = ObservabilityService(str(tmp_path / "traces.jsonl"), store, settings=settings)
    monkeypatch.setattr(obs_module, "_observability_service", obs)
    monkeypatch.setattr(progress_module, "_tracker", progress_module.ProgressTracker(), raising=False)

    vector = PartitionedVectorStore()
    assets = AssetStore(root=str(tmp_path / "assets"))
    generation = EchoGeneration()
    summarizer = EchoSummarizer()
    retrieval = RetrievalService(vector, store)
    scheduled: list = []

    def ingest(*args):
        pass

    def clone_from(*args):
        pass

    monkeypatch.setattr("app.api.upload.submit_ingestion", lambda fn, *a: scheduled.append((fn, a)))
    monkeypatch.setattr("app.api.summarize._job_summarizer", lambda base: summarizer)

    overrides = {
        deps.get_vector_store_dep: lambda: vector,
        deps.get_asset_store_dep: lambda: assets,
        deps.get_retrieval_service: lambda: retrieval,
        deps.get_generation_service: lambda: generation,
        deps.get_evaluation_service: lambda: PassingEvaluation(),
        deps.get_reranker_service: lambda: IdentityReranker(),
        deps.get_spell_corrector_service: lambda: IdentityText(),
        deps.get_query_rewriter_service: lambda: IdentityText(),
        deps.get_observability_service_dep: lambda: obs,
        deps.get_summarization_service: lambda: summarizer,
        deps.get_ingestion_service: lambda: SimpleNamespace(ingest=ingest, clone_from=clone_from),
    }
    app.dependency_overrides.update(overrides)

    world = SimpleNamespace(
        store=store, vector=vector, assets=assets, generation=generation,
        summarizer=summarizer, obs=obs, retrieval=retrieval, scheduled=scheduled,
        settings=settings, tmp_path=tmp_path, actors={},
    )
    _seed(world)

    with TestClient(app) as client:
        world.client = client
        yield world

    app.dependency_overrides.clear()
    cancellation._requested.clear()
    reset_caches()


def _seed(w) -> None:
    store = w.store

    def collection(cid, tenant, visibility="tenant"):
        store.create_collection(Collection(id=cid, name=cid, tenant_id=tenant, visibility=visibility))

    def document(did, cid, tenant, status=DocumentStatus.READY, content_hash=""):
        store.create_document(Document(
            id=did, collection_id=cid, filename=f"{did}.pdf", status=status,
            tenant_id=tenant, content_hash=content_hash,
            pipeline_version=w.settings.ingestion_pipeline_version if content_hash else "",
        ))

    def node(did, cid, text, chunk_id=None, node_type=NodeType.TEXT, asset_path=None, index=0):
        chunk_id = chunk_id or f"chunk_{did}"
        chunk = Chunk(
            chunk_id=chunk_id, document_id=did, collection_id=cid, page_number=1,
            text=text, node_type=node_type, node_index=index, asset_path=asset_path,
        )
        store.add_nodes([chunk])
        store.add_chunks_to_fts([chunk])
        if node_type == NodeType.TEXT:
            w.vector.add(RetrievedChunk(
                chunk_id=chunk_id, document_id=did, collection_id=cid, page_number=1,
                text=text, score=0.5,
            ))

    collection("coll_a", "tenant_a")
    collection("coll_a_priv", "tenant_a", "private")
    collection("coll_s", "tenant_a")
    collection("coll_b", "tenant_b")

    document("doc_a1", "coll_a", "tenant_a")
    document("doc_a2", "coll_a", "tenant_a")
    document("doc_ap", "coll_a_priv", "tenant_a")
    document("doc_s", "coll_s", "tenant_a")
    document("doc_b1", "coll_b", "tenant_b")

    node("doc_a1", "coll_a", f"{OPEN_A1} alpha")
    node("doc_a2", "coll_a", f"{RESTRICTED_A2} alpha")
    node("doc_ap", "coll_a_priv", f"{PRIVATE_AP} alpha")
    node("doc_s", "coll_s", "doc s body alpha")
    node("doc_b1", "coll_b", f"{TENANT_B_SECRET} alpha")

    # Figures, with real bytes on disk.
    for did, cid, payload in (
        ("doc_a1", "coll_a", b"PNG-A1"), ("doc_a2", "coll_a", b"PNG-A2"),
        ("doc_b1", "coll_b", b"PNG-B1"),
    ):
        path = w.assets.save(did, f"img_{did}", payload, "png")
        node(did, cid, f"figure of {did}", chunk_id=f"img_{did}",
             node_type=NodeType.IMAGE, asset_path=path, index=1)

    # doc_a2 and doc_s are RESTRICTED: they carry a grant naming somebody else, so
    # for everyone not named (and not an admin) they must not exist.
    store.grant_document_access("doc_a2", "coll_a", "user", "someone-else", Permission.DOCUMENT_READ.value)
    store.grant_document_access("doc_s", "coll_s", "user", "someone-else", Permission.DOCUMENT_READ.value)

    # Entities: Acme is mentioned in both a1 and a2; Zeta only in the restricted a2.
    acme, _ = store.get_or_create_entity("coll_a", "Acme", "org")
    zeta, _ = store.get_or_create_entity("coll_a", "Zeta", "org")
    w.acme, w.zeta = acme, zeta
    store.add_entity_mentions([
        (acme.entity_id, "chunk_doc_a1", "doc_a1", "coll_a", "Acme", "open snippet"),
        (acme.entity_id, "chunk_doc_a2", "doc_a2", "coll_a", "Acme", "SNIPPET-FROM-A2"),
        (zeta.entity_id, "chunk_doc_a2", "doc_a2", "coll_a", "Zeta", "SNIPPET-ZETA"),
    ])

    # Stored traces.
    for trace_id, cid, query in (
        ("trace_a", "coll_a", "secret question of tenant a"),
        ("trace_ap", "coll_a_priv", "question about the private kb"),
        ("trace_b", "coll_b", "secret question of tenant b"),
    ):
        store.upsert_trace(Trace(trace_id=trace_id, query=query, collection_id=cid,
                                 mode=ExecutionMode.SYNC, answer=f"answer to {query}"))

    # A finished summary of the restricted document.
    get_summary_cache(w.settings.summary_cache_path).put_document_summary(
        "doc_s", "book", "", SECRET_SUMMARY, prompt_version=SUMMARIZE_PROMPT_VERSION,
    )


def actor(w, name: str, role: str = "user", tenant: str = "tenant_a") -> Actor:
    """Register an account, then place it in a tenant/role the way an operator
    would - registration can never choose either."""
    if name in w.actors:
        return w.actors[name]
    email = f"{name}@example.com"
    response = w.client.post(
        "/api/auth/register", json={"email": email, "password": PASSWORD},
        headers={"X-Token-Delivery": "body"},
    )
    assert response.status_code == 201, response.text
    with session_scope() as db:
        user = db.query(User).filter(User.email == email).one()
        user.role = role
        user.is_admin = role in ("admin", "super_admin")
        user.tenant_id = tenant
        db.commit()
        user_id = user.user_id
    w.actors[name] = Actor({"Authorization": f"Bearer {response.json()['access_token']}"}, user_id)
    return w.actors[name]


def chat(w, who: Actor, collection: str, **extra):
    body = {"query": "alpha", "collection_id": collection, "mode": "async", **extra}
    return w.client.post("/api/chat", json=body, headers=who.headers)


# ═══ 1. Retrieval ═══════════════════════════════════════════════════════════

def test_chat_in_another_tenants_collection_is_not_found(env):
    user_b = actor(env, "b_user", "user", "tenant_b")
    for path in ("/api/chat", "/api/chat/stream"):
        response = env.client.post(
            path, json={"query": "alpha", "collection_id": "coll_a"}, headers=user_b.headers,
        )
        assert response.status_code == 404, path
    assert TENANT_B_SECRET not in chat(env, actor(env, "a_user"), "coll_a").text


def test_chat_never_shows_the_model_another_tenants_text(env):
    response = chat(env, actor(env, "a_user"), "coll_a")
    assert response.status_code == 200, response.text
    shown = " ".join(c.text for c in env.generation.last_chunks)
    assert OPEN_A1 in shown
    assert TENANT_B_SECRET not in shown and TENANT_B_SECRET not in response.text


def test_restricted_document_is_invisible_to_chat_dense_and_sparse(env):
    """Hybrid retrieval: the fake dense side hands back the restricted chunk and
    only the backstop stops it; the sparse side is pre-filtered in SQL. Neither
    may reach the model, nor the response, nor the sources."""
    response = chat(env, actor(env, "a_user"), "coll_a")
    assert response.status_code == 200, response.text
    body = response.text
    assert OPEN_A1 in body
    assert RESTRICTED_A2 not in body
    assert all(s["document_id"] != "doc_a2" for s in response.json()["sources"])


@pytest.mark.parametrize("strategy", [s.value for s in RetrievalStrategy])
def test_restricted_document_hidden_under_every_strategy(env, strategy):
    response = chat(env, actor(env, "a_user"), "coll_a", strategy=strategy)
    assert response.status_code == 200, response.text
    assert RESTRICTED_A2 not in response.text


def test_per_document_grant_is_honoured_by_chat(env):
    reader = actor(env, "a_reader", "user")
    stranger = actor(env, "a_stranger", "user")
    env.store.grant_document_access("doc_a2", "coll_a", "user", reader.user_id, "document:read")

    assert RESTRICTED_A2 in chat(env, reader, "coll_a").text
    assert RESTRICTED_A2 not in chat(env, stranger, "coll_a").text
    # Admins hold every permission within their tenant.
    assert RESTRICTED_A2 in chat(env, actor(env, "a_admin", "admin"), "coll_a").text


def test_document_id_filter_cannot_reach_a_restricted_or_foreign_document(env):
    user = actor(env, "a_user")
    # Restricted document of the SAME collection, a document of ANOTHER tenant's
    # collection, and one that does not exist: all indistinguishable 404s.
    for document_id in ("doc_a2", "doc_b1", "doc_nope"):
        response = chat(env, user, "coll_a", document_id=document_id)
        assert response.status_code == 404, document_id
        assert TENANT_B_SECRET not in response.text and RESTRICTED_A2 not in response.text


def test_entity_expansion_does_not_pull_in_a_restricted_document(env, monkeypatch):
    """The entity graph links the permitted chunk to a chunk of the restricted
    document (same entity, 'Acme'). Following that link must not smuggle the
    restricted passage into the prompt."""
    monkeypatch.setattr(env.settings, "entity_expansion_max_nodes", 5, raising=False)
    user = actor(env, "a_user")

    response = chat(env, user, "coll_a", document_id="doc_a1", expand_entities=True)
    assert response.status_code == 200, response.text
    assert RESTRICTED_A2 not in response.text
    assert all(c.document_id != "doc_a2" for c in env.generation.last_chunks)

    # Positive control: the same request as an admin does follow the link, so the
    # absence above is the authorization's doing and not an inert test.
    admin = actor(env, "a_admin", "admin")
    assert RESTRICTED_A2 in chat(env, admin, "coll_a", document_id="doc_a1", expand_entities=True).text


def test_retrieval_backstop_drops_chunks_expansion_fetched_from_elsewhere():
    """Unit-level: whatever an expander fetched by id is re-checked against the
    collection and the document scope before it can leave retrieval."""
    keep = RetrievedChunk(chunk_id="k", document_id="d1", collection_id="c1", page_number=1,
                          text="t", score=1.0, retrieved_via="entity")
    foreign = keep.model_copy(update={"chunk_id": "f", "collection_id": "c2"})
    hidden = keep.model_copy(update={"chunk_id": "h", "document_id": "d2"})
    kept, dropped = RetrievalService._confine_to_scope([keep, foreign, hidden], "c1", frozenset({"d1"}))
    assert [c.chunk_id for c in kept] == ["k"] and dropped == 2


def test_summary_shortcut_never_serves_a_restricted_documents_summary(env):
    """coll_s holds ONE ready document, with a stored summary. Unrestricted that
    is the unambiguous scope the summary router answers from; for a caller with no
    grant that document does not exist, so the stored summary must not be served."""
    outsider = actor(env, "a_user")
    insider = actor(env, "a_insider", "user")
    env.store.grant_document_access("doc_s", "coll_s", "user", insider.user_id, "document:read")
    question = {"query": "Summarize this document", "mode": "async"}

    for path in ("/api/chat", ):
        denied = env.client.post(path, json={**question, "collection_id": "coll_s"}, headers=outsider.headers)
        assert denied.status_code == 200 and SECRET_SUMMARY not in denied.text

    allowed = env.client.post("/api/chat", json={**question, "collection_id": "coll_s"}, headers=insider.headers)
    assert SECRET_SUMMARY in allowed.text and allowed.json()["route"] == "summary:book"

    # Naming the document explicitly is refused outright for the outsider.
    named = env.client.post(
        "/api/chat", json={**question, "collection_id": "coll_s", "document_id": "doc_s"},
        headers=outsider.headers,
    )
    assert named.status_code == 404 and SECRET_SUMMARY not in named.text

    # ...and a summary can never be reached through ANOTHER tenant's collection.
    foreign = env.client.post(
        "/api/chat", json={**question, "collection_id": "coll_s"},
        headers=actor(env, "b_user", "user", "tenant_b").headers,
    )
    assert foreign.status_code == 404


def test_summary_streaming_route_is_scoped_too(env):
    outsider = actor(env, "a_user")
    response = env.client.post(
        "/api/chat/stream", json={"query": "Summarize this document", "collection_id": "coll_s"},
        headers=outsider.headers,
    )
    assert response.status_code == 200 and SECRET_SUMMARY not in response.text


def test_summarize_endpoint_respects_tenant_and_document_grants(env):
    outsider = actor(env, "a_user")
    other_tenant = actor(env, "b_user", "user", "tenant_b")
    post = lambda who, **body: env.client.post("/api/summarize", json=body, headers=who.headers)

    assert post(other_tenant, collection_id="coll_a").status_code == 404
    assert post(outsider, collection_id="coll_a", document_id="doc_a2").status_code == 404
    assert post(outsider, collection_id="coll_a", document_id="doc_b1").status_code == 404

    # Whole-collection: the summarizer is never even handed the restricted chunks.
    ok = post(outsider, collection_id="coll_a")
    assert ok.status_code == 200, ok.text
    assert env.summarizer.seen_document_ids == {"doc_a1"}
    assert RESTRICTED_A2 not in ok.text and OPEN_A1 in ok.text

    admin = actor(env, "a_admin", "admin")
    assert post(admin, collection_id="coll_a").status_code == 200
    assert "doc_a2" in env.summarizer.seen_document_ids


def test_evaluate_compare_is_confined_by_tenant_and_document_grants(env, monkeypatch):
    monkeypatch.setattr(
        "app.api.evaluate.EvaluationService",
        lambda: type("E", (), {"evaluate": lambda self, **kw: PassingEvaluation().evaluate(**{
            k: kw.get(k) for k in ("query", "chunks", "answer")
        })})(),
    )
    monkeypatch.setattr("app.services.evaluation.ragas_eval.ragas_available", lambda: False)
    body = {"query": "alpha", "collection_id": "coll_a"}
    manager = actor(env, "a_manager", "manager")

    # Another tenant's manager: 404. A plain user: 403 (operational endpoint).
    assert env.client.post("/api/evaluate/compare", json=body,
                           headers=actor(env, "b_manager", "manager", "tenant_b").headers).status_code == 404
    assert env.client.post("/api/evaluate/compare", json=body,
                           headers=actor(env, "a_user").headers).status_code == 403

    response = env.client.post("/api/evaluate/compare", json=body, headers=manager.headers)
    assert response.status_code == 200, response.text
    assert RESTRICTED_A2 not in response.text
    assert all(c.document_id != "doc_a2" for c in env.generation.last_chunks)
    named = env.client.post("/api/evaluate/compare", json={**body, "document_id": "doc_a2"},
                            headers=manager.headers)
    assert named.status_code == 404


# ═══ 2. Traces, metrics, feedback, history ══════════════════════════════════

def test_the_only_history_endpoints_are_the_per_user_conversation_routes(env):
    """Chat history exists, in exactly one place: /api/conversations. This used to assert
    that no such endpoint existed, as a tripwire forcing its authorization to be written
    and tested when one was added. It now pins the surface: any OTHER route that stores or
    returns past turns fails here, and the conversation routes themselves must refuse
    anonymous callers. (Owner-only access, and that administrators get no override, is
    covered in tests/test_conversations.py.)"""
    paths = {getattr(r, "path", "") for r in app.routes}
    words = ("conversation", "history", "thread", "messages")
    stray = [p for p in paths if any(w in p.lower() for w in words) and not p.startswith("/api/conversations")]
    assert not stray
    assert any(p.startswith("/api/conversations") for p in paths)
    for method, path in (("get", "/api/conversations"), ("get", "/api/conversations/conv_x"),
                         ("put", "/api/conversations/conv_x"), ("delete", "/api/conversations/conv_x")):
        kwargs = {"json": {}} if method == "put" else {}
        assert getattr(env.client, method)(path, **kwargs).status_code == 401


def test_trace_reads_are_confined_to_the_callers_tenant_and_readable_collections(env):
    manager_a = actor(env, "a_manager", "manager")
    ids = {t["trace_id"] for t in env.client.get("/api/traces", headers=manager_a.headers).json()}
    # Same tenant, but the private KB's questions and answers are not the
    # manager's to read.
    assert ids == {"trace_a"}
    assert env.client.get("/api/traces/trace_ap", headers=manager_a.headers).status_code == 404
    assert env.client.get("/api/traces/trace_b", headers=manager_a.headers).status_code == 404
    assert env.client.get("/api/traces?collection_id=coll_b", headers=manager_a.headers).status_code == 404
    # A manager knows the private KB exists (they administer the tenant) but may not
    # read what was asked of it: refused, not merely filtered.
    assert env.client.get("/api/traces?collection_id=coll_a_priv", headers=manager_a.headers).status_code == 403

    admin_a = actor(env, "a_admin", "admin")
    ids = {t["trace_id"] for t in env.client.get("/api/traces", headers=admin_a.headers).json()}
    assert ids == {"trace_a", "trace_ap"}

    for who in ("a_user", "a_viewer"):
        who = actor(env, who, "user" if who == "a_user" else "viewer")
        assert env.client.get("/api/traces", headers=who.headers).status_code == 403
        # Not theirs: "not found" (404), which also does not confirm the trace exists. A user
        # CAN read the trace of their own question: see test_production_readiness.py.
        assert env.client.get("/api/traces/trace_a", headers=who.headers).status_code == 404


def test_metrics_summary_is_confined_and_bounded(env):
    manager_b = actor(env, "b_manager", "manager", "tenant_b")
    assert env.client.get("/api/metrics/summary?collection_id=coll_a", headers=manager_b.headers).status_code == 404
    assert env.client.get("/api/metrics/summary", headers=manager_b.headers).status_code == 200
    assert env.client.get("/api/metrics/summary?limit=-1", headers=manager_b.headers).status_code == 422
    assert env.client.get("/api/metrics/summary?limit=0", headers=manager_b.headers).status_code == 422
    assert env.client.get("/api/traces?limit=-1", headers=manager_b.headers).status_code == 422
    assert env.client.get("/api/metrics/summary", headers=actor(env, "a_user").headers).status_code == 403


def test_a_chat_trace_records_who_asked(env):
    user = actor(env, "a_user")
    trace_id = chat(env, user, "coll_a").json()["trace_id"]
    assert env.store.get_trace(trace_id).user_id == user.user_id


def test_feedback_requires_credentials_and_an_accessible_trace(env):
    asker = actor(env, "a_user")
    trace_id = chat(env, asker, "coll_a").json()["trace_id"]
    rate = lambda headers, trace=trace_id: env.client.post(
        "/api/feedback", json={"rating": 1, "trace_id": trace}, headers=headers,
    )

    env.client.cookies.clear()  # registration left a session cookie in the jar
    anonymous = env.client.post("/api/feedback", json={"rating": 1})
    assert anonymous.status_code == 401, anonymous.text
    assert rate(asker.headers).status_code == 201
    assert rate(actor(env, "a_manager", "manager").headers).status_code == 201
    # A colleague who is not the asker, and another tenant, cannot attach ratings
    # to this answer.
    assert rate(actor(env, "a_viewer", "viewer").headers).status_code == 404
    assert rate(actor(env, "b_user", "user", "tenant_b").headers).status_code == 404
    # A bare comment with no trace is fine.
    assert env.client.post("/api/feedback", json={"rating": 1},
                           headers=actor(env, "b_user", "user", "tenant_b").headers).status_code == 201


# ═══ 3. Documents, nodes, figures, entities, grants ═════════════════════════

def test_documents_of_another_tenant_are_unreachable_by_every_route(env):
    b = actor(env, "b_user", "user", "tenant_b")
    get = lambda path: env.client.get(path, headers=b.headers).status_code

    assert get("/api/documents?collection_id=coll_a") == 404
    assert get("/api/documents/doc_a1") == 404
    assert get("/api/documents/doc_a1/nodes") == 404
    assert get("/api/assets/img_doc_a1") == 404
    assert get("/api/entities?collection_id=coll_a") == 404
    assert get(f"/api/entities/{env.acme.entity_id}") == 404
    assert get("/api/collections/coll_a") == 404
    # The listing shows the caller's own tenant only, whatever the query says.
    names = {c["id"] for c in env.client.get("/api/collections?tenant_id=tenant_a", headers=b.headers).json()}
    assert names == {"coll_b"}


def test_deleting_another_tenants_document_or_collection_is_refused_and_a_no_op(env):
    manager_b = actor(env, "b_manager", "manager", "tenant_b")
    assert env.client.delete("/api/documents/doc_a1", headers=manager_b.headers).status_code == 404
    assert env.client.delete("/api/collections/coll_a", headers=manager_b.headers).status_code == 404
    assert env.store.get_document("doc_a1") is not None
    assert env.store.get_collection("coll_a") is not None
    assert any(c.document_id == "doc_a1" for c in env.vector.chunks["coll_a"])


def test_restricted_document_is_hidden_from_listing_get_nodes_and_figures(env):
    user = actor(env, "a_user")
    get = lambda path: env.client.get(path, headers=user.headers)

    listed = {d["id"] for d in get("/api/documents?collection_id=coll_a").json()}
    assert listed == {"doc_a1"}
    assert get("/api/documents/doc_a2").status_code == 404
    assert get("/api/documents/doc_a2/nodes").status_code == 404
    assert get("/api/assets/img_doc_a2").status_code == 404
    assert get("/api/documents/doc_a1/nodes").status_code == 200
    figure = get("/api/assets/img_doc_a1")
    assert figure.status_code == 200 and figure.content == b"PNG-A1"

    admin = actor(env, "a_admin", "admin")
    assert env.client.get("/api/assets/img_doc_a2", headers=admin.headers).content == b"PNG-A2"
    reader = actor(env, "a_reader", "user")
    env.store.grant_document_access("doc_a2", "coll_a", "user", reader.user_id, "document:read")
    assert env.client.get("/api/documents/doc_a2/nodes", headers=reader.headers).status_code == 200


def test_private_knowledge_base_is_hidden_from_the_rest_of_the_tenant(env):
    owner = actor(env, "a_owner", "user")
    env.store.set_collection_ownership("coll_a_priv", owner_user_id=owner.user_id)
    colleague = actor(env, "a_colleague", "user")
    manager = actor(env, "a_manager", "manager")

    listing = lambda who: {c["id"] for c in env.client.get("/api/collections", headers=who.headers).json()}
    assert "coll_a_priv" in listing(owner)
    assert "coll_a_priv" not in listing(colleague)
    assert env.client.get("/api/collections/coll_a_priv", headers=colleague.headers).status_code == 403
    assert chat(env, colleague, "coll_a_priv").status_code == 403
    assert chat(env, manager, "coll_a_priv").status_code == 403
    assert PRIVATE_AP in chat(env, owner, "coll_a_priv").text


def test_entities_list_and_profile_hide_what_only_a_restricted_document_says(env):
    user = actor(env, "a_user")
    listed = {e["canonical_name"]: e for e in env.client.get(
        "/api/entities?collection_id=coll_a", headers=user.headers).json()}
    assert set(listed) == {"Acme"} and listed["Acme"]["mention_count"] == 1

    assert env.client.get(f"/api/entities/{env.zeta.entity_id}", headers=user.headers).status_code == 404
    profile = env.client.get(f"/api/entities/{env.acme.entity_id}", headers=user.headers)
    assert profile.status_code == 200
    assert {m["document_id"] for m in profile.json()["mentions"]} == {"doc_a1"}
    assert "SNIPPET-FROM-A2" not in profile.text and "SNIPPET-ZETA" not in profile.text

    admin = actor(env, "a_admin", "admin")
    everything = {e["canonical_name"] for e in env.client.get(
        "/api/entities?collection_id=coll_a", headers=admin.headers).json()}
    assert everything == {"Acme", "Zeta"}


def test_document_grant_endpoints_cannot_be_aimed_at_a_foreign_document(env):
    """The collection in the path is authorized; the document must be IN it. Before,
    pairing your own collection with anyone's document id listed (or revoked) the
    grants of that document."""
    manager_b = actor(env, "b_manager", "manager", "tenant_b")
    base = "/api/collections/coll_b/documents"

    # doc_a2 belongs to tenant A. Both reads and writes are refused.
    assert env.client.get(f"{base}/doc_a2/grants", headers=manager_b.headers).status_code == 404
    assert env.client.post(
        f"{base}/doc_a2/grants", json={"principal_id": manager_b.user_id}, headers=manager_b.headers,
    ).status_code == 404
    assert env.client.delete(
        f"{base}/doc_a2/grants/user/someone-else", headers=manager_b.headers).status_code == 404
    assert [g["principal_id"] for g in env.store.list_document_grants("doc_a2")] == ["someone-else"]


def test_collection_grant_endpoints_are_tenant_and_role_gated(env):
    manager_b = actor(env, "b_manager", "manager", "tenant_b")
    user_a = actor(env, "a_user")
    manager_a = actor(env, "a_manager", "manager")

    for method, path in (("get", "/api/collections/coll_a/grants"),
                         ("get", "/api/collections/coll_a/documents/doc_a2/grants")):
        assert getattr(env.client, method)(path, headers=manager_b.headers).status_code == 404
        assert getattr(env.client, method)(path, headers=user_a.headers).status_code == 403
    assert env.client.post("/api/collections/coll_a/grants", json={"principal_id": "x"},
                           headers=manager_b.headers).status_code == 404

    # A manager can share, but not above their own station.
    grant = lambda role: env.client.post(
        "/api/collections/coll_a/grants",
        json={"principal_type": "user", "principal_id": user_a.user_id, "role": role},
        headers=manager_a.headers,
    ).status_code
    assert grant("viewer") == 201
    assert grant("manager") == 201
    assert grant("admin") == 403
    assert grant("super_admin") == 403
    assert may_grant_role(Identity(user_id="u", role=Role.ADMIN, is_admin=True), Role.ADMIN)
    assert not may_grant_role(Identity(user_id="u", role=Role.ADMIN, is_admin=True), Role.SUPER_ADMIN)


def test_collection_creation_stamps_the_servers_tenant_not_the_clients(env):
    manager = actor(env, "a_manager", "manager")
    response = env.client.post(
        "/api/collections",
        json={"name": "mine", "tenant_id": "tenant_b", "owner_user_id": "someone", "visibility": "tenant"},
        headers={**manager.headers, "X-Tenant-Id": "tenant_b"},
    )
    assert response.status_code == 200, response.text
    created = env.store.get_collection(response.json()["id"])
    assert created.tenant_id == "tenant_a" and created.owner_user_id == manager.user_id
    bad = env.client.post("/api/collections", json={"name": "x", "visibility": "public"}, headers=manager.headers)
    assert bad.status_code == 422


def test_identity_headers_and_registration_fields_are_never_trusted(env):
    user_b = actor(env, "b_user", "user", "tenant_b")
    spoof = {**user_b.headers, "X-Tenant-Id": "tenant_a", "X-User-Id": "x", "X-Role": "super_admin"}
    assert env.client.get("/api/collections/coll_a", headers=spoof).status_code == 404

    response = env.client.post(
        "/api/auth/register",
        json={"email": "sneaky@example.com", "password": PASSWORD,
              "role": "super_admin", "tenant_id": "tenant_a", "is_admin": True},
        headers={"X-Token-Delivery": "body"},
    )
    assert response.status_code == 201
    with session_scope() as db:
        sneaky = db.query(User).filter(User.email == "sneaky@example.com").one()
        assert Role.parse(sneaky.role, Role.VIEWER) not in (Role.SUPER_ADMIN, Role.ADMIN)
        assert sneaky.tenant_id != "tenant_a" and not sneaky.is_admin


def test_upload_is_confined_to_writable_collections_and_never_clones_across_tenants(env):
    payload = b"%PDF-1.4 identical bytes in two tenants"
    digest = hashlib.sha256(payload).hexdigest()
    # Tenant B already holds this exact file, fully indexed under the current pipeline.
    env.store.create_document(Document(
        id="doc_b_same", collection_id="coll_b", filename="same.pdf", status=DocumentStatus.READY,
        tenant_id="tenant_b", content_hash=digest,
        pipeline_version=env.settings.ingestion_pipeline_version,
    ))
    user_a = actor(env, "a_user")
    upload = lambda who, collection, name="same.pdf": env.client.post(
        f"/api/upload?collection_id={collection}",
        files={"file": (name, payload, "application/pdf")}, headers=who.headers,
    )

    assert upload(actor(env, "a_viewer", "viewer"), "coll_a").status_code == 403
    assert upload(user_a, "coll_b").status_code == 404

    response = upload(user_a, "coll_a")
    assert response.status_code == 200, response.text
    assert response.json()["cloned_from"] is None
    assert response.json()["id"] != "doc_b_same"
    fn, _args = env.scheduled[-1]
    assert fn.__name__ == "ingest"   # a fresh ingest, not clone_from(tenant B's document)

    # The job is registered with its uploader so only they (or a manager) can stop it.
    job = progress_module.get_progress_tracker().get(response.json()["id"])
    assert job["owner_user_id"] == user_a.user_id and job["collection_id"] == "coll_a"


def test_same_content_upload_does_not_reveal_a_restricted_duplicate(env):
    payload = b"%PDF-1.4 bytes of the restricted file"
    digest = hashlib.sha256(payload).hexdigest()
    env.store.create_document(Document(
        id="doc_hidden_dup", collection_id="coll_a", filename="HIDDEN-NAME.pdf",
        status=DocumentStatus.READY, tenant_id="tenant_a", content_hash=digest,
    ))
    env.store.grant_document_access("doc_hidden_dup", "coll_a", "user", "someone-else", "document:read")
    response = env.client.post(
        "/api/upload?collection_id=coll_a", files={"file": ("mine.pdf", payload, "application/pdf")},
        headers=actor(env, "a_user").headers,
    )
    assert response.status_code == 200
    assert response.json()["id"] != "doc_hidden_dup" and "HIDDEN-NAME" not in response.text


# ═══ 4. Caches ══════════════════════════════════════════════════════════════

def test_retrieval_cache_is_scoped_by_tenant_collection_and_document_access(env):
    user_a, user_b = actor(env, "a_user"), actor(env, "b_user", "user", "tenant_b")
    admin = actor(env, "a_admin", "admin")

    # Warm the cache with the MOST privileged view of coll_a, and with tenant B's.
    assert RESTRICTED_A2 in chat(env, admin, "coll_a").text
    assert TENANT_B_SECRET in chat(env, user_b, "coll_b").text
    assert len(get_caches().retrieval) >= 2

    # A less privileged caller asking the identical question must not be served it.
    assert RESTRICTED_A2 not in chat(env, user_a, "coll_a").text
    # Tenant A repeating the question gets A's data; B never gets A's.
    assert TENANT_B_SECRET not in chat(env, user_a, "coll_a").text
    assert OPEN_A1 not in chat(env, user_b, "coll_b").text
    assert chat(env, user_b, "coll_a").status_code == 404


def test_retrieval_cache_keys_differ_on_every_scope_dimension():
    base = dict(tenant_id="t1", collection_id="c1", query="q", version="v1", top_k=5,
                strategy="dense", document_id=None, modalities=None, allowed_document_ids=None)
    key = retrieval_cache_key(**base)
    assert retrieval_cache_key(**base) == key
    for change in (dict(tenant_id="t2"), dict(collection_id="c2"), dict(document_id="d1"),
                   dict(allowed_document_ids=frozenset({"d1"})), dict(allowed_document_ids=frozenset())):
        assert retrieval_cache_key(**{**base, **change}) != key, change
    assert retrieval_cache_key(**{**base, "allowed_document_ids": frozenset({"a", "b"})}) == \
        retrieval_cache_key(**{**base, "allowed_document_ids": frozenset({"b", "a"})})


def test_retrieval_cache_serves_a_restricted_caller_only_their_own_entry(env):
    """Direct service-level version: the unrestricted entry exists, then a
    restricted scope asks the same question."""
    def scope(allowed):
        return AccessScope(tenant_id="tenant_a", collection_id="coll_a", user_id="u",
                           role=Role.USER, allowed_document_ids=allowed,
                           permissions=frozenset(Permission))

    ask = lambda access: env.retrieval.retrieve(
        "alpha", "coll_a", top_k=5, strategy=RetrievalStrategy.DENSE, access=access)
    everything = ask(scope(None))
    assert {c.document_id for c in everything} >= {"doc_a1", "doc_a2"}
    restricted = ask(scope(frozenset({"doc_a1"})))
    assert {c.document_id for c in restricted} == {"doc_a1"}
    hits_before = get_caches().retrieval.stats.hits
    ask(scope(frozenset({"doc_a1"})))
    assert get_caches().retrieval.stats.hits == hits_before + 1  # and it IS cached per scope


def test_deleted_document_is_not_served_from_the_retrieval_cache(env):
    manager = actor(env, "a_manager", "manager")
    assert OPEN_A1 in chat(env, manager, "coll_a").text      # populates the cache
    assert OPEN_A1 in chat(env, manager, "coll_a").text      # served from it
    assert get_caches().retrieval.stats.hits >= 1

    assert env.client.delete("/api/documents/doc_a1", headers=manager.headers).status_code == 204

    env.generation.last_chunks = []
    assert OPEN_A1 not in chat(env, manager, "coll_a").text
    assert "doc_a1" not in {c.document_id for c in env.generation.last_chunks}


def test_deleted_collection_empties_its_cache_entries(env):
    admin = actor(env, "a_admin", "admin")
    assert OPEN_A1 in chat(env, admin, "coll_a").text
    assert len(get_caches().retrieval) >= 1
    assert env.client.delete("/api/collections/coll_a", headers=admin.headers).status_code == 204
    assert len(get_caches().retrieval) == 0
    assert chat(env, admin, "coll_a").status_code == 404


def test_deleting_a_document_purges_its_cached_summaries(env):
    cache = get_summary_cache(env.settings.summary_cache_path)
    assert cache.list_document_summaries("doc_s")
    admin = actor(env, "a_admin", "admin")
    assert env.client.delete("/api/documents/doc_s", headers=admin.headers).status_code == 204
    assert cache.list_document_summaries("doc_s") == []


def test_ttl_cache_tag_invalidation_is_exact():
    cache = TTLCache(maxsize=10, ttl_seconds=60)
    cache.put("k1", 1, tags={"document:d1", "collection:c1"})
    cache.put("k2", 2, tags={"document:d2", "collection:c1"})
    cache.put("k3", 3, tags={"collection:c2"})
    assert cache.invalidate_tag("document:d1") == 1
    assert cache.get("k1") is None and cache.get("k2") == 2
    assert cache.invalidate_tag("collection:c1") == 1
    assert cache.get("k2") is None and cache.get("k3") == 3
    cache.put("k4", 4, tags={"collection:c3"})
    cache.clear()
    assert cache.invalidate_tag("collection:c3") == 0 and len(cache) == 0


def test_rerank_cache_is_scoped_and_dropped_with_the_document(env):
    calls: list[int] = []

    def score(query, chunks):
        calls.append(len(chunks))
        return [0.9 - 0.1 * i for i in range(len(chunks))]

    reranker = LLMReranker(score_fn=score, settings=env.settings)
    mk = lambda cid, coll, doc: RetrievedChunk(
        chunk_id=cid, document_id=doc, collection_id=coll, page_number=1, text=cid, score=0.1)

    reranker.rerank("q", [mk("c1", "coll_a", "doc_a1"), mk("c2", "coll_a", "doc_a1")], top_k=2)
    reranker.rerank("q", [mk("c1", "coll_a", "doc_a1"), mk("c2", "coll_a", "doc_a1")], top_k=2)
    assert len(calls) == 1 and reranker.last_stats.cache_hit
    # Same chunk ids presented as another collection's candidates: a different key.
    reranker.rerank("q", [mk("c1", "coll_b", "doc_b1"), mk("c2", "coll_b", "doc_b1")], top_k=2)
    assert len(calls) == 2 and not reranker.last_stats.cache_hit
    assert rerank_cache_key(query="q", candidate_ids=["c1"], version="v", top_k=1, scope=["a"]) != \
        rerank_cache_key(query="q", candidate_ids=["c1"], version="v", top_k=1, scope=["b"])

    get_caches().invalidate_document("doc_a1")
    reranker.rerank("q", [mk("c1", "coll_a", "doc_a1"), mk("c2", "coll_a", "doc_a1")], top_k=2)
    assert len(calls) == 3  # evicted, so it had to score again


def test_ingestion_completion_invalidates_the_collections_cached_results(tmp_path):
    from app.db.vector_store import ChromaVectorStore
    from app.services.ingestion.ingestion_service import IngestionService

    meta = MetadataStore(str(tmp_path / "meta.db"))
    vector = ChromaVectorStore(str(tmp_path / "chroma"))
    service = IngestionService(meta, vector, asset_store=AssetStore(root=str(tmp_path / "assets")))
    service.settings = SimpleNamespace(embedding_version="test@2", entity_extraction_enabled=False)
    source = Document(id="src", collection_id="col_src", filename="s.pdf", status=DocumentStatus.READY,
                      text_count=1, content_hash="h", pipeline_version="pv")
    meta.create_document(source)
    node = Chunk(chunk_id="n1", document_id="src", collection_id="col_src", page_number=1, text="t")
    meta.add_nodes([node])
    meta.add_chunks_to_fts([node])
    vector.add([node], [[1.0, 0.0]], embedding_version="test@2")
    meta.create_document(Document(id="new", collection_id="col_dst", filename="s.pdf",
                                  status=DocumentStatus.PROCESSING))

    reset_caches()
    get_caches().retrieval.put("stale", "old result", tags={retrieval_cache.collection_tag("col_dst")})
    service.clone_from(source, "new", "col_dst", "s.pdf")
    assert get_caches().retrieval.get("stale") is None
    reset_caches()


# ═══ 5. Background jobs and in-flight answers ═══════════════════════════════

def _job(w, job_id, collection, owner, document_id="", kind="ingestion", label=None):
    progress_module.get_progress_tracker().start(
        job_id, kind, label or f"{job_id}.pdf", collection_id=collection,
        document_id=document_id, owner_user_id=owner,
    )


def test_progress_lists_only_jobs_the_caller_may_see_and_hides_owner_ids(env):
    owner = actor(env, "a_user")
    _job(env, "doc_a1", "coll_a", owner.user_id, "doc_a1")
    _job(env, "doc_a2", "coll_a", owner.user_id, "doc_a2", label="RESTRICTED-FILENAME.pdf")
    _job(env, "doc_ap", "coll_a_priv", owner.user_id, "doc_ap", label="PRIVATE-FILENAME.pdf")
    _job(env, "doc_b1", "coll_b", "somebody", "doc_b1", label="TENANT-B-FILENAME.pdf")

    def seen(who):
        response = env.client.get("/api/progress", headers=who.headers)
        assert response.status_code == 200
        assert "owner_user_id" not in response.text
        return {j["job_id"] for j in response.json()["jobs"]}, response.text

    colleague = actor(env, "a_colleague", "user")
    ids, text = seen(colleague)
    # Same tenant, but the restricted document's and the private KB's jobs (and
    # their filenames) are not theirs to see; nor is anything of tenant B.
    assert ids == {"doc_a1"}
    assert "RESTRICTED-FILENAME" not in text and "PRIVATE-FILENAME" not in text and "TENANT-B" not in text
    assert env.client.get("/api/progress/doc_a2", headers=colleague.headers).status_code == 404
    assert env.client.get("/api/progress/doc_b1", headers=colleague.headers).status_code == 404

    assert seen(actor(env, "b_user", "user", "tenant_b"))[0] == {"doc_b1"}
    assert seen(actor(env, "a_admin", "admin"))[0] == {"doc_a1", "doc_a2", "doc_ap"}
    # The owner of a job always sees it, whatever its document's restrictions.
    assert "doc_a2" in seen(owner)[0]


def test_only_the_starter_or_a_manager_can_cancel_a_job(env):
    owner = actor(env, "a_user")
    viewer = actor(env, "a_viewer", "viewer")
    manager = actor(env, "a_manager", "manager")
    stranger_b = actor(env, "b_manager", "manager", "tenant_b")
    _job(env, "doc_a1", "coll_a", owner.user_id, "doc_a1")
    cancel = lambda who: env.client.post("/api/progress/doc_a1/cancel", headers=who.headers)

    assert cancel(stranger_b).status_code == 404            # another tenant's job does not exist
    assert not cancellation.is_cancelled("doc_a1")
    assert cancel(viewer).status_code == 403                # visible, but not theirs
    assert not cancellation.is_cancelled("doc_a1")

    view = env.client.get("/api/progress/doc_a1", headers=viewer.headers).json()
    assert view["cancellable"] is False                     # the UI is not offered a refused button
    assert env.client.get("/api/progress/doc_a1", headers=owner.headers).json()["cancellable"] is True

    assert cancel(owner).status_code == 200
    assert cancellation.is_cancelled("doc_a1")
    cancellation._requested.clear()
    assert cancel(manager).status_code == 200               # a manager may stop anyone's in the tenant
    assert cancellation.is_cancelled("doc_a1")


def test_cancelling_an_inflight_answer_is_limited_to_the_asker_and_managers(env):
    asker = actor(env, "a_user")
    env.obs.start_trace(trace_id="trace_live", query="q", collection_id="coll_a", document_id=None,
                        mode=ExecutionMode.ASYNC, user_id=asker.user_id)
    cancel = lambda who: env.client.post("/api/chat/trace_live/cancel", headers=who.headers)

    assert cancel(actor(env, "b_user", "user", "tenant_b")).status_code == 404   # another tenant
    assert cancel(actor(env, "a_viewer", "viewer")).status_code == 404          # a colleague
    assert not cancellation.is_cancelled("trace_live")
    assert cancel(asker).status_code == 202
    assert cancellation.is_cancelled("trace_live")
    cancellation._requested.clear()
    assert cancel(actor(env, "a_manager", "manager")).status_code == 202
    assert env.client.post("/api/chat/unknown_trace/cancel", headers=asker.headers).status_code == 404


def test_summarize_job_belongs_to_the_caller_and_is_hidden_from_other_tenants(env):
    owner = actor(env, "a_user")
    response = env.client.post(
        "/api/summarize", json={"collection_id": "coll_a", "document_id": "doc_a1", "mode": "async"},
        headers=owner.headers,
    )
    assert response.status_code == 200, response.text
    trace_id = response.json()["trace_id"]
    assert env.store.get_trace(trace_id) is None or env.store.get_trace(trace_id).user_id == owner.user_id
    job = progress_module.get_progress_tracker().get(trace_id)
    assert job["owner_user_id"] == owner.user_id and job["document_id"] == "doc_a1"
    other_tenant = actor(env, "b_user", "user", "tenant_b")
    assert env.client.get(f"/api/progress/{trace_id}", headers=other_tenant.headers).status_code == 404


def test_can_manage_job_policy():
    ident = lambda role, uid="u1": Identity(user_id=uid, role=role, is_admin=role in (Role.ADMIN, Role.SUPER_ADMIN))
    assert can_manage_job(ident(Role.USER), "u1")
    assert not can_manage_job(ident(Role.USER), "someone-else")
    assert not can_manage_job(ident(Role.VIEWER), "")
    assert can_manage_job(ident(Role.MANAGER), "someone-else")
    assert can_manage_job(Identity(user_id=None), "anyone")      # open, no-accounts deployment


# ═══ 6. Input bounds ════════════════════════════════════════════════════════

@pytest.mark.parametrize("override", [
    {"top_k": 0}, {"top_k": -5}, {"top_k": 10_000_000},
    {"query": ""}, {"query": "x" * 8001}, {"collection_id": "c" * 129},
    {"document_id": "d" * 129}, {"ground_truth": "g" * 8001},
])
def test_chat_request_bounds_are_enforced(env, override):
    body = {"query": "alpha", "collection_id": "coll_a", **override}
    user = actor(env, "a_user")
    assert env.client.post("/api/chat", json=body, headers=user.headers).status_code == 422
    assert env.client.post("/api/chat/stream", json=body, headers=user.headers).status_code == 422


def test_node_listing_limit_is_bounded(env):
    user = actor(env, "a_user")
    for limit in (0, -1, 100_000):
        assert env.client.get(f"/api/documents/doc_a1/nodes?limit={limit}", headers=user.headers).status_code == 422
    assert env.client.get("/api/documents/doc_a1/nodes?limit=10", headers=user.headers).status_code == 200


def test_other_request_bodies_are_bounded(env):
    manager = actor(env, "a_manager", "manager")
    assert env.client.post("/api/summarize", json={"collection_id": ""}, headers=manager.headers).status_code == 422
    assert env.client.post("/api/evaluate/compare", json={"query": "q" * 8001, "collection_id": "coll_a"},
                           headers=manager.headers).status_code == 422
    assert env.client.post("/api/collections", json={"name": "n" * 201}, headers=manager.headers).status_code == 422


# ═══ 7. Vertical escalation ═════════════════════════════════════════════════

def test_lower_roles_cannot_perform_higher_role_actions(env):
    viewer = actor(env, "a_viewer", "viewer")
    user = actor(env, "a_user")
    manager = actor(env, "a_manager", "manager")
    admin = actor(env, "a_admin", "admin")
    status = lambda method, path, who, **kw: getattr(env.client, method)(path, headers=who.headers, **kw).status_code
    upload = lambda who: env.client.post(
        "/api/upload?collection_id=coll_a", files={"file": ("n.pdf", b"%PDF-1.4 x", "application/pdf")},
        headers=who.headers).status_code

    # viewer: read-only
    assert upload(viewer) == 403
    assert status("post", "/api/collections", viewer, json={"name": "n"}) == 403
    assert status("delete", "/api/documents/doc_a1", viewer) == 403
    # user: can add content and create a knowledge base of their OWN (private to them);
    # cannot delete content, manage others' knowledge bases, or administer
    assert upload(user) == 200
    assert status("post", "/api/collections", user, json={"name": "n"}) == 200
    assert status("delete", "/api/documents/doc_a1", user) == 403
    assert status("delete", "/api/collections/coll_a", user) == 403
    assert status("get", "/api/collections/coll_a/grants", user) == 403
    assert status("get", "/api/traces", user) == 403
    assert status("get", "/api/analytics/overview", user) == 403
    assert status("get", "/api/mcp/stats", user) == 403
    # manager: ops and content management, but not platform/admin surfaces
    assert status("get", "/api/traces", manager) == 200
    assert status("put", "/api/mcp/thresholds", manager,
                  json={"context_precision_min": 0.1, "faithfulness_min": 0.1}) == 403
    assert status("get", "/api/mcp/stats", manager) == 403
    assert status("get", "/api/analytics/overview", manager) == 403
    assert status("get", "/api/auth/admin/users", manager) == 403
    # admin: tenant-wide, but not platform-wide
    assert status("get", "/api/auth/admin/users", admin) == 200
    assert status("get", "/api/analytics/overview", admin) == 403
    assert status("put", "/api/mcp/thresholds", admin,
                  json={"context_precision_min": 0.1, "faithfulness_min": 0.1}) == 403
    assert env.store.get_document("doc_a1") is not None


def test_manager_cannot_delete_a_restricted_document_they_were_not_granted(env):
    manager = actor(env, "a_manager", "manager")
    assert env.client.delete("/api/documents/doc_a2", headers=manager.headers).status_code == 404
    assert env.store.get_document("doc_a2") is not None
    # A read grant is not a delete grant...
    env.store.grant_document_access("doc_a2", "coll_a", "user", manager.user_id, "document:read")
    assert env.client.delete("/api/documents/doc_a2", headers=manager.headers).status_code == 404
    # ...a delete grant is.
    env.store.grant_document_access("doc_a2", "coll_a", "user", manager.user_id, "document:delete")
    assert env.client.delete("/api/documents/doc_a2", headers=manager.headers).status_code == 204


# ═══ 8. No credentials, no data ═════════════════════════════════════════════

ANONYMOUS_REQUESTS = [
    ("GET", "/api/collections", None),
    ("POST", "/api/collections", {"name": "n"}),
    ("GET", "/api/collections/coll_a", None),
    ("DELETE", "/api/collections/coll_a", None),
    ("GET", "/api/collections/coll_a/grants", None),
    ("GET", "/api/collections/coll_a/documents/doc_a1/grants", None),
    ("GET", "/api/documents?collection_id=coll_a", None),
    ("GET", "/api/documents/doc_a1", None),
    ("DELETE", "/api/documents/doc_a1", None),
    ("GET", "/api/documents/doc_a1/nodes", None),
    ("GET", "/api/assets/img_doc_a1", None),
    ("GET", "/api/entities?collection_id=coll_a", None),
    ("POST", "/api/upload?collection_id=coll_a", None),
    ("POST", "/api/chat", {"query": "alpha", "collection_id": "coll_a"}),
    ("POST", "/api/chat/stream", {"query": "alpha", "collection_id": "coll_a"}),
    ("POST", "/api/chat/trace_a/cancel", None),
    ("POST", "/api/summarize", {"collection_id": "coll_a"}),
    ("POST", "/api/evaluate/compare", {"query": "q", "collection_id": "coll_a"}),
    ("POST", "/api/feedback", {"rating": 1}),
    ("GET", "/api/traces", None),
    ("GET", "/api/traces/trace_a", None),
    ("GET", "/api/metrics/summary", None),
    ("GET", "/api/progress", None),
    ("GET", "/api/progress/doc_a1", None),
    ("POST", "/api/progress/doc_a1/cancel", None),
    ("GET", "/api/mcp/thresholds", None),
    ("GET", "/api/analytics/overview", None),
    ("GET", "/api/analytics/usage/overview", None),
]


@pytest.mark.parametrize("method,path,body", ANONYMOUS_REQUESTS)
def test_requests_with_no_credentials_are_refused(env, method, path, body):
    kwargs = {"json": body} if body is not None else {}
    if path.startswith("/api/upload"):
        kwargs = {"files": {"file": ("n.pdf", b"x", "application/pdf")}}
    assert env.client.request(method, path, **kwargs).status_code == 401


def test_forged_and_malformed_tokens_are_refused(env):
    for header in ("Bearer not-a-jwt", "Bearer ", "Basic abc", "Bearer a.b.c"):
        response = env.client.get("/api/collections", headers={"Authorization": header})
        assert response.status_code == 401, header


def test_a_revoked_session_stops_working_immediately(env):
    user = actor(env, "a_user")
    assert env.client.get("/api/collections", headers=user.headers).status_code == 200
    with session_scope() as db:
        row = db.query(User).filter(User.user_id == user.user_id).one()
        row.is_active = False
        db.commit()
    assert env.client.get("/api/collections", headers=user.headers).status_code == 401
