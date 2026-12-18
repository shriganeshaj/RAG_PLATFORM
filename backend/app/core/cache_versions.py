"""Cache epochs: the durable counters that make a cache key stop matching when its inputs change.

An epoch is a small integer per scope, stored in the metadata database (`cache_versions` table) and bumped in the
same transaction as the change it describes -- see `MetadataStore._bump_epoch`. Every cache key that depends on
indexed content or on access rules embeds the current epoch, so:

    * a document upload, update, re-ingest or delete moves `coll:<collection>`;
    * a grant, a revoke, a visibility change or a role change moves `acl:<tenant>`.

(A tenant's quality-gate configuration needs no epoch of its own: `gate_config.effective(tenant).label` already names the
platform and tenant versions in force and is shared across workers by its own revision counter, so the answer cache puts
that label in its key.)

After a bump no key built from the old epoch can be produced again, on any worker, because every worker reads the
epoch from the same database. Nothing has to reach into Redis to delete anything, and a Redis outage while the change
happens cannot leave a stale entry reachable -- which is why the epoch is NOT kept in Redis.

Reading an epoch is one indexed point query. If it cannot be read (a substituted store without the method, a database
error) the caller gets None and must not use the cache for that request: an unknown epoch is an unprovable key.
"""
from __future__ import annotations

from typing import Iterable, Optional

from app.core.logger import get_logger
from app.db.metadata_normalization import normalize_id

logger = get_logger(__name__)

DEFAULT_TENANT = "default"


def collection_scope(collection_id: str) -> str:
    return f"coll:{normalize_id(collection_id)}"


def acl_scope(tenant_id: Optional[str]) -> str:
    return f"acl:{tenant_id or DEFAULT_TENANT}"


def read_epochs(store, scopes: Iterable[str]) -> Optional[dict[str, int]]:
    """{scope: epoch}, or None when the epochs cannot be read (the caller then skips the cache)."""
    reader = getattr(store, "cache_versions", None)
    if reader is None:
        return None
    try:
        return reader(list(scopes))
    except Exception:  # noqa: BLE001 -- never let a cache read fail a request
        logger.debug("Could not read cache epochs.", exc_info=True)
        return None


def bump(store, scope: str, reason: str = "") -> Optional[int]:
    """Advance one epoch. Returns the new value, or None if the store cannot (best effort: the access change
    that triggered it has already been committed and must not be undone by a cache problem)."""
    bumper = getattr(store, "bump_cache_version", None)
    if bumper is None:
        return None
    try:
        return bumper(scope, reason)
    except Exception:  # noqa: BLE001
        logger.warning("Could not advance cache epoch %s.", scope, exc_info=True)
        return None


def bump_access(store, tenant_id: Optional[str], reason: str = "") -> Optional[int]:
    """Call after ANY change to who may read what (grant, revoke, visibility, role, deactivation)."""
    return bump(store, acl_scope(tenant_id), reason or "access change")


def bump_access_if_open(tenant_id: Optional[str], reason: str = "") -> Optional[int]:
    """`bump_access` for code that does not hold a store handle (the account-management endpoints, which live in the
    auth database). Uses the process-wide metadata store if it is open -- it always is on a running server, which opens
    it at startup -- and does nothing otherwise, rather than opening a database as a side effect."""
    from app.db.metadata_store import peek_metadata_store

    store = peek_metadata_store()
    return bump_access(store, tenant_id, reason) if store is not None else None
