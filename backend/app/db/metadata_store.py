"""
Lightweight metadata store backed by SQLite. Stands in for a production
Postgres schema (see docs/ARCHITECTURE.md §4.2). Holds collections,
documents, and trace records — everything that isn't a vector embedding.

Kept deliberately dependency-light (stdlib sqlite3) so the skeleton has no
external DB to stand up.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
import re
from typing import Any, Optional

from app.auth.rbac import DEFAULT_TENANT_ID, DEFAULT_WORKSPACE_ID
from app.core.config import get_settings
from app.core.logger import get_logger
from app.db.metadata_normalization import normalize_id, validate_filter
from app.models.schemas import (
    Chunk,
    Collection,
    Document,
    DocumentStatus,
    Entity,
    EntityMentionDetail,
    EntityNeighbor,
    EntityProfile,
    EntityRef,
    EntityType,
    EvaluationMetrics,
    ExecutionMode,
    MCPDecisionResult,
    NodeType,
    Trace,
    TraceSpan,
    RetrievedChunk,
    new_id,
)

# Columns of document_nodes hydrated onto a Chunk, in one place so the several
# queries that join against it can never drift out of sync.
_NODE_FIELDS = (
    "node_type", "node_index", "section_path", "caption",
    "asset_path", "table_markdown", "bbox_json",
    "parva", "section_no", "page_end",
)


def _node_columns(prefix: str = "") -> str:
    """Select-list for the node columns, optionally table-qualified."""
    p = f"{prefix}." if prefix else ""
    return ", ".join(f"{p}{field}" for field in _NODE_FIELDS)


_NODE_COLUMNS = _node_columns()

_lock = threading.Lock()
logger = get_logger(__name__)

class MetadataStore:
    def __init__(self, db_path: str):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_schema()

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self):
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS collections (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY,
                    collection_id TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    status TEXT NOT NULL,
                    page_count INTEGER DEFAULT 0,
                    chunk_count INTEGER DEFAULT 0,
                    created_at REAL NOT NULL,
                    error TEXT,
                    FOREIGN KEY (collection_id) REFERENCES collections(id)
                );

                CREATE TABLE IF NOT EXISTS traces (
                    trace_id TEXT PRIMARY KEY,
                    query TEXT NOT NULL,
                    collection_id TEXT NOT NULL,
                    document_id TEXT,
                    mode TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    spans_json TEXT NOT NULL,
                    metrics_json TEXT,
                    mcp_decision_json TEXT,
                    answer TEXT,
                    blocked INTEGER,
                    retry_count INTEGER DEFAULT 0
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    chunk_id UNINDEXED,
                    collection_id UNINDEXED,
                    document_id UNINDEXED,
                    page_number UNINDEXED,
                    text,
                    tokenize='porter'
                );

                CREATE TABLE IF NOT EXISTS embedding_cache (
                    text_hash TEXT NOT NULL,
                    embedding_version TEXT NOT NULL,
                    embedding_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (text_hash, embedding_version)
                );

                -- ── Multimodal node store ─────────────────────────────────
                -- The authoritative record of every indexed node, of every
                -- modality. The vector DB holds embeddings and the FTS index
                -- holds tokens; this is where a node's structure lives — its
                -- type, its heading trail, its caption, its layout box, and
                -- the pointer to its extracted asset on disk.
                CREATE TABLE IF NOT EXISTS document_nodes (
                    node_id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL,
                    collection_id TEXT NOT NULL,
                    node_type TEXT NOT NULL DEFAULT 'text',
                    page_number INTEGER DEFAULT 0,
                    node_index INTEGER DEFAULT 0,
                    section_path TEXT DEFAULT '',
                    caption TEXT DEFAULT '',
                    text TEXT NOT NULL DEFAULT '',
                    asset_path TEXT,
                    table_markdown TEXT,
                    bbox_json TEXT,
                    parva TEXT DEFAULT '',
                    section_no TEXT DEFAULT '',
                    page_end INTEGER DEFAULT 0,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_nodes_document ON document_nodes(document_id);
                CREATE INDEX IF NOT EXISTS idx_nodes_collection ON document_nodes(collection_id);
                CREATE INDEX IF NOT EXISTS idx_nodes_type ON document_nodes(collection_id, node_type);
                CREATE INDEX IF NOT EXISTS idx_nodes_order ON document_nodes(document_id, node_index);

                -- ── Relationship graph ────────────────────────────────────
                -- Typed, directed edges between nodes. This is the "Graph DB"
                -- of the architecture: it is what lets a retrieved table
                -- arrive together with the caption that names its columns and
                -- the paragraph that explains them.
                CREATE TABLE IF NOT EXISTS node_relations (
                    src_node_id TEXT NOT NULL,
                    dst_node_id TEXT NOT NULL,
                    rel_type TEXT NOT NULL,
                    weight REAL NOT NULL DEFAULT 1.0,
                    document_id TEXT NOT NULL,
                    PRIMARY KEY (src_node_id, dst_node_id, rel_type)
                );
                CREATE INDEX IF NOT EXISTS idx_rel_src ON node_relations(src_node_id, rel_type);
                CREATE INDEX IF NOT EXISTS idx_rel_dst ON node_relations(dst_node_id, rel_type);
                CREATE INDEX IF NOT EXISTS idx_rel_document ON node_relations(document_id);

                -- ── Entity graph (phase 1) ────────────────────────────────
                -- A second, SEMANTIC graph alongside node_relations' structural
                -- one: named entities (people, orgs, dates, ...) resolved
                -- across a collection's documents, and the factual
                -- relationships extracted between them. Populated only when
                -- ENTITY_EXTRACTION_ENABLED is on (app/services/ingestion/
                -- entity_service.py); empty otherwise.
                CREATE TABLE IF NOT EXISTS entities (
                    entity_id TEXT PRIMARY KEY,
                    collection_id TEXT NOT NULL,
                    canonical_name TEXT NOT NULL,
                    entity_type TEXT NOT NULL,
                    normalized_key TEXT NOT NULL,
                    first_seen_at REAL NOT NULL,
                    last_seen_at REAL NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_entities_key
                    ON entities(collection_id, entity_type, normalized_key);
                CREATE INDEX IF NOT EXISTS idx_entities_collection ON entities(collection_id);

                -- Every occurrence of an entity, pointing at the node it was
                -- read from. A live pointer (like document_nodes), so it is
                -- cascade-deleted with its document/collection; the `entities`
                -- row itself is NOT cascade-deleted when its last mention goes
                -- (mirrors the embedding_cache precedent: an orphaned row here
                -- is harmless and simply won't surface in list_entities).
                CREATE TABLE IF NOT EXISTS entity_mentions (
                    mention_id TEXT PRIMARY KEY,
                    entity_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    document_id TEXT NOT NULL,
                    collection_id TEXT NOT NULL,
                    surface_form TEXT NOT NULL,
                    context_snippet TEXT DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_mentions_entity ON entity_mentions(entity_id);
                CREATE INDEX IF NOT EXISTS idx_mentions_node ON entity_mentions(node_id);
                CREATE INDEX IF NOT EXISTS idx_mentions_document ON entity_mentions(document_id);
                CREATE INDEX IF NOT EXISTS idx_mentions_collection ON entity_mentions(collection_id);

                -- Subject-predicate-object triples between two entities.
                -- occurrence_count/weight grow when the same triple is restated
                -- in another passage (or document) — a fact repeated is more
                -- corroborated, a confidence signal an extracted edge needs
                -- that a deterministic structural edge (node_relations) doesn't.
                -- Only the MOST RECENT corroborating document_id/node_id is
                -- kept (a known v1 limitation: deleting that one document drops
                -- the row even if another surviving document also stated the
                -- fact — full multi-document evidence tracking is a later phase).
                CREATE TABLE IF NOT EXISTS entity_relations (
                    src_entity_id TEXT NOT NULL,
                    dst_entity_id TEXT NOT NULL,
                    predicate TEXT NOT NULL,
                    weight REAL NOT NULL DEFAULT 0.6,
                    occurrence_count INTEGER NOT NULL DEFAULT 1,
                    document_id TEXT NOT NULL,
                    node_id TEXT,
                    collection_id TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (src_entity_id, dst_entity_id, predicate)
                );
                CREATE INDEX IF NOT EXISTS idx_entity_rel_src ON entity_relations(src_entity_id, predicate);
                CREATE INDEX IF NOT EXISTS idx_entity_rel_dst ON entity_relations(dst_entity_id, predicate);
                CREATE INDEX IF NOT EXISTS idx_entity_rel_collection ON entity_relations(collection_id);

                -- ── Authorization grants ──────────────────────────────────
                -- Per-resource permissions layered ON TOP of a user's
                -- tenant-wide role (app/auth/rbac.py). Two separate tables
                -- rather than one polymorphic table: a knowledge-base grant
                -- confers a ROLE over everything in that KB, while a document
                -- grant confers a single PERMISSION over one document, and
                -- collapsing the two would mean every read of either had to
                -- re-discover which shape it was looking at.
                --
                -- principal_type is 'user' or 'role', so a grant can name one
                -- person ("alice may manage this KB") or everyone holding a
                -- role ("every viewer in this tenant may read this KB").
                CREATE TABLE IF NOT EXISTS collection_grants (
                    collection_id TEXT NOT NULL,
                    principal_type TEXT NOT NULL,
                    principal_id TEXT NOT NULL,
                    granted_role TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (collection_id, principal_type, principal_id)
                );
                CREATE INDEX IF NOT EXISTS idx_collection_grants_principal
                    ON collection_grants(principal_type, principal_id);

                -- A document with ANY row here is RESTRICTED: it is readable
                -- only by the principals named, regardless of KB access. A
                -- document with no rows inherits its collection's access.
                -- That "presence means restricted" rule is what makes the
                -- authorization filter cheap — one indexed lookup tells us
                -- whether a collection has any restricted documents at all,
                -- and the overwhelmingly common answer is "no".
                CREATE TABLE IF NOT EXISTS document_grants (
                    document_id TEXT NOT NULL,
                    collection_id TEXT NOT NULL,
                    principal_type TEXT NOT NULL,
                    principal_id TEXT NOT NULL,
                    permission TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (document_id, principal_type, principal_id, permission)
                );
                CREATE INDEX IF NOT EXISTS idx_document_grants_collection
                    ON document_grants(collection_id);
                CREATE INDEX IF NOT EXISTS idx_document_grants_principal
                    ON document_grants(principal_type, principal_id);

                -- ── Document-level routing profiles ───────────────────────
                -- One row per document: a centroid of its chunk embeddings
                -- plus the descriptive fields a router can rank on. This is
                -- the "document-level representation" that lets a query pick
                -- which documents to search before touching their chunks.
                --
                -- The centroid is stored here rather than in the vector index
                -- because it is a different unit of identity (one row per
                -- DOCUMENT, not per chunk) and because routing reads all of a
                -- collection's centroids at once — a handful of rows by an
                -- indexed key, which SQLite serves far faster than an ANN
                -- query over a second index would.
                CREATE TABLE IF NOT EXISTS document_profiles (
                    document_id TEXT PRIMARY KEY,
                    collection_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    centroid_json TEXT NOT NULL,
                    chunk_count INTEGER NOT NULL DEFAULT 0,
                    embedding_version TEXT NOT NULL DEFAULT '',
                    title TEXT DEFAULT '',
                    summary TEXT DEFAULT '',
                    section_paths TEXT DEFAULT '',
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_document_profiles_collection
                    ON document_profiles(collection_id, embedding_version);

                -- Cache invalidation epochs (app/core/cache_versions.py). One counter per scope:
                -- 'coll:<collection_id>' moves whenever that collection's searchable content changes,
                -- 'acl:<tenant>' whenever access rules change, 'cfg:<tenant>' on tenant config changes.
                -- Every cache key embeds the current value, so a bump makes every older entry
                -- unreachable on every worker at once. It lives HERE, in the same transaction as the
                -- change it describes, not in Redis: a Redis outage during a delete can then never leave
                -- a stale epoch behind. Rows are never deleted (a deleted collection keeps its row).
                CREATE TABLE IF NOT EXISTS cache_versions (
                    scope TEXT PRIMARY KEY,
                    version INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL DEFAULT 0
                );
                """
            )
            # Lightweight migration: `retry_count` was added after `traces` may
            # already exist on disk from an earlier version of the schema.
            # CREATE TABLE IF NOT EXISTS above is a no-op on those databases,
            # so add the column here if missing.
            existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(traces)")}
            if "retry_count" not in existing_cols:
                conn.execute("ALTER TABLE traces ADD COLUMN retry_count INTEGER DEFAULT 0")
            # Same treatment for the §27 version bundle. Traces written before
            # versioning existed report an empty bundle, which is accurate:
            # nothing recorded what produced them.
            if "versions_json" not in existing_cols:
                conn.execute("ALTER TABLE traces ADD COLUMN versions_json TEXT")
            # Who asked, so stopping or rating an answer can be limited to its
            # owner. NULL for older rows: nobody can claim them, only a manager.
            if "user_id" not in existing_cols:
                conn.execute("ALTER TABLE traces ADD COLUMN user_id TEXT")

            # Structure metadata on nodes (parva / section number / page range).
            # Rows ingested earlier report empty values, which is accurate: no
            # structure was detected for them.
            node_cols = {row["name"] for row in conn.execute("PRAGMA table_info(document_nodes)")}
            for column, ddl in (
                ("parva", "TEXT DEFAULT ''"), ("section_no", "TEXT DEFAULT ''"),
                ("page_end", "INTEGER DEFAULT 0"),
            ):
                if column not in node_cols:
                    conn.execute(f"ALTER TABLE document_nodes ADD COLUMN {column} {ddl}")

            # Same treatment for the per-modality document counters, added with
            # multimodal support. Documents ingested before it report zeroes,
            # which is accurate — they held only text nodes.
            doc_cols = {row["name"] for row in conn.execute("PRAGMA table_info(documents)")}
            for column in ("text_count", "table_count", "image_count"):
                if column not in doc_cols:
                    conn.execute(f"ALTER TABLE documents ADD COLUMN {column} INTEGER DEFAULT 0")

            # Duplicate detection / cloning columns, added with content-hash
            # based dedup. content_hash/pipeline_version default to '' (always
            # a string on the Document model); cloned_from stays nullable —
            # it maps directly to Optional[str].
            for column in ("content_hash", "pipeline_version"):
                if column not in doc_cols:
                    conn.execute(f"ALTER TABLE documents ADD COLUMN {column} TEXT DEFAULT ''")
            if "cloned_from" not in doc_cols:
                conn.execute("ALTER TABLE documents ADD COLUMN cloned_from TEXT")
            existing_indexes = {row["name"] for row in conn.execute("PRAGMA index_list(documents)")}
            if "idx_documents_content_hash" not in existing_indexes:
                conn.execute("CREATE INDEX idx_documents_content_hash ON documents(content_hash)")

            # Entity extraction columns. entities_extracted_at is nullable
            # (None = never run under this feature) rather than a boolean, so
            # it also records WHEN extraction ran — useful for a future
            # backfill tool over documents ingested before the feature existed.
            if "entity_count" not in doc_cols:
                conn.execute("ALTER TABLE documents ADD COLUMN entity_count INTEGER DEFAULT 0")
            if "entities_extracted_at" not in doc_cols:
                conn.execute("ALTER TABLE documents ADD COLUMN entities_extracted_at REAL")

            # ── Tenancy migration ────────────────────────────────────────
            # Additive columns with a non-null default, so every row that
            # existed before multi-tenancy lands in DEFAULT_TENANT_ID rather
            # than in a null-tenant limbo that no filter would match. Nothing
            # is rewritten or deleted; rolling back only means ignoring these
            # columns again.
            collection_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(collections)")
            }
            for column, default in (
                ("tenant_id", DEFAULT_TENANT_ID),
                ("workspace_id", DEFAULT_WORKSPACE_ID),
                ("owner_user_id", ""),
                # tenant | private | restricted — see AuthorizationService.
                ("visibility", "tenant"),
            ):
                if column not in collection_cols:
                    conn.execute(
                        f"ALTER TABLE collections ADD COLUMN {column} TEXT DEFAULT '{default}'"
                    )
            # Denormalized onto documents so an authorization filter never has
            # to join to collections on the retrieval path.
            if "tenant_id" not in doc_cols:
                conn.execute(
                    f"ALTER TABLE documents ADD COLUMN tenant_id TEXT DEFAULT '{DEFAULT_TENANT_ID}'"
                )
            collection_indexes = {
                row["name"] for row in conn.execute("PRAGMA index_list(collections)")
            }
            if "idx_collections_tenant" not in collection_indexes:
                conn.execute(
                    "CREATE INDEX idx_collections_tenant ON collections(tenant_id, workspace_id)"
                )
            document_indexes = {
                row["name"] for row in conn.execute("PRAGMA index_list(documents)")
            }
            if "idx_documents_tenant" not in document_indexes:
                conn.execute(
                    "CREATE INDEX idx_documents_tenant ON documents(tenant_id, collection_id)"
                )

    # -- Collections ---------------------------------------------------

    def create_collection(self, collection: Collection) -> None:
        with self._lock_conn() as conn:
            conn.execute(
                """INSERT INTO collections
                   (id, name, description, created_at, tenant_id, workspace_id,
                    owner_user_id, visibility)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    collection.id, collection.name, collection.description,
                    collection.created_at,
                    collection.tenant_id or DEFAULT_TENANT_ID,
                    collection.workspace_id or DEFAULT_WORKSPACE_ID,
                    collection.owner_user_id or "",
                    collection.visibility or "tenant",
                ),
            )
            logger.debug("Persisted new collection '%s' to metadata store", collection.id)

    @staticmethod
    def _row_to_collection(r: sqlite3.Row, document_count: int = 0) -> Collection:
        keys = r.keys()

        def get(name, default):
            return r[name] if name in keys and r[name] is not None else default

        return Collection(
            id=r["id"],
            name=r["name"],
            description=r["description"],
            created_at=r["created_at"],
            document_count=document_count,
            tenant_id=get("tenant_id", DEFAULT_TENANT_ID),
            workspace_id=get("workspace_id", DEFAULT_WORKSPACE_ID),
            owner_user_id=get("owner_user_id", ""),
            visibility=get("visibility", "tenant"),
        )

    def list_collections(
        self, tenant_id: Optional[str] = None, workspace_id: Optional[str] = None,
    ) -> list[Collection]:
        """List collections, optionally scoped to one tenant/workspace.

        The filter is applied in SQL rather than by the caller: a listing that
        fetches every tenant's collections and then hides some is one forgotten
        branch away from a cross-tenant leak, and it does needless work.
        """
        sql = """
            SELECT c.*, (SELECT COUNT(*) FROM documents d WHERE d.collection_id = c.id) AS doc_count
            FROM collections c
        """
        conditions: list[str] = []
        params: list = []
        if tenant_id:
            conditions.append("c.tenant_id = ?")
            params.append(tenant_id)
        if workspace_id:
            conditions.append("c.workspace_id = ?")
            params.append(workspace_id)
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        sql += " ORDER BY c.created_at DESC"
        with self._lock_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_collection(r, r["doc_count"]) for r in rows]

    def get_collection(self, collection_id: str) -> Optional[Collection]:
        with self._lock_conn() as conn:
            r = conn.execute("SELECT * FROM collections WHERE id = ?", (collection_id,)).fetchone()
            if not r:
                return None
            return self._row_to_collection(r)

    def set_collection_ownership(
        self, collection_id: str, tenant_id: Optional[str] = None,
        workspace_id: Optional[str] = None, owner_user_id: Optional[str] = None,
        visibility: Optional[str] = None,
    ) -> bool:
        """Update a collection's tenancy/ownership fields. Only the arguments
        actually supplied are written, so a caller changing visibility cannot
        silently reassign the tenant."""
        updates: list[str] = []
        params: list = []
        for column, value in (
            ("tenant_id", tenant_id), ("workspace_id", workspace_id),
            ("owner_user_id", owner_user_id), ("visibility", visibility),
        ):
            if value is not None:
                updates.append(f"{column} = ?")
                params.append(value)
        if not updates:
            return False
        params.append(collection_id)
        with self._lock_conn() as conn:
            # Visibility, owner and tenant decide who may read the collection: an access change.
            self._bump_epoch(conn, *self._access_scopes(conn, collection_id, tenant_id))
            cursor = conn.execute(
                f"UPDATE collections SET {', '.join(updates)} WHERE id = ?", params
            )
            if tenant_id is not None:
                # Keep the denormalized copy on documents in step, or the
                # retrieval-path filter would disagree with the collection.
                conn.execute(
                    "UPDATE documents SET tenant_id = ? WHERE collection_id = ?",
                    (tenant_id, collection_id),
                )
            return cursor.rowcount > 0

    @staticmethod
    def _access_scopes(conn, collection_id: str, *extra_tenants: Optional[str]) -> list[str]:
        """The access epochs a change on this collection moves: its tenant's (and any tenant it is being moved to)."""
        row = conn.execute("SELECT tenant_id FROM collections WHERE id = ?", (collection_id,)).fetchone()
        tenants = {(row["tenant_id"] if row and row["tenant_id"] else DEFAULT_TENANT_ID)}
        tenants.update(t for t in extra_tenants if t)
        return [f"acl:{t}" for t in sorted(tenants)]

    # -- Authorization grants ---------------------------------------------

    def grant_collection_access(
        self, collection_id: str, principal_type: str, principal_id: str, granted_role: str,
    ) -> None:
        with self._lock_conn() as conn:
            self._bump_epoch(conn, *self._access_scopes(conn, collection_id))
            conn.execute(
                """INSERT OR REPLACE INTO collection_grants
                   (collection_id, principal_type, principal_id, granted_role, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (collection_id, principal_type, principal_id, granted_role, time.time()),
            )

    def revoke_collection_access(
        self, collection_id: str, principal_type: str, principal_id: str,
    ) -> bool:
        with self._lock_conn() as conn:
            self._bump_epoch(conn, *self._access_scopes(conn, collection_id))
            cursor = conn.execute(
                """DELETE FROM collection_grants
                   WHERE collection_id = ? AND principal_type = ? AND principal_id = ?""",
                (collection_id, principal_type, principal_id),
            )
            return cursor.rowcount > 0

    def list_collection_grants(self, collection_id: str) -> list[dict]:
        with self._lock_conn() as conn:
            rows = conn.execute(
                """SELECT principal_type, principal_id, granted_role, created_at
                   FROM collection_grants WHERE collection_id = ?""",
                (collection_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def collection_grants_for_principals(
        self, collection_id: str, principals: list[tuple[str, str]],
    ) -> list[str]:
        """Roles granted on one collection to any of the caller's principals.

        `principals` is [(type, id), ...] — typically the user itself plus
        their role — so one query answers "does this caller hold a grant here?"
        instead of one query per principal.
        """
        if not principals:
            return []
        clauses = " OR ".join("(principal_type = ? AND principal_id = ?)" for _ in principals)
        params: list = [collection_id]
        for principal_type, principal_id in principals:
            params.extend([principal_type, principal_id])
        with self._lock_conn() as conn:
            rows = conn.execute(
                f"""SELECT granted_role FROM collection_grants
                    WHERE collection_id = ? AND ({clauses})""",
                params,
            ).fetchall()
            return [r["granted_role"] for r in rows]

    def grant_document_access(
        self, document_id: str, collection_id: str, principal_type: str,
        principal_id: str, permission: str,
    ) -> None:
        with self._lock_conn() as conn:
            self._bump_epoch(conn, *self._access_scopes(conn, collection_id))
            conn.execute(
                """INSERT OR REPLACE INTO document_grants
                   (document_id, collection_id, principal_type, principal_id, permission, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (document_id, collection_id, principal_type, principal_id, permission, time.time()),
            )

    def revoke_document_access(
        self, document_id: str, principal_type: str, principal_id: str,
        permission: Optional[str] = None,
    ) -> bool:
        sql = "DELETE FROM document_grants WHERE document_id = ? AND principal_type = ? AND principal_id = ?"
        params: list = [document_id, principal_type, principal_id]
        if permission:
            sql += " AND permission = ?"
            params.append(permission)
        with self._lock_conn() as conn:
            owner = conn.execute("SELECT collection_id FROM documents WHERE id = ?", (document_id,)).fetchone()
            if owner:
                self._bump_epoch(conn, *self._access_scopes(conn, owner["collection_id"]))
            return conn.execute(sql, params).rowcount > 0

    def list_document_grants(self, document_id: str) -> list[dict]:
        with self._lock_conn() as conn:
            rows = conn.execute(
                """SELECT collection_id, principal_type, principal_id, permission, created_at
                   FROM document_grants WHERE document_id = ?""",
                (document_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def restricted_documents_in_collection(self, collection_id: str) -> set[str]:
        """Documents in this collection that carry ANY grant row, i.e. the ones
        whose access does NOT simply follow the collection's. Usually empty,
        which is what lets the authorization filter stay off the hot path."""
        with self._lock_conn() as conn:
            rows = conn.execute(
                "SELECT DISTINCT document_id FROM document_grants WHERE collection_id = ?",
                (collection_id,),
            ).fetchall()
            return {r["document_id"] for r in rows}

    def documents_granted_to_principals(
        self, collection_id: str, principals: list[tuple[str, str]], permission: str,
    ) -> set[str]:
        """Which restricted documents in this collection the caller may access
        under `permission`. One query for every principal (see
        `collection_grants_for_principals`)."""
        if not principals:
            return set()
        clauses = " OR ".join("(principal_type = ? AND principal_id = ?)" for _ in principals)
        params: list = [collection_id, permission]
        for principal_type, principal_id in principals:
            params.extend([principal_type, principal_id])
        with self._lock_conn() as conn:
            rows = conn.execute(
                f"""SELECT DISTINCT document_id FROM document_grants
                    WHERE collection_id = ? AND permission = ? AND ({clauses})""",
                params,
            ).fetchall()
            return {r["document_id"] for r in rows}

    # -- Document routing profiles -----------------------------------------

    def upsert_document_profile(
        self, document_id: str, collection_id: str, centroid: list[float],
        chunk_count: int, embedding_version: str, tenant_id: str = DEFAULT_TENANT_ID,
        title: str = "", summary: str = "", section_paths: Optional[list[str]] = None,
    ) -> None:
        with self._lock_conn() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO document_profiles
                   (document_id, collection_id, tenant_id, centroid_json, chunk_count,
                    embedding_version, title, summary, section_paths, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    normalize_id(document_id), normalize_id(collection_id), tenant_id,
                    json.dumps([round(float(v), 6) for v in centroid]),
                    chunk_count, embedding_version, title, summary,
                    json.dumps(section_paths or []), time.time(),
                ),
            )

    def list_document_profiles(
        self, collection_id: str, embedding_version: Optional[str] = None,
    ) -> list[dict]:
        """Every routable document in a collection, with its centroid.

        Returned as plain dicts rather than a model: the router turns them
        straight into a numpy matrix, and a Pydantic round-trip of a 1024-float
        vector per document on the hot path would cost more than the routing
        saves.
        """
        sql = """SELECT document_id, collection_id, tenant_id, centroid_json, chunk_count,
                        embedding_version, title, summary, section_paths, updated_at
                 FROM document_profiles WHERE collection_id = ?"""
        params: list = [normalize_id(collection_id)]
        if embedding_version:
            sql += " AND embedding_version = ?"
            params.append(embedding_version)
        with self._lock_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        out = []
        for r in rows:
            out.append({
                "document_id": r["document_id"],
                "collection_id": r["collection_id"],
                "tenant_id": r["tenant_id"],
                "centroid": json.loads(r["centroid_json"] or "[]"),
                "chunk_count": r["chunk_count"],
                "embedding_version": r["embedding_version"],
                "title": r["title"] or "",
                "summary": r["summary"] or "",
                "section_paths": json.loads(r["section_paths"] or "[]"),
                "updated_at": r["updated_at"],
            })
        return out


    def count_document_profiles(self, collection_id: Optional[str] = None) -> int:
        sql = "SELECT COUNT(*) AS n FROM document_profiles"
        params: list = []
        if collection_id:
            sql += " WHERE collection_id = ?"
            params.append(normalize_id(collection_id))
        with self._lock_conn() as conn:
            return int(conn.execute(sql, params).fetchone()["n"])

    def document_ids_in_collection(self, collection_id: str) -> set[str]:
        with self._lock_conn() as conn:
            rows = conn.execute(
                "SELECT id FROM documents WHERE collection_id = ?", (collection_id,)
            ).fetchall()
            return {r["id"] for r in rows}

    def count_chunks(self, collection_id: str, document_ids: Optional[list[str]] = None) -> int:
        """Indexed nodes in a collection, optionally only those of `document_ids`.
        Retrieval uses it to size a vector-side document filter (cost is
        proportional to the matched set) before deciding to push one down."""
        sql = "SELECT COUNT(*) AS n FROM document_nodes WHERE collection_id = ?"
        params: list = [normalize_id(collection_id)]
        if document_ids is not None:
            scope = [normalize_id(d) for d in document_ids]
            if not scope:
                return 0
            sql += f" AND document_id IN ({','.join('?' for _ in scope)})"
            params.extend(scope)
        with self._lock_conn() as conn:
            return int(conn.execute(sql, params).fetchone()["n"])

    def document_labels(
        self, collection_id: str, document_ids: Optional[list[str]] = None,
    ) -> list[dict]:
        """What a person would call each ready document: its filename and the
        opening text of its first node (usually the title, policy code and
        version line). Used to resolve "the 2024 pricing sheet" or "policy
        POL-RF-2024-03" in a question to the documents it names."""
        sql = (
            "SELECT d.id AS id, d.filename AS filename, "
            "(SELECT substr(n.text, 1, 400) FROM document_nodes n WHERE n.document_id = d.id "
            " ORDER BY n.node_index LIMIT 1) AS head "
            "FROM documents d WHERE d.collection_id = ? AND d.status = 'ready'"
        )
        params: list = [normalize_id(collection_id)]
        if document_ids is not None:
            scope = [normalize_id(d) for d in document_ids]
            if not scope:
                return []
            sql += f" AND d.id IN ({','.join('?' for _ in scope)})"
            params.extend(scope)
        with self._lock_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [{"id": r["id"], "filename": r["filename"] or "", "head": r["head"] or ""} for r in rows]

    # -- Cache epochs -------------------------------------------------------

    @staticmethod
    def _bump_epoch(conn, *scopes: str) -> None:
        """Advance cache epochs inside the caller's transaction (no lock taken: the caller holds it).
        A rolled-back change also rolls back its bump, so the epoch never moves for a change that did not
        happen; a committed change always carries its bump."""
        now = time.time()
        for scope in scopes:
            conn.execute(
                "INSERT INTO cache_versions (scope, version, updated_at) VALUES (?, 1, ?) "
                "ON CONFLICT(scope) DO UPDATE SET version = version + 1, updated_at = excluded.updated_at",
                (scope, now),
            )
        try:
            from app.core.cache_service import metrics

            for scope in scopes:
                metrics().invalidation(scope.split(":", 1)[0])
        except Exception:  # noqa: BLE001 -- accounting must never fail a write
            pass

    def cache_versions(self, scopes: list[str]) -> dict[str, int]:
        """Current epoch of each scope (0 for one never bumped), in a single query."""
        scopes = list(dict.fromkeys(scopes))
        if not scopes:
            return {}
        with self._lock_conn() as conn:
            rows = conn.execute(
                f"SELECT scope, version FROM cache_versions WHERE scope IN ({','.join('?' for _ in scopes)})",
                scopes,
            ).fetchall()
        found = {r["scope"]: int(r["version"]) for r in rows}
        return {s: found.get(s, 0) for s in scopes}

    def bump_cache_version(self, scope: str, reason: str = "") -> int:
        """Advance one epoch on its own (access and tenant-config changes, which have no row of their
        own to carry the bump). Returns the new value."""
        with self._lock_conn() as conn:
            self._bump_epoch(conn, scope)
            row = conn.execute("SELECT version FROM cache_versions WHERE scope = ?", (scope,)).fetchone()
        logger.debug("Cache epoch %s advanced (%s).", scope, reason or "unspecified")
        return int(row["version"]) if row else 0

    def delete_collection(self, collection_id: str) -> bool:
        """Delete a collection and cascade-delete all its documents and chunks."""
        with self._lock_conn() as conn:
            existing = conn.execute(
                "SELECT id FROM collections WHERE id = ?", (collection_id,)
            ).fetchone()
            if not existing:
                return False
            self._bump_epoch(conn, f"coll:{normalize_id(collection_id)}")
            conn.execute("DELETE FROM chunks_fts WHERE collection_id = ?", (collection_id,))
            conn.execute(
                """DELETE FROM node_relations WHERE document_id IN
                   (SELECT id FROM documents WHERE collection_id = ?)""",
                (collection_id,),
            )
            conn.execute("DELETE FROM document_nodes WHERE collection_id = ?", (collection_id,))
            conn.execute("DELETE FROM entity_mentions WHERE collection_id = ?", (collection_id,))
            conn.execute("DELETE FROM entity_relations WHERE collection_id = ?", (collection_id,))
            # Unlike a single-document delete (where an entity may still be
            # mentioned by OTHER documents in the same collection and must
            # survive), a whole-collection delete leaves nothing left that
            # could ever reference these entities again — so, unlike the
            # document-level cascades above, the entities themselves go too.
            conn.execute("DELETE FROM entities WHERE collection_id = ?", (collection_id,))
            conn.execute("DELETE FROM document_grants WHERE collection_id = ?", (collection_id,))
            conn.execute("DELETE FROM collection_grants WHERE collection_id = ?", (collection_id,))
            conn.execute("DELETE FROM document_profiles WHERE collection_id = ?", (collection_id,))
            conn.execute("DELETE FROM documents WHERE collection_id = ?", (collection_id,))
            conn.execute("DELETE FROM collections WHERE id = ?", (collection_id,))
            logger.debug(
                "Cascade-deleted collection '%s' and its documents/chunks/nodes/edges from metadata store",
                collection_id,
            )
            return True

    # -- Documents -------------------------------------------------------

    def create_document(self, document: Document) -> None:
        with self._lock_conn() as conn:
            conn.execute(
                """INSERT INTO documents
                   (id, collection_id, filename, status, page_count, chunk_count, created_at, error,
                    text_count, table_count, image_count, content_hash, pipeline_version, cloned_from,
                    entity_count, tenant_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    document.id,
                    document.collection_id,
                    document.filename,
                    document.status.value,
                    document.page_count,
                    document.chunk_count,
                    document.created_at,
                    document.error,
                    document.text_count,
                    document.table_count,
                    document.image_count,
                    document.content_hash,
                    document.pipeline_version,
                    document.cloned_from,
                    document.entity_count,
                    document.tenant_id or DEFAULT_TENANT_ID,
                ),
            )
            logger.debug("Persisted new document '%s' to metadata store", document.id)

    def update_document_status(
        self, document_id: str, status: DocumentStatus, page_count: int = 0,
        chunk_count: int = 0, error: Optional[str] = None,
        modality_counts: Optional[dict[str, int]] = None,
    ) -> None:
        counts = modality_counts or {}
        with self._lock_conn() as conn:
            conn.execute(
                """UPDATE documents
                   SET status=?, page_count=?, chunk_count=?, error=?,
                       text_count=?, table_count=?, image_count=?
                   WHERE id=?""",
                (
                    status.value, page_count, chunk_count, error,
                    counts.get("text", 0), counts.get("table", 0), counts.get("image", 0),
                    document_id,
                ),
            )
            # A document becoming READY (or FAILED) changes what the collection can answer, and it happens
            # AFTER the vector write that the earlier node/FTS writes were only the first half of.
            owner = conn.execute(
                "SELECT collection_id FROM documents WHERE id = ?", (document_id,)
            ).fetchone()
            if owner:
                self._bump_epoch(conn, f"coll:{normalize_id(owner['collection_id'])}")
            if error:
                logger.error("Document '%s' status set to FAILED: %s", document_id, error)
            else:
                logger.debug("Document '%s' status updated to %s", document_id, status.value)

    @staticmethod
    def _row_to_document(r: sqlite3.Row) -> Document:
        keys = r.keys()
        return Document(
            id=r["id"], collection_id=r["collection_id"], filename=r["filename"],
            status=DocumentStatus(r["status"]), page_count=r["page_count"],
            chunk_count=r["chunk_count"], created_at=r["created_at"], error=r["error"],
            text_count=(r["text_count"] or 0) if "text_count" in keys else 0,
            table_count=(r["table_count"] or 0) if "table_count" in keys else 0,
            image_count=(r["image_count"] or 0) if "image_count" in keys else 0,
            content_hash=(r["content_hash"] or "") if "content_hash" in keys else "",
            pipeline_version=(r["pipeline_version"] or "") if "pipeline_version" in keys else "",
            cloned_from=(r["cloned_from"] if "cloned_from" in keys else None) or None,
            entity_count=(r["entity_count"] or 0) if "entity_count" in keys else 0,
            tenant_id=(
                (r["tenant_id"] or DEFAULT_TENANT_ID) if "tenant_id" in keys else DEFAULT_TENANT_ID
            ),
        )

    def list_documents(self, collection_id: str) -> list[Document]:
        with self._lock_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM documents WHERE collection_id = ? ORDER BY created_at DESC",
                (collection_id,),
            ).fetchall()
            return [self._row_to_document(r) for r in rows]

    def search_documents(
        self, collection_ids: Optional[list[str]] = None, status: Optional[str] = None,
        q: Optional[str] = None, limit: int = 50, offset: int = 0,
    ) -> tuple[list[tuple[Document, str]], int]:
        """Filtered, paginated documents across collections, newest first, as
        ([(document, collection_name)], total matching).

        `collection_ids` confines the query IN SQL to a caller's readable
        collections (None = every collection; [] = none). The admin document
        inventory is the only cross-collection listing, so the scope is a
        parameter here rather than a post-filter on the result.
        """
        where, params = [], []
        if collection_ids is not None:
            if not collection_ids:
                return [], 0
            where.append(f"d.collection_id IN ({','.join('?' for _ in collection_ids)})")
            params.extend(collection_ids)
        if status:
            where.append("d.status = ?")
            params.append(status)
        if q:
            needle = q.strip().lower().replace("\\", "").replace("%", "").replace("_", "")
            where.append("LOWER(d.filename) LIKE ?")
            params.append(f"%{needle}%")
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        with self._lock_conn() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) AS n FROM documents d{clause}", params
            ).fetchone()["n"]
            rows = conn.execute(
                "SELECT d.*, c.name AS collection_name FROM documents d "
                "LEFT JOIN collections c ON c.id = d.collection_id"
                f"{clause} ORDER BY d.created_at DESC, d.id DESC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
            return [(self._row_to_document(r), r["collection_name"] or "") for r in rows], int(total)

    def delete_traces_before(self, cutoff_epoch: float) -> int:
        """Retention: remove traces (full questions and answers) older than the cutoff."""
        with self._lock_conn() as conn:
            return conn.execute("DELETE FROM traces WHERE created_at < ?", (cutoff_epoch,)).rowcount

    def delete_embedding_cache_before(self, cutoff_epoch: float) -> int:
        """Retention: drop cached embeddings older than the cutoff. They are only a
        cache (a miss re-embeds), so this loses nothing but a little time."""
        with self._lock_conn() as conn:
            return conn.execute("DELETE FROM embedding_cache WHERE created_at < ?", (cutoff_epoch,)).rowcount

    def list_processing_documents(self) -> list[Document]:
        """Every document still marked `processing`, across all collections.
        Used at startup to find ingestions a restart interrupted."""
        with self._lock_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM documents WHERE status = ?", (DocumentStatus.PROCESSING.value,),
            ).fetchall()
            return [self._row_to_document(r) for r in rows]

    def get_document(self, document_id: str) -> Optional[Document]:
        with self._lock_conn() as conn:
            r = conn.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
            if not r:
                return None
            return self._row_to_document(r)

    def find_active_document_by_hash(self, content_hash: str, collection_id: str) -> Optional[Document]:
        """A document already in THIS collection with byte-identical content
        and not FAILED — lets an upload short-circuit before any file is even
        saved. A FAILED match is deliberately excluded: the user may be
        retrying after fixing whatever caused the failure (a corrupt PDF, a
        transient endpoint error), and matching it would trap them in the
        same failure forever."""
        if not content_hash:
            return None
        with self._lock_conn() as conn:
            r = conn.execute(
                """SELECT * FROM documents WHERE collection_id = ? AND content_hash = ?
                   AND status != ? ORDER BY created_at ASC LIMIT 1""",
                (normalize_id(collection_id), content_hash, DocumentStatus.FAILED.value),
            ).fetchone()
            return self._row_to_document(r) if r else None

    def find_clone_source(
        self, content_hash: str, pipeline_version: str, tenant_id: Optional[str] = None,
    ) -> Optional[Document]:
        """A READY document ANYWHERE with byte-identical content, ingested
        under the settings currently configured — safe to clone its nodes,
        vectors, assets and graph instead of re-parsing, re-describing and
        re-embedding from scratch. Only READY sources qualify: cloning from a
        still-processing or failed document would copy incomplete or absent
        output.

        `tenant_id` confines the search to one tenant's documents. The upload
        path always passes it for an authenticated caller: matching across
        tenants would let anyone test whether another tenant holds a given file
        (the upload finishes in seconds instead of minutes) and would copy
        another tenant's derived data - extracted entities, vision descriptions -
        into this one."""
        if not content_hash or not pipeline_version:
            return None
        sql = """SELECT * FROM documents WHERE content_hash = ? AND pipeline_version = ?
                 AND status = ?"""
        params: list = [content_hash, pipeline_version, DocumentStatus.READY.value]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        sql += " ORDER BY created_at ASC LIMIT 1"
        with self._lock_conn() as conn:
            r = conn.execute(sql, params).fetchone()
            return self._row_to_document(r) if r else None

    def delete_document(self, document_id: str) -> bool:
        """Delete a document record, its chunks, its nodes and its graph edges.
        Returns True if it existed."""
        with self._lock_conn() as conn:
            existing = conn.execute(
                "SELECT id, collection_id FROM documents WHERE id = ?", (document_id,)
            ).fetchone()
            if not existing:
                return False
            self._bump_epoch(conn, f"coll:{normalize_id(existing['collection_id'])}")
            conn.execute("DELETE FROM chunks_fts WHERE document_id = ?", (document_id,))
            conn.execute("DELETE FROM node_relations WHERE document_id = ?", (document_id,))
            conn.execute("DELETE FROM document_nodes WHERE document_id = ?", (document_id,))
            conn.execute("DELETE FROM entity_mentions WHERE document_id = ?", (document_id,))
            conn.execute("DELETE FROM entity_relations WHERE document_id = ?", (document_id,))
            # Grants die with the document: leaving them behind would silently
            # re-restrict a NEW document that happened to reuse the id.
            conn.execute("DELETE FROM document_grants WHERE document_id = ?", (document_id,))
            conn.execute("DELETE FROM document_profiles WHERE document_id = ?", (document_id,))
            conn.execute("DELETE FROM documents WHERE id = ?", (document_id,))
            logger.debug("Deleted document '%s' and its chunks/nodes/edges from metadata store", document_id)
            return True

    def clear_document_content(self, document_id: str) -> None:
        """Drop a document's indexed content while KEEPING its document row.

        The counterpart to re-ingestion: re-parsing a document must not orphan
        its old chunks (they would linger in search forever, since new chunks
        get fresh ids), but it also must not destroy the document's identity,
        created_at, or its place in the collection.
        """
        document_id = normalize_id(document_id)
        with self._lock_conn() as conn:
            owner = conn.execute(
                "SELECT collection_id FROM documents WHERE id = ?", (document_id,)
            ).fetchone()
            if owner:
                self._bump_epoch(conn, f"coll:{normalize_id(owner['collection_id'])}")
            conn.execute("DELETE FROM chunks_fts WHERE document_id = ?", (document_id,))
            conn.execute("DELETE FROM node_relations WHERE document_id = ?", (document_id,))
            conn.execute("DELETE FROM document_nodes WHERE document_id = ?", (document_id,))
            conn.execute("DELETE FROM entity_mentions WHERE document_id = ?", (document_id,))
            conn.execute("DELETE FROM entity_relations WHERE document_id = ?", (document_id,))
            logger.debug("Cleared indexed content for document '%s' (row kept).", document_id)

    # -- Hybrid Search (BM25 FTS5) ----------------------------------------
    
    def add_chunks_to_fts(self, chunks: list[Chunk]) -> None:
        if not chunks:
            return
        with self._lock_conn() as conn:
            self._bump_epoch(conn, *{f"coll:{normalize_id(c.collection_id)}" for c in chunks})
            conn.executemany(
                "INSERT INTO chunks_fts (chunk_id, collection_id, document_id, page_number, text) VALUES (?, ?, ?, ?, ?)",
                [
                    (normalize_id(c.chunk_id), normalize_id(c.collection_id),
                     normalize_id(c.document_id), c.page_number, c.text)
                    for c in chunks
                ],
            )
            logger.debug("Added %d chunks to SQLite FTS5 index.", len(chunks))

    # -- Node store (multimodal) -------------------------------------------
    # The FTS index above stores only what BM25 needs (tokens). Everything that
    # makes a node *structured* — its modality, caption, heading trail, layout
    # box, asset pointer — lives here, and is joined back on at query time so a
    # sparse hit is as richly described as a dense one.

    def add_nodes(self, chunks: list[Chunk]) -> None:
        if not chunks:
            return
        now = time.time()
        with self._lock_conn() as conn:
            self._bump_epoch(conn, *{f"coll:{normalize_id(c.collection_id)}" for c in chunks})
            conn.executemany(
                """INSERT INTO document_nodes
                   (node_id, document_id, collection_id, node_type, page_number, node_index,
                    section_path, caption, text, asset_path, table_markdown, bbox_json,
                    parva, section_no, page_end, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(node_id) DO UPDATE SET
                     node_type=excluded.node_type, page_number=excluded.page_number,
                     node_index=excluded.node_index, section_path=excluded.section_path,
                     caption=excluded.caption, text=excluded.text,
                     asset_path=excluded.asset_path, table_markdown=excluded.table_markdown,
                     bbox_json=excluded.bbox_json, parva=excluded.parva,
                     section_no=excluded.section_no, page_end=excluded.page_end""",
                [
                    (
                        normalize_id(c.chunk_id), normalize_id(c.document_id),
                        normalize_id(c.collection_id), c.node_type.value, c.page_number,
                        c.node_index, c.section_path, c.caption, c.text, c.asset_path,
                        c.table_markdown, json.dumps(c.bbox) if c.bbox else None,
                        c.parva, c.section_no, c.page_end, now,
                    )
                    for c in chunks
                ],
            )
            logger.debug("Persisted %d node record(s).", len(chunks))

    @staticmethod
    def _hydrate(r: sqlite3.Row, score: Optional[float] = None):
        """Build a Chunk/RetrievedChunk from a row that may or may not have
        joined a document_nodes record.

        Rows ingested before multimodal support have no node record, so every
        multimodal field falls back to its text-flavored default — which is
        exactly right for them.
        """
        keys = r.keys()

        def get(name, default=None):
            return r[name] if name in keys and r[name] is not None else default

        bbox_raw = get("bbox_json")
        try:
            bbox = json.loads(bbox_raw) if bbox_raw else None
        except (json.JSONDecodeError, TypeError):
            bbox = None

        fields = dict(
            chunk_id=r["chunk_id"],
            document_id=r["document_id"],
            collection_id=r["collection_id"],
            page_number=r["page_number"],
            text=r["text"],
            node_type=NodeType(get("node_type", NodeType.TEXT.value)),
            node_index=int(get("node_index", 0)),
            section_path=get("section_path", "") or "",
            caption=get("caption", "") or "",
            asset_path=get("asset_path"),
            table_markdown=get("table_markdown"),
            bbox=bbox,
            parva=get("parva", "") or "",
            section_no=get("section_no", "") or "",
            page_end=int(get("page_end", 0) or 0),
        )
        if score is None:
            return Chunk(**fields)
        return RetrievedChunk(**fields, score=score)

    def get_nodes(self, node_ids: list[str]) -> list[Chunk]:
        """Fetch full node records by id, preserving the caller's order."""
        if not node_ids:
            return []
        normalized = [normalize_id(n) for n in node_ids]
        placeholders = ",".join("?" for _ in normalized)
        with self._lock_conn() as conn:
            rows = conn.execute(
                f"""SELECT node_id AS chunk_id, document_id, collection_id, page_number, text,
                           {_NODE_COLUMNS}
                    FROM document_nodes WHERE node_id IN ({placeholders})""",
                normalized,
            ).fetchall()
        by_id = {r["chunk_id"]: self._hydrate(r) for r in rows}
        return [by_id[n] for n in normalized if n in by_id]

    def get_document_names(self, document_ids: list[str]) -> dict[str, str]:
        """{document_id: filename} for the given ids, in one query. Retrieval uses
        it to stamp every returned chunk with the name of the document it came
        from."""
        ids = sorted({normalize_id(d) for d in document_ids if d})
        if not ids:
            return {}
        with self._lock_conn() as conn:
            rows = conn.execute(
                f"SELECT id, filename FROM documents WHERE id IN ({','.join('?' for _ in ids)})", ids,
            ).fetchall()
        return {r["id"]: r["filename"] or "" for r in rows}

    def get_neighbor_nodes(
        self, anchors: list[tuple[str, int]], window: int = 1,
    ) -> dict[tuple[str, int], list[Chunk]]:
        """Reading-order neighbours of each (document_id, node_index) anchor.

        ONE query for every anchor, not one per anchor: neighbour expansion runs
        on the retrieval hot path over the top-N hits, and a per-anchor query is
        the classic N+1 that turns a 2 ms lookup into 20. The
        idx_nodes_order(document_id, node_index) index makes the range scan
        cheap; `EXPLAIN QUERY PLAN` on this statement reports
        "SEARCH document_nodes USING INDEX idx_nodes_order".

        Returns {anchor: [neighbours in reading order]}, excluding the anchor
        itself. Anchors with no neighbours are simply absent.
        """
        if not anchors or window <= 0:
            return {}
        clauses = []
        params: list = []
        for document_id, node_index in anchors:
            clauses.append("(document_id = ? AND node_index BETWEEN ? AND ?)")
            params.extend([normalize_id(document_id), node_index - window, node_index + window])
        sql = (
            f"SELECT node_id AS chunk_id, document_id, collection_id, page_number, text, "
            f"{_NODE_COLUMNS} FROM document_nodes WHERE {' OR '.join(clauses)} "
            f"ORDER BY document_id, node_index"
        )
        with self._lock_conn() as conn:
            rows = conn.execute(sql, params).fetchall()

        by_document: dict[str, list] = {}
        for row in rows:
            by_document.setdefault(row["document_id"], []).append(row)

        out: dict[tuple[str, int], list[Chunk]] = {}
        for document_id, node_index in anchors:
            normalized = normalize_id(document_id)
            neighbours = [
                self._hydrate(r) for r in by_document.get(normalized, [])
                if r["node_index"] != node_index
                and abs((r["node_index"] or 0) - node_index) <= window
            ]
            if neighbours:
                out[(document_id, node_index)] = neighbours
        return out

    def list_nodes(
        self, document_id: Optional[str] = None, collection_id: Optional[str] = None,
        node_types: Optional[list[NodeType]] = None, limit: Optional[int] = None,
    ) -> list[Chunk]:
        """Nodes in reading order, optionally filtered by document/collection
        and modality. Backs the document inspector and modality-only search."""
        clauses, params = [], []
        if document_id:
            clauses.append("document_id = ?")
            params.append(normalize_id(document_id))
        if collection_id:
            clauses.append("collection_id = ?")
            params.append(normalize_id(collection_id))
        if node_types:
            clauses.append(f"node_type IN ({','.join('?' for _ in node_types)})")
            params.extend(t.value for t in node_types)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            f"SELECT node_id AS chunk_id, document_id, collection_id, page_number, text, "
            f"{_NODE_COLUMNS} FROM document_nodes{where} ORDER BY document_id, node_index"
        )
        if limit:
            sql += " LIMIT ?"
            params.append(limit)
        with self._lock_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._hydrate(r) for r in rows]

    def count_nodes_by_type(self, collection_id: Optional[str] = None) -> dict[str, int]:
        """Node inventory per modality — the dashboard tile that proves images
        and tables actually made it into the index."""
        sql = "SELECT node_type, COUNT(*) AS n FROM document_nodes"
        params: list = []
        if collection_id:
            sql += " WHERE collection_id = ?"
            params.append(normalize_id(collection_id))
        sql += " GROUP BY node_type"
        with self._lock_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return {r["node_type"]: r["n"] for r in rows}

    # -- Relationship graph -------------------------------------------------

    def add_relations(self, relations: list[tuple[str, str, str, float, str]]) -> None:
        """relations: list of (src_node_id, dst_node_id, rel_type, weight, document_id)."""
        if not relations:
            return
        with self._lock_conn() as conn:
            conn.executemany(
                """INSERT INTO node_relations (src_node_id, dst_node_id, rel_type, weight, document_id)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(src_node_id, dst_node_id, rel_type)
                   DO UPDATE SET weight=excluded.weight""",
                [
                    (normalize_id(s), normalize_id(d), t, float(w), normalize_id(doc))
                    for s, d, t, w, doc in relations
                ],
            )
            logger.debug("Persisted %d graph edge(s).", len(relations))

    def list_relations(self, document_id: str) -> list[tuple[str, str, str, float]]:
        """(src_node_id, dst_node_id, rel_type, weight) edges for one
        document — used to remap a cloned document's graph onto its new
        node ids."""
        with self._lock_conn() as conn:
            rows = conn.execute(
                "SELECT src_node_id, dst_node_id, rel_type, weight FROM node_relations WHERE document_id = ?",
                (normalize_id(document_id),),
            ).fetchall()
        return [(r["src_node_id"], r["dst_node_id"], r["rel_type"], r["weight"]) for r in rows]

    def neighbors(
        self, node_ids: list[str], rel_types: Optional[list[str]] = None,
        limit: int = 20, exclude_ids: Optional[set[str]] = None,
    ) -> list[tuple[Chunk, str, str]]:
        """One-hop neighbours of the given nodes.

        Edges are treated as UNDIRECTED for expansion: a caption points at its
        figure, but retrieving the caption should also surface the figure. The
        returned tuples are (neighbour node, rel_type, source node id) so the
        caller can attribute and score each addition.

        Ordered by edge weight so the strongest structural relationships (a
        caption, an explicit cross-reference) are added before weaker ones
        (mere adjacency) when the budget is tight.
        """
        if not node_ids:
            return []
        normalized = [normalize_id(n) for n in node_ids]
        exclude = {normalize_id(e) for e in (exclude_ids or set())} | set(normalized)

        id_placeholders = ",".join("?" for _ in normalized)
        params: list = list(normalized)
        rel_clause = ""
        if rel_types:
            rel_clause = f" AND r.rel_type IN ({','.join('?' for _ in rel_types)})"

        # Both directions, unioned, then joined to the node record.
        sql = f"""
            SELECT n.node_id AS chunk_id, n.document_id, n.collection_id, n.page_number, n.text,
                   {_node_columns("n")},
                   e.rel_type, e.weight, e.src
            FROM (
                SELECT r.dst_node_id AS neighbor_id, r.rel_type, r.weight, r.src_node_id AS src
                FROM node_relations r
                WHERE r.src_node_id IN ({id_placeholders}){rel_clause}
                UNION ALL
                SELECT r.src_node_id AS neighbor_id, r.rel_type, r.weight, r.dst_node_id AS src
                FROM node_relations r
                WHERE r.dst_node_id IN ({id_placeholders}){rel_clause}
            ) AS e
            JOIN document_nodes n ON n.node_id = e.neighbor_id
            ORDER BY e.weight DESC
        """
        if rel_types:
            params.extend(rel_types)
        params.extend(normalized)
        if rel_types:
            params.extend(rel_types)

        with self._lock_conn() as conn:
            rows = conn.execute(sql, params).fetchall()

        out: list[tuple[Chunk, str, str]] = []
        seen: set[str] = set()
        for r in rows:
            node_id = r["chunk_id"]
            if node_id in exclude or node_id in seen:
                continue
            seen.add(node_id)
            out.append((self._hydrate(r), r["rel_type"], r["src"]))
            if len(out) >= limit:
                break
        return out

    # -- Entity graph (phase 1) ---------------------------------------------
    # Named entities resolved across a collection's documents, plus the
    # mentions and relations extracted for them. See entities/entity_mentions/
    # entity_relations in _init_schema for the shape and rationale.

    @staticmethod
    def _normalize_entity_key(name: str) -> str:
        key = re.sub(r"\s+", " ", name or "").strip().lower()
        return key.rstrip(".,;:!?")

    @staticmethod
    def _row_to_entity(
        r: sqlite3.Row, mention_count: int = 0, document_count: int = 0,
        last_seen_at: Optional[float] = None,
    ) -> Entity:
        return Entity(
            entity_id=r["entity_id"], collection_id=r["collection_id"],
            canonical_name=r["canonical_name"], entity_type=EntityType(r["entity_type"]),
            mention_count=mention_count, document_count=document_count,
            first_seen_at=r["first_seen_at"],
            last_seen_at=last_seen_at if last_seen_at is not None else r["last_seen_at"],
        )

    def find_entity_by_key(
        self, collection_id: str, entity_type: str, canonical_name: str,
    ) -> Optional[Entity]:
        """Read-only Tier-1 lookup (no create, no last_seen_at touch) — the
        cheap, free exact-match check entity_service's two-tier resolution
        tries before ever calling the embedding endpoint. A miss here does
        NOT mean the entity doesn't exist elsewhere in a form Tier 2 (semantic
        match) would still catch; it only means no identical normalized name
        is on record yet."""
        collection_id = normalize_id(collection_id)
        entity_type = (entity_type or EntityType.OTHER.value).strip().lower()
        key = self._normalize_entity_key(canonical_name)
        with self._lock_conn() as conn:
            row = conn.execute(
                """SELECT * FROM entities WHERE collection_id = ? AND entity_type = ?
                   AND normalized_key = ?""",
                (collection_id, entity_type, key),
            ).fetchone()
        return self._row_to_entity(row) if row else None

    def get_entity(self, entity_id: str) -> Optional[Entity]:
        with self._lock_conn() as conn:
            row = conn.execute("SELECT * FROM entities WHERE entity_id = ?", (entity_id,)).fetchone()
        return self._row_to_entity(row) if row else None

    def touch_entity(self, entity_id: str) -> None:
        """Bump last_seen_at on a Tier-2 (semantic) merge match — Tier-1
        exact matches already touch it inline in get_or_create_entity."""
        with self._lock_conn() as conn:
            conn.execute(
                "UPDATE entities SET last_seen_at = ? WHERE entity_id = ?",
                (time.time(), entity_id),
            )

    def get_or_create_entity(
        self, collection_id: str, canonical_name: str, entity_type: str,
    ) -> tuple[Entity, bool]:
        """Find-or-create an entity keyed on (collection_id, entity_type,
        normalized_key). The whole lookup-then-insert runs inside ONE
        _lock_conn() acquisition — MetadataStore already serializes every
        write behind a single global lock, so this is race-free against
        concurrent ingestion threads without any extra coordination.
        Returns (entity, created)."""
        collection_id = normalize_id(collection_id)
        name = (canonical_name or "").strip()
        entity_type = (entity_type or EntityType.OTHER.value).strip().lower()
        key = self._normalize_entity_key(name)
        now = time.time()
        with self._lock_conn() as conn:
            row = conn.execute(
                """SELECT * FROM entities WHERE collection_id = ? AND entity_type = ?
                   AND normalized_key = ?""",
                (collection_id, entity_type, key),
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE entities SET last_seen_at = ? WHERE entity_id = ?",
                    (now, row["entity_id"]),
                )
                return self._row_to_entity(row, last_seen_at=now), False

            entity_id = new_id("ent")
            conn.execute(
                """INSERT INTO entities
                   (entity_id, collection_id, canonical_name, entity_type, normalized_key,
                    first_seen_at, last_seen_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (entity_id, collection_id, name, entity_type, key, now, now),
            )
            entity = Entity(
                entity_id=entity_id, collection_id=collection_id, canonical_name=name,
                entity_type=EntityType(entity_type), first_seen_at=now, last_seen_at=now,
            )
            logger.debug("Created new entity '%s' (%s) in collection %s", name, entity_type, collection_id)
            return entity, True

    def add_entity_mentions(
        self, mentions: list[tuple[str, str, str, str, str, str]]
    ) -> None:
        """mentions: list of (entity_id, node_id, document_id, collection_id,
        surface_form, context_snippet). One mention_id is generated per row."""
        if not mentions:
            return
        now = time.time()
        with self._lock_conn() as conn:
            conn.executemany(
                """INSERT INTO entity_mentions
                   (mention_id, entity_id, node_id, document_id, collection_id,
                    surface_form, context_snippet, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (new_id("mention"), entity_id, node_id, document_id, collection_id,
                     surface_form, context_snippet, now)
                    for entity_id, node_id, document_id, collection_id, surface_form, context_snippet
                    in mentions
                ],
            )
            logger.debug("Persisted %d entity mention(s).", len(mentions))

    def add_entity_relations(
        self, relations: list[tuple[str, str, str, str, str, str]]
    ) -> None:
        """relations: list of (src_entity_id, dst_entity_id, predicate,
        document_id, node_id, collection_id). Restating the same triple bumps
        occurrence_count and nudges weight up (capped at 1.0) rather than
        creating a duplicate row — a fact repeated across multiple passages is
        more corroborated, the confidence signal an extracted triple needs
        that a deterministic structural edge (node_relations) doesn't."""
        if not relations:
            return
        now = time.time()
        with self._lock_conn() as conn:
            conn.executemany(
                """INSERT INTO entity_relations
                   (src_entity_id, dst_entity_id, predicate, weight, occurrence_count,
                    document_id, node_id, collection_id, created_at)
                   VALUES (?, ?, ?, 0.6, 1, ?, ?, ?, ?)
                   ON CONFLICT(src_entity_id, dst_entity_id, predicate) DO UPDATE SET
                     occurrence_count = occurrence_count + 1,
                     weight = MIN(1.0, entity_relations.weight + 0.1),
                     document_id = excluded.document_id,
                     node_id = excluded.node_id""",
                [
                    (src, dst, predicate, document_id, node_id, collection_id, now)
                    for src, dst, predicate, document_id, node_id, collection_id in relations
                ],
            )
            logger.debug("Persisted %d entity relation(s).", len(relations))

    def list_entities(
        self, collection_id: str, entity_type: Optional[str] = None,
        q: Optional[str] = None, limit: int = 50, offset: int = 0,
        allowed_document_ids: Optional[list[str]] = None,
    ) -> list[Entity]:
        """Entities in a collection, most-mentioned first. `allowed_document_ids`
        confines mentions (and so counts, and which entities appear at all) to the
        documents a restricted caller may read. mention_count/
        document_count are computed at read time via aggregation over
        entity_mentions rather than maintained as stored counters — mirrors
        Collection.document_count's correlated-subquery pattern, avoiding an
        update-consistency class of bug a cached counter would need guarding."""
        clauses = ["e.collection_id = ?"]
        params: list = [normalize_id(collection_id)]
        if entity_type:
            clauses.append("e.entity_type = ?")
            params.append(entity_type)
        if q:
            clauses.append("e.canonical_name LIKE ?")
            params.append(f"%{q}%")
        where = " AND ".join(clauses)
        join_scope, having = "", ""
        if allowed_document_ids is not None:
            if not allowed_document_ids:
                return []
            marks = ",".join("?" for _ in allowed_document_ids)
            # In the JOIN, not WHERE: it must narrow what is COUNTED. HAVING then
            # hides entities whose every mention is in a document the caller
            # cannot read.
            join_scope = f" AND m.document_id IN ({marks})"
            having = "HAVING COUNT(m.mention_id) > 0"
            params = [normalize_id(d) for d in allowed_document_ids] + params
        sql = f"""
            SELECT e.*, COUNT(m.mention_id) AS mention_count,
                   COUNT(DISTINCT m.document_id) AS document_count
            FROM entities e
            LEFT JOIN entity_mentions m ON m.entity_id = e.entity_id{join_scope}
            WHERE {where}
            GROUP BY e.entity_id
            {having}
            ORDER BY mention_count DESC, e.last_seen_at DESC
            LIMIT ? OFFSET ?
        """
        params.extend([limit, offset])
        with self._lock_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            self._row_to_entity(r, mention_count=r["mention_count"], document_count=r["document_count"])
            for r in rows
        ]

    def update_entity_stats(self, document_id: str, entity_count: int, extracted_at: float) -> None:
        with self._lock_conn() as conn:
            conn.execute(
                "UPDATE documents SET entity_count = ?, entities_extracted_at = ? WHERE id = ?",
                (entity_count, extracted_at, normalize_id(document_id)),
            )

    def get_entities_for_nodes(self, node_ids: list[str]) -> dict[str, list[EntityRef]]:
        """Entities mentioned in each of the given nodes, batched into ONE
        query — avoids an N+1 when generation_service builds citations for a
        whole context at once."""
        if not node_ids:
            return {}
        normalized = [normalize_id(n) for n in node_ids]
        placeholders = ",".join("?" for _ in normalized)
        sql = f"""
            SELECT DISTINCT m.node_id, e.entity_id, e.canonical_name, e.entity_type
            FROM entity_mentions m
            JOIN entities e ON e.entity_id = m.entity_id
            WHERE m.node_id IN ({placeholders})
        """
        with self._lock_conn() as conn:
            rows = conn.execute(sql, normalized).fetchall()
        out: dict[str, list[EntityRef]] = {}
        for r in rows:
            out.setdefault(r["node_id"], []).append(
                EntityRef(entity_id=r["entity_id"], name=r["canonical_name"], entity_type=EntityType(r["entity_type"]))
            )
        return out

    def entity_neighbors(
        self, entity_ids: list[str], limit: int = 20,
        document_ids: Optional[list[str]] = None,
    ) -> list[tuple[Entity, str, float, int]]:
        """One-hop neighbours of the given entities via entity_relations,
        both directions unioned — the semantic-graph counterpart to
        neighbors() over node_relations. Returns (neighbour entity, predicate,
        weight, occurrence_count), strongest relationships first."""
        if not entity_ids:
            return []
        normalized = [normalize_id(e) for e in entity_ids]
        exclude = set(normalized)
        id_placeholders = ",".join("?" for _ in normalized)
        # A relation row remembers the document that LAST stated it; for a
        # restricted caller only relations last stated in a readable document are
        # shown, so a restricted document cannot surface as a "related entity".
        scope_sql, scope_params = "", []
        if document_ids is not None:
            if not document_ids:
                return []
            scope_sql = f" AND document_id IN ({','.join('?' for _ in document_ids)})"
            scope_params = [normalize_id(d) for d in document_ids]
        sql = f"""
            SELECT ent.*, e.predicate, e.weight, e.occurrence_count
            FROM (
                SELECT dst_entity_id AS neighbor_id, predicate, weight, occurrence_count
                FROM entity_relations WHERE src_entity_id IN ({id_placeholders}){scope_sql}
                UNION ALL
                SELECT src_entity_id AS neighbor_id, predicate, weight, occurrence_count
                FROM entity_relations WHERE dst_entity_id IN ({id_placeholders}){scope_sql}
            ) AS e
            JOIN entities ent ON ent.entity_id = e.neighbor_id
            ORDER BY e.weight DESC
        """
        with self._lock_conn() as conn:
            rows = conn.execute(
                sql, normalized + scope_params + normalized + scope_params,
            ).fetchall()

        out: list[tuple[Entity, str, float, int]] = []
        seen: set[str] = set()
        for r in rows:
            eid = r["entity_id"]
            if eid in exclude or eid in seen:
                continue
            seen.add(eid)
            out.append((self._row_to_entity(r), r["predicate"], r["weight"], r["occurrence_count"]))
            if len(out) >= limit:
                break
        return out

    def get_entity_profile(
        self, entity_id: str, allowed_document_ids: Optional[list[str]] = None,
    ) -> Optional[EntityProfile]:
        """Full detail for one entity: its counts, every mention (with
        document/page provenance), and its one-hop related entities.

        `allowed_document_ids` limits mentions, counts and related entities to
        the documents a restricted caller may read; None is "no restriction"."""
        entity_id = normalize_id(entity_id)
        entity = self.get_entity(entity_id)
        if entity is None:
            return None

        scope_sql, scope_params = "", []
        if allowed_document_ids is not None:
            scope = [normalize_id(d) for d in allowed_document_ids]
            # An empty set must match nothing; `IN ()` is a syntax error in SQLite.
            scope_sql = f" AND {{col}} IN ({','.join('?' for _ in scope) or 'NULL'})"
            scope_params = scope

        with self._lock_conn() as conn:
            agg = conn.execute(
                """SELECT COUNT(*) AS mention_count, COUNT(DISTINCT document_id) AS document_count
                   FROM entity_mentions WHERE entity_id = ?""" + scope_sql.format(col="document_id"),
                (entity_id, *scope_params),
            ).fetchone()
            rows = conn.execute(
                """SELECT m.mention_id, m.document_id, d.filename, dn.page_number, m.node_id,
                          m.surface_form, m.context_snippet
                   FROM entity_mentions m
                   JOIN documents d ON d.id = m.document_id
                   LEFT JOIN document_nodes dn ON dn.node_id = m.node_id
                   WHERE m.entity_id = ?""" + scope_sql.format(col="m.document_id") + """
                   ORDER BY m.created_at ASC""",
                (entity_id, *scope_params),
            ).fetchall()

        entity = entity.model_copy(update={
            "mention_count": agg["mention_count"] or 0,
            "document_count": agg["document_count"] or 0,
        })
        mentions = [
            EntityMentionDetail(
                mention_id=r["mention_id"], document_id=r["document_id"], filename=r["filename"],
                page_number=r["page_number"] or 0, node_id=r["node_id"],
                surface_form=r["surface_form"], context_snippet=r["context_snippet"] or "",
            )
            for r in rows
        ]
        related = [
            EntityNeighbor(entity=neighbor, predicate=predicate, weight=weight, occurrence_count=occurrence)
            for neighbor, predicate, weight, occurrence in self.entity_neighbors(
                [entity_id],
                document_ids=allowed_document_ids,
            )
        ]
        return EntityProfile(entity=entity, mentions=mentions, related=related)

    def expand_via_entities(
        self, node_ids: list[str], min_mention_count: int = 2,
        limit: int = 10, exclude_ids: Optional[set[str]] = None,
        document_ids: Optional[list[str]] = None,
    ) -> list[tuple[Chunk, str, str]]:
        """Nodes that mention the SAME entities as the given seed nodes,
        excluding the seeds/already-retrieved set — the retrieval-time
        counterpart to neighbors(), walking the semantic (entity) graph
        instead of the structural (node_relations) one.

        Only entities mentioned at least `min_mention_count` times across the
        WHOLE collection are expanded through — a single passing mention has
        no cross-document value to expand to, and would just add noise.

        `document_ids`, when given, restricts the RETURNED nodes (and the
        corroboration count) to those documents - the caller's authorized set.

        Returns (node, entity_name, source_node_id) — source_node_id is
        whichever seed node the returned node shares an entity with, mirroring
        neighbors()'s (neighbour, rel_type, src) shape.
        """
        if not node_ids:
            return []
        scope = None
        if document_ids is not None:
            scope = [normalize_id(d) for d in document_ids]
            if not scope:
                return []
        normalized = [normalize_id(n) for n in node_ids]
        exclude = {normalize_id(e) for e in (exclude_ids or set())} | set(normalized)
        id_placeholders = ",".join("?" for _ in normalized)

        with self._lock_conn() as conn:
            seed_entities = conn.execute(
                f"""SELECT DISTINCT em.node_id AS source_node_id, em.entity_id, e.canonical_name
                    FROM entity_mentions em
                    JOIN entities e ON e.entity_id = em.entity_id
                    WHERE em.node_id IN ({id_placeholders})""",
                normalized,
            ).fetchall()
            if not seed_entities:
                return []

            entity_ids = list({r["entity_id"] for r in seed_entities})
            entity_placeholders = ",".join("?" for _ in entity_ids)
            scope_sql = ""
            scope_params: list = []
            if scope is not None:
                scope_sql = f" AND document_id IN ({','.join('?' for _ in scope)})"
                scope_params = list(scope)
            counts = conn.execute(
                f"""SELECT entity_id, COUNT(*) AS n FROM entity_mentions
                    WHERE entity_id IN ({entity_placeholders}){scope_sql} GROUP BY entity_id""",
                entity_ids + scope_params,
            ).fetchall()
            corroborated = {r["entity_id"] for r in counts if r["n"] >= min_mention_count}
            if not corroborated:
                return []

            corroborated_placeholders = ",".join("?" for _ in corroborated)
            rows = conn.execute(
                f"""SELECT em.entity_id, n.node_id AS chunk_id, n.document_id, n.collection_id,
                           n.page_number, n.text, {_NODE_COLUMNS}
                    FROM entity_mentions em
                    JOIN document_nodes n ON n.node_id = em.node_id
                    WHERE em.entity_id IN ({corroborated_placeholders})
                    {scope_sql.replace("document_id", "n.document_id")}""",
                list(corroborated) + scope_params,
            ).fetchall()

        # entity_id -> (which seed node it came from, its display name), for
        # attribution. When one entity is mentioned by more than one seed,
        # the last one processed wins — a minor attribution ambiguity, not a
        # correctness issue (neighbors() makes the same simplification).
        entity_source = {r["entity_id"]: (r["source_node_id"], r["canonical_name"]) for r in seed_entities}

        out: list[tuple[Chunk, str, str]] = []
        seen: set[str] = set()
        for r in rows:
            node_id = r["chunk_id"]
            if node_id in exclude or node_id in seen:
                continue
            source = entity_source.get(r["entity_id"])
            if source is None:
                continue
            source_node_id, entity_name = source
            seen.add(node_id)
            out.append((self._hydrate(r), entity_name, source_node_id))
            if len(out) >= limit:
                break
        return out

    def list_entity_mentions_for_document(
        self, document_id: str,
    ) -> list[tuple[str, str, str, str, str, str]]:
        """(entity_id, canonical_name, entity_type, node_id, surface_form,
        context_snippet) for every mention in one document. Used to CLONE a
        document's entity data onto a new document_id/collection_id without
        re-running LLM extraction — see
        IngestionService.clone_from/entity_service.clone_entities_for_document."""
        document_id = normalize_id(document_id)
        with self._lock_conn() as conn:
            rows = conn.execute(
                """SELECT m.entity_id, e.canonical_name, e.entity_type, m.node_id,
                          m.surface_form, m.context_snippet
                   FROM entity_mentions m
                   JOIN entities e ON e.entity_id = m.entity_id
                   WHERE m.document_id = ?
                   ORDER BY m.created_at ASC""",
                (document_id,),
            ).fetchall()
        return [
            (r["entity_id"], r["canonical_name"], r["entity_type"], r["node_id"],
             r["surface_form"], r["context_snippet"] or "")
            for r in rows
        ]

    def list_entity_relations_for_document(
        self, document_id: str,
    ) -> list[tuple[str, str, str, Optional[str]]]:
        """(src_entity_id, dst_entity_id, predicate, node_id) for relations
        whose most-recent corroborating document is this one — the clone-time
        counterpart to list_relations() for entity_relations."""
        document_id = normalize_id(document_id)
        with self._lock_conn() as conn:
            rows = conn.execute(
                "SELECT src_entity_id, dst_entity_id, predicate, node_id "
                "FROM entity_relations WHERE document_id = ?",
                (document_id,),
            ).fetchall()
        return [(r["src_entity_id"], r["dst_entity_id"], r["predicate"], r["node_id"]) for r in rows]

    # -- Embedding cache ---------------------------------------------------
    # Keyed by a hash of the chunk text (+ embedding_version, so a model swap
    # never serves a stale/wrong-dimension vector). Lets ingestion skip
    # re-calling the embedding endpoint for content it has already embedded
    # before — e.g. re-uploading the same document, or a document that
    # shares boilerplate text with another.

    def get_cached_embeddings(
        self, text_hashes: list[str], embedding_version: str
    ) -> dict[str, list[float]]:
        if not text_hashes:
            return {}
        with self._lock_conn() as conn:
            placeholders = ",".join("?" for _ in text_hashes)
            rows = conn.execute(
                f"SELECT text_hash, embedding_json FROM embedding_cache "
                f"WHERE embedding_version = ? AND text_hash IN ({placeholders})",
                (embedding_version, *text_hashes),
            ).fetchall()
        return {r["text_hash"]: json.loads(r["embedding_json"]) for r in rows}

    def cache_embeddings(
        self, entries: list[tuple[str, str, list[float]]]
    ) -> None:
        """entries: list of (text_hash, embedding_version, embedding)."""
        if not entries:
            return
        with self._lock_conn() as conn:
            conn.executemany(
                """INSERT INTO embedding_cache (text_hash, embedding_version, embedding_json, created_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(text_hash, embedding_version) DO UPDATE SET
                     embedding_json=excluded.embedding_json, created_at=excluded.created_at""",
                [(h, v, json.dumps(emb), time.time()) for h, v, emb in entries],
            )
            logger.debug("Cached %d new embedding(s).", len(entries))

    def count_documents_by_status(self, tenant_id: Optional[str] = None) -> dict[str, int]:
        """Document counts grouped by status (for dashboard tiles). `tenant_id`
        confines the count to one tenant's documents."""
        sql, params = "SELECT status, COUNT(*) AS n FROM documents", ()
        if tenant_id is not None:
            sql, params = sql + " WHERE tenant_id = ?", (tenant_id,)
        with self._lock_conn() as conn:
            rows = conn.execute(sql + " GROUP BY status", params).fetchall()
        return {r["status"]: r["n"] for r in rows}

    def chunk_stats(self, collection_ids: Optional[list[str]] = None) -> tuple[int, float]:
        """(total chunk count, average chunk size in characters), optionally
        confined to a set of collections."""
        sql, params = "SELECT COUNT(*) AS n, AVG(LENGTH(text)) AS avg_len FROM chunks_fts", ()
        if collection_ids is not None:
            if not collection_ids:
                return 0, 0.0
            marks = ",".join("?" for _ in collection_ids)
            sql += f" WHERE collection_id IN ({marks})"
            params = tuple(normalize_id(c) for c in collection_ids)
        with self._lock_conn() as conn:
            row = conn.execute(sql, params).fetchone()
        count = row["n"] or 0
        avg_len = round(row["avg_len"], 2) if row["avg_len"] is not None else 0.0
        return count, avg_len

    def list_all_chunks(
        self, collection_id: Optional[str] = None, document_id: Optional[str] = None
    ) -> list[Chunk]:
        """Return stored chunks from the FTS index, optionally scoped to a
        collection and/or document, ordered by page. Used by the re-index tool
        (re-embed without re-parsing) and whole-document summarization."""
        clauses, params = [], []
        if collection_id:
            clauses.append("chunks_fts.collection_id = ?")
            params.append(normalize_id(collection_id))
        if document_id:
            clauses.append("chunks_fts.document_id = ?")
            params.append(normalize_id(document_id))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        # Ordered by reading position where a node record exists, so a
        # summarized document reads in document order rather than page order —
        # which matters once a page carries interleaved text, tables and
        # figures. Falls back to page order for pre-multimodal rows.
        sql = (
            f"SELECT chunks_fts.chunk_id, chunks_fts.collection_id, chunks_fts.document_id, "
            f"chunks_fts.page_number, chunks_fts.text, {_node_columns('n')} "
            "FROM chunks_fts LEFT JOIN document_nodes n ON n.node_id = chunks_fts.chunk_id"
            + where
            + " ORDER BY chunks_fts.document_id, chunks_fts.page_number, COALESCE(n.node_index, 0)"
        )
        with self._lock_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._hydrate(r) for r in rows]

    def search_fts(
        self, query: str, collection_id: str, document_id: Optional[str] = None,
        top_k: int = 10, node_types: Optional[list[NodeType]] = None,
        document_ids: Optional[list[str]] = None, match: Optional[str] = None,
    ) -> list[RetrievedChunk]:
        """Keyword (BM25) search.

        `match`, when given, is a ready-made FTS5 MATCH expression built by
        app.services.retrieval.query_terms (function words dropped, identifiers
        as quoted phrases). It replaces the default "OR every word of `query`".
        Callers must build it from `\\w` tokens only; this method does not escape.

        `document_ids` is a set-valued scope — the caller's authorized document
        set, intersected with any document-level routing decision. It is applied
        as a real SQL pre-filter rather than by discarding rows afterwards:
        post-filtering an FTS top-k silently returns fewer than k results (or
        none) whenever the unrestricted best matches were outside the scope,
        which is both a correctness bug and, for the authorization case, the
        exact "retrieve everything then hide some" pattern this pipeline
        forbids. `document_id` (singular) remains the pre-existing single-
        document scope and composes with it.
        """
        # Clean query for FTS5 syntax (remove special characters that might break FTS match)
        # We split by non-alphanumeric and join with OR to maximize recall (similar to standard search)
        if match:
            fts_query = match
        else:
            terms = [w for w in re.split(r'\W+', query) if w]
            if not terms:
                return []
            fts_query = " OR ".join(terms)

        # Normalize the filter to match normalized stored ids.
        collection_id, document_id = validate_filter(collection_id, document_id)

        with self._lock_conn() as conn:
            # LEFT JOIN so the modality/caption/section fields ride along with a
            # sparse hit. It must be a LEFT join: rows indexed before multimodal
            # support have no node record and would otherwise vanish from
            # keyword search entirely.
            sql = f"""
                SELECT chunks_fts.chunk_id, chunks_fts.collection_id, chunks_fts.document_id,
                       chunks_fts.page_number, chunks_fts.text, rank AS bm25_score,
                       {_node_columns("n")}
                FROM chunks_fts
                LEFT JOIN document_nodes n ON n.node_id = chunks_fts.chunk_id
                WHERE chunks_fts.collection_id = ?
            """
            params: list = [collection_id]

            if document_id:
                sql += " AND chunks_fts.document_id = ? "
                params.append(document_id)

            if document_ids is not None:
                scope = [normalize_id(d) for d in document_ids]
                if not scope:
                    # An empty scope means "authorized for nothing here", which
                    # is a real answer: return nothing rather than degrading to
                    # an unscoped search.
                    return []
                sql += f" AND chunks_fts.document_id IN ({','.join('?' for _ in scope)}) "
                params.extend(scope)

            if node_types:
                # `n.node_type IS NULL` keeps pre-multimodal rows visible when
                # the caller asked for text — they are text by definition.
                placeholders = ",".join("?" for _ in node_types)
                sql += f" AND (n.node_type IN ({placeholders})"
                params.extend(t.value for t in node_types)
                if NodeType.TEXT in node_types:
                    sql += " OR n.node_type IS NULL"
                sql += ") "

            sql += " AND chunks_fts MATCH ? ORDER BY rank ASC LIMIT ?"
            params.extend([fts_query, top_k])

            rows = conn.execute(sql, params).fetchall()

            # Note: SQLite FTS5 rank is inherently negative (more negative = better match)
            # We will invert it for a positive score proxy
            results = [self._hydrate(r, score=-float(r["bm25_score"])) for r in rows]
            for chunk in results:
                chunk.retrieved_via = "sparse"
            return results

    def contains_term(
        self, term: str, collection_id: str, document_id: Optional[str] = None,
        document_ids: Optional[list[str]] = None,
    ) -> bool:
        """Whether `term` (one word) occurs in the keyword index of this scope.

        Same scoping as search_fts — collection, optional document, and the
        caller's authorized document set — because the answer is observable
        (the spell-check gate uses it, and an LLM call shows up as latency):
        an unscoped lookup would reveal which words exist in documents the
        caller cannot read. The index's own porter tokenizer stems the term,
        so the match is exactly as the indexed text was tokenized. No ranking:
        existence only, so it stops at the first row.
        """
        word = re.sub(r"[^\w]", "", term or "")
        if not word:
            return False
        collection_id, document_id = validate_filter(collection_id, document_id)
        sql = "SELECT 1 FROM chunks_fts WHERE chunks_fts.collection_id = ?"
        params: list = [collection_id]
        if document_id:
            sql += " AND chunks_fts.document_id = ?"
            params.append(document_id)
        if document_ids is not None:
            scope = [normalize_id(d) for d in document_ids]
            if not scope:
                return False
            sql += f" AND chunks_fts.document_id IN ({','.join('?' for _ in scope)})"
            params.extend(scope)
        sql += " AND chunks_fts MATCH ? LIMIT 1"
        params.append(f'"{word}"')
        with self._lock_conn() as conn:
            return conn.execute(sql, params).fetchone() is not None

    # -- Traces -----------------------------------------------------------

    def upsert_trace(self, trace: Trace) -> None:
        spans_json = json.dumps({k: v.model_dump() for k, v in trace.spans.items()})
        metrics_json = json.dumps(trace.metrics.model_dump()) if trace.metrics else None
        mcp_json = json.dumps(trace.mcp_decision.model_dump()) if trace.mcp_decision else None
        with self._lock_conn() as conn:
            conn.execute(
                """INSERT INTO traces
                   (trace_id, query, collection_id, document_id, mode, created_at,
                    spans_json, metrics_json, mcp_decision_json, answer, blocked, retry_count,
                    versions_json, user_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(trace_id) DO UPDATE SET
                     spans_json=excluded.spans_json,
                     metrics_json=excluded.metrics_json,
                     mcp_decision_json=excluded.mcp_decision_json,
                     answer=excluded.answer,
                     blocked=excluded.blocked,
                     retry_count=excluded.retry_count,
                     versions_json=excluded.versions_json
                """,
                (
                    trace.trace_id, trace.query, trace.collection_id, trace.document_id,
                    trace.mode.value, trace.created_at, spans_json, metrics_json, mcp_json,
                    trace.answer, int(trace.blocked) if trace.blocked is not None else None,
                    trace.retry_count,
                    json.dumps(trace.versions) if trace.versions else None,
                    trace.user_id,
                ),
            )

    def delete_traces_for(self, collection_id: str = "", document_id: str = "") -> int:
        """Delete the stored traces of a deleted collection, or pinned to a deleted
        document. A trace keeps the question, the answer and the prompt (the retrieved
        passages), i.e. a copy of the document's text that would otherwise outlive it."""
        if not (collection_id or document_id):
            return 0
        clauses, params = [], []
        if collection_id:
            clauses.append("collection_id = ?")
            params.append(collection_id)
        if document_id:
            clauses.append("document_id = ?")
            params.append(document_id)
        with self._lock_conn() as conn:
            cur = conn.execute(f"DELETE FROM traces WHERE {' OR '.join(clauses)}", params)
            return cur.rowcount or 0

    def fail_pending_traces(self, message: str) -> int:
        """Finalize every trace that was persisted as pending (no answer yet) as
        blocked, with `message`. Called at startup: a pending trace belongs to work a
        previous process was doing, which the restart killed, so nothing will ever
        complete it and a client polling it would wait forever."""
        with self._lock_conn() as conn:
            cur = conn.execute(
                "UPDATE traces SET answer = ?, blocked = 1 WHERE answer IS NULL", (message,),
            )
            return cur.rowcount or 0

    def get_trace(self, trace_id: str) -> Optional[Trace]:
        with self._lock_conn() as conn:
            r = conn.execute("SELECT * FROM traces WHERE trace_id = ?", (trace_id,)).fetchone()
            if not r:
                return None
            return self._row_to_trace(r)

    def list_traces(
        self, limit: int = 50, collection_id: Optional[str] = None,
        collection_ids: Optional[list[str]] = None,
    ) -> list[Trace]:
        """Newest traces first. `collection_ids` confines the query to a set of
        collections IN SQL (a tenant's own); an empty list therefore matches
        nothing rather than everything."""
        with self._lock_conn() as conn:
            if collection_ids is not None and not collection_id:
                if not collection_ids:
                    return []
                marks = ",".join("?" for _ in collection_ids)
                rows = conn.execute(
                    f"SELECT * FROM traces WHERE collection_id IN ({marks}) "
                    "ORDER BY created_at DESC LIMIT ?",
                    (*collection_ids, limit),
                ).fetchall()
            elif collection_id:
                rows = conn.execute(
                    "SELECT * FROM traces WHERE collection_id=? ORDER BY created_at DESC LIMIT ?",
                    (collection_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM traces ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            return [self._row_to_trace(r) for r in rows]

    def _row_to_trace(self, r: sqlite3.Row) -> Trace:
        spans_raw: dict[str, Any] = json.loads(r["spans_json"])
        spans = {k: TraceSpan(**v) for k, v in spans_raw.items()}
        metrics = EvaluationMetrics(**json.loads(r["metrics_json"])) if r["metrics_json"] else None
        mcp_decision = (
            MCPDecisionResult(**json.loads(r["mcp_decision_json"])) if r["mcp_decision_json"] else None
        )
        return Trace(
            trace_id=r["trace_id"], query=r["query"], collection_id=r["collection_id"],
            document_id=r["document_id"], mode=ExecutionMode(r["mode"]), created_at=r["created_at"],
            spans=spans, metrics=metrics, mcp_decision=mcp_decision, answer=r["answer"],
            blocked=bool(r["blocked"]) if r["blocked"] is not None else None,
            retry_count=r["retry_count"] if r["retry_count"] is not None else 0,
            versions=(
                json.loads(r["versions_json"])
                if "versions_json" in r.keys() and r["versions_json"] else {}
            ),
            user_id=r["user_id"] if "user_id" in r.keys() else None,
        )

    @contextmanager
    def _lock_conn(self):
        with _lock:
            with self._conn() as conn:
                yield conn


_store: Optional[MetadataStore] = None


def get_metadata_store() -> MetadataStore:
    global _store
    if _store is None:
        settings = get_settings()
        _store = MetadataStore(settings.metadata_db_path)
    return _store


def peek_metadata_store() -> Optional[MetadataStore]:
    """The process-wide store IF it has been opened, else None -- never constructs one. For callers that only want
    to notify the store of something (a cache-epoch bump) and must not open a database as a side effect."""
    return _store
