"""
Live progress for long-running work.

Polled by the dashboard so ingestion and summarization report which stage they
are on instead of appearing hung. It reads an in-memory dict and returns a
handful of rows, and it is excluded from request telemetry so dashboard polling
does not register as user traffic.

Jobs are attributed to the knowledge base (and document) they work on and to the
user who started them. A caller SEES a job only if they may read that knowledge
base and, for a restricted document, that document - a job's label is a filename
and a collection id, which are exactly what a restriction protects. A caller may
STOP a job only if it is their own or they are a manager/admin. A job with no
attribution is visible to platform administrators only.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_metadata_store_dep
from app.auth.authorization import Identity, can_manage_job
from app.auth.deps import authorize_collection, get_identity, tenant_scope
from app.auth.rbac import Permission
from app.db.metadata_store import MetadataStore
from app.services import cancellation
from app.services.progress import get_progress_tracker

router = APIRouter(prefix="/api", tags=["progress"])


def _may_see(job: dict[str, Any], identity: Identity, store: MetadataStore) -> bool:
    tenant = tenant_scope(identity)
    if tenant is None:
        return True
    collection_id = job.get("collection_id") or ""
    if not collection_id:
        return False
    collection = store.get_collection(collection_id)
    if not collection or (getattr(collection, "tenant_id", None) or "default") != tenant:
        return False
    # The starter always sees their own job, even if their access was narrowed
    # since; everyone else needs read access to what the job is about.
    owner = job.get("owner_user_id") or ""
    if owner and owner == identity.user_id:
        return True
    try:
        scope = authorize_collection(identity, collection_id, Permission.DOCUMENT_READ, store=store)
    except HTTPException:
        return False
    document_id = job.get("document_id") or ""
    return not document_id or scope.allows_document(document_id)


def _public(job: dict[str, Any], identity: Identity) -> dict[str, Any]:
    """What a client is told about a job: no user ids, and `cancellable` only for
    a caller who could actually stop it (so the UI does not offer a button that
    would be refused)."""
    view = {k: v for k, v in job.items() if k not in ("owner_user_id", "owner_instance")}
    view["cancellable"] = bool(job.get("cancellable")) and can_manage_job(
        identity, job.get("owner_user_id"),
    )
    return view


@router.get("/progress")
def list_progress(
    kind: Optional[str] = None,
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> dict[str, Any]:
    """Jobs of the caller's tenant, running first.

    Finished jobs linger for a short while so the UI can show a completed state
    rather than having rows vanish mid-glance.
    """
    jobs = [
        _public(j, identity) for j in get_progress_tracker().snapshot()
        if _may_see(j, identity, store)
    ]
    if kind:
        jobs = [j for j in jobs if j["kind"] == kind]
    return {
        "jobs": jobs,
        "active": sum(1 for j in jobs if j["status"] == "running"),
    }


@router.get("/progress/{job_id}")
def get_progress(
    job_id: str,
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> dict[str, Any]:
    job = get_progress_tracker().get(job_id)
    # 404 for a job the caller may not see: its existence is not theirs to know.
    if job is None or not _may_see(job, identity, store):
        raise HTTPException(status_code=404, detail="No progress for that job")
    return _public(job, identity)


@router.post("/progress/{job_id}/cancel")
def cancel_job(
    job_id: str,
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> dict[str, Any]:
    """Ask a running job to stop at its next checkpoint.

    Returns immediately with the job as it stands. The job finishes as "cancelled"
    once it reaches a checkpoint — which for an LLM call is one call's latency
    away, not instant. Only a caller who may see the job may stop it, and only if
    it is theirs or they are a manager/admin: a viewer who can see a colleague's
    upload on the progress panel must not be able to kill it.
    """
    tracker = get_progress_tracker()
    job = tracker.get(job_id)
    if job is None or not _may_see(job, identity, store):
        raise HTTPException(status_code=404, detail="No progress for that job")
    if not can_manage_job(identity, job.get("owner_user_id")):
        raise HTTPException(status_code=403, detail="Only the person who started this job, or a manager, can stop it.")
    if job["status"] != "running":
        raise HTTPException(status_code=409, detail="That job has already finished.")
    cancellation.request_cancel(job_id)
    return _public(tracker.get(job_id) or job, identity)
