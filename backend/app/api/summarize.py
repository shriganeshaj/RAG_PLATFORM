"""
Whole-document summarization endpoint.

Bypasses similarity retrieval (wrong tool for "summarize everything") and the
MCP gate (its QA metrics don't apply to summaries). Loads all chunks of the
selected document and map-reduce summarizes them. Returns the same ChatResponse
shape as /api/chat so the frontend can render it through the existing message UI.
"""
from __future__ import annotations

import dataclasses
import time

from fastapi import APIRouter, Depends, HTTPException, Request

from app import audit
from app.api.deps import (
    get_metadata_store_dep,
    get_observability_service_dep,
    get_summarization_service,
)
from app.auth.authorization import Identity
from app.auth.deps import authorize_collection, get_identity
from app.core.rate_limit import check_quota
from app.auth.rbac import Permission
from app.core.logger import get_logger
from app.guardrails import get_guardrails
from app.guardrails.pipeline import apply_output_guard
from app.db.metadata_store import MetadataStore
from app.models.schemas import ChatResponse, ExecutionMode, SummarizeRequest, new_id
from app.services.observability.observability_service import ObservabilityService
from app.core.config import get_settings
from app.services import cancellation
from app.services.summarization.summary_cache import get_summary_cache
from app.services.ingestion.limits import public_error
from app.services.job_runner import get_job_runner
from app.services.progress import get_progress_tracker
from app.services.summarization.summarization_service import SummarizationService

router = APIRouter(prefix="/api", tags=["summarize"])
logger = get_logger(__name__)


@router.post("/summarize", response_model=ChatResponse)
def summarize(
    request: SummarizeRequest,
    http_request: Request,
    store: MetadataStore = Depends(get_metadata_store_dep),
    summarizer: SummarizationService = Depends(get_summarization_service),
    observability: ObservabilityService = Depends(get_observability_service_dep),
    identity: Identity = Depends(get_identity),
) -> ChatResponse:
    # Existence, tenant and permission in one check (404 for a foreign tenant).
    scope = authorize_collection(
        identity, request.collection_id, Permission.DOCUMENT_READ, store=store,
    )
    check_quota(identity, "summarize")

    audit.record(
        "summary.start", actor=identity, request=http_request, tenant_id=scope.tenant_id,
        target_type="document" if request.document_id else "collection",
        target_id=request.document_id or request.collection_id,
        detail={"collection_id": request.collection_id, "mode": request.mode.value},
    )

    # Scope: a specific document, or the whole collection when document_id omitted.
    if request.document_id:
        document = store.get_document(request.document_id)
        # 404 also for a restricted document the caller holds no grant on: its
        # existence (and filename, echoed below) is not theirs to learn.
        if (
            not document or document.collection_id != request.collection_id
            or not scope.allows_document(document.id)
        ):
            raise HTTPException(status_code=404, detail="Document not found in this collection")
        label = document.filename
    else:
        label = "collection"

    chunks = store.list_all_chunks(
        collection_id=request.collection_id, document_id=request.document_id
    )
    if scope.allowed_document_ids is not None:
        # Whole-collection summary: the model must never be shown (and so can never
        # paraphrase) a document the caller cannot read. Filtered BEFORE the
        # summarizer sees anything, not redacted from its output.
        chunks = [c for c in chunks if c.document_id in scope.allowed_document_ids]
    # The same screen retrieval gets: the summariser reads every passage of the document, so a planted
    # instruction in one of them has a long reach. No chunk cap here (the whole document is the job).
    guardrails = get_guardrails()
    policy = guardrails.policy_for(scope.tenant_id)
    screened = guardrails.screen_context(
        chunks, access=scope, store_=store, policy=dataclasses.replace(policy, max_context_chunks=0),
    )
    if screened.decision.reason.value != "ok":
        guardrails.record(screened.decision, tenant_id=scope.tenant_id, user_id=identity.user_id or "")
    chunks = screened.chunks
    logger.info("Summarize request for %s (%d chunks).", label, len(chunks))

    trace_id = new_id("trace")
    latency: dict[str, float] = {}
    observability.start_trace(
        trace_id=trace_id, query=f"[summarize] {label}",
        collection_id=request.collection_id, document_id=request.document_id,
        mode=ExecutionMode.SYNC, user_id=identity.user_id,
    )

    # This legitimately runs for minutes on a large document, so it publishes
    # live progress under the trace_id either way.
    progress = get_progress_tracker()
    progress.start(
        trace_id, "summarization", label, stage="loading", collection_id=request.collection_id,
        document_id=request.document_id or "", owner_user_id=identity.user_id or "",
    )

    # A fresh summarizer per job: progress reporting is per instance, so jobs
    # sharing one would report into each other's progress bars.
    job_summarizer = _job_summarizer(summarizer)

    if request.mode == ExecutionMode.ASYNC:
        # Return now and finish in the background. A 966-node book is 10-20
        # minutes of LLM calls; holding the connection open that long is what
        # produced net::ERR_EMPTY_RESPONSE in practice, because browsers and
        # proxies abandon the request long before the work completes.
        # The client polls /api/progress/{trace_id} then /api/traces/{trace_id}.
        observability.persist_pending(trace_id)
        get_job_runner().submit(
            _run_summarization, job_summarizer, observability, chunks, trace_id, len(chunks), scope
        )
        return ChatResponse(
            trace_id=trace_id, mode=ExecutionMode.ASYNC, answer="", blocked=False,
            sources=[], metrics=None, mcp_decision=None, latency_ms={},
        )

    t0 = time.time()
    summary = _run_summarization(job_summarizer, observability, chunks, trace_id, len(chunks), scope)
    latency["summarization_ms"] = round((time.time() - t0) * 1000, 2)

    # Summaries skip the MCP gate by design (blocked is always False here).
    return ChatResponse(
        trace_id=trace_id, mode=ExecutionMode.SYNC, answer=summary, blocked=False,
        sources=[], metrics=None, mcp_decision=None, latency_ms=latency,
    )


def _job_summarizer(base: SummarizationService) -> SummarizationService:
    fresh = SummarizationService(settings=base.settings)
    fresh._complete = base._complete
    return fresh


def _run_summarization(
    summarizer: SummarizationService, observability: ObservabilityService,
    chunks, trace_id: str, chunk_count: int, access=None,
) -> str:
    """Do the work and finalize the trace.

    Shared by both modes so the async path cannot drift from the sync one — and
    so the finished summary always lands in the trace store, which is where the
    async client reads it from.
    """
    progress = get_progress_tracker()
    observability.start_span(trace_id, "summarization")
    try:
        summary = summarizer.summarize_hierarchical(chunks, job_id=trace_id)
        cache = get_summary_cache(get_settings().summary_cache_path)
        logger.info(
            "Summary for trace %s finished: %d cache hit(s), %d miss(es) so far this process.",
            trace_id, cache.hits, cache.misses,
        )
    except cancellation.JobCancelled:
        # A stop is a user decision, not a failure: finish the trace as stopped
        # and return normally, so the scheduler does not log it as an error.
        progress.finish(trace_id, "cancelled", "Stopped by user.")
        observability.end_span(
            trace_id, "summarization", data={"chunk_count": chunk_count, "cancelled": True}
        )
        try:
            observability.finalize_trace(
                trace_id, answer="Summary stopped before it finished.", blocked=True
            )
        except KeyError:
            pass
        logger.info("Summarization stopped by user for trace %s", trace_id)
        return ""
    except Exception as exc:
        # What the user (and a manager) can read is a scrubbed message; the full
        # exception, URL and all, is in the server log below.
        reason = public_error(exc)
        progress.finish(trace_id, "failed", reason)
        observability.end_span(
            trace_id, "summarization", data={"chunk_count": chunk_count, "error": reason}
        )
        # Finalize even on failure: an async caller polling the trace must get a
        # terminal answer rather than polling a trace that never completes.
        try:
            observability.finalize_trace(
                trace_id, answer=f"Summarization failed: {reason}", blocked=True
            )
        except KeyError:
            pass
        logger.exception("Summarization failed for trace %s", trace_id)
        raise

    # Secrets, unsafe markup and system-prompt text are removed from the summary before it is stored
    # or returned; personal data in it is grounded in the passages it was written from.
    summary = apply_output_guard(observability, trace_id, "", summary, chunks, access)
    progress.finish(trace_id, "done")
    observability.end_span(
        trace_id, "summarization",
        data={"chunk_count": chunk_count, "summary": summary},
    )
    observability.finalize_trace(trace_id, answer=summary, blocked=False)
    return summary
