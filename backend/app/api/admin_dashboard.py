"""
Admin dashboard API: the read models and the few actions the dashboard needs
that no other router already offers.

What lives elsewhere and is reused as-is by the frontend:
  user list / create / role / activate  ->  /api/auth/admin/users
  document delete                        ->  DELETE /api/documents/{id}
  ingestion jobs                         ->  /api/progress
  audit trail                            ->  /api/audit
  MCP thresholds                         ->  /api/mcp/thresholds
  platform telemetry                     ->  /api/analytics/*

Scope. Two audiences with different reach:
  tenant admin     everything is confined to their own tenant, in the query.
  platform admin   (super_admin, or the machine token) spans tenants and may read
                   platform-only data: telemetry errors, benchmark reports,
                   configuration.

Every figure is computed from stored data. A section that cannot be measured says
so (`available: false` with a reason) rather than returning a zero that looks like
a measurement.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit
from app.api.deps import (
    get_asset_store_dep, get_ingestion_service, get_metadata_store_dep,
    get_observability_service_dep, get_vector_store_dep,
)
from app.api.metrics import HALLUCINATION_FAITHFULNESS_THRESHOLD
from app.api.scoping import readable_collection_ids
from app.api.upload import upload_file_path
from app.auth.authorization import Identity
from app.auth.deps import (
    authorize_collection, get_db, require_admin, require_platform_admin, tenant_scope,
)
from app.auth.models import User, utcnow
from app.auth.rbac import Permission, Role
from app.auth.service import may_assign
from app.core.config import get_settings
from app.core.logger import get_logger
from app.db.asset_store import AssetStore
from app.db.metadata_store import MetadataStore
from app.db.vector_store import ChromaVectorStore
from app.models.schemas import DocumentStatus, Trace
from app.services.ingestion.ingestion_queue import submit_ingestion
from app.services.ingestion.ingestion_service import IngestionService
from app.services.observability.observability_service import ObservabilityService
from app.services.progress import get_progress_tracker
from app.telemetry import metrics as telemetry_metrics

router = APIRouter(prefix="/api/admin", tags=["admin"])
logger = get_logger(__name__)

#: Pipeline stages in the order a request passes through them; any other span a
#: trace carries is reported after these.
STAGE_ORDER = (
    "spellcheck", "query_classification", "rewrite", "retrieval_planning", "retrieval", "rerank",
    "evidence_assembly", "answer_planning", "generation", "claim_verification", "evaluation",
    "gate", "mcp_gate",
)
#: Summarization jobs are traced like chat but are minutes-long batch work; mixing
#: them in would make every chat percentile meaningless. Counted separately.
SUMMARY_QUERY_PREFIX = "[summarize]"
#: Most traces one dashboard query reads. Percentiles over a capped window are
#: reported with `truncated: true` rather than pretending to cover all of it.
MAX_TRACES = 2000
#: Answers at or above this faithfulness count as well grounded in the overview's
#: evaluation summary; below HALLUCINATION_FAITHFULNESS_THRESHOLD they count as low.
FAITHFULNESS_HIGH = 0.8
TOP_SOURCES = 6
MAX_ERROR_CHARS = 500


# ─── Identity & capabilities ────────────────────────────────────────────────

def _identity(user: Optional[User]) -> Identity:
    """Caller as the authorization layer sees them. The machine token (no user)
    is a platform-wide reader with no tenant of its own."""
    if user is not None:
        return Identity.from_user(user)
    return Identity(
        user_id=None, tenant_id=get_settings().default_tenant_id,
        role=Role.SUPER_ADMIN, is_admin=True,
    )


def _is_platform(identity: Identity) -> bool:
    return tenant_scope(identity) is None


def _unavailable(reason: str) -> dict[str, Any]:
    return {"available": False, "reason": reason}


@router.get("/capabilities")
def capabilities(user: Optional[User] = Depends(require_admin)) -> dict[str, Any]:
    """What the signed-in admin may do, so the UI can hide the rest.

    Presentation only: every action below is re-checked by the endpoint that
    performs it. The assignable roles are computed with the same `may_assign`
    rule the server applies when a role is actually changed.
    """
    identity = _identity(user)
    platform = _is_platform(identity)
    assignable = [
        role.value for role in (Role.USER, Role.VIEWER, Role.MANAGER, Role.ADMIN)
        if may_assign(identity.role, Role.USER, role)
    ]
    return {
        "role": identity.role.value,
        "tenant_id": identity.tenant_id,
        "scope": "platform" if platform else "tenant",
        "can": {
            "manage_users": user is not None,
            "assign_roles": assignable if user is not None else [],
            "create_users_in_other_tenants": platform and user is not None,
            "view_audit": True,
            "view_platform_telemetry": platform,
            "view_benchmarks": platform,
            "view_config": platform,
            "edit_mcp_thresholds": identity.role == Role.SUPER_ADMIN and user is not None,
            "manage_documents": True,
        },
    }


# ─── Trace-derived read models ──────────────────────────────────────────────

def _percentiles(values: list[float]) -> dict[str, Optional[float]]:
    if not values:
        return {"n": 0, "mean": None, "p50": None, "p95": None, "p99": None}
    arr = np.asarray(values, dtype=float)
    return {
        "n": int(arr.size),
        "mean": round(float(arr.mean()), 2),
        "p50": round(float(np.percentile(arr, 50)), 2),
        "p95": round(float(np.percentile(arr, 95)), 2),
        "p99": round(float(np.percentile(arr, 99)), 2),
    }


def _window_traces(
    store: MetadataStore, observability: ObservabilityService, identity: Identity,
    days: int, collection_id: Optional[str] = None,
) -> tuple[list[Trace], bool, int]:
    """Chat traces of the caller's reach inside the window, whether the cap cut
    the window short, and how many summarization jobs were set aside."""
    if collection_id:
        authorize_collection(identity, collection_id, Permission.DOCUMENT_READ, store=store)
        traces = observability.list_traces(limit=MAX_TRACES, collection_id=collection_id)
    else:
        traces = observability.list_traces(
            limit=MAX_TRACES, collection_ids=readable_collection_ids(store, identity),
        )
    cutoff = (utcnow() - timedelta(days=days)).timestamp()
    inside = [t for t in traces if t.created_at >= cutoff]
    truncated = len(traces) >= MAX_TRACES and len(inside) == len(traces)
    chat = [t for t in inside if not t.query.startswith(SUMMARY_QUERY_PREFIX)]
    return chat, truncated, len(inside) - len(chat)


def _stage_latency(traces: list[Trace]) -> dict[str, Any]:
    by_stage: dict[str, list[float]] = defaultdict(list)
    for trace in traces:
        for name, span in trace.spans.items():
            if span.end_ts is not None and span.end_ts >= span.start_ts:
                by_stage[name].append((span.end_ts - span.start_ts) * 1000.0)
    order = [s for s in STAGE_ORDER if s in by_stage] + sorted(set(by_stage) - set(STAGE_ORDER))
    return {name: _percentiles(by_stage[name]) for name in order}


def _quality(traces: list[Trace]) -> dict[str, Any]:
    evaluated = [t for t in traces if t.metrics is not None]
    if not evaluated:
        return {"available": False, "reason": "No answers in this window were evaluated.",
                "answers": len(traces), "evaluated": 0}

    def avg(field: str) -> Optional[float]:
        vals = [getattr(t.metrics, field) for t in evaluated if getattr(t.metrics, field) is not None]
        return round(sum(vals) / len(vals), 4) if vals else None

    total = len(evaluated)
    blocked = sum(1 for t in evaluated if t.blocked is True)
    failed_eval = sum(1 for t in evaluated if t.metrics.evaluation_status != "ok")
    low_faith = sum(1 for t in evaluated if t.metrics.faithfulness < HALLUCINATION_FAITHFULNESS_THRESHOLD)
    return {
        "available": True,
        "answers": len(traces),
        "evaluated": total,
        "context_precision": avg("context_precision"),
        "context_recall": avg("context_recall"),
        "faithfulness": avg("faithfulness"),
        "answer_relevance": avg("answer_relevance"),
        "hit_rate": avg("hit_rate"),
        "mrr": avg("mrr"),
        "ndcg": avg("ndcg"),
        "block_rate": round(blocked / total, 4),
        "faithfulness_buckets": {
            "high": sum(1 for t in evaluated if t.metrics.faithfulness >= FAITHFULNESS_HIGH),
            "medium": total - low_faith - sum(1 for t in evaluated if t.metrics.faithfulness >= FAITHFULNESS_HIGH),
            "low": low_faith,
        },
        "hallucination_rate": round(low_faith / total, 4),
        "evaluation_failure_rate": round(failed_eval / total, 4),
    }


def _daily(traces: list[Trace], days: int) -> list[dict[str, Any]]:
    """One row per UTC day in the window, zero-filled so a chart has no gaps."""
    buckets: dict[str, list[Trace]] = defaultdict(list)
    for trace in traces:
        day = datetime.fromtimestamp(trace.created_at, tz=timezone.utc).date().isoformat()
        buckets[day].append(trace)
    today = utcnow().date()
    out = []
    for offset in range(days - 1, -1, -1):
        day = (today - timedelta(days=offset)).isoformat()
        rows = buckets.get(day, [])
        evaluated = [t for t in rows if t.metrics is not None]
        gen = [
            (t.spans["generation"].end_ts - t.spans["generation"].start_ts) * 1000.0
            for t in rows if "generation" in t.spans and t.spans["generation"].end_ts is not None
        ]
        out.append({
            "date": day,
            "requests": len(rows),
            "blocked": sum(1 for t in rows if t.blocked is True),
            "faithfulness": (
                round(sum(t.metrics.faithfulness for t in evaluated) / len(evaluated), 4)
                if evaluated else None
            ),
            "answer_relevance": (
                round(sum(t.metrics.answer_relevance for t in evaluated) / len(evaluated), 4)
                if evaluated else None
            ),
            "ndcg": (
                round(sum(t.metrics.ndcg for t in evaluated) / len(evaluated), 4)
                if evaluated else None
            ),
            "generation_p95_ms": _percentiles(gen)["p95"],
        })
    return out


# ─── Users, documents, health ───────────────────────────────────────────────

def _user_stats(db: Session, tenant_id: Optional[str]) -> dict[str, Any]:
    conditions = [User.tenant_id == tenant_id] if tenant_id is not None else []
    now = utcnow()

    def count(*extra) -> int:
        return int(db.scalar(select(func.count(User.id)).where(*conditions, *extra)) or 0)

    by_role = dict(
        db.execute(
            select(User.role, func.count(User.id)).where(*conditions).group_by(User.role)
        ).all()
    )
    return {
        "total": count(),
        "active_accounts": count(User.is_active.is_(True)),
        "disabled": count(User.is_active.is_(False)),
        "active_last_24h": count(User.last_active_at >= now - timedelta(hours=24)),
        "active_last_7d": count(User.last_active_at >= now - timedelta(days=7)),
        "by_role": by_role,
    }


def _sources(store: MetadataStore, identity: Identity, tenant: Optional[str]) -> list[dict[str, Any]]:
    """The knowledge bases the caller can read, largest first: where the answers come from."""
    visible = readable_collection_ids(store, identity)
    rows = []
    for collection in store.list_collections(tenant_id=tenant):
        if visible is not None and collection.id not in visible:
            continue
        ready = [d for d in store.list_documents(collection.id) if d.status == DocumentStatus.READY]
        if not ready:
            continue
        rows.append({
            "collection_id": collection.id, "name": collection.name,
            "documents": len(ready), "chunks": store.count_chunks(collection.id),
        })
    rows.sort(key=lambda r: (-r["documents"], r["name"]))
    return rows[:TOP_SOURCES]


def _health(identity: Identity) -> dict[str, Any]:
    """Component reachability only. No versions, hosts, paths or exception text:
    that is reconnaissance material, and this is shown to tenant admins too."""
    components: dict[str, str] = {}
    try:
        from app.db.metadata_store import get_metadata_store

        get_metadata_store().count_documents_by_status()
        components["metadata_db"] = "ok"
    except Exception:  # noqa: BLE001 - health must never raise
        components["metadata_db"] = "down"
    try:
        from app.db.vector_store import get_vector_store

        get_vector_store().count()
        components["vector_store"] = "ok"
    except Exception:  # noqa: BLE001
        components["vector_store"] = "down"
    try:
        from app.db.sql import session_scope

        with session_scope() as session:
            session.execute(select(1))
        components["auth_telemetry_db"] = "ok"
    except Exception:  # noqa: BLE001
        components["auth_telemetry_db"] = "down"
    if getattr(get_settings(), "redis_url", ""):
        from app.core import redis_client

        components["redis"] = "ok" if redis_client.safely(lambda r: r.ping(), default=False) else "unreachable"
    else:
        components["redis"] = "not_configured"
    degraded = [k for k, v in components.items() if v in ("down", "unreachable")]
    return {
        "available": True,
        "status": "degraded" if degraded else "ok",
        "components": components,
        "degraded": degraded,
        "checked_at": utcnow().isoformat(),
    }


def _telemetry_window(days: int) -> tuple[datetime, datetime]:
    end = utcnow()
    return end - timedelta(days=days), end


@router.get("/overview")
def overview(
    days: int = Query(default=7, ge=1, le=90),
    db: Session = Depends(get_db),
    store: MetadataStore = Depends(get_metadata_store_dep),
    observability: ObservabilityService = Depends(get_observability_service_dep),
    user: Optional[User] = Depends(require_admin),
) -> dict[str, Any]:
    identity = _identity(user)
    tenant = tenant_scope(identity)
    traces, truncated, summaries = _window_traces(store, observability, identity, days)

    status_counts = store.count_documents_by_status(tenant_id=tenant)
    total_docs = sum(status_counts.values())
    failed_docs = status_counts.get("failed", 0)
    jobs = get_progress_tracker().snapshot()
    scoped_jobs = [
        j for j in jobs
        if tenant is None or (
            j.get("collection_id") and (store.get_collection(j["collection_id"]) is not None)
            and (store.get_collection(j["collection_id"]).tenant_id == tenant)
        )
    ]

    out: dict[str, Any] = {
        "scope": "platform" if tenant is None else "tenant",
        "tenant_id": None if tenant is None else tenant,
        "window_days": days,
        "generated_at": utcnow().isoformat(),
        "users": _user_stats(db, tenant),
        "documents": {
            "total": total_docs,
            "indexed": status_counts.get("ready", 0),
            "processing": status_counts.get("processing", 0),
            "failed": failed_docs,
            "failure_rate": round(failed_docs / total_docs, 4) if total_docs else None,
            "running_jobs": sum(1 for j in scoped_jobs if j["status"] == "running"),
        },
        "chat": {
            "requests": len(traces),
            "blocked": sum(1 for t in traces if t.blocked is True),
            "source": "traces",
            "summaries": summaries,
            "truncated": truncated,
            "daily": _daily(traces, days),
        },
        "latency": {
            "available": bool(traces),
            "reason": None if traces else "No requests in this window.",
            "stages": _stage_latency(traces),
            "samples": len(traces),
            "truncated": truncated,
        },
        "quality": _quality(traces),
        "sources": _sources(store, identity, tenant),
        "health": _health(identity),
    }

    if tenant is None:
        start, end = _telemetry_window(days)
        try:
            out["platform"] = {
                "available": True,
                "requests": telemetry_metrics.request_totals(db, start, end),
                "errors": telemetry_metrics.recent_errors(db, start, end, limit=8),
            }
        except Exception:  # noqa: BLE001 - one broken section must not blank the page
            logger.warning("Platform telemetry unavailable for the admin overview", exc_info=True)
            out["platform"] = _unavailable("Telemetry could not be read.")
    else:
        out["platform"] = _unavailable("Platform-wide telemetry and error logs are visible to platform administrators only.")
    return out


@router.get("/observability")
def observability_view(
    days: int = Query(default=7, ge=1, le=90),
    collection_id: Optional[str] = None,
    db: Session = Depends(get_db),
    store: MetadataStore = Depends(get_metadata_store_dep),
    observability: ObservabilityService = Depends(get_observability_service_dep),
    user: Optional[User] = Depends(require_admin),
) -> dict[str, Any]:
    """Stage latency, answer quality and failure rates for the caller's reach,
    optionally for one knowledge base. Platform admins also get grounding and
    citation figures and endpoint-level errors from telemetry."""
    identity = _identity(user)
    traces, truncated, summaries = _window_traces(store, observability, identity, days, collection_id)
    settings = get_settings()
    out: dict[str, Any] = {
        "window_days": days,
        "collection_id": collection_id,
        "samples": len(traces),
        "summaries": summaries,
        "truncated": truncated,
        "stages": _stage_latency(traces),
        "quality": _quality(traces),
        "daily": _daily(traces, days),
        "langfuse": {"enabled": bool(getattr(settings, "langfuse_enabled", False))},
        "evaluation_backend": getattr(settings, "evaluation_backend", "inhouse"),
    }
    if _is_platform(identity):
        start, end = _telemetry_window(days)
        try:
            out["grounding"] = {"available": True, **telemetry_metrics.grounding_totals(db, start, end)}
            out["errors"] = {
                "available": True,
                "totals": telemetry_metrics.error_totals(db, start, end),
                "top": telemetry_metrics.top_errors(db, start, end, limit=10),
                "recent": telemetry_metrics.recent_errors(db, start, end, limit=25),
            }
        except Exception:  # noqa: BLE001
            logger.warning("Platform telemetry unavailable for observability", exc_info=True)
            out["grounding"] = _unavailable("Telemetry could not be read.")
            out["errors"] = _unavailable("Telemetry could not be read.")
    else:
        reason = "Grounding, citation and error telemetry are platform-wide and visible to platform administrators only."
        out["grounding"] = _unavailable(reason)
        out["errors"] = _unavailable(reason)
    return out


# ─── Documents ──────────────────────────────────────────────────────────────

def _document_row(doc, collection_name: str, jobs: dict[str, dict]) -> dict[str, Any]:
    job = jobs.get(doc.id)
    error = (doc.error or "")[:MAX_ERROR_CHARS] or None
    return {
        "id": doc.id,
        "filename": doc.filename,
        "collection_id": doc.collection_id,
        "collection_name": collection_name,
        "status": doc.status.value,
        "error": error,
        "page_count": doc.page_count,
        "chunk_count": doc.chunk_count,
        "text_count": doc.text_count,
        "table_count": doc.table_count,
        "image_count": doc.image_count,
        "entity_count": doc.entity_count,
        "created_at": doc.created_at,
        "pipeline_version": doc.pipeline_version or None,
        "content_hash": doc.content_hash[:12] if doc.content_hash else None,
        "cloned_from": doc.cloned_from,
        "tenant_id": doc.tenant_id,
        "job": (
            {"stage": job["stage"], "percent": job.get("percent"), "status": job["status"],
             "updated_at": job.get("updated_at")}
            if job else None
        ),
        # Re-running needs the original upload; it is purged after the retention
        # window, and then there is nothing to re-index from.
        "can_reindex": (
            doc.status != DocumentStatus.PROCESSING
            and upload_file_path(doc.id, doc.filename).is_file()
        ),
    }


@router.get("/documents")
def list_documents(
    collection_id: Optional[str] = None,
    status: Optional[str] = Query(default=None, pattern="^(processing|ready|failed)$"),
    q: Optional[str] = Query(default=None, max_length=100),
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    store: MetadataStore = Depends(get_metadata_store_dep),
    user: Optional[User] = Depends(require_admin),
) -> dict[str, Any]:
    """Documents the caller may read, with ingestion state, errors and the
    pipeline version that produced the index."""
    identity = _identity(user)
    if collection_id:
        authorize_collection(identity, collection_id, Permission.KNOWLEDGE_BASE_READ, store=store)
        scope: Optional[list[str]] = [collection_id]
    else:
        scope = readable_collection_ids(store, identity, Permission.KNOWLEDGE_BASE_READ)
    rows, total = store.search_documents(scope, status, q, limit, offset)
    jobs = {j["job_id"]: j for j in get_progress_tracker().snapshot()}
    return {
        "documents": [_document_row(d, name, jobs) for d, name in rows],
        "total": total, "limit": limit, "offset": offset,
        "collections": [
            {"id": c.id, "name": c.name}
            for c in store.list_collections(tenant_id=tenant_scope(identity))
            if scope is None or c.id in scope
        ],
    }


@router.post("/documents/{document_id}/reindex", status_code=202)
def reindex_document(
    document_id: str,
    request: Request,
    store: MetadataStore = Depends(get_metadata_store_dep),
    vector_store: ChromaVectorStore = Depends(get_vector_store_dep),
    assets: AssetStore = Depends(get_asset_store_dep),
    ingestion: IngestionService = Depends(get_ingestion_service),
    user: Optional[User] = Depends(require_admin),
) -> dict[str, Any]:
    """Re-run ingestion for a document from its stored upload: the retry for a
    failed one, and a re-index for a ready one.

    Needs a signed-in admin (an action on content is attributable) and the
    original file; without it there is nothing to rebuild from and the request is
    refused rather than leaving the document emptied.
    """
    if user is None:
        raise HTTPException(status_code=401, detail="A signed-in administrator is required.")
    identity = _identity(user)
    document = store.get_document(document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found")
    # Tenant + permission in one check; a foreign tenant's document is a 404.
    authorize_collection(identity, document.collection_id, Permission.DOCUMENT_UPDATE, store=store)
    if document.status == DocumentStatus.PROCESSING:
        raise HTTPException(status_code=409, detail="This document is already being processed.")
    path = upload_file_path(document.id, document.filename)
    if not path.is_file():
        raise HTTPException(
            status_code=409,
            detail="The original upload is no longer stored, so the document cannot be re-indexed. "
                   "Upload it again.",
        )

    # Clear the previous index first so new chunks (fresh ids) cannot sit beside
    # orphans of the old ones; the same order scripts/reingest_multimodal.py uses.
    store.clear_document_content(document.id)
    vector_store.delete_document(document.id)
    assets.delete_document(document.id)
    store.update_document_status(document.id, DocumentStatus.PROCESSING)
    get_progress_tracker().start(
        document.id, "ingestion", document.filename, stage="queued",
        collection_id=document.collection_id,
    )
    submit_ingestion(ingestion.ingest, str(path), document.filename, document.id, document.collection_id)
    audit.record(
        "document.reindex", actor=user, request=request, tenant_id=document.tenant_id,
        target_type="document", target_id=document.id,
        detail={"collection_id": document.collection_id, "previous_status": document.status.value},
    )
    return {"document_id": document.id, "status": DocumentStatus.PROCESSING.value}


# ─── Evaluation reports (platform) ──────────────────────────────────────────

_REPORT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}\.json$")
_SUMMARY_KEYS = (
    "n", "answer_fact_recall", "cand_recall", "cand_mrr", "cand_ndcg", "rerank_mrr",
    "rerank_ndcg", "context_recall", "context_precision", "citation_precision",
    "citation_recall", "judge_faithfulness", "judge_answer_relevance", "answer_accuracy",
    "hallucinated_answer_rate", "false_abstention_rate", "abstention_accuracy",
    "must_not_claim_violations", "invalid_citation_markers", "claim_support_rate",
)


def _report_dir() -> Path:
    configured = getattr(get_settings(), "benchmark_report_dir", "") or ""
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[2] / "benchmarks" / "quality" / "results"


def _load_report(path: Path) -> Optional[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("overall"), dict) else None


def _report_summary(path: Path, data: dict[str, Any]) -> dict[str, Any]:
    overall = data["overall"]
    return {
        "name": path.name,
        "label": str(data.get("label") or path.stem)[:80],
        "profile": data.get("profile"),
        "finished_at": data.get("finished_at"),
        "elapsed_s": data.get("elapsed_s"),
        "questions": overall.get("n"),
        "errors": data.get("n_errors"),
        "overall": {k: overall.get(k) for k in _SUMMARY_KEYS if k in overall},
    }


@router.get("/evaluations")
def list_evaluations(
    limit: int = Query(default=25, ge=1, le=100),
    _admin=Depends(require_platform_admin),
) -> dict[str, Any]:
    """Benchmark runs written by scripts/run_quality_eval.py, newest first.
    These ran against the benchmark corpus, not any tenant's data, hence
    platform-only."""
    directory = _report_dir()
    if not directory.is_dir():
        return {"available": False, "reason": "No evaluation reports have been produced yet.", "reports": []}
    files = sorted(
        (p for p in directory.glob("*.json") if _REPORT_NAME.match(p.name)),
        key=lambda p: p.stat().st_mtime, reverse=True,
    )
    reports = []
    for path in files:
        data = _load_report(path)
        if data is not None:
            reports.append(_report_summary(path, data))
        if len(reports) >= limit:
            break
    if not reports:
        return {"available": False, "reason": "No evaluation reports have been produced yet.", "reports": []}
    return {"available": True, "reports": reports}


@router.get("/evaluations/{name}")
def get_evaluation(name: str, _admin=Depends(require_platform_admin)) -> dict[str, Any]:
    """One report's aggregates. Per-question rows, the server environment and
    anything else a run recorded are deliberately left out."""
    if not _REPORT_NAME.match(name):
        raise HTTPException(status_code=404, detail="Report not found")
    directory = _report_dir().resolve()
    path = (directory / name).resolve()
    if path.parent != directory or not path.is_file():
        raise HTTPException(status_code=404, detail="Report not found")
    data = _load_report(path)
    if data is None:
        raise HTTPException(status_code=404, detail="Report not found")
    return {
        **_report_summary(path, data),
        "overall_full": data["overall"],
        "by_category": data.get("by_category", {}),
        "latency": data.get("latency", {}),
        "versions": data.get("versions", {}),
        "k": data.get("k"),
    }


# ─── Configuration (platform, read-only) ────────────────────────────────────

#: The only settings this screen ever shows. An allow-list, not a deny-list: a
#: setting added tomorrow stays hidden until someone decides it is safe to show.
_CONFIG_VIEW: dict[str, tuple[str, ...]] = {
    "Deployment": ("app_env", "auth_enabled", "rbac_enabled", "default_tenant_id", "default_user_role"),
    "Sessions": ("jwt_expire_minutes", "password_min_length"),
    "Retrieval": ("top_k", "retrieval_strategy", "vector_index_partitioned", "duplicate_detection_enabled"),
    "Generation": ("llm_model", "embedding_model", "evaluation_backend", "claim_verification_enabled"),
    "Observability": ("langfuse_enabled", "telemetry_enabled", "telemetry_retention_days", "audit_enabled"),
    "Limits": ("rate_limit_enabled", "rate_limit_per_minute", "max_upload_mb"),
}
#: Reported as set / not set, never with a value.
_SECRET_PRESENCE = ("jwt_secret", "analytics_admin_token", "llm_api_key", "langfuse_secret_key", "redis_url")


@router.get("/config")
def configuration(_admin=Depends(require_platform_admin)) -> dict[str, Any]:
    settings = get_settings()
    groups = []
    for title, keys in _CONFIG_VIEW.items():
        items = []
        for key in keys:
            if not hasattr(settings, key):
                continue
            value = getattr(settings, key)
            if hasattr(value, "value"):
                value = value.value
            if isinstance(value, (bool, int, float, str)) or value is None:
                items.append({"key": key, "value": value})
        if items:
            groups.append({"title": title, "items": items})
    return {
        "editable": ["mcp_thresholds"],
        "groups": groups,
        "secrets": [
            {"key": key, "configured": bool(getattr(settings, key, ""))}
            for key in _SECRET_PRESENCE if hasattr(settings, key)
        ],
        "note": "Settings are read from the environment at startup. Only the MCP gate "
                "thresholds can be changed at runtime.",
    }
