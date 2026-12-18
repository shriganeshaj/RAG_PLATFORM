"""
Knowledge-base CRUD, and the grant endpoints that make document-level
authorization administrable.

Every route resolves the caller's `Identity` and checks a `Permission` before
touching the store. The checks are inert while RBAC_ENABLED is off (the
default), so an existing deployment's API behaviour is unchanged — but the
enforcement points exist in the backend rather than in a frontend that hides
buttons, which is the requirement.
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app import audit
from app.api.deps import get_asset_store_dep, get_metadata_store_dep, get_vector_store_dep
from app.api.upload import delete_uploaded_file
from app.auth.authorization import Identity, may_grant_role
from app.auth.deps import authorize_collection, get_identity
from app.auth.rbac import Permission, Role
from app.core.config import get_settings
from app.core.logger import get_logger
from app.db.asset_store import AssetStore
from app.db.metadata_store import MetadataStore
from app.db.vector_store import ChromaVectorStore
from app.models.schemas import Collection, CollectionCreate, CollectionVisibilityUpdate, new_id
from app.services.retrieval.retrieval_cache import invalidate_collection_cache
from app.services.summarization.summary_cache import purge_document_summaries

router = APIRouter(prefix="/api/collections", tags=["collections"])
logger = get_logger(__name__)


class GrantRequest(BaseModel):
    """A knowledge-base grant. `principal_type` is "user" (one person) or
    "role" (everyone holding that tenant-wide role)."""

    principal_type: str = "user"
    principal_id: str = Field(min_length=1, max_length=128)
    role: str = Role.VIEWER.value


class DocumentGrantRequest(BaseModel):
    principal_type: str = "user"
    principal_id: str = Field(min_length=1, max_length=128)
    permission: str = Permission.DOCUMENT_READ.value


def _require(identity: Identity, permission: Permission, store: MetadataStore) -> None:
    from app.auth.authorization import AuthorizationError, AuthorizationService

    try:
        AuthorizationService(metadata_store=store).require(identity, permission)
    except AuthorizationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


def _purge_traces(store: MetadataStore, collection_id: str = "", document_id: str = "") -> None:
    """Traces hold copies of document text (prompt, answer); remove them with the data
    they were derived from. Best effort: a failure here must not undo the delete."""
    try:
        from app.services.retention import purge_jsonl_matching

        store.delete_traces_for(collection_id=collection_id, document_id=document_id)
        purge_jsonl_matching(
            getattr(get_settings(), "trace_log_path", "./data/traces.jsonl"),
            collection_id=collection_id, document_id=document_id,
        )
    except Exception:  # noqa: BLE001
        logger.warning("Could not purge traces of deleted data.", exc_info=True)


def _require_document_in_collection(
    store: MetadataStore, collection_id: str, document_id: str, scope=None,
) -> None:
    """404 unless `document_id` is a document OF `collection_id` that the caller may
    read. The collection has already been authorized, so this is what ties the
    document to it.

    `scope` matters: managing a knowledge base is not the same as being allowed to
    read every document in it. A document carrying grants is readable only by the
    principals named, and the grant endpoints would otherwise let a manager (or the
    owner) who is NOT named list its grants, add themselves, or revoke the
    restriction, turning "manager of the collection" into "reader of any document in
    it". Answering 404 also keeps the document's existence to those who may know it."""
    document = store.get_document(document_id)
    if document is None or document.collection_id != collection_id:
        raise HTTPException(status_code=404, detail="Document not found in this collection")
    if scope is not None and not scope.allows_document(document_id):
        raise HTTPException(status_code=404, detail="Document not found in this collection")


@router.post("", response_model=Collection)
def create_collection(
    payload: CollectionCreate,
    request: Request,
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> Collection:
    _require(identity, Permission.KNOWLEDGE_BASE_CREATE, store)
    # Stamped with the CREATOR's tenant, not a request field: letting a client
    # name the tenant its content lands in would make tenant isolation
    # self-service.
    collection = Collection(
        id=new_id("coll"),
        name=payload.name,
        description=payload.description,
        tenant_id=identity.tenant_id,
        owner_user_id=identity.user_id or "",
        visibility=payload.visibility or "private",
    )
    store.create_collection(collection)
    logger.info(
        "Created new collection: %s (%s) in tenant %s",
        collection.name, collection.id, collection.tenant_id,
    )
    audit.record(
        "collection.create", actor=identity, request=request, tenant_id=collection.tenant_id,
        target_type="collection", target_id=collection.id,
        detail={"visibility": collection.visibility},
    )
    return collection


@router.get("", response_model=list[Collection])
def list_collections(
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> list[Collection]:
    """Collections the caller's tenant owns AND the caller may see.

    The tenant filter is pushed into SQL rather than applied to the result:
    fetching every tenant's collections and then hiding some is one forgotten
    branch away from a leak. Within the tenant, a `private` or `restricted`
    knowledge base is invisible to people it was not shared with - listing it
    (name, description, document count) would make "private" a label only - so
    each candidate is run through the same check a direct GET makes. An
    unauthenticated caller on a deployment with no auth configured has no tenant
    to scope to and sees everything, which is the pre-existing behaviour for that
    configuration.
    """
    tenant_id = identity.tenant_id if identity.user_id else None
    candidates = store.list_collections(tenant_id=tenant_id)
    if identity.user_id is None:
        return candidates
    visible: list[Collection] = []
    for collection in candidates:
        try:
            authorize_collection(
                identity, collection.id, Permission.KNOWLEDGE_BASE_READ, store=store,
            )
        except HTTPException:
            continue
        visible.append(collection)
    return visible


@router.get("/{collection_id}", response_model=Collection)
def get_collection(
    collection_id: str,
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> Collection:
    authorize_collection(identity, collection_id, Permission.KNOWLEDGE_BASE_READ, store=store)
    collection = store.get_collection(collection_id)
    if not collection:
        logger.warning("Requested collection not found: %s", collection_id)
        raise HTTPException(status_code=404, detail="Collection not found")
    return collection


@router.patch("/{collection_id}/visibility", response_model=Collection)
def set_visibility(
    collection_id: str,
    payload: CollectionVisibilityUpdate,
    request: Request,
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> Collection:
    """Share a knowledge base with the whole workspace, or take it private again.
    Needs manage rights on it: the owner, a manager, or an administrator."""
    authorize_collection(identity, collection_id, Permission.KNOWLEDGE_BASE_MANAGE, store=store)
    before = store.get_collection(collection_id)
    store.set_collection_ownership(collection_id, visibility=payload.visibility)
    audit.record(
        "collection.visibility", actor=identity, request=request, tenant_id=identity.tenant_id,
        target_type="collection", target_id=collection_id,
        detail={"before": before.visibility if before else None, "after": payload.visibility},
    )
    return store.get_collection(collection_id)


@router.delete("/{collection_id}", status_code=204)
def delete_collection(
    collection_id: str,
    request: Request,
    store: MetadataStore = Depends(get_metadata_store_dep),
    vector_store: ChromaVectorStore = Depends(get_vector_store_dep),
    assets: AssetStore = Depends(get_asset_store_dep),
    identity: Identity = Depends(get_identity),
) -> None:
    """Delete a collection and all its documents (cascade): metadata/chunk/node
    rows, graph edges, vectors, uploaded files, and extracted image assets — so
    deleting a collection actually frees the storage it used, rather than
    leaking it indefinitely."""
    authorize_collection(identity, collection_id, Permission.DOCUMENT_DELETE, store=store)
    documents = store.list_documents(collection_id)
    deleted = store.delete_collection(collection_id)
    if not deleted:
        logger.warning("Attempted to delete non-existent collection: %s", collection_id)
        raise HTTPException(status_code=404, detail="Collection not found")

    vector_store.delete_collection(collection_id)
    vector_store.delete_entity_embeddings_for_collection(collection_id)
    invalidate_collection_cache(collection_id)
    _purge_traces(store, collection_id=collection_id)
    summary_cache_path = get_settings().summary_cache_path
    for document in documents:
        delete_uploaded_file(document.id, document.filename)
        assets.delete_document(document.id)
        purge_document_summaries(summary_cache_path, document.id)
    logger.info("Deleted collection: %s (%d document(s))", collection_id, len(documents))
    audit.record(
        "collection.delete", actor=identity, request=request, target_type="collection",
        target_id=collection_id, detail={"documents": len(documents)},
    )


# ── Grants ──────────────────────────────────────────────────────────────────
# New endpoints, additive only: nothing below changes an existing route's
# contract. They exist so per-resource authorization is administrable through
# the API rather than by editing the database.

@router.get("/{collection_id}/grants")
def list_grants(
    collection_id: str,
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> dict:
    authorize_collection(identity, collection_id, Permission.KNOWLEDGE_BASE_MANAGE, store=store)
    return {"collection_id": collection_id, "grants": store.list_collection_grants(collection_id)}


@router.post("/{collection_id}/grants", status_code=201)
def create_grant(
    collection_id: str,
    payload: GrantRequest,
    request: Request,
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> dict:
    authorize_collection(identity, collection_id, Permission.KNOWLEDGE_BASE_MANAGE, store=store)
    if payload.principal_type not in ("user", "role"):
        raise HTTPException(status_code=400, detail="principal_type must be 'user' or 'role'.")
    # Round-tripped through Role.parse so an unrecognised role is stored as the
    # least-privileged interpretation rather than as free text that later reads
    # as something else.
    role = Role.parse(payload.role)
    if not may_grant_role(identity, role):
        # Managing a knowledge base does not entitle you to mint privileges above
        # your own: a manager could otherwise grant `admin` to themselves or a
        # friend, and `_effective_permissions` would honour it.
        raise HTTPException(status_code=403, detail="You cannot grant a role higher than your own.")
    granted = role.value
    store.grant_collection_access(
        collection_id, payload.principal_type, payload.principal_id, granted
    )
    logger.info(
        "Granted %s on collection %s to %s:%s",
        granted, collection_id, payload.principal_type, payload.principal_id,
    )
    audit.record(
        "grant.create", actor=identity, request=request, target_type="collection",
        target_id=collection_id,
        detail={"principal_type": payload.principal_type, "principal_id": payload.principal_id, "role": granted},
    )
    return {"collection_id": collection_id, "granted_role": granted}


@router.delete("/{collection_id}/grants/{principal_type}/{principal_id}", status_code=204)
def revoke_grant(
    collection_id: str,
    principal_type: str,
    principal_id: str,
    request: Request,
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> None:
    authorize_collection(identity, collection_id, Permission.KNOWLEDGE_BASE_MANAGE, store=store)
    if not store.revoke_collection_access(collection_id, principal_type, principal_id):
        raise HTTPException(status_code=404, detail="Grant not found")
    audit.record(
        "grant.revoke", actor=identity, request=request, target_type="collection",
        target_id=collection_id,
        detail={"principal_type": principal_type, "principal_id": principal_id},
    )


@router.post("/{collection_id}/documents/{document_id}/grants", status_code=201)
def create_document_grant(
    collection_id: str,
    document_id: str,
    payload: DocumentGrantRequest,
    request: Request,
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> dict:
    """Restrict one document to named principals.

    The first grant on a document flips it from "inherits the knowledge base's
    access" to "readable only by the principals named here" — so adding a grant
    REMOVES access for everyone else, which is the opposite of how an additive
    permission usually reads and is worth knowing before calling it.
    """
    scope = authorize_collection(identity, collection_id, Permission.KNOWLEDGE_BASE_MANAGE, store=store)
    _require_document_in_collection(store, collection_id, document_id, scope)
    if payload.principal_type not in ("user", "role"):
        raise HTTPException(status_code=400, detail="principal_type must be 'user' or 'role'.")
    if payload.principal_type == "role" and not may_grant_role(identity, Role.parse(payload.principal_id)):
        raise HTTPException(status_code=403, detail="You cannot grant a role higher than your own.")
    try:
        permission = Permission(payload.permission)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Unknown permission.") from exc
    store.grant_document_access(
        document_id, collection_id, payload.principal_type, payload.principal_id,
        permission.value,
    )
    audit.record(
        "grant.create", actor=identity, request=request, target_type="document",
        target_id=document_id,
        detail={"principal_type": payload.principal_type, "principal_id": payload.principal_id,
                "permission": permission.value, "collection_id": collection_id},
    )
    return {"document_id": document_id, "permission": permission.value}


@router.get("/{collection_id}/documents/{document_id}/grants")
def list_document_grants(
    collection_id: str,
    document_id: str,
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> dict:
    scope = authorize_collection(identity, collection_id, Permission.KNOWLEDGE_BASE_MANAGE, store=store)
    # Without this the collection in the path is a decoy: a manager of THEIR OWN
    # knowledge base could list the grants (user ids, roles) of any document in
    # the system by pairing their collection id with someone else's document id.
    _require_document_in_collection(store, collection_id, document_id, scope)
    return {"document_id": document_id, "grants": store.list_document_grants(document_id)}


@router.delete(
    "/{collection_id}/documents/{document_id}/grants/{principal_type}/{principal_id}",
    status_code=204,
)
def revoke_document_grant(
    collection_id: str,
    document_id: str,
    principal_type: str,
    principal_id: str,
    request: Request,
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> None:
    scope = authorize_collection(identity, collection_id, Permission.KNOWLEDGE_BASE_MANAGE, store=store)
    # Same decoy-collection hole as the listing, but a write: revoking a grant on
    # another tenant's document would widen access to it (a document with no
    # grants reverts to "everyone in the knowledge base").
    _require_document_in_collection(store, collection_id, document_id, scope)
    if not store.revoke_document_access(document_id, principal_type, principal_id):
        raise HTTPException(status_code=404, detail="Grant not found")
    audit.record(
        "grant.revoke", actor=identity, request=request, target_type="document",
        target_id=document_id,
        detail={"principal_type": principal_type, "principal_id": principal_id,
                "collection_id": collection_id},
    )
