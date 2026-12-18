"""
Entity graph read API.

Entities are extracted during ingestion when ENTITY_EXTRACTION_ENABLED is on
(app/services/ingestion/entity_service.py) and persisted/deduped by
app/db/metadata_store.py. List + profile here; the graph itself (which
entities a chat citation mentions) is surfaced on SourceAttribution.entities.
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import get_metadata_store_dep
from app.auth.authorization import Identity
from app.auth.deps import authorize_collection, get_identity
from app.auth.rbac import Permission
from app.db.metadata_store import MetadataStore
from app.models.schemas import Entity, EntityProfile

router = APIRouter(prefix="/api/entities", tags=["entities"])


@router.get("", response_model=list[Entity])
def list_entities(
    collection_id: str,
    entity_type: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = Query(default=50, le=200),
    offset: int = Query(default=0, ge=0),
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> list[Entity]:
    scope = authorize_collection(identity, collection_id, Permission.DOCUMENT_READ, store=store)
    extra = {}
    if scope.allowed_document_ids is not None:
        # Entities are collection-wide, so an entity (and its counts) can exist
        # only because of a restricted document. Count and list from the
        # documents the caller may read, in SQL.
        extra["allowed_document_ids"] = sorted(scope.allowed_document_ids)
    return store.list_entities(
        collection_id, entity_type=entity_type, q=q, limit=limit, offset=offset, **extra,
    )


@router.get("/{entity_id}", response_model=EntityProfile)
def get_entity_profile(
    entity_id: str,
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> EntityProfile:
    profile = store.get_entity_profile(entity_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Entity not found")
    scope = authorize_collection(
        identity, profile.entity.collection_id, Permission.DOCUMENT_READ, store=store,
    )
    if scope.allowed_document_ids is not None:
        # Mentions carry filename, page and a text snippet of the document they
        # came from, and the related-entity list is derived from every document.
        # Re-read the profile from only what the caller may see.
        profile = store.get_entity_profile(
            entity_id, allowed_document_ids=sorted(scope.allowed_document_ids),
        )
        if not profile or not profile.mentions:
            # Nothing the caller may read mentions this entity: for them it does
            # not exist.
            raise HTTPException(status_code=404, detail="Entity not found")
    return profile
