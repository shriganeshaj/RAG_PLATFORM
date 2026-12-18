"""
Roles and permissions.

Deliberately a pure, dependency-free vocabulary module: no database, no
FastAPI, no settings. Everything that decides *whether* a caller may do
something imports from here, which is what keeps the permission matrix in one
readable place instead of scattered across route handlers as ad-hoc
`if user.is_admin` checks.

Two layers, because they answer different questions:

  Role      — what a user is allowed to do ANYWHERE in their tenant, carried on
              the user record. Coarse, and the only thing most deployments need.
  Grant     — what a user is additionally allowed to do on ONE knowledge base or
              ONE document, stored per-resource. Fine-grained, and the reason a
              VIEWER can be given management rights on a single KB without
              becoming a tenant-wide MANAGER.

The effective permission set for a request is the union of the two, computed in
authorization.py. Nothing here reads a request or a database, so the matrix can
be unit-tested exhaustively.
"""
from __future__ import annotations

from enum import Enum

#: Tenant assigned to everything that predates multi-tenancy, and to any caller
#: a deployment cannot attribute (anonymous access on an open deployment). It is
#: a real tenant, not a bypass: content stamped with it is isolated from every
#: other tenant exactly like any other.
DEFAULT_TENANT_ID = "default"

#: Workspace assigned to collections created before workspaces existed.
DEFAULT_WORKSPACE_ID = "default"


class Role(str, Enum):
    """Tenant-wide role. Ordered from most to least privileged."""

    SUPER_ADMIN = "super_admin"
    ADMIN = "admin"
    MANAGER = "manager"
    USER = "user"
    VIEWER = "viewer"

    @classmethod
    def parse(cls, value: object, default: "Role" = None) -> "Role":
        """Best-effort coercion. An unrecognised role degrades to the LEAST
        privileged interpretation rather than raising: a typo in a stored role
        must never accidentally grant more access than intended."""
        fallback = default if default is not None else cls.VIEWER
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).strip().lower())
        except (ValueError, AttributeError):
            return fallback


class Permission(str, Enum):
    DOCUMENT_READ = "document:read"
    DOCUMENT_CREATE = "document:create"
    DOCUMENT_UPDATE = "document:update"
    DOCUMENT_DELETE = "document:delete"
    KNOWLEDGE_BASE_READ = "knowledge_base:read"
    KNOWLEDGE_BASE_CREATE = "knowledge_base:create"
    KNOWLEDGE_BASE_MANAGE = "knowledge_base:manage"
    USER_MANAGE = "user:manage"
    ANALYTICS_READ = "analytics:read"


#: The permission matrix. Written out per role rather than derived from an
#: ordering, because privilege is not actually a straight line — ANALYTICS_READ
#: belongs to MANAGER but is not implied by DOCUMENT_DELETE, and a future
#: role may need an arbitrary subset.
ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.SUPER_ADMIN: frozenset(Permission),
    Role.ADMIN: frozenset(Permission),
    Role.MANAGER: frozenset({
        Permission.DOCUMENT_READ,
        Permission.DOCUMENT_CREATE,
        Permission.DOCUMENT_UPDATE,
        Permission.DOCUMENT_DELETE,
        Permission.KNOWLEDGE_BASE_READ,
        Permission.KNOWLEDGE_BASE_CREATE,
        Permission.KNOWLEDGE_BASE_MANAGE,
        Permission.ANALYTICS_READ,
    }),
    Role.USER: frozenset({
        Permission.DOCUMENT_READ,
        Permission.DOCUMENT_CREATE,
        Permission.KNOWLEDGE_BASE_READ,
        # May create knowledge bases of their own. This is NOT the right to manage
        # other people's: that comes only from owning one (see authorization.py).
        Permission.KNOWLEDGE_BASE_CREATE,
    }),
    Role.VIEWER: frozenset({
        Permission.DOCUMENT_READ,
        Permission.KNOWLEDGE_BASE_READ,
    }),
}


#: Roles that may use admin-only endpoints and pages. Both are stored in the
#: database; neither is ever granted by a request that isn't itself authorized.
ADMIN_ROLES = frozenset({Role.SUPER_ADMIN, Role.ADMIN})


def is_admin_role(role: Role) -> bool:
    return role in ADMIN_ROLES


def permissions_for(role: Role) -> frozenset[Permission]:
    return ROLE_PERMISSIONS.get(role, ROLE_PERMISSIONS[Role.VIEWER])


def role_allows(role: Role, permission: Permission) -> bool:
    return permission in permissions_for(role)
