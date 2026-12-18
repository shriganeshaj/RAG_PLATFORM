"""
Multi-tenancy, RBAC and document-level authorization.

These are the tests the security claims rest on, so they are written to fail
LOUDLY if enforcement is ever quietly relaxed: each one asserts on the actual
data a caller can reach, not on whether a check was called.

Covered:
  * tenant isolation           — a tenant cannot see or query another's KB
  * role permissions           — the matrix, exhaustively
  * knowledge-base visibility  — tenant / private / restricted
  * per-document grants        — restricted documents disappear for others
  * retrieval-layer filtering   — the scope is a PRE-filter, not a post-filter
  * backward compatibility     — RBAC off behaves exactly as before
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.auth.authorization import (
    AccessScope,
    AuthorizationError,
    AuthorizationService,
    Identity,
)
from app.auth.rbac import DEFAULT_TENANT_ID, Permission, Role, permissions_for, role_allows
from app.db.metadata_store import MetadataStore
from app.models.schemas import Collection, Document, DocumentStatus, RetrievalStrategy
from app.services.retrieval.retrieval_service import RetrievalService
from tests.conftest import make_chunk


# ── Fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture
def store(tmp_path) -> MetadataStore:
    return MetadataStore(str(tmp_path / "meta.db"))


def _settings(**overrides):
    base = dict(rbac_enabled=True, default_tenant_id=DEFAULT_TENANT_ID)
    base.update(overrides)
    return SimpleNamespace(**base)


def _service(store, **overrides) -> AuthorizationService:
    return AuthorizationService(metadata_store=store, settings=_settings(**overrides))


def _collection(store, collection_id, tenant_id, **kwargs) -> Collection:
    collection = Collection(
        id=collection_id, name=collection_id, tenant_id=tenant_id, **kwargs
    )
    store.create_collection(collection)
    return collection


def _document(store, document_id, collection_id, tenant_id=DEFAULT_TENANT_ID) -> Document:
    document = Document(
        id=document_id, collection_id=collection_id, filename=f"{document_id}.pdf",
        status=DocumentStatus.READY, tenant_id=tenant_id,
    )
    store.create_document(document)
    return document


def _identity(user_id="u1", tenant_id="tenant_a", role=Role.USER, is_admin=False) -> Identity:
    return Identity(user_id=user_id, tenant_id=tenant_id, role=role, is_admin=is_admin)


# ── The permission matrix ───────────────────────────────────────────────────

def test_role_permission_matrix_is_exactly_as_specified():
    assert permissions_for(Role.ADMIN) == frozenset(Permission)
    assert permissions_for(Role.VIEWER) == frozenset({
        Permission.DOCUMENT_READ, Permission.KNOWLEDGE_BASE_READ,
    })
    assert Permission.DOCUMENT_CREATE in permissions_for(Role.USER)
    assert Permission.DOCUMENT_DELETE not in permissions_for(Role.USER)
    assert Permission.KNOWLEDGE_BASE_MANAGE not in permissions_for(Role.USER)
    assert Permission.DOCUMENT_DELETE in permissions_for(Role.MANAGER)
    assert Permission.USER_MANAGE not in permissions_for(Role.MANAGER)


@pytest.mark.parametrize("role", list(Role))
def test_no_role_below_admin_can_manage_users(role):
    if role in (Role.ADMIN, Role.SUPER_ADMIN):
        return
    assert not role_allows(role, Permission.USER_MANAGE)


def test_unknown_role_degrades_to_least_privilege():
    """A typo in a stored role must never grant MORE access than intended."""
    assert Role.parse("superuser") is Role.VIEWER
    assert Role.parse(None) is Role.VIEWER
    assert Role.parse("ADMIN") is Role.ADMIN


# ── Tenant isolation ────────────────────────────────────────────────────────

def test_tenant_cannot_authorize_another_tenants_collection(store):
    _collection(store, "coll_a", "tenant_a")
    service = _service(store)
    with pytest.raises(AuthorizationError) as excinfo:
        service.authorize(_identity(tenant_id="tenant_b"), "coll_a")
    assert excinfo.value.status_code == 404, "existence must not leak across tenants"


def test_tenant_isolation_holds_even_with_rbac_disabled(store):
    """Isolation is containment, not permission — it has no off switch."""
    _collection(store, "coll_a", "tenant_a")
    service = _service(store, rbac_enabled=False)
    with pytest.raises(AuthorizationError):
        service.authorize(_identity(tenant_id="tenant_b"), "coll_a")
    # ...and the owning tenant is unaffected.
    scope = service.authorize(_identity(tenant_id="tenant_a"), "coll_a")
    assert scope.tenant_id == "tenant_a"


def test_admin_of_one_tenant_is_not_admin_of_another(store):
    """A tenant admin is an admin WITHIN their tenant. Cross-tenant escalation
    is the failure this guards."""
    _collection(store, "coll_a", "tenant_a")
    service = _service(store)
    with pytest.raises(AuthorizationError):
        service.authorize(
            _identity(tenant_id="tenant_b", role=Role.ADMIN, is_admin=True), "coll_a"
        )


def test_list_collections_is_scoped_in_sql(store):
    _collection(store, "coll_a", "tenant_a")
    _collection(store, "coll_b", "tenant_b")
    assert [c.id for c in store.list_collections(tenant_id="tenant_a")] == ["coll_a"]
    assert [c.id for c in store.list_collections(tenant_id="tenant_b")] == ["coll_b"]
    assert len(store.list_collections()) == 2


def test_anonymous_caller_is_not_refused_on_an_open_deployment(store):
    """An unauthenticated caller has no tenant to compare against; refusing
    would break every existing open deployment's API."""
    _collection(store, "coll_a", "tenant_a")
    scope = _service(store).authorize(Identity.anonymous(), "coll_a")
    assert scope.tenant_id == "tenant_a"


# ── Knowledge-base visibility ───────────────────────────────────────────────

def test_private_collection_is_invisible_to_other_members_of_the_tenant(store):
    _collection(store, "coll_p", "tenant_a", visibility="private", owner_user_id="owner")
    service = _service(store)
    with pytest.raises(AuthorizationError) as excinfo:
        service.authorize(_identity(user_id="someone_else"), "coll_p")
    assert excinfo.value.status_code == 403


def test_private_collection_is_readable_by_its_owner(store):
    _collection(store, "coll_p", "tenant_a", visibility="private", owner_user_id="owner")
    scope = _service(store).authorize(_identity(user_id="owner"), "coll_p")
    assert scope.allows(Permission.DOCUMENT_READ)


def test_restricted_collection_needs_an_explicit_grant(store):
    _collection(store, "coll_r", "tenant_a", visibility="restricted", owner_user_id="owner")
    service = _service(store)
    with pytest.raises(AuthorizationError):
        service.authorize(_identity(user_id="alice"), "coll_r")

    store.grant_collection_access("coll_r", "user", "alice", Role.VIEWER.value)
    scope = service.authorize(_identity(user_id="alice"), "coll_r")
    assert scope.allows(Permission.DOCUMENT_READ)


def test_a_role_grant_covers_everyone_holding_that_role(store):
    _collection(store, "coll_r", "tenant_a", visibility="restricted")
    store.grant_collection_access("coll_r", "role", Role.VIEWER.value, Role.VIEWER.value)
    scope = _service(store).authorize(_identity(user_id="anyone", role=Role.VIEWER), "coll_r")
    assert scope.allows(Permission.KNOWLEDGE_BASE_READ)


def test_a_grant_can_raise_a_viewer_to_manager_on_one_collection_only(store):
    _collection(store, "coll_1", "tenant_a")
    _collection(store, "coll_2", "tenant_a")
    store.grant_collection_access("coll_1", "user", "bob", Role.MANAGER.value)
    service = _service(store)
    viewer = _identity(user_id="bob", role=Role.VIEWER)

    assert service.authorize(viewer, "coll_1").allows(Permission.KNOWLEDGE_BASE_MANAGE)
    assert not service.authorize(viewer, "coll_2").allows(Permission.KNOWLEDGE_BASE_MANAGE)


def test_missing_permission_is_403_not_a_silent_pass(store):
    _collection(store, "coll_a", "tenant_a")
    service = _service(store)
    with pytest.raises(AuthorizationError) as excinfo:
        service.authorize(
            _identity(role=Role.VIEWER), "coll_a", Permission.KNOWLEDGE_BASE_MANAGE
        )
    assert excinfo.value.status_code == 403


# ── Document-level authorization ────────────────────────────────────────────

def test_no_restricted_documents_means_no_per_document_filter(store):
    """The common case must stay on the cheap path: None means "everything",
    which is what keeps the vector query filter-free."""
    _collection(store, "coll_a", "tenant_a")
    _document(store, "doc_1", "coll_a")
    assert _service(store).allowed_document_ids(_identity(), "coll_a") is None


def test_a_restricted_document_disappears_for_callers_without_a_grant(store):
    _collection(store, "coll_a", "tenant_a")
    _document(store, "doc_open", "coll_a")
    _document(store, "doc_secret", "coll_a")
    store.grant_document_access(
        "doc_secret", "coll_a", "user", "alice", Permission.DOCUMENT_READ.value
    )
    service = _service(store)

    allowed_bob = service.allowed_document_ids(_identity(user_id="bob"), "coll_a")
    assert allowed_bob == frozenset({"doc_open"})

    allowed_alice = service.allowed_document_ids(_identity(user_id="alice"), "coll_a")
    assert allowed_alice == frozenset({"doc_open", "doc_secret"})


def test_document_grants_are_scoped_to_their_collection(store):
    """A grant in one KB must not unlock a document in another."""
    _collection(store, "coll_a", "tenant_a")
    _collection(store, "coll_b", "tenant_a")
    _document(store, "doc_a", "coll_a")
    _document(store, "doc_b", "coll_b")
    store.grant_document_access(
        "doc_a", "coll_a", "user", "alice", Permission.DOCUMENT_READ.value
    )
    store.grant_document_access(
        "doc_b", "coll_b", "user", "carol", Permission.DOCUMENT_READ.value
    )
    service = _service(store)
    assert service.allowed_document_ids(_identity(user_id="alice"), "coll_b") == frozenset()


def test_tenant_admin_sees_every_document_in_their_tenant(store):
    _collection(store, "coll_a", "tenant_a")
    _document(store, "doc_secret", "coll_a")
    store.grant_document_access(
        "doc_secret", "coll_a", "user", "alice", Permission.DOCUMENT_READ.value
    )
    admin = _identity(user_id="root", role=Role.ADMIN, is_admin=True)
    assert _service(store).allowed_document_ids(admin, "coll_a") is None


def test_revoking_a_document_grant_takes_effect_immediately(store):
    _collection(store, "coll_a", "tenant_a")
    _document(store, "doc_secret", "coll_a")
    store.grant_document_access(
        "doc_secret", "coll_a", "user", "alice", Permission.DOCUMENT_READ.value
    )
    service = _service(store)
    assert "doc_secret" in service.allowed_document_ids(_identity(user_id="alice"), "coll_a")

    store.revoke_document_access("doc_secret", "user", "alice")
    # With no grants left the document is unrestricted again, so it becomes
    # visible to everyone — the documented meaning of "no grant rows".
    assert service.allowed_document_ids(_identity(user_id="alice"), "coll_a") is None


def test_grants_die_with_their_document(store):
    """A stale grant would silently re-restrict a new document reusing the id."""
    _collection(store, "coll_a", "tenant_a")
    _document(store, "doc_1", "coll_a")
    store.grant_document_access(
        "doc_1", "coll_a", "user", "alice", Permission.DOCUMENT_READ.value
    )
    store.delete_document("doc_1")
    assert store.list_document_grants("doc_1") == []
    assert store.restricted_documents_in_collection("coll_a") == set()


def test_rbac_disabled_applies_no_document_filter(store):
    """Backward compatibility: an existing deployment sees no change."""
    _collection(store, "coll_a", "tenant_a")
    _document(store, "doc_secret", "coll_a")
    store.grant_document_access(
        "doc_secret", "coll_a", "user", "alice", Permission.DOCUMENT_READ.value
    )
    service = _service(store, rbac_enabled=False)
    assert service.allowed_document_ids(_identity(user_id="bob"), "coll_a") is None


# ── The scope reaches retrieval as a PRE-filter ─────────────────────────────

class _RecordingVectorStore:
    def __init__(self, results):
        self._results = results

    def search(self, query_embedding, top_k, collection_id, document_id=None,
               embedding_version=None, node_types=None):
        return [c.model_copy(deep=True) for c in self._results[:top_k]]


class _RecordingMetadataStore:
    """Records the document scope it was asked to search, so a test can prove
    the restriction was pushed DOWN rather than applied afterwards."""

    def __init__(self, results):
        self._results = results
        self.last_document_ids = "unset"

    def search_fts(self, query, collection_id, document_id=None, top_k=10,
                   node_types=None, document_ids=None):
        self.last_document_ids = document_ids
        if document_ids is not None:
            allowed = set(document_ids)
            return [c.model_copy(deep=True) for c in self._results if c.document_id in allowed]
        return [c.model_copy(deep=True) for c in self._results[:top_k]]


def _retrieval_settings():
    return SimpleNamespace(
        retrieval_strategy=RetrievalStrategy.HYBRID_RRF.value,
        retrieval_candidate_k=20, rrf_k=60, dense_weight=0.5, sparse_weight=0.5,
        embedding_version="test-model@1024",
    )


def _chunk_in(chunk_id, document_id, score=1.0):
    chunk = make_chunk(chunk_id, score)
    chunk.document_id = document_id
    return chunk


def test_authorized_scope_is_pushed_into_the_keyword_store(store):
    """§5: the retrieval layer must never retrieve unauthorized documents and
    filter afterwards."""
    allowed = frozenset({"doc_open"})
    chunks = [_chunk_in("c1", "doc_open"), _chunk_in("c2", "doc_secret")]
    metadata = _RecordingMetadataStore(chunks)
    service = RetrievalService(
        _RecordingVectorStore(chunks), metadata, settings=_retrieval_settings()
    )
    scope = AccessScope(
        tenant_id="tenant_a", collection_id="coll_a", allowed_document_ids=allowed,
    )
    results = service.retrieve(
        query="q", collection_id="coll_a", top_k=10, access=scope,
    )
    assert metadata.last_document_ids == ["doc_open"], "scope must reach the store"
    assert {c.document_id for c in results} == {"doc_open"}


def test_unrestricted_scope_leaves_the_fast_path_untouched(store):
    chunks = [_chunk_in("c1", "doc_open")]
    metadata = _RecordingMetadataStore(chunks)
    service = RetrievalService(
        _RecordingVectorStore(chunks), metadata, settings=_retrieval_settings()
    )
    service.retrieve(query="q", collection_id="coll_a", top_k=10, access=None)
    assert metadata.last_document_ids is None, "no scope means no filter argument"


def test_dense_results_outside_the_scope_are_dropped_by_the_backstop(store):
    """The dense path cannot push a document set into Chroma without
    reintroducing the O(matched set) filter, so it is enforced on the way out.
    That backstop has to actually work."""
    chunks = [_chunk_in("c1", "doc_open"), _chunk_in("c2", "doc_secret")]
    service = RetrievalService(
        _RecordingVectorStore(chunks), _RecordingMetadataStore([]),
        settings=_retrieval_settings(),
    )
    scope = AccessScope(
        tenant_id="tenant_a", collection_id="coll_a",
        allowed_document_ids=frozenset({"doc_open"}),
    )
    results = service.retrieve(
        query="q", collection_id="coll_a", top_k=10,
        strategy=RetrievalStrategy.DENSE, access=scope,
    )
    assert [c.chunk_id for c in results] == ["c1"]


def test_empty_scope_returns_nothing_rather_than_everything(store):
    """A caller authorized for no documents must get no results — never a
    silent fallback to an unscoped search."""
    chunks = [_chunk_in("c1", "doc_open")]
    metadata = _RecordingMetadataStore(chunks)
    service = RetrievalService(
        _RecordingVectorStore(chunks), metadata, settings=_retrieval_settings()
    )
    scope = AccessScope(
        tenant_id="tenant_a", collection_id="coll_a", allowed_document_ids=frozenset(),
    )
    results = service.retrieve(
        query="q", collection_id="coll_a", top_k=10,
        strategy=RetrievalStrategy.SPARSE, access=scope,
    )
    assert results == []


def test_search_fts_with_an_empty_scope_returns_nothing(tmp_path):
    """Same guarantee at the store level, against a real SQLite FTS index."""
    from app.models.schemas import Chunk

    metadata = MetadataStore(str(tmp_path / "fts.db"))
    metadata.add_chunks_to_fts([
        Chunk(chunk_id="c1", document_id="doc_open", collection_id="coll_a",
              page_number=1, text="alpha beta gamma"),
    ])
    assert metadata.search_fts(query="alpha", collection_id="coll_a") != []
    assert metadata.search_fts(query="alpha", collection_id="coll_a", document_ids=[]) == []
    assert metadata.search_fts(
        query="alpha", collection_id="coll_a", document_ids=["doc_other"]
    ) == []
    assert metadata.search_fts(
        query="alpha", collection_id="coll_a", document_ids=["doc_open"]
    ) != []


# ══ Both backends must enforce the same scope ═══════════════════════════════
# The LangGraph backend performed the collection-level check at the endpoint and
# then retrieved with NO document-level filter, so a restricted document was
# reachable there while correctly hidden on the linear backend. These tests pin
# that closed on both paths, and are parametrized so a THIRD orchestrator cannot
# be added without being covered.

def test_workflow_state_carries_the_access_scope():
    """The scope has to reach retrieve_node, or the filter cannot be applied."""
    pytest.importorskip("langgraph")
    from app.services.workflow.state import WorkflowState

    assert "access" in WorkflowState.__annotations__


def test_langgraph_retrieve_node_pushes_the_scope_into_retrieval():
    pytest.importorskip("langgraph")
    from app.models.schemas import RetrievalStrategy as _Strategy
    from app.services.workflow.nodes import retrieve_node_factory

    captured = {}

    class _SpyRetrieval:
        def retrieve_multimodal(self, **kwargs):
            captured.update(kwargs)
            from app.services.retrieval.retrieval_service import RetrievalResult

            return RetrievalResult(chunks=[])

    class _NoOpObservability:
        def start_span(self, *a, **kw): pass
        def end_span(self, *a, **kw): pass

    scope = AccessScope(
        tenant_id="tenant_a", collection_id="coll_a",
        allowed_document_ids=frozenset({"doc_open"}),
    )
    node = retrieve_node_factory(
        _SpyRetrieval(), _NoOpObservability(), SimpleNamespace(embedding_version="v1")
    )
    node({
        "trace_id": "t", "search_query": "q", "collection_id": "coll_a",
        "retrieve_k": 5, "strategy": _Strategy.HYBRID_RRF,
        "rewrite_enabled": False, "rerank_enabled": False,
        "access": scope,
    })
    assert captured.get("access") is scope, "LangGraph retrieval must receive the scope"
    assert captured["access"].allowed_document_ids == frozenset({"doc_open"})


def test_langgraph_retrieve_node_forwards_entity_expansion():
    """Parity: the linear backend has always forwarded this; this one dropped it."""
    pytest.importorskip("langgraph")
    from app.models.schemas import RetrievalStrategy as _Strategy
    from app.services.workflow.nodes import retrieve_node_factory

    captured = {}

    class _SpyRetrieval:
        def retrieve_multimodal(self, **kwargs):
            captured.update(kwargs)
            from app.services.retrieval.retrieval_service import RetrievalResult

            return RetrievalResult(chunks=[])

    class _NoOpObservability:
        def start_span(self, *a, **kw): pass
        def end_span(self, *a, **kw): pass

    node = retrieve_node_factory(
        _SpyRetrieval(), _NoOpObservability(), SimpleNamespace(embedding_version="v1")
    )
    node({
        "trace_id": "t", "search_query": "q", "collection_id": "c",
        "retrieve_k": 5, "strategy": _Strategy.HYBRID_RRF,
        "rewrite_enabled": False, "rerank_enabled": False,
        "expand_entities": True,
    })
    assert captured.get("expand_entities") is True


def test_no_node_may_overwrite_the_access_scope():
    """The escalation ladder widens retrieval parameters on retry. It must never
    be able to widen WHO the caller is, so no node may return this key."""
    pytest.importorskip("langgraph")
    import re
    from pathlib import Path

    source = Path("app/services/workflow/nodes.py").read_text(encoding="utf-8")
    # A node returns state by `return {...}`; "access" must never appear as a
    # key being written back.
    offenders = re.findall(r'return\s*\{[^}]*["\']access["\']\s*:', source, re.S)
    assert offenders == [], f"a node writes back 'access': {offenders}"
