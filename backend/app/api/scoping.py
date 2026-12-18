"""
Small helpers that turn an Identity into the SET of knowledge bases / documents a
list-style endpoint may expose.

Single-resource endpoints call `authorize_collection` and get a 404/403. List
endpoints cannot: they must decide, per row, whether the caller may know it
exists. Keeping that decision in one module is what stops traces, metrics and
the collection list from each growing their own slightly different idea of
"visible".
"""
from __future__ import annotations

from typing import Optional

from fastapi import HTTPException

from app.auth.authorization import Identity
from app.auth.deps import authorize_collection, tenant_scope
from app.auth.rbac import Permission


def readable_collection_ids(
    store, identity: Identity, permission: Permission = Permission.DOCUMENT_READ,
) -> Optional[list[str]]:
    """Ids of the collections whose CONTENT the caller may read, or None when the
    caller spans tenants (platform super_admin / machine token / open deployment).

    "In my tenant" is not enough: a private or restricted knowledge base is
    invisible to the rest of its tenant (see AuthorizationService), and a trace
    or a metric over it carries the very questions and answers that restriction
    protects. Each candidate is run through the same authorization the chat
    endpoint uses, so a list can never be wider than a single read would be.
    """
    tenant = tenant_scope(identity)
    if tenant is None:
        return None
    visible: list[str] = []
    for collection in store.list_collections(tenant_id=tenant):
        try:
            authorize_collection(identity, collection.id, permission, store=store)
        except HTTPException:
            continue
        visible.append(collection.id)
    return visible
