"""Ingestion and index health checks: deterministic queries over what is stored, no model, no guesses.

Each check returns `{id, title, status, count, ...}` with status one of
    pass     checked, nothing found
    warn     something found that deserves a look (a hypothesis-grade signal)
    fail     something found that is wrong by construction (e.g. a `ready` document with no chunks)
    n/a      could not be evaluated here (and why)

Confinement: every query is limited to the collections the caller may read, in SQL. A tenant caller
with no readable collections gets `n/a`, not a global count.
"""
from __future__ import annotations

import re
import time
from collections import Counter
from typing import Any, Optional

from app.core.config import get_settings
from app.core.logger import get_logger
from app.diagnostics.config import get_diag_settings

logger = get_logger(__name__)

_MIN_DUP_CHARS = 40       # shorter text repeats legitimately (headings, "Table 1", page furniture)
_MAX_SAMPLES = 5


def _marks(ids: list[str]) -> str:
    return ",".join("?" for _ in ids)


def _check(id_: str, title: str, status: str, count: int = 0, **extra: Any) -> dict:
    return {"id": id_, "title": title, "status": status, "count": count, **extra}


def _error_class(message: str) -> str:
    """Group failure messages without keeping their text: strip ids, paths, numbers."""
    text = re.sub(r"[A-Za-z]:\\[^\s]+|/[\w./-]+", "<path>", message or "")
    text = re.sub(r"\b[0-9a-f]{8,}\b|\d+", "#", text)
    return text.strip()[:60] or "unknown"


def run_checks(store: Any, collection_ids: Optional[list[str]], vector_store: Any = None) -> dict:
    """`collection_ids=None` = every collection (platform caller); a list = only these."""
    cfg = get_diag_settings()
    settings = get_settings()
    if collection_ids is not None and not collection_ids:
        return {"available": False, "reason": "No knowledge bases are readable in this scope.", "checks": []}

    where = "" if collection_ids is None else f" AND collection_id IN ({_marks(collection_ids)})"
    args: list = [] if collection_ids is None else list(collection_ids)
    checks: list[dict] = []
    try:
        with store._lock_conn() as conn:           # read-only queries on the metadata DB
            rows = conn.execute(
                f"SELECT status, COUNT(*) AS n FROM documents WHERE 1=1{where} GROUP BY status", args).fetchall()
            by_status = {r["status"]: r["n"] for r in rows}
            total_docs = sum(by_status.values())

            # 1. parsing / ingestion failures
            failed = conn.execute(
                f"SELECT id, error FROM documents WHERE status='failed'{where}", args).fetchall()
            classes = Counter(_error_class(r["error"]) for r in failed)
            checks.append(_check(
                "ingestion_failures", "Documents that failed ingestion or parsing",
                "fail" if failed else "pass", len(failed),
                total_documents=total_docs, failure_rate=round(len(failed) / total_docs, 4) if total_docs else None,
                top_error_classes=[{"class": c, "count": n} for c, n in classes.most_common(5)],
                sample_document_ids=[r["id"] for r in failed[:_MAX_SAMPLES]],
            ))

            # 2. stuck ingestion
            cutoff = time.time() - cfg.stuck_processing_minutes * 60
            stuck = conn.execute(
                f"SELECT id FROM documents WHERE status='processing' AND created_at < ?{where}", [cutoff, *args]).fetchall()
            checks.append(_check(
                "stuck_ingestion", f"Documents still processing after {cfg.stuck_processing_minutes:g} min",
                "warn" if stuck else "pass", len(stuck), sample_document_ids=[r["id"] for r in stuck[:_MAX_SAMPLES]]))

            # 3. ready but empty
            empty_docs = conn.execute(
                f"""SELECT d.id FROM documents d WHERE d.status='ready'{where.replace('collection_id', 'd.collection_id')}
                    AND NOT EXISTS (SELECT 1 FROM document_nodes n WHERE n.document_id = d.id)""", args).fetchall()
            checks.append(_check(
                "ready_without_chunks", "Documents marked ready that have no indexed chunks",
                "fail" if empty_docs else "pass", len(empty_docs), sample_document_ids=[r["id"] for r in empty_docs[:_MAX_SAMPLES]]))

            # 4. empty chunks
            empty_chunks = conn.execute(
                f"""SELECT COUNT(*) AS n FROM document_nodes
                    WHERE node_type IN ('text','table') AND TRIM(COALESCE(text,''))='' AND TRIM(COALESCE(table_markdown,''))=''{where}""",
                args).fetchone()["n"]
            total_nodes = conn.execute(f"SELECT COUNT(*) AS n FROM document_nodes WHERE 1=1{where}", args).fetchone()["n"]
            checks.append(_check(
                "empty_chunks", "Text/table chunks with no content", "fail" if empty_chunks else "pass", empty_chunks,
                total_chunks=total_nodes, share=round(empty_chunks / total_nodes, 4) if total_nodes else None))

            # 5. duplicated chunks inside one document (the chunker's fault; cross-document repeats are
            # legitimate boilerplate or cloned documents and are not counted here)
            dup = conn.execute(
                f"""SELECT document_id, COUNT(*) AS copies FROM document_nodes
                    WHERE node_type='text' AND LENGTH(text) >= ?{where}
                    GROUP BY document_id, text HAVING COUNT(*) > 1""", [_MIN_DUP_CHARS, *args]).fetchall()
            extra = sum(r["copies"] - 1 for r in dup)
            checks.append(_check(
                "duplicate_chunks", f"Identical text chunks (>= {_MIN_DUP_CHARS} chars) repeated inside one document",
                "warn" if dup else "pass", extra, duplicate_groups=len(dup),
                share=round(extra / total_nodes, 4) if total_nodes else None,
                sample_document_ids=sorted({r["document_id"] for r in dup})[:_MAX_SAMPLES]))

            # 6. stale pipeline version
            current_pipeline = str(getattr(settings, "ingestion_pipeline_version", "") or "")
            if current_pipeline:
                stale = conn.execute(
                    f"""SELECT id FROM documents WHERE status='ready' AND COALESCE(pipeline_version,'') <> ?{where}""",
                    [current_pipeline, *args]).fetchall()
                checks.append(_check(
                    "stale_pipeline_version", "Ready documents ingested with a different pipeline version than the current one",
                    "warn" if stale else "pass", len(stale), current_version=current_pipeline,
                    sample_document_ids=[r["id"] for r in stale[:_MAX_SAMPLES]],
                    note="Documents with no recorded version (ingested before versioning) count as stale."))
            else:
                checks.append(_check("stale_pipeline_version", "Pipeline-version drift", "n/a", reason="no ingestion_pipeline_version configured"))

            # 7. stale embedding version (document profiles carry the embedding version they were built with)
            current_emb = str(getattr(settings, "embedding_version", "") or "")
            try:
                if current_emb:
                    stale_emb = conn.execute(
                        f"""SELECT document_id FROM document_profiles WHERE embedding_version <> ?{where}""",
                        [current_emb, *args]).fetchall()
                    checks.append(_check(
                        "stale_embedding_version", "Document profiles built with a different embedding version than the current one",
                        "warn" if stale_emb else "pass", len(stale_emb), current_version=current_emb,
                        sample_document_ids=[r["document_id"] for r in stale_emb[:_MAX_SAMPLES]]))
                else:
                    checks.append(_check("stale_embedding_version", "Embedding-version drift", "n/a", reason="no embedding_version configured"))
            except Exception:  # noqa: BLE001 — older schema without document_profiles
                checks.append(_check("stale_embedding_version", "Embedding-version drift", "n/a", reason="document_profiles table unavailable"))

            # 8. keyword index vs node store (FTS5 must mirror the nodes it indexes)
            try:
                fts_n = conn.execute(f"SELECT COUNT(*) AS n FROM chunks_fts WHERE 1=1{where}", args).fetchone()["n"]
                text_nodes = conn.execute(
                    f"SELECT COUNT(*) AS n FROM document_nodes WHERE node_type IN ('text','table'){where}", args).fetchone()["n"]
                drift = abs(fts_n - text_nodes)
                checks.append(_check(
                    "fts_node_drift", "Keyword (FTS5) index entries vs text/table nodes", "warn" if drift else "pass", drift,
                    fts_entries=fts_n, text_and_table_nodes=text_nodes,
                    note="A difference means BM25 cannot see some chunks (or sees deleted ones); image nodes are not in FTS."))
            except Exception:  # noqa: BLE001
                checks.append(_check("fts_node_drift", "Keyword index drift", "n/a", reason="FTS table unavailable"))
    except Exception:  # noqa: BLE001
        logger.warning("Index health checks failed", exc_info=True)
        return {"available": False, "reason": "The metadata store could not be read.", "checks": checks}

    # 9. vector index vs node store (platform-wide counts only: the vector store has no per-tenant count)
    if collection_ids is None and vector_store is not None:
        try:
            vectors = int(vector_store.count())
            nodes = int(total_nodes)
            drift = abs(vectors - nodes)
            checks.append(_check(
                "vector_node_drift", "Stored vectors vs indexed nodes", "warn" if drift else "pass", drift,
                vectors=vectors, nodes=nodes,
                note="Informational: nodes of types that are not embedded make a small gap normal; a large or growing gap means the vector index is stale."))
        except Exception:  # noqa: BLE001
            checks.append(_check("vector_node_drift", "Vector index drift", "n/a", reason="vector store unavailable"))
    else:
        checks.append(_check("vector_node_drift", "Vector index drift", "n/a",
                             reason="the vector store reports totals only; shown to platform administrators"))

    worst = "fail" if any(c["status"] == "fail" for c in checks) else ("warn" if any(c["status"] == "warn" for c in checks) else "pass")
    return {"available": True, "status": worst, "checks": checks, "generated_at": time.time()}
