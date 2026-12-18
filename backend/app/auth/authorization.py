"""
Authorization: who may see which knowledge base, and which documents inside it.

The ordering this module enforces is the point of it:

    user -> authentication -> authorization -> allowed corpus -> metadata
    filter -> retrieval

Retrieval receives an `AccessScope` describing what the caller is allowed to
see, and pushes it down as a filter. Nothing retrieves broadly and redacts
afterwards — that is both a leak waiting to happen and wasted work.

Three layers combine into one decision:

  1. Tenant.      A collection belongs to exactly one tenant. A caller from
                  another tenant is refused before anything is read. Because a
                  collection is also a physical vector index
                  (app.db.vector_store.partition_name), passing this check is
                  what makes cross-tenant retrieval structurally impossible
                  rather than merely filtered out.
  2. Collection.  visibility (tenant | private | restricted) plus any explicit
                  grants, combined with the caller's tenant-wide role.
  3. Document.    A document carrying any grant row is restricted to the
                  principals named. Documents with no grants inherit the
                  collection's access — which is the overwhelmingly common
                  case, and why `allowed_document_ids` usually returns None
                  ("everything in this collection") and costs one indexed
                  lookup.

Enforcement follows `Settings.rbac_effective`: RBAC_ENABLED, OR real
authentication being on. The flag alone only ever meant "open single-user
deployment" (AUTH_ENABLED=false, no accounts); the moment callers are
authenticated, permissions are enforced whatever the flag says, so a stale or
mistaken RBAC_ENABLED=false cannot turn every signed-in user into an
administrator. TENANT ISOLATION applies to every caller who has a tenant
regardless, because it is containment rather than permission.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol

from app.auth.rbac import (
    DEFAULT_TENANT_ID,
    Permission,
    Role,
    is_admin_role,
    permissions_for,
    role_allows,
)
from app.core.config import get_settings
from app.core.logger import get_logger

logger = get_logger(__name__)

#: What owning a knowledge base grants on that knowledge base.
OWNER_PERMISSIONS = frozenset({
    Permission.DOCUMENT_READ,
    Permission.DOCUMENT_CREATE,
    Permission.DOCUMENT_UPDATE,
    Permission.DOCUMENT_DELETE,
    Permission.KNOWLEDGE_BASE_READ,
    Permission.KNOWLEDGE_BASE_MANAGE,
})


class Principal(Protocol):
    """The subset of a user this module needs. A Protocol rather than the ORM
    model so tests, scripts and a future SSO identity can all be authorized
    without constructing a database row."""

    user_id: str
    tenant_id: str
    role: str
    is_admin: bool


@dataclass(frozen=True)
class Identity:
    """A resolved caller. Built from a `User` row, or synthesised for anonymous
    access on a deployment that allows it."""

    user_id: Optional[str]
    tenant_id: str = DEFAULT_TENANT_ID
    role: Role = Role.VIEWER
    is_admin: bool = False

    @classmethod
    def anonymous(cls, tenant_id: str = DEFAULT_TENANT_ID) -> "Identity":
        """The identity used when a request carries no credentials.

        Given VIEWER rather than a bypass role: an unauthenticated caller on an
        open deployment can read, and nothing else. Whether they can reach the
        endpoint at all is the endpoint's decision, not this module's.
        """
        return cls(user_id=None, tenant_id=tenant_id, role=Role.VIEWER, is_admin=False)

    @classmethod
    def from_user(cls, user) -> "Identity":
        if user is None:
            return cls.anonymous()
        # The stored role is the source of truth; the is_admin column is only a
        # denormalized copy of it for queries, so it is not trusted here.
        role = Role.parse(getattr(user, "role", None), Role.USER)
        is_admin = is_admin_role(role)
        return cls(
            user_id=getattr(user, "user_id", None),
            tenant_id=getattr(user, "tenant_id", None) or DEFAULT_TENANT_ID,
            role=role,
            is_admin=is_admin,
        )

    def principals(self) -> list[tuple[str, str]]:
        """(type, id) pairs a grant may name this caller by — the user itself
        and the role they hold — so one query can test every one of them."""
        pairs: list[tuple[str, str]] = [("role", self.role.value)]
        if self.user_id:
            pairs.append(("user", self.user_id))
        return pairs


@dataclass(frozen=True)
class AccessScope:
    """What one caller may retrieve from one collection.

    `allowed_document_ids is None` means "every document in this collection",
    which is the common case and the one that keeps the vector query
    filter-free. A non-None set is a HARD pre-filter pushed into both the
    vector and keyword stores — never a post-filter.
    """

    tenant_id: str
    collection_id: str
    user_id: Optional[str] = None
    role: Role = Role.VIEWER
    allowed_document_ids: Optional[frozenset[str]] = None
    permissions: frozenset[Permission] = field(default_factory=frozenset)

    @property
    def restricted(self) -> bool:
        return self.allowed_document_ids is not None

    def allows(self, permission: Permission) -> bool:
        return permission in self.permissions

    def allows_document(self, document_id: Optional[str]) -> bool:
        """Whether this caller may touch ONE document of the collection.

        The collection-level check says the caller may read the knowledge base;
        a document carrying grants is narrower than that. Every endpoint that
        addresses a single document (or a node / figure / entity mention that
        belongs to one) must ask this, or per-document grants only constrain
        search and nothing else.
        """
        if self.allowed_document_ids is None:
            return True
        return bool(document_id) and document_id in self.allowed_document_ids

    def telemetry(self) -> dict:
        """Non-sensitive shape of this decision, for a trace span. Document ids
        are counted, not listed — a trace should not become a directory of
        restricted content."""
        return {
            "tenant_id": self.tenant_id,
            "role": self.role.value,
            "restricted": self.restricted,
            "allowed_document_count": (
                len(self.allowed_document_ids) if self.allowed_document_ids is not None else None
            ),
        }


class AuthorizationError(Exception):
    """Raised when a caller may not touch a resource. Carries the HTTP status
    the API layer should use, so route handlers do not each re-decide whether a
    given refusal is a 403 or a 404."""

    def __init__(self, message: str, status_code: int = 403):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


class AuthorizationService:
    def __init__(self, metadata_store=None, settings=None):
        self._metadata_store = metadata_store
        self.settings = settings or get_settings()

    @property
    def store(self):
        # Lazy, matching the convention used by GenerationService and
        # EvidenceAssembler: constructing this service must not open the
        # metadata database for a caller that never authorizes anything.
        if self._metadata_store is None:
            from app.db.metadata_store import get_metadata_store

            self._metadata_store = get_metadata_store()
        return self._metadata_store

    @property
    def enabled(self) -> bool:
        s = self.settings
        return bool(getattr(s, "rbac_effective", None) if hasattr(s, "rbac_effective")
                    else getattr(s, "rbac_enabled", False))

    # -- Collection-level ---------------------------------------------------

    def authorize(
        self, identity: Identity, collection_id: str,
        permission: Permission = Permission.KNOWLEDGE_BASE_READ,
    ) -> AccessScope:
        """Resolve what `identity` may retrieve from `collection_id`.

        Raises AuthorizationError when the caller may not touch it at all. The
        returned scope is the ONLY thing retrieval should trust — it already
        accounts for tenant, visibility, grants and per-document restrictions.
        """
        collection = self.store.get_collection(collection_id)
        if collection is None:
            raise AuthorizationError("Collection not found", status_code=404)

        owner_tenant = getattr(collection, "tenant_id", None) or DEFAULT_TENANT_ID

        # Tenant isolation applies even with RBAC off: it is containment, not
        # permission. The one exemption is a caller with no identity at all on
        # a deployment that has not enabled auth — there is no tenant to
        # compare against, and refusing would break every existing open
        # deployment's API.
        if identity.user_id is not None and identity.tenant_id != owner_tenant:
            logger.warning(
                "Cross-tenant access refused: user tenant=%s, collection %s tenant=%s",
                identity.tenant_id, collection_id, owner_tenant,
            )
            # 404, not 403: confirming that a collection exists in another
            # tenant is itself a disclosure.
            raise AuthorizationError("Collection not found", status_code=404)

        if not self.enabled:
            return AccessScope(
                tenant_id=owner_tenant, collection_id=collection_id,
                user_id=identity.user_id, role=identity.role,
                allowed_document_ids=None,
                permissions=frozenset(Permission),
            )

        granted_roles = [
            Role.parse(value)
            for value in self.store.collection_grants_for_principals(
                collection_id, identity.principals()
            )
        ]
        effective = self._effective_permissions(identity, collection, granted_roles)

        if permission not in effective:
            raise AuthorizationError(
                f"Missing permission {permission.value} on this knowledge base.",
                status_code=403,
            )

        return AccessScope(
            tenant_id=owner_tenant,
            collection_id=collection_id,
            user_id=identity.user_id,
            role=identity.role,
            allowed_document_ids=self.allowed_document_ids(identity, collection_id),
            permissions=effective,
        )

    def _effective_permissions(
        self, identity: Identity, collection, granted_roles: list[Role],
    ) -> frozenset[Permission]:
        """Union of the caller's tenant-wide role and any per-collection grant,
        narrowed by the collection's visibility."""
        if identity.is_admin or identity.role == Role.ADMIN:
            return frozenset(Permission)

        permissions = set(permissions_for(identity.role))
        for role in granted_roles:
            permissions |= set(permissions_for(role))

        visibility = (getattr(collection, "visibility", None) or "tenant").lower()
        owner = getattr(collection, "owner_user_id", "") or ""

        # The person who created a knowledge base controls it: they upload, edit and
        # delete its documents, share it and delete it. This is what lets an
        # ordinary user run their own collection without being a tenant-wide
        # manager. A viewer never gets it - a demoted owner must not keep write
        # access - and it applies to THIS collection only.
        if owner and identity.user_id == owner and identity.role != Role.VIEWER:
            permissions |= OWNER_PERMISSIONS

        if visibility == "private" and identity.user_id != owner:
            # A private KB is invisible to the rest of the tenant unless a grant
            # names them — MANAGER alone is not enough, or "private" would mean
            # nothing.
            if not granted_roles and identity.role != Role.MANAGER:
                return frozenset()
            if not granted_roles and identity.role == Role.MANAGER:
                # Managers administer their tenant's knowledge bases; they can
                # see that one exists and manage it, but a private KB's content
                # still requires a grant.
                return frozenset({Permission.KNOWLEDGE_BASE_READ})
        elif visibility == "restricted" and not granted_roles and identity.user_id != owner:
            return frozenset()

        return frozenset(permissions)

    # -- Document-level -----------------------------------------------------

    def allowed_document_ids(
        self, identity: Identity, collection_id: str,
        permission: Permission = Permission.DOCUMENT_READ,
    ) -> Optional[frozenset[str]]:
        """The documents in this collection the caller may retrieve.

        None means "no per-document restriction applies", which is what keeps
        the vector query filter-free. A set is returned only when the
        collection actually contains restricted documents, so the cost of the
        stricter path is paid only where the restriction exists.
        """
        if not self.enabled:
            return None
        restricted = self.store.restricted_documents_in_collection(collection_id)
        if not restricted:
            return None
        if identity.is_admin or identity.role == Role.ADMIN:
            return None

        permitted = self.store.documents_granted_to_principals(
            collection_id, identity.principals(), permission.value
        )
        unrestricted = self.store.document_ids_in_collection(collection_id) - restricted
        allowed = unrestricted | (restricted & permitted)
        logger.debug(
            "Document authorization for collection %s: %d allowed, %d restricted-and-denied.",
            collection_id, len(allowed), len(restricted - permitted),
        )
        return frozenset(allowed)

    # -- Simple role checks -------------------------------------------------

    def require(self, identity: Identity, permission: Permission) -> None:
        """Tenant-wide permission check for actions not scoped to one
        collection (creating a knowledge base, managing users)."""
        if not self.enabled:
            return
        if identity.is_admin or role_allows(identity.role, permission):
            return
        raise AuthorizationError(f"Missing permission {permission.value}.", status_code=403)


#: Roles that may act on other people's background work (stop an in-flight
#: answer or an ingestion job). Everyone else may act only on their own.
JOB_MANAGER_ROLES = frozenset({Role.SUPER_ADMIN, Role.ADMIN, Role.MANAGER})

#: Privilege order, most privileged first, for "may not hand out more than you
#: hold" checks.
_ROLE_RANK = {role: index for index, role in enumerate(Role)}


def can_manage_job(identity: Identity, owner_user_id: Optional[str]) -> bool:
    """May `identity` stop a job / in-flight answer started by `owner_user_id`?

    The owner always may; a manager or admin may stop anyone's in their tenant
    (the tenant boundary itself is the caller's job - see authorize_collection).
    A caller with no user id is the open, no-accounts deployment, where there is
    nobody to protect a job from.
    """
    if identity.user_id is None:
        return True
    if identity.is_admin or identity.role in JOB_MANAGER_ROLES:
        return True
    return bool(owner_user_id) and owner_user_id == identity.user_id


def may_grant_role(identity: Identity, role: Role) -> bool:
    """A granter may hand out a role no higher than their own.

    Without this a manager (who holds knowledge_base:manage) could grant
    `admin` or `super_admin` on a collection and so mint privileges above their
    own. `super_admin` is never grantable per-collection: it is a platform role.
    """
    if role == Role.SUPER_ADMIN:
        return False
    if identity.role == Role.SUPER_ADMIN:
        return True
    return _ROLE_RANK[role] >= _ROLE_RANK[identity.role]


_authorization_service: Optional[AuthorizationService] = None


def get_authorization_service() -> AuthorizationService:
    global _authorization_service
    if _authorization_service is None:
        _authorization_service = AuthorizationService()
    return _authorization_service
