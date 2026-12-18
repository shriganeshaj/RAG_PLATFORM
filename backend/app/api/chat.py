"""
The main orchestration endpoint. This is the only place that wires
retrieval, generation, evaluation, MCP, and observability together — every
module it calls is otherwise independent and swappable (see
docs/ARCHITECTURE.md §3).

Two entry points share the same pipeline:
  POST /api/chat         — the original JSON contract, unchanged
  POST /api/chat/stream  — SSE token streaming, for time-to-first-token

They intentionally diverge on ONE thing: streaming reveals tokens as the model
produces them, so the MCP faithfulness gate can no longer prevent a low-quality
answer from reaching the user before it is evaluated — it can only flag it
afterwards. `/api/chat/stream` therefore always behaves like today's ASYNC
mode (answer now, verdict later), regardless of `request.mode`, and reuses
`_evaluate_decide_and_finalize` — the SAME function ASYNC mode already
schedules as a background task — so post-processing cannot silently diverge
between the two endpoints.
"""
from __future__ import annotations

import functools
import inspect
import json
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from typing import Iterator, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from app import audit
from app.core.logger import get_logger

from app.api.deps import (
    get_answer_planner_service,
    get_answer_repairer_service,
    get_citation_aligner_service,
    get_claim_extractor_service,
    get_claim_verifier_service,
    get_evaluation_service,
    get_evidence_assembler_service,
    get_generation_service,
    get_mcp_service_dep,
    get_metadata_store_dep,
    get_multi_hop_planner_service,
    get_observability_service_dep,
    get_query_rewriter_service,
    get_reranker_service,
    get_retrieval_planner_service,
    get_retrieval_service,
    get_spell_corrector_service,
    get_workflow_service_dep,
)
from app.auth.authorization import Identity, can_manage_job
from app.auth.deps import authorize_collection, get_identity
from app.core.rate_limit import check_quota
from app.guardrails import Action, Reason, get_guardrails
from app.guardrails.output_guard import known_secret_values
from app.guardrails.pipeline import apply_output_guard, guard_followups
from app.services.workflow.workflow_service import MAX_REPAIR_PASSES
from app.guardrails.streaming import StreamGuard
from app.services.ingestion.limits import public_error
from app.auth.rbac import Permission
from app.core.config import get_settings
from app.core.llm_client import current_chat_model
from app.core.tokens import count_tokens
from app.db.metadata_store import MetadataStore
from app.models.schemas import (
    AnswerPlan,
    ChatRequest,
    ChatResponse,
    EvidenceItem,
    ExecutionMode,
    GroundingInfo,
    RetrievalStrategy,
    new_id,
)
from app.services.claims.answer_repairer import AnswerRepairer
from app.services.claims.citation_aligner import CitationAligner
from app.services.claims.claim_extractor import ClaimExtractor
from app.services.claims.claim_verifier import ClaimVerifier
from app.services.claims.pipeline import run_claim_verification_pipeline
from app.services.claims.citations import validate_and_repair
from app.services.claims.validation import ABSTAIN_REASON, abstained
from app.services.evaluation.evaluation_service import EvaluationService
from app.services.evidence.evidence_assembler import EvidenceAssembler
from app.services.evidence.manifest import INSUFFICIENT_REASON, build_manifest
from app.services.generation.generation_service import GenerationService
from app.services.mcp.mcp_service import FALLBACK_MESSAGE, MCPService
from app.services.observability.observability_service import ObservabilityService
from app.services.planning.answer_planner import AnswerPlanner
from app.services.planning.retrieval_planner import MultiHopPlanner, RetrievalPlanner
from app.services.query_rewriting.rewriter_service import LLMQueryRewriter
from app.services.query_rewriting.spellcheck_service import SpellCorrector
from app.services.reranking.coverage_rerank import rerank_with_coverage
from app.services.reranking.reranker_service import LLMReranker
from app.services.routing.summary_router import find_summary
from app.services.response import followups_async
from app.services.response.answer_record import build_answer_record
from app.services.response.enrichment import (
    NO_ANSWER_MESSAGE,
    NO_ANSWER_REASON,
    generate_followups,
    reranker_scored,
    retrieval_top_score,
    should_abstain,
)
from app.services.retrieval.candidate_filter import filter_candidates
from app.services.retrieval.planned_retrieval import run_planned_retrieval
from app.services.retrieval.query_classifier import get_query_classifier
from app.services.retrieval.retrieval_service import RetrievalService, run_retrieval
from app.services.workflow.state import WorkflowState
from app.services import cancellation
from app.services.workflow.workflow_service import WorkflowService
from app.core.llm_ledger import get_ledger, llm_scope, submit_in_context
from app.core.token_allocator import required_chunk_ids
from app.telemetry import EventType, set_trace_id, track_event, track_usage

router = APIRouter(prefix="/api", tags=["chat"])
logger = get_logger(__name__)


def _modality_counts(chunks) -> dict[str, int]:
    """Per-modality tally of a context set, recorded on every span so a trace
    shows at a glance whether a figure or a table actually reached the model."""
    counts: dict[str, int] = {}
    for chunk in chunks:
        key = chunk.node_type.value
        counts[key] = counts.get(key, 0) + 1
    graph_added = sum(1 for c in chunks if c.retrieved_via == "graph")
    if graph_added:
        counts["from_graph"] = graph_added
    return counts


def _chat_event(event_type: EventType, data: dict) -> None:
    """Emit a chat-pipeline event to the central tracker.

    Every payload here is small, numeric and non-textual by design (§8, §9):
    counts, flags, latencies, a model name. The prompt, the retrieved documents
    and the completion are already in Langfuse in full, correlated by the same
    trace_id — copying them into the analytics database would double the storage
    and guarantee the two eventually disagree.
    """
    track_event(event_type, data)


def _track_generation_usage(
    prompt_sent: str, answer: str, latency_ms: Optional[float],
    generation: GenerationService, settings, trace_id: Optional[str] = None,
) -> None:
    """Record one generation call's estimated token counts for the usage
    dashboard. Counts are estimated via the same cl100k_base tokenizer already
    used for context-budget estimation elsewhere in this service — see
    TelemetryUsage's docstring for why. Never raises: a usage-tracking miss
    must not affect the answer already produced (`track_usage` itself is
    failure-isolated, but counting tokens and reading `settings` happen
    outside it, so the whole thing is wrapped here too).

    `trace_id` is passed explicitly rather than left to track_usage's ambient-
    context default: the streaming endpoint's generator body runs in
    Starlette's threadpool, where the `set_trace_id()` contextvar set in the
    enclosing async view does not reliably propagate (verified live — the
    ambient default silently came back None there while request_id/user_id,
    bound earlier by TelemetryMiddleware, still worked). Every call site here
    already has trace_id as a plain local variable, so there is no reason to
    depend on a contextvar that one specific caller can't reach.
    """
    try:
        compression = getattr(generation, "last_compression", None)
        track_usage(
            model=current_chat_model(settings),
            input_tokens=count_tokens(prompt_sent or ""),
            output_tokens=count_tokens(answer or ""),
            latency_ms=latency_ms or 0.0,
            compression_ratio=compression.ratio if compression else None,
            tokens_saved=(
                max(0, compression.tokens_before - compression.tokens_after) if compression else None
            ),
            trace_id=trace_id,
        )
    except Exception:  # noqa: BLE001 — usage tracking must never break the chat response
        logger.debug("Usage tracking failed for this generation call.", exc_info=True)


def _authorize(request: ChatRequest, store: MetadataStore, identity):
    """Resolve the caller's scope over the requested collection.

    Runs BEFORE anything is retrieved, and replaces the previous bare
    `store.get_collection(...)` existence check — an existence check answers
    "is there such a collection?", which is a different and much weaker
    question than "may this caller read it?". A missing collection and an
    unauthorized one both surface as 404 (see AuthorizationService.authorize)
    so the API cannot be used to enumerate another tenant's knowledge bases.
    """
    scope = authorize_collection(
        identity, request.collection_id, Permission.KNOWLEDGE_BASE_READ, store=store,
    )
    if not scope.allows(Permission.DOCUMENT_READ):
        raise HTTPException(status_code=403, detail="Missing permission document:read.")
    if request.document_id:
        # A document id is client input like any other: it must be a document OF
        # THIS collection that the caller may read. Retrieval is partitioned per
        # collection so a foreign id would only come back empty, but a restricted
        # document in the SAME collection is a real target, and the cache, the
        # summary shortcut and the trace should never be keyed on a lie.
        # 404 for all three reasons, so the answer reveals nothing.
        get_document = getattr(store, "get_document", None)
        if get_document is not None:
            document = get_document(request.document_id)
            if document is None or document.collection_id != request.collection_id:
                raise HTTPException(status_code=404, detail="Document not found in this collection")
        if not scope.allows_document(request.document_id):
            raise HTTPException(status_code=404, detail="Document not found in this collection")
    check_quota(identity, "chat")
    return scope


_INPUT_REFUSALS = {
    Reason.QUERY_TOO_LONG: "Your question is too long. Please shorten it and try again.",
    Reason.QUERY_TOO_MANY_TOKENS: "Your question is too long. Please shorten it and try again.",
    Reason.QUERY_EMPTY_AFTER_NORMALISATION: "Your question has no readable text.",
    Reason.QUERY_CONTROL_CHARACTERS: "Your question contains characters that can't be processed.",
    Reason.INJECTION_REJECTED: (
        "This request can't be processed because it appears to be trying to override the "
        "assistant's instructions. Rephrase it as a question about your documents."
    ),
}


def _guard_input(request: ChatRequest, identity, access, trace_id: str, observability: ObservabilityService):
    """Input guardrail (app/guardrails): size and token limits, normalisation, and prompt-injection
    scoring. Runs after authorization and before anything is retrieved or sent to a model.

    A hard limit (or a tenant policy that refuses high-confidence injection) ends the request with
    a 4xx and a finished trace. A suspected injection that policy only FLAGS continues: the pipeline
    treats every user and document string as data whatever this score says, so detection is a
    signal for review, never the thing that keeps anyone out of anyone's data."""
    guardrails = get_guardrails()
    tenant = getattr(access, "tenant_id", None)
    observability.start_span(trace_id, "guardrail_input")
    result = guardrails.check_input(request.query, tenant_id=tenant)
    decision = result.decision
    observability.end_span(trace_id, "guardrail_input", data={
        "action": decision.action.value, "reason": decision.reason.value, "stage": decision.stage.value,
        "policy_version": decision.policy_version, "latency_ms": round(decision.latency_ms, 2),
        **{k: v for k, v in decision.details.items() if isinstance(v, (int, float, bool, list))},
    })
    guardrails.record(decision, tenant_id=tenant or "", user_id=getattr(identity, "user_id", "") or "", trace_id=trace_id)
    if decision.blocks:
        outage = decision.action is Action.ERROR
        message = (
            "Safety checks are temporarily unavailable. Please try again."
            if outage else _INPUT_REFUSALS.get(decision.reason, "This request can't be processed.")
        )
        try:
            observability.finalize_trace(trace_id, answer=message, blocked=True)
        except KeyError:
            pass
        _chat_event(EventType.CHAT_FAILED, {"stage": "guardrail_input", "reason": decision.reason.value})
        raise HTTPException(
            status_code=503 if outage else 422, detail=message,
            headers={"X-Guardrail-Reason": decision.reason.value},
        )
    return result


def _guard_output(
    trace_id: str, request: ChatRequest, answer: str, chunks, access, observability: ObservabilityService,
    latency: dict,
) -> str:
    """Output guardrail (secrets, ungrounded personal data, system-prompt leakage, unsafe markup).
    Shared with the LangGraph backend through app.guardrails.pipeline. Returns the text to show."""
    return apply_output_guard(observability, trace_id, request.query, answer, chunks, access, latency)


def _classify_query(trace_id: str, query: str, settings, observability, latency: dict):
    """Deterministic query classification (§9) — the gate in front of every
    optional LLM stage.

    Returns the classification, or None when QUERY_CLASSIFICATION_ENABLED is
    off (in which case every downstream stage falls back to its configured
    default, exactly as before this stage existed).
    """
    if not getattr(settings, "query_classification_enabled", False):
        return None
    t0 = time.time()
    observability.start_span(trace_id, "query_classification")
    classification = get_query_classifier().classify(query)
    latency["query_classification_ms"] = round((time.time() - t0) * 1000, 3)
    observability.end_span(trace_id, "query_classification", data=classification.telemetry())
    return classification


def _plan_retrieval(
    trace_id: str, search_query: str, settings, observability: ObservabilityService,
    retrieval_planner: RetrievalPlanner, latency: dict, classification=None,
):
    """Shared by chat() and _stream_pipeline(). Classifies the query BEFORE
    retrieval when RETRIEVAL_ROUTING_ENABLED (Phase 2 §2-6) — returns None
    when the flag is off, which run_planned_retrieval() treats identically
    to "no plan" (falls straight through to the pre-existing single
    run_retrieval() call).

    When the deterministic classifier has already settled the routing question
    (a fact lookup, a summary, a comparison whose subjects it could extract),
    its plan is used and the LLM planner is SKIPPED — that call is a full
    generation round-trip, and paying it to rediscover "this is a fact lookup"
    is exactly the unnecessary critical-path LLM call §11 rules out. The LLM
    planner still runs for the cases only it can settle: multi-hop, genuinely
    complex questions, and comparisons whose subjects could not be extracted.
    """
    routing_enabled = getattr(settings, "retrieval_routing_enabled", False)
    if not routing_enabled and (
        classification is None or not getattr(settings, "deterministic_planning_enabled", False)
    ):
        return None

    classifier = get_query_classifier()
    # With the LLM planner off (RETRIEVAL_ROUTING_ENABLED=false) the deterministic
    # plan is still used: it costs no model call, and it is what turns "compare
    # A, B and C" into three searches and "the 2024 sheet" into the right document.
    if classification is not None and (not routing_enabled or not classifier.needs_llm_plan(classification)):
        retrieval_plan = classification.to_plan()
        latency["retrieval_planning_ms"] = 0.0
        observability.start_span(trace_id, "retrieval_planning")
        observability.end_span(
            trace_id, "retrieval_planning",
            data={
                "task_type": retrieval_plan.task_type.value,
                "retrieval_strategy": retrieval_plan.retrieval_strategy.value,
                "comparison_entities": retrieval_plan.comparison_entities,
                "requires_multi_hop": retrieval_plan.requires_multi_hop,
                "requires_calculation": retrieval_plan.requires_calculation,
                "planner": "deterministic",
                "query_class": classification.query_class.value,
            },
        )
        return retrieval_plan

    observability.start_span(trace_id, "retrieval_planning")
    t0 = time.time()
    retrieval_plan = retrieval_planner.plan(search_query)
    latency["retrieval_planning_ms"] = round((time.time() - t0) * 1000, 2)
    observability.end_span(
        trace_id, "retrieval_planning",
        data={
            "task_type": retrieval_plan.task_type.value,
            "retrieval_strategy": retrieval_plan.retrieval_strategy.value,
            "comparison_entities": retrieval_plan.comparison_entities,
            "requires_multi_hop": retrieval_plan.requires_multi_hop,
            "requires_calculation": retrieval_plan.requires_calculation,
            "planner": "llm",
        },
    )
    return retrieval_plan


def _should_rewrite(settings, request: ChatRequest, classification) -> bool:
    """Whether to pay for LLM query rewriting on this request.

    An explicit per-request override always wins. Otherwise the classifier
    decides: a simple fact lookup keeps the fast path, a complex or ambiguous
    question is worth the round-trip (§11).
    """
    if request.rewrite is not None:
        return request.rewrite
    if not settings.query_rewriting_enabled:
        return False
    if classification is None:
        return True
    return get_query_classifier().needs_query_rewrite(classification)


def _retrieve(
    trace_id: str, request: ChatRequest, search_query: str, settings, observability,
    retrieval, retrieval_planner, multi_hop_planner, retrieval_plan,
    retrieve_k: int, strategy, access, latency: dict,
):
    """Retrieval + its trace span, shared by chat() and _stream_pipeline().

    Extracted so the two orchestrators cannot drift: before this, each built
    the identical span payload by hand, and every new retrieval field had to be
    added to both or silently go missing from one.
    """
    observability.start_span(trace_id, "retrieval")
    t0 = time.time()
    planned = run_planned_retrieval(
        retrieval, retrieval_plan=retrieval_plan, multi_hop_planner=multi_hop_planner,
        query=search_query, collection_id=request.collection_id,
        top_k=retrieve_k, document_id=request.document_id, strategy=strategy,
        modalities=request.modalities, expand_graph=request.expand_graph,
        expand_entities=request.expand_entities, access=access,
    )
    result = planned.result
    chunks = result.chunks
    latency["retrieval_ms"] = round((time.time() - t0) * 1000, 2)
    # Per-stage retrieval latency (§28): embedding, vector, BM25, fusion,
    # expansion and dedup each reported separately, so a slow retrieval can be
    # attributed instead of guessed at.
    for stage, value in (result.timings or {}).items():
        latency[f"retrieval_{stage}_ms"] = round(value, 2)

    span_data = {
        "strategy": strategy.value,
        "top_k": retrieve_k,
        "embedding_version": settings.embedding_version,
        "retrieval_version": getattr(settings, "retrieval_version", None),
        "filters": {
            "collection_id": request.collection_id,
            "document_id": request.document_id,
            "modalities": [m.value for m in (request.modalities or [])] or None,
        },
        "chunk_count": len(chunks),
        "chunk_ids": [c.chunk_id for c in chunks],
        "scores": [round(c.score, 6) for c in chunks],
        "modality_counts": _modality_counts(chunks),
        # Phase 2 §5: hop_number/query_used/evidence_retrieved per retrieval
        # pass — empty unless retrieval_routing_enabled routed to dual_entity
        # or multi_hop.
        "hops": planned.hops,
        "query_intent": (
            {
                "preferred_modalities": [m.value for m in result.intent.preferred_modalities],
                "reason": result.intent.reason,
            }
            if result.intent and result.intent.has_preference else None
        ),
        "graph_expansion": result.expansion or None,
        # The decomposition used, the documents the question named, the call
        # budget spent and how coverage came out (empty for a plain question).
        "planning": planned.telemetry() if hasattr(planned, "telemetry") else None,
    }
    span_data.update(result.telemetry())
    if access is not None:
        span_data["authorization"] = access.telemetry()
    observability.end_span(trace_id, "retrieval", data=span_data)

    # Aggregate retrieval telemetry (§8): counts and latency, never the chunks.
    _chat_event(EventType.SEARCH_PERFORMED, {
        "strategy": strategy.value,
        "retrieved_count": len(chunks),
        "retrieval_ms": latency.get("retrieval_ms"),
        "retrieval_success": bool(chunks),
        "graph_expanded": len(result.expansion or []),
        "modalities": _modality_counts(chunks),
        "cache_hit": result.cache_hit,
        "fallbacks": result.fallbacks,
    })
    return planned, chunks


def _rerank(
    trace_id: str, search_query: str, chunks, reranker, top_k: int, observability,
    latency: dict,
):
    """Reranking + its trace span, shared by both orchestrators.

    Reports the reranker's own stats (candidates in, candidates scored, final
    count, its measured latency, cache hit, timeouts) rather than only the
    wall-clock around the call — §12 requires the reranker to be independently
    measurable, and "how long did it take" without "over how many candidates"
    cannot be acted on.
    """
    pre_rerank_ids = [c.chunk_id for c in chunks]
    observability.start_span(trace_id, "rerank")
    t0 = time.time()
    reranked, coverage = rerank_with_coverage(reranker, search_query, chunks, top_k)
    latency["rerank_ms"] = round((time.time() - t0) * 1000, 2)
    stats = getattr(reranker, "last_stats", None)
    # 1.0 when the order below is the RETRIEVAL order (timeout / error / overload / breaker): the time in
    # `rerank_ms` was spent and nothing was reranked. Never inferred from the mere presence of rerank_ms.
    latency["rerank_degraded"] = 1.0 if (stats is not None and getattr(stats, "status", "") == "degraded") else 0.0
    span_data = {
        "candidates_in": len(pre_rerank_ids),
        "pre_order": pre_rerank_ids,
        "post_order": [c.chunk_id for c in reranked],
        "scores": [round(c.score, 6) for c in reranked],
        "modality_counts": _modality_counts(reranked),
    }
    if coverage is not None:
        # Which pieces of a decomposed question kept a chunk, and which had none
        # worth keeping (the evidence manifest reports those as unsupported).
        span_data["coverage"] = coverage.telemetry()
    if stats is not None:
        span_data.update(stats.as_dict())
    observability.end_span(trace_id, "rerank", data=span_data)
    return reranked


def _audit_chat(identity, http_request, request: ChatRequest, stream: bool) -> None:
    """One audit event per question: who asked, of which collection, when. The
    question itself is NOT stored: only a short hash and its length, which is
    enough to correlate and to prove what was asked without keeping it."""
    audit.record(
        "chat.query", actor=identity, request=http_request, tenant_id=identity.tenant_id,
        target_type="collection", target_id=request.collection_id,
        detail={**audit.query_digest(request.query), "stream": stream,
                "document_id": request.document_id or ""},
    )


def _route_to_summary(
    trace_id: str, request: ChatRequest, store: MetadataStore, settings, observability,
    latency: dict, access=None,
) -> Optional[ChatResponse]:
    """Answer a summarization question from a finished summary when one exists.

    Shared by chat() and the streaming pipeline. Returns None to mean "carry on
    with normal retrieval", which is the safe default for anything uncertain."""
    t0 = time.time()
    observability.start_span(trace_id, "summary_route")
    try:
        hit = find_summary(
            request.query, request.collection_id, request.document_id, store, settings,
            access=access,
        )
    except Exception:  # noqa: BLE001 — routing is an optimization, never a failure mode
        logger.warning("Summary routing failed; using retrieval.", exc_info=True)
        observability.end_span(trace_id, "summary_route", data={"hit": False, "error": True})
        return None
    if hit is None:
        observability.end_span(trace_id, "summary_route", data={"hit": False})
        return None
    latency["summary_route_ms"] = round((time.time() - t0) * 1000, 2)
    answer = apply_output_guard(
        observability, trace_id, request.query, hit.answer(), [], access, latency, check_pii=False,
    )
    observability.end_span(trace_id, "summary_route", data={
        "level": hit.level, "name": hit.name, "document_id": hit.doc_id,
    })
    observability.finalize_trace(trace_id, answer=answer, blocked=False)
    _chat_event(EventType.CHAT_COMPLETED, {"blocked": False, "route": hit.route})
    return ChatResponse(
        trace_id=trace_id, mode=request.mode, answer=answer, blocked=False,
        sources=[], latency_ms=latency, route=hit.route,
    )


def _prefilter_candidates(trace_id: str, query: str, chunks, settings, observability, latency: dict):
    """Drop duplicates, cover pages and stub images before the context is built (see
    services/retrieval/candidate_filter.py). Always recorded on the trace, even when nothing was removed."""
    if not getattr(settings, "candidate_prefilter_enabled", True) or not chunks:
        return chunks
    t0 = time.perf_counter()
    kept, report = filter_candidates(
        chunks, query, keep_at_least=int(getattr(settings, "candidate_prefilter_keep_at_least", 3)),
    )
    latency["candidate_filter_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    observability.start_span(trace_id, "candidate_filter")
    observability.end_span(trace_id, "candidate_filter", data=report.telemetry())
    return kept


def _abstain_if_irrelevant(
    trace_id: str, request: ChatRequest, chunks, settings, reranker, rerank_enabled: bool,
    observability, latency: dict,
) -> Optional[ChatResponse]:
    """Low-relevance guardrail, shared by the sync/async and streaming paths.

    Returns a finished ChatResponse (trace finalized, no generation spent) when
    retrieval found nothing good enough to answer from, else None."""
    abstain, best = should_abstain(
        chunks, settings, scores_are_calibrated=rerank_enabled and reranker_scored(reranker),
    )
    if not abstain:
        return None
    logger.info("Guardrail abstained: top relevance %s below threshold.", best)
    observability.finalize_trace(trace_id, answer=NO_ANSWER_MESSAGE, blocked=False)
    _chat_event(EventType.ANSWER_FAILED, {
        "blocked": False, "reason": NO_ANSWER_REASON, "retrieved_count": len(chunks),
        "top_relevance": best,
    })
    _chat_event(EventType.CHAT_COMPLETED, {"blocked": False, "reason": NO_ANSWER_REASON})
    return ChatResponse(
        trace_id=trace_id, mode=request.mode, answer=NO_ANSWER_MESSAGE, blocked=False,
        sources=[], latency_ms=latency, no_answer_reason=NO_ANSWER_REASON, top_relevance=best,
    )


def _assemble_evidence_and_plan(
    trace_id: str, query: str, chunks, settings, observability: ObservabilityService,
    evidence_assembler: EvidenceAssembler, answer_planner: AnswerPlanner, latency: dict,
) -> tuple[list[EvidenceItem], Optional[AnswerPlan]]:
    """Shared by chat() and _stream_pipeline() (Section 18: linear/LangGraph
    parity — both orchestrators call the exact same EvidenceAssembler/
    AnswerPlanner services). Only called when claim_verification_enabled;
    runs BEFORE generation so the draft's citations are evidence_ids from
    the first pass rather than remapped afterward."""
    observability.start_span(trace_id, "evidence_assembly")
    t0 = time.time()
    evidence = evidence_assembler.assemble(chunks)
    latency["evidence_assembly_ms"] = round((time.time() - t0) * 1000, 2)
    observability.end_span(trace_id, "evidence_assembly", data={"evidence_count": len(evidence)})

    answer_plan = None
    if getattr(settings, "answer_planning_enabled", False):
        observability.start_span(trace_id, "answer_planning")
        t0 = time.time()
        answer_plan = answer_planner.plan(query, evidence)
        latency["answer_planning_ms"] = round((time.time() - t0) * 1000, 2)
        observability.end_span(
            trace_id, "answer_planning",
            data={
                "task_type": answer_plan.task_type.value,
                "required_operations": answer_plan.required_operations,
                "answer_structure": answer_plan.answer_structure,
            },
        )
    return evidence, answer_plan


def _run_claim_pipeline(
    trace_id: str, query: str, answer: str, evidence: list[EvidenceItem],
    answer_plan: Optional[AnswerPlan], settings, observability: ObservabilityService,
    claim_extractor: ClaimExtractor, claim_verifier: ClaimVerifier,
    answer_repairer: AnswerRepairer, citation_aligner: CitationAligner, latency: dict,
    manifest=None,
) -> tuple[str, Optional[GroundingInfo]]:
    """Shared by chat() and _stream_pipeline(). No-op (returns the answer
    unchanged, grounding=None) when there is no evidence to verify claims
    against — an ungrounded verdict would be meaningless, not reassuring."""
    if not evidence:
        return answer, None
    observability.start_span(trace_id, "claim_verification")
    t0 = time.time()
    result = run_claim_verification_pipeline(
        query=query, answer=answer, evidence=evidence, answer_plan=answer_plan,
        claim_extractor=claim_extractor, claim_verifier=claim_verifier,
        answer_repairer=answer_repairer, citation_aligner=citation_aligner,
        max_repair_attempts=min(max(int(getattr(settings, "max_repair_attempts", 0) or 0), 0), MAX_REPAIR_PASSES),
        repair_enabled=getattr(settings, "answer_repair_enabled", False),
        citation_alignment_enabled=getattr(settings, "citation_alignment_enabled", False),
        generation_prompt_version=getattr(settings, "generation_prompt_version", ""),
        claim_verifier_prompt_version=getattr(settings, "claim_verifier_prompt_version", ""),
        settings=settings, manifest=manifest,
    )
    latency["claim_verification_ms"] = round((time.time() - t0) * 1000, 2)
    observability.end_span(
        trace_id, "claim_verification",
        data={
            "verified": result.grounding.verified,
            "claim_count": result.grounding.claim_count,
            "supported": result.grounding.supported_claim_count,
            "unsupported": result.grounding.unsupported_claim_count,
            "contradicted": result.grounding.contradicted_claim_count,
            "repair_attempts": result.repair_attempts,
            "verdict": result.grounding.verdict,
            "verdict_reason": result.grounding.verdict_reason,
            "invalid_citations_removed": result.grounding.invalid_citations_removed,
        },
    )
    return result.answer, result.grounding


def _validation_abstain_response(
    trace_id: str, request: ChatRequest, answer: str, grounding: GroundingInfo,
    latency: dict, observability: ObservabilityService, chunks=None,
) -> ChatResponse:
    """The validation step withheld the draft. Finalize the trace and return an
    explicit "could not verify" response: no sources (they back a claim set we
    refused to ship), no evaluation or MCP gate (there is no draft to score)."""
    logger.info("Validation ABSTAINED: %s", grounding.verdict_reason)
    observability.finalize_trace(trace_id, answer=answer, blocked=False)
    _chat_event(EventType.ANSWER_FAILED, {
        "blocked": False, "reason": ABSTAIN_REASON, "verdict_reason": grounding.verdict_reason,
        "claim_count": grounding.claim_count, "supported": grounding.supported_claim_count,
    })
    _chat_event(EventType.CHAT_COMPLETED, {"blocked": False, "reason": ABSTAIN_REASON})
    return ChatResponse(
        trace_id=trace_id, mode=request.mode, answer=answer, blocked=False, sources=[],
        latency_ms=latency, grounding=grounding, no_answer_reason=ABSTAIN_REASON,
        top_relevance=retrieval_top_score(chunks or []),
    )


def _assess_evidence(
    trace_id: str, request: ChatRequest, chunks, planned, reranker, rerank_enabled: bool,
    settings, observability: ObservabilityService, latency: dict,
):
    """Work out, BEFORE generating, which parts of the question the retrieved
    evidence supports (services/evidence/manifest.py). Shared by chat() and the
    streaming pipeline.

    Returns (manifest, generator note, early response). The early response is set
    only when NOTHING the question needs has any evidence: generating would be
    inventing, so the request ends in an explicit insufficient-evidence answer.
    Otherwise the note (possibly empty) goes to the generator.
    """
    if not getattr(settings, "evidence_manifest_enabled", False):
        return None, "", None
    t0 = time.time()
    observability.start_span(trace_id, "evidence_manifest")
    manifest = build_manifest(
        request.query, chunks, getattr(planned, "subqueries", None) or [],
        calibrated=bool(rerank_enabled and reranker_scored(reranker)),
        supported_min=float(getattr(settings, "manifest_supported_min", 0.5)),
        partial_min=float(getattr(settings, "manifest_partial_min", 0.2)),
    )
    latency["evidence_manifest_ms"] = round((time.time() - t0) * 1000, 2)
    observability.end_span(trace_id, "evidence_manifest", data=manifest.telemetry())

    if not manifest.nothing_supported:
        return manifest, manifest.prompt_note(), None

    message = manifest.insufficient_message()
    logger.info("Evidence manifest: nothing supported (%s); not generating.", manifest.telemetry()["counts"])
    observability.finalize_trace(trace_id, answer=message, blocked=False)
    _chat_event(EventType.ANSWER_FAILED, {
        "blocked": False, "reason": INSUFFICIENT_REASON, "retrieved_count": len(chunks),
    })
    _chat_event(EventType.CHAT_COMPLETED, {"blocked": False, "reason": INSUFFICIENT_REASON})
    return manifest, "", ChatResponse(
        trace_id=trace_id, mode=request.mode, answer=message, blocked=False, sources=[],
        latency_ms=latency, no_answer_reason=INSUFFICIENT_REASON,
        top_relevance=retrieval_top_score(chunks), manifest=manifest.as_dict(),
    )


def _corpus_vocabulary(store: MetadataStore, request: ChatRequest, access, settings):
    """`known_word` for the spell-check gate: does this word occur in what the caller
    may search? Scoped to the request's collection, document and authorized document set,
    because the outcome is observable as latency (see MetadataStore.contains_term)."""
    if not getattr(settings, "spell_correction_corpus_vocab_enabled", True):
        return None
    allowed = getattr(access, "allowed_document_ids", None)
    scope = sorted(allowed) if allowed is not None else None
    return lambda word: store.contains_term(word, request.collection_id, request.document_id, scope)


def _followups(request: ChatRequest, answer: str, settings, access, latency: Optional[dict] = None) -> list[str]:
    """Suggested follow-up questions (one small LLM call) plus their guard, timed as
    `followups_ms` so its share of the response time is visible."""
    t0 = time.perf_counter()
    try:
        return guard_followups(generate_followups(request.query, answer, settings), request.query, answer, access)
    finally:
        if latency is not None:
            latency["followups_ms"] = round((time.perf_counter() - t0) * 1000, 2)


def _gen_extras(fn, **kwargs) -> dict:
    """Pass only the keyword arguments `fn` accepts, so an older/substituted generation
    service (tests, plug-ins) without the budget parameters keeps working."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return kwargs
    return {k: v for k, v in kwargs.items() if k in params}


def _answer_budget_note(budget: dict, trace_id: str) -> dict:
    """What the client may know about how the request was fitted: sizes and counts only, never
    prompt text or policy. `answer_truncated` is inferred (no provider surfaces finish_reason):
    the generation call produced as many tokens as it was allowed."""
    calls = [c for c in get_ledger().for_trace(trace_id) if c["purpose"] == "generation"]
    truncated = bool(calls and calls[-1].get("hit_cap"))
    ans = (budget or {}).get("answer") or {}
    return {
        "answer_tokens_requested": ans.get("requested"),
        "answer_tokens_granted": ans.get("granted"),
        "answer_budget_reduced": bool(ans.get("reduced")),
        "evidence_blocks_dropped": len((budget or {}).get("dropped") or []),
        "answer_truncated": truncated,
    }


def _in_trace_scope(fn):
    """Decorator for post-processing that takes `trace_id` first: its model calls (judges,
    fallback message) are attributed to that trace in the ledger."""
    @functools.wraps(fn)
    def wrapper(trace_id, *args, **kwargs):
        with llm_scope(trace_id=trace_id):
            return fn(trace_id, *args, **kwargs)
    return wrapper


def _scoped(gen: Iterator[str], trace_id: str) -> Iterator[str]:
    """Run a pipeline generator with the request's trace bound for the model-call ledger.

    Each `next()` of a sync generator served by Starlette may run in a different worker
    thread with a freshly copied context, so a contextvar set once does not stick. The scope
    is therefore entered and left INSIDE every step, never held across a `yield`."""
    while True:
        with llm_scope(trace_id=trace_id):
            try:
                item = next(gen)
            except StopIteration:
                return
        yield item


_POST_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="post")


def _start_followups(request: ChatRequest, answer: str, settings, access, latency: dict):
    """Begin the follow-up suggestion call NOW (it needs only the finished answer), so it
    overlaps the remaining checks instead of running after `done`."""
    return submit_in_context(_POST_POOL, _followups, request, answer, settings, access, latency)


class _FollowupPlan:
    """What to do about follow-up suggestions for ONE answer.

    inline mode: the call is started now (it needs only the finished answer) and `tail()` waits for it,
    at most `followups_max_wait_ms`, after `done`.
    async mode: nothing is started until `tail()`; `status` goes into the `done` event ("pending" + the
    URL to poll) and `tail()` just hands the work to the background pool and returns, so the stream closes
    the moment the answer is complete."""

    def __init__(self, future=None, status: Optional[dict] = None, launcher=None):
        self.future, self.status, self.launcher = future, status, launcher

    def tail(self, settings, latency: dict, degraded: Optional[list] = None) -> Iterator[str]:
        if self.future is not None:
            yield _sse("followups", {"followups": _await_followups(self.future, settings, latency, degraded)})
        elif self.launcher is not None:
            self.launcher()


def _plan_followups(
    request: ChatRequest, answer: str, settings, access, latency: dict, trace_id: str,
    observability: ObservabilityService,
) -> _FollowupPlan:
    if not getattr(settings, "followup_suggestions_enabled", True):
        return _FollowupPlan()
    if not followups_async.mode_is_async(settings):
        return _FollowupPlan(future=_start_followups(request, answer, settings, access, latency))
    try:
        owner = observability.owner_of(trace_id)
    except Exception:  # noqa: BLE001
        owner = None
    status = followups_async.begin(trace_id, owner, request.collection_id)
    return _FollowupPlan(
        status=status,
        launcher=lambda: followups_async.launch(
            trace_id, lambda: _followups(request, answer, settings, access, latency), settings,
        ),
    )


def _rerank_summary(reranker, ran: bool) -> Optional[dict]:
    """How this answer's passage ranking ended, in terms a client may show: `outcome` is one of completed |
    timed_out | cancelled | skipped_overloaded | provider_error | skipped. Nothing internal (no ids, timings,
    endpoint names): those stay in the trace."""
    if not ran:
        return None
    stats = getattr(reranker, "last_stats", None)
    if stats is None or not hasattr(stats, "outcome"):
        return None
    return {"outcome": stats.outcome, "fallback_used": bool(stats.fallback_used), "error_category": stats.error_category}


def _degradations(planned, reranker) -> list[str]:
    """Which stages fell back this request (vector_timeout, rerank_timeout, ...). Reported to the client:
    a hybrid search that quietly became keyword-only, or a ranking that was skipped, changes how much the
    answer can be trusted, and was previously visible only inside the trace."""
    out: list[str] = []
    try:
        out += list(getattr(getattr(planned, "result", None), "fallbacks", None) or [])
        out += list(getattr(getattr(reranker, "last_stats", None), "fallbacks", None) or [])
    except Exception:  # noqa: BLE001
        pass
    return list(dict.fromkeys(str(x) for x in out))


def _await_followups(future, settings, latency: dict, degraded: Optional[list] = None) -> list[str]:
    """Wait for suggestions at most `followups_max_wait_ms`. Suggestions are a nicety: they
    must not hold the stream open (and with it the background evaluation) behind a slow call.
    Observed: a 150-token follow-up call on a ~7 tok/s endpoint kept the stream open 17 s."""
    wait = float(getattr(settings, "followups_max_wait_ms", 5000) or 0) / 1000.0
    try:
        return future.result(timeout=wait if wait > 0 else None)
    except FutureTimeout:
        if degraded is not None:
            degraded.append("followups_timeout")
        logger.warning("Follow-up suggestions exceeded %.1fs; sending the answer without them.", wait)
        return []
    except Exception:  # noqa: BLE001 — never fails a turn
        return []


def _validate_default_citations(answer: str, sources, chunks, settings):
    """Citation validation for the non-grounded path, where markers are positional
    ([1], [2]) and claim verification is off. Returns (answer, report or None).

    A marker beyond the returned sources, or one whose passage has nothing in
    common with its sentence, is removed or re-pointed exactly as on the grounded
    path. Streamed answers cannot be rewritten (the tokens are already sent), so
    the streaming path calls this for the report only."""
    if not getattr(settings, "citation_validation_enabled", False) or not sources:
        return answer, None
    by_id = {c.chunk_id: c for c in chunks}
    ordered = [by_id[s.chunk_id] for s in sources if s.chunk_id in by_id]
    if len(ordered) != len(sources):
        return answer, None
    return validate_and_repair(
        answer, ordered, positional=True,
        repair=bool(getattr(settings, "citation_support_check_enabled", False)),
    )


@router.post("/chat", response_model=ChatResponse)
def chat(
    request: ChatRequest,
    http_request: Request,
    background_tasks: BackgroundTasks,
    store: MetadataStore = Depends(get_metadata_store_dep),
    spell_corrector: SpellCorrector = Depends(get_spell_corrector_service),
    rewriter: LLMQueryRewriter = Depends(get_query_rewriter_service),
    retrieval: RetrievalService = Depends(get_retrieval_service),
    reranker: LLMReranker = Depends(get_reranker_service),
    generation: GenerationService = Depends(get_generation_service),
    evaluation: EvaluationService = Depends(get_evaluation_service),
    mcp: MCPService = Depends(get_mcp_service_dep),
    observability: ObservabilityService = Depends(get_observability_service_dep),
    workflow: Optional[WorkflowService] = Depends(get_workflow_service_dep),
    evidence_assembler: EvidenceAssembler = Depends(get_evidence_assembler_service),
    answer_planner: AnswerPlanner = Depends(get_answer_planner_service),
    claim_extractor: ClaimExtractor = Depends(get_claim_extractor_service),
    claim_verifier: ClaimVerifier = Depends(get_claim_verifier_service),
    answer_repairer: AnswerRepairer = Depends(get_answer_repairer_service),
    citation_aligner: CitationAligner = Depends(get_citation_aligner_service),
    retrieval_planner: RetrievalPlanner = Depends(get_retrieval_planner_service),
    multi_hop_planner: MultiHopPlanner = Depends(get_multi_hop_planner_service),
    identity: Identity = Depends(get_identity),
) -> ChatResponse:
    access = _authorize(request, store, identity)
    _audit_chat(identity, http_request, request, stream=False)

    logger.info("Incoming chat request (mode: %s) for collection: %s", request.mode, request.collection_id)

    settings = get_settings()
    top_k = request.top_k or settings.top_k
    strategy = request.strategy or RetrievalStrategy(settings.retrieval_strategy)
    spell_correct_enabled = (
        request.spell_correct if request.spell_correct is not None else settings.spell_correction_enabled
    )
    rerank_enabled = request.rerank if request.rerank is not None else settings.reranking_enabled
    # When reranking, over-fetch a candidate pool then trim to top_k post-rerank.
    retrieve_k = max(top_k, settings.resolved_hybrid_top_k) if rerank_enabled else top_k
    trace_id = new_id("trace")
    latency: dict[str, float] = {}

    # Bind the trace_id into the ambient telemetry context. This single line is
    # what makes dashboard drill-down into Langfuse possible: the telemetry
    # request row, every event emitted below, and the detailed Langfuse trace all
    # carry the same id, so none of Langfuse's data has to be duplicated here.
    set_trace_id(trace_id)

    # Chat lifecycle opens. CHAT_STARTED and CHAT_MESSAGE_SENT coincide for
    # today's single-turn API; they diverge if multi-turn threads are added, so
    # both are recorded rather than collapsing the distinction now.
    # NB: no query text is stored — only its length. The text itself is already
    # in Langfuse as the trace input.
    _chat_event(EventType.CHAT_STARTED, {
        "collection_id": request.collection_id,
        "mode": request.mode.value,
        "backend": settings.workflow_backend,
    })
    _chat_event(EventType.CHAT_MESSAGE_SENT, {
        "query_length": len(request.query or ""),
        "answer_style": request.answer_style.value,
    })

    observability.start_trace(
        trace_id=trace_id, query=request.query, collection_id=request.collection_id,
        document_id=request.document_id, mode=request.mode, user_id=identity.user_id,
    )

    _guard_input(request, identity, access, trace_id, observability)

    routed = _route_to_summary(trace_id, request, store, settings, observability, latency, access)
    if routed is not None:
        return routed

    if settings.workflow_backend == "langgraph":
        if workflow is not None:
            return _run_langgraph(
                request, trace_id, background_tasks, workflow, observability, access,
            )
        logger.warning(
            "WORKFLOW_BACKEND=langgraph but the langgraph package is not installed "
            "(pip install -r requirements/workflow.txt); falling back to the linear pipeline."
        )

    # --- Query classification (deterministic, no LLM) --------------------
    # Runs first because it decides which of the expensive optional stages
    # below are worth paying for on this particular query.
    classification = _classify_query(trace_id, request.query, settings, observability, latency)
    rewrite_enabled = _should_rewrite(settings, request, classification)

    # --- Spell correction (optional) -------------------------------------
    # Retrieval and reranking use `search_query`; generation and evaluation use
    # the user's original query so the answer addresses what was actually asked.
    search_query = request.query
    if spell_correct_enabled:
        observability.start_span(trace_id, "spellcheck")
        t0 = time.time()
        search_query = spell_corrector.correct(search_query, _corpus_vocabulary(store, request, access, settings))
        latency["spellcheck_ms"] = round((time.time() - t0) * 1000, 2)
        observability.end_span(
            trace_id, "spellcheck",
            data={
                "original": request.query, "corrected": search_query,
                # A stage that costs 0 ms most of the time and ~1.2 s the rest
                # is unreadable in aggregate without knowing which happened.
                "llm_call_skipped": getattr(spell_corrector, "last_call_skipped", False),
            },
        )

    # --- Query rewriting (optional) -------------------------------------
    if rewrite_enabled:
        pre_rewrite_query = search_query
        observability.start_span(trace_id, "rewrite")
        t0 = time.time()
        search_query = rewriter.rewrite(pre_rewrite_query)
        latency["rewrite_ms"] = round((time.time() - t0) * 1000, 2)
        observability.end_span(
            trace_id, "rewrite",
            data={"original": pre_rewrite_query, "rewritten": search_query},
        )

    # --- Retrieval planning (optional) + retrieval (multimodal search +
    # relationship expansion) ----------------------------------------------
    retrieval_plan = _plan_retrieval(
        trace_id, search_query, settings, observability, retrieval_planner, latency,
        classification,
    )

    planned, chunks = _retrieve(
        trace_id, request, search_query, settings, observability, retrieval,
        retrieval_planner, multi_hop_planner, retrieval_plan, retrieve_k,
        strategy, access, latency,
    )
    result = planned.result

    # --- Reranking (optional) -------------------------------------------
    if rerank_enabled:
        chunks = _rerank(trace_id, search_query, chunks, reranker, top_k, observability, latency)

    chunks = _prefilter_candidates(trace_id, request.query, chunks, settings, observability, latency)
    refusal = _abstain_if_irrelevant(
        trace_id, request, chunks, settings, reranker, rerank_enabled, observability, latency,
    )
    if refusal is not None:
        return refusal

    # --- Evidence manifest: what does the question need, and do we have it? ---
    manifest, manifest_note, insufficient = _assess_evidence(
        trace_id, request, chunks, planned, reranker, rerank_enabled, settings, observability, latency,
    )
    if insufficient is not None:
        return insufficient

    # --- Evidence assembly + answer planning (optional) -------------------
    # Runs BEFORE generation so a grounded-synthesis draft cites stable
    # evidence_ids from the start rather than needing a citation remap.
    evidence: list = []
    answer_plan = None
    if getattr(settings, "claim_verification_enabled", False):
        evidence, answer_plan = _assemble_evidence_and_plan(
            trace_id, request.query, chunks, settings, observability,
            evidence_assembler, answer_planner, latency,
        )

    # --- Generation (multimodal context) ---------------------------------
    observability.start_span(trace_id, "generation")
    t0 = time.time()
    budget_report: dict = {}
    try:
        answer, sources, prompt_sent = generation.generate(
            request.query, chunks, answer_style=request.answer_style,
            evidence=evidence or None, answer_plan=answer_plan, manifest_note=manifest_note,
            **_gen_extras(
                generation.generate, budget_sink=budget_report,
                required_chunk_ids=required_chunk_ids(manifest),
            ),
        )
    except Exception as exc:
        # Record the chat-level failure, then re-raise untouched so the response
        # the client gets is exactly what it would be without telemetry.
        _chat_event(EventType.ANSWER_FAILED, {
            "stage": "generation", "error_type": type(exc).__name__,
        })
        _chat_event(EventType.CHAT_FAILED, {"stage": "generation"})
        raise
    latency["generation_ms"] = round((time.time() - t0) * 1000, 2)
    observability.end_span(
        trace_id, "generation",
        data={
            "answer": answer,
            "prompt": prompt_sent,
            "context_modalities": _modality_counts(chunks),
            "token_budget": budget_report or None,
            # What compression achieved, or None when it did not run. A
            # compression ratio has to be auditable against the token counts
            # that produced it, so the whole stat goes on the span.
            "compression": (
                generation.last_compression.as_dict()
                if getattr(generation, "last_compression", None) else None
            ),
        },
    )
    _track_generation_usage(prompt_sent, answer, latency["generation_ms"], generation, settings, trace_id)

    # --- Claim extraction, verification, repair, citation alignment ------
    grounding = None
    if evidence:
        answer, grounding = _run_claim_pipeline(
            trace_id, request.query, answer, evidence, answer_plan, settings, observability,
            claim_extractor, claim_verifier, answer_repairer, citation_aligner, latency,
            manifest=manifest,
        )
        if abstained(grounding):
            return _validation_abstain_response(
                trace_id, request, answer, grounding, latency, observability, chunks,
            )
    else:
        answer, _citation_report = _validate_default_citations(answer, sources, chunks, settings)

    answer = _guard_output(trace_id, request, answer, chunks, access, observability, latency)

    top_relevance = retrieval_top_score(chunks)
    if request.mode == ExecutionMode.SYNC:
        response = _evaluate_scoped(
            trace_id=trace_id, request=request, chunks=chunks, answer=answer,
            sources=sources, latency=latency, evaluation=evaluation, mcp=mcp,
            observability=observability, generation=generation, grounding=grounding,
            evidence=evidence or None, tenant_id=getattr(access, "tenant_id", None),
        )
        response.top_relevance = top_relevance
        response.manifest = manifest.as_dict() if manifest is not None else None
        response.answer_record = build_answer_record(
            answer=response.answer, grounding=grounding, manifest=response.manifest,
            claim_verified=bool(grounding),
        )
        if not response.blocked:
            if followups_async.mode_is_async(settings):
                plan = _plan_followups(request, response.answer, settings, access, latency, trace_id, observability)
                response.followups_status = plan.status
                list(plan.tail(settings, latency))            # hand off to the background pool
            else:
                response.suggested_followups = _followups(request, response.answer, settings, access, latency)
        return response

    # --- Async mode: respond now, evaluate + decide in background -------
    background_tasks.add_task(
        _evaluate_scoped,
        trace_id, request, chunks, answer, sources, latency,
        evaluation, mcp, observability, generation, grounding, evidence or None,
        tenant_id=getattr(access, "tenant_id", None),
    )
    followup_plan = _plan_followups(request, answer, settings, access, latency, trace_id, observability)
    if followup_plan.future is not None:
        suggested = _await_followups(followup_plan.future, settings, latency)
    else:
        suggested = []
        list(followup_plan.tail(settings, latency))             # async: hand off to the background pool
    return ChatResponse(
        trace_id=trace_id, mode=request.mode, answer=answer, blocked=False,
        sources=sources, metrics=None, mcp_decision=None, latency_ms=latency,
        grounding=grounding, top_relevance=top_relevance,
        suggested_followups=suggested, followups_status=followup_plan.status,
        manifest=manifest.as_dict() if manifest is not None else None,
        answer_record=build_answer_record(
            answer=answer, grounding=grounding,
            manifest=manifest.as_dict() if manifest is not None else None, claim_verified=bool(grounding),
        ),
    )


def _evaluate_decide_and_finalize(
    trace_id: str, request: ChatRequest, chunks, answer: str, sources, latency: dict,
    evaluation: EvaluationService, mcp: MCPService, observability: ObservabilityService,
    generation: GenerationService, grounding: Optional[GroundingInfo] = None,
    evidence: Optional[list[EvidenceItem]] = None, tenant_id: Optional[str] = None,
) -> ChatResponse:
    """Score the answer, gate it, and finalize the trace.

    This IS the platform's "asynchronous post-processing" primitive: it is
    already what ASYNC mode schedules as a `background_tasks.add_task(...)`
    target (see the linear-async branch above), and `/api/chat/stream` reuses
    it verbatim so a streamed answer is evaluated the exact same way an
    unstreamed one is — the two paths cannot silently drift apart.

    `evidence`, when the caller already built an EvidenceItem set, is passed
    straight through to EvaluationService so the SAME evidence
    representation generation used is what evaluation judges — not a
    second, independent read of `chunk.text` (Section 1 of Phase 2: canonical
    evidence integration).
    """
    observability.start_span(trace_id, "evaluation")
    t0 = time.time()
    metrics = evaluation.evaluate(
        query=request.query, chunks=chunks, answer=answer, ground_truth=request.ground_truth,
        evidence=evidence, **_gen_extras(evaluation.evaluate, grounding=grounding),
    )
    latency["evaluation_ms"] = round((time.time() - t0) * 1000, 2)
    observability.end_span(trace_id, "evaluation", data={"metrics": metrics.model_dump()})
    observability.set_metrics(trace_id, metrics)

    decision = mcp.decide(metrics, **_gen_extras(mcp.decide, tenant_id=tenant_id))
    observability.set_mcp_decision(trace_id, decision)

    if not decision.allow:
        logger.warning("MCP BLOCKED the response. Metrics: %s", metrics.model_dump())
    else:
        logger.info("MCP ALLOWED the response.")

    if decision.allow:
        final_answer = answer
        final_sources = sources
    else:
        # Blocked: either an LLM-generated low-confidence message (from the
        # question only) or the fixed fallback string.
        final_sources = []
        if get_settings().llm_fallback_message_enabled:
            final_answer = generation.generate_fallback(request.query)
        else:
            final_answer = FALLBACK_MESSAGE

    # Every model call this request made, by purpose: tokens, queue vs provider time, TTFT,
    # tokens/s. Before this the trace showed one generation call and nothing for the rerank
    # batches, the follow-up suggestions or the four judges.
    try:
        ledger_summary = get_ledger().trace_summary(trace_id)
        observability.start_span(trace_id, "llm_calls")
        observability.end_span(trace_id, "llm_calls", data=ledger_summary)
    except Exception:  # noqa: BLE001 — accounting never blocks finalizing
        logger.debug("llm_calls span failed", exc_info=True)

    observability.finalize_trace(trace_id, answer=final_answer, blocked=not decision.allow)

    # Aggregate LLM/answer telemetry (§9). Model name, stage latencies, counts and
    # quality scores — no prompt, no completion, no retrieved documents.
    outcome = {
        "blocked": not decision.allow,
        "model": getattr(get_settings(), "llm_model", None),
        "retrieved_count": len(chunks),
        "retrieval_ms": latency.get("retrieval_ms"),
        "rerank_ms": latency.get("rerank_ms"),
        "rerank_used": "rerank_ms" in latency and not latency.get("rerank_degraded"),
        "rerank_degraded": bool(latency.get("rerank_degraded")),
        "generation_ms": latency.get("generation_ms"),
        "evaluation_ms": latency.get("evaluation_ms"),
        "answer_length": len(final_answer or ""),
        "answer_style": request.answer_style.value,
        "faithfulness": metrics.faithfulness,
        "context_precision": metrics.context_precision,
    }
    # Grounding telemetry (Phase 2 dashboard gap): only present when
    # claim_verification_enabled produced a GroundingInfo — absent (not
    # zeroed) otherwise, so the dashboard can tell "feature off" apart from
    # "feature on, zero claims". `calculation_engine_fired_count` counts
    # claims whose `calculation` field is populated, i.e. the deterministic
    # engine actually computed a result — as opposed to a `derived` claim
    # that fell back to soft corroboration (calculation=None either way).
    if grounding is not None:
        outcome["grounding"] = {
            "verified": grounding.verified,
            "task_type": grounding.task_type.value if grounding.task_type else None,
            "claim_count": grounding.claim_count,
            "supported_claim_count": grounding.supported_claim_count,
            "unsupported_claim_count": grounding.unsupported_claim_count,
            "contradicted_claim_count": grounding.contradicted_claim_count,
            "derived_claim_count": grounding.derived_claim_count,
            "claim_support_rate": grounding.claim_support_rate,
            "repair_attempts": grounding.repair_attempts,
            "failure_reason": grounding.failure_reason,
            "verdict": grounding.verdict,
            "calculation_engine_fired_count": sum(
                1 for c in grounding.claims if c.calculation is not None
            ),
        }
        outcome["claim_verification_ms"] = latency.get("claim_verification_ms")
    _chat_event(
        EventType.ANSWER_GENERATED if decision.allow else EventType.ANSWER_FAILED,
        outcome if decision.allow else {**outcome, "reason": decision.reason},
    )
    _chat_event(EventType.CHAT_COMPLETED, {
        "blocked": not decision.allow,
        "total_ms": round(sum(v for k, v in latency.items() if k.endswith("_ms") and isinstance(v, (int, float))), 2),
    })

    return ChatResponse(
        trace_id=trace_id, mode=request.mode, answer=final_answer, blocked=not decision.allow,
        sources=final_sources, metrics=metrics, mcp_decision=decision, latency_ms=latency,
        # Grounding reflects the DRAFT's claim support regardless of the MCP
        # verdict — still surfaced when blocked, since a caller inspecting
        # why an answer was rejected benefits from seeing which claims
        # failed, not just the final allow/block boolean.
        grounding=grounding,
    )


# The scoped entry point every caller uses: its model calls (judges, fallback message) are attributed to
# the trace in the ledger. The undecorated function stays the inspectable body (a telemetry test reads its source).
_evaluate_scoped = _in_trace_scope(_evaluate_decide_and_finalize)


# --- Streaming (SSE): time-to-first-token ----------------------------------

@router.post("/chat/{trace_id}/cancel", status_code=202)
def cancel_chat(
    trace_id: str,
    http_request: Request,
    identity: Identity = Depends(get_identity),
    observability: ObservabilityService = Depends(get_observability_service_dep),
    store: MetadataStore = Depends(get_metadata_store_dep),
) -> dict:
    """Stop an in-flight answer. The stream emits a `cancelled` event and closes.

    Takes effect at the next checkpoint: between pipeline stages, or before the
    next streamed token. The partial answer already sent stays on screen.
    """
    collection_id = observability.collection_of(trace_id)
    if collection_id is None:
        # Ownership cannot be established (finished, never existed, or in flight
        # on another replica), and a stop flag is a write. Fail CLOSED: letting an
        # unverifiable id through would let any signed-in user cancel anyone's
        # answer by guessing a trace id.
        raise HTTPException(status_code=404, detail="No in-flight answer with that id.")
    # Another tenant's in-flight answer is not ours to stop (404, not 403).
    authorize_collection(identity, collection_id, Permission.DOCUMENT_READ, store=store)
    # Within the tenant, a stop is the asker's to give (or a manager's): without
    # this any viewer who learns a trace id - they appear in shared dashboards -
    # could silence a colleague's answer mid-stream. 404, not 403, so a probe
    # cannot tell "not yours" from "not running".
    if not can_manage_job(identity, observability.owner_of(trace_id)):
        raise HTTPException(status_code=404, detail="No in-flight answer with that id.")
    cancellation.request_cancel(trace_id, ttl=cancellation.CHAT_STOP_TTL_SECONDS)
    audit.record(
        "chat.cancel", actor=identity, request=http_request, tenant_id=identity.tenant_id,
        target_type="trace", target_id=trace_id,
    )
    return {"trace_id": trace_id, "cancel_requested": True}


@router.get("/chat/{trace_id}/followups")
def get_followups(
    trace_id: str,
    identity: Identity = Depends(get_identity),
    store: MetadataStore = Depends(get_metadata_store_dep),
) -> dict:
    """Follow-up suggestions for a finished answer: {"status": "pending" | "ready" | "skipped" |
    "failed", "followups": [...]}. Poll until the status is not "pending" (typically one to a few
    calls). Same visibility rule as stopping an answer: the asker or a manager of their tenant; anything
    else is a 404, so a probe cannot tell "not yours" from "does not exist"."""
    entry = followups_async.get_followup_store().get(trace_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="No follow-up suggestions for that answer.")
    if entry.collection_id:
        authorize_collection(identity, entry.collection_id, Permission.DOCUMENT_READ, store=store)
    if not can_manage_job(identity, entry.owner):
        raise HTTPException(status_code=404, detail="No follow-up suggestions for that answer.")
    return entry.as_dict()


def _stopped_stream(trace_id: str, observability: ObservabilityService, partial: str = "") -> Iterator[str]:
    """Close out a stopped answer: finalize the trace, then tell the client."""
    try:
        observability.finalize_trace(trace_id, answer=partial or "Stopped by user.", blocked=True)
    except KeyError:
        pass
    yield _sse("cancelled", {"trace_id": trace_id, "partial_length": len(partial)})


def _sse(event: str, data: dict) -> str:
    """One SSE frame. `default=str` is a safety net for anything that slips
    through un-serialized (e.g. a stray Enum) rather than crashing the whole
    stream over one bad field."""
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def _stage_sse(stage: str, status: str) -> str:
    """One frame of the live pipeline tracker. `status` is "running", "done",
    or "error" — the frontend's state machine handles exactly those three and
    nothing else."""
    return _sse("stage", {"stage": stage, "status": status})


def _planned_stages(
    spell_correct_enabled: bool, rewrite_enabled: bool, rerank_enabled: bool,
) -> list[str]:
    """The stage names this specific request will run, in order — only the
    ones actually enabled for it. Sent as the `plan` frame so the UI can draw
    the whole tracker up front instead of discovering stages one at a time.

    "evaluation" and "mcp_gate" are always listed even though this function
    emits no `stage` frame for them — they run in a background task after the
    stream closes (see _stream_pipeline's docstring); the client picks their
    completion up by polling the trace instead.
    """
    stages = []
    if spell_correct_enabled:
        stages.append("spellcheck")
    if rewrite_enabled:
        stages.append("rewrite")
    stages.append("retrieval")
    if rerank_enabled:
        stages.append("rerank")
    stages.append("generation")
    stages.append("evaluation")
    stages.append("mcp_gate")
    return stages


async def _abort_on_disconnect(sync_gen: Iterator[str], http_request: Request, trace_id: str):
    """Serve a sync SSE generator, and when the CLIENT goes away make the abandoned work actually stop.

    Starlette cancels its own task on a disconnect, but the generator is blocked inside a worker thread (waiting
    for the model's next token); nothing told the pipeline or the model call, so the provider kept generating an
    answer nobody would read (measured: 6 s generation completed in full after the client left). Now:
      1. a watcher notices the disconnect and sets the request's cancellation flag, which the pipeline already
         honours between stages and between tokens;
      2. it closes the model stream that is open right now (llm_governor.abort_inflight): a blocked read cannot be
         interrupted, but closing the response ends it at once, and the provider sees the hang-up.
    A stream that finishes normally touches none of this."""
    import asyncio

    from starlette.concurrency import iterate_in_threadpool

    from app.core.llm_governor import abort_inflight

    state = {"gone": False}

    async def watch():
        try:
            while True:
                if await http_request.is_disconnected():
                    state["gone"] = True
                    cancellation.request_cancel(trace_id)
                    closed = abort_inflight(trace_id)
                    logger.info("Client disconnected from trace %s; cancelled it (%d model stream(s) closed).", trace_id, closed)
                    return
                await asyncio.sleep(0.25)
        except asyncio.CancelledError:
            raise

    watcher = asyncio.create_task(watch())
    finished = False
    try:
        async for item in iterate_in_threadpool(sync_gen):
            yield item
        finished = True
    finally:
        watcher.cancel()
        if not finished:
            # Starlette cancelled us (disconnect) or the consumer stopped early: same cleanup, idempotent.
            cancellation.request_cancel(trace_id)
            abort_inflight(trace_id)
        try:
            sync_gen.close()
        except Exception:  # noqa: BLE001 - a generator mid-`next()` in another thread cannot be closed
            pass


@router.post("/chat/stream")
def chat_stream(
    request: ChatRequest,
    http_request: Request,
    background_tasks: BackgroundTasks,
    store: MetadataStore = Depends(get_metadata_store_dep),
    spell_corrector: SpellCorrector = Depends(get_spell_corrector_service),
    rewriter: LLMQueryRewriter = Depends(get_query_rewriter_service),
    retrieval: RetrievalService = Depends(get_retrieval_service),
    reranker: LLMReranker = Depends(get_reranker_service),
    generation: GenerationService = Depends(get_generation_service),
    evaluation: EvaluationService = Depends(get_evaluation_service),
    mcp: MCPService = Depends(get_mcp_service_dep),
    observability: ObservabilityService = Depends(get_observability_service_dep),
    workflow: Optional[WorkflowService] = Depends(get_workflow_service_dep),
    evidence_assembler: EvidenceAssembler = Depends(get_evidence_assembler_service),
    answer_planner: AnswerPlanner = Depends(get_answer_planner_service),
    claim_extractor: ClaimExtractor = Depends(get_claim_extractor_service),
    claim_verifier: ClaimVerifier = Depends(get_claim_verifier_service),
    answer_repairer: AnswerRepairer = Depends(get_answer_repairer_service),
    citation_aligner: CitationAligner = Depends(get_citation_aligner_service),
    retrieval_planner: RetrievalPlanner = Depends(get_retrieval_planner_service),
    multi_hop_planner: MultiHopPlanner = Depends(get_multi_hop_planner_service),
    identity: Identity = Depends(get_identity),
) -> StreamingResponse:
    """Token-streaming counterpart to POST /api/chat.

    Same request contract, same pipeline (spellcheck → retrieval → rerank →
    generation), but the answer is sent to the client as it is produced instead
    of being buffered whole — the measured win on this deployment was a 74%
    reduction in time-to-first-token (10.1s to full response vs. 2.6s to first
    token for a ~200-word answer).

    Event stream (each frame is `event: <name>\\ndata: <json>\\n\\n`):
      meta    — {trace_id}                                        (first)
      plan    — {stages: [str, ...]}                               (second; the stage names this
                                                                     request will actually run, in
                                                                     order — only the ones enabled
                                                                     for it, e.g. "rerank" is absent
                                                                     when RERANKING_ENABLED=false)
      stage   — {stage, status: "running"|"done"}                  (repeated, one running+done pair
                                                                     per entry in `plan` up through
                                                                     "generation" — a live progress
                                                                     feed for the UI, nothing here
                                                                     changes what's already recorded
                                                                     on the Langfuse span)
      sources — {sources: [SourceAttribution, ...]}                (once, before any delta)
      delta   — {text: "..."}                                      (repeated, or ONE frame with
                                                                     the whole answer when
                                                                     claim_verification_enabled —
                                                                     see below)
      done    — {answer_length, trace_id[, grounding]}             (raw stream finished)
      error   — {detail}                                           (terminal, in place of done)

    `done` does NOT include `blocked`/`metrics` — evaluation runs AFTER the
    stream closes (§ module docstring), and the existing trace-polling UI
    already knows how to pick up the verdict from GET /api/traces/{trace_id}
    once it lands, exactly as it does for ASYNC-mode /api/chat today. The
    client-side pipeline tracker treats `plan`'s trailing "evaluation" and
    "mcp_gate" entries as "running" from the moment `done` arrives, and
    "done" once that same poll returns a populated `trace.metrics` — there
    is no further SSE frame for those two stages because nothing is left
    listening on this connection by the time they finish.

    When Settings.claim_verification_enabled, streaming falls back to the
    SAME "resolve fully, then emit as one delta" pattern already used below
    for the LangGraph backend: claim verification/repair need the complete
    draft before anything reaches the client, so per-token TTFT is not
    achievable together with pre-stream verification. `done` then also
    carries `grounding` (GroundingInfo), since it's already resolved by the
    time the stream closes rather than landing later via the trace. This
    trade-off is opt-in — the default (flag off) keeps the unmodified
    per-token streaming behavior.
    """
    started_at = time.perf_counter()
    access = _authorize(request, store, identity)
    _audit_chat(identity, http_request, request, stream=True)

    logger.info(
        "Incoming streaming chat request for collection: %s", request.collection_id
    )

    settings = get_settings()
    trace_id = new_id("trace")
    set_trace_id(trace_id)

    _chat_event(EventType.CHAT_STARTED, {
        "collection_id": request.collection_id,
        "mode": "stream",
        "backend": settings.workflow_backend,
    })
    _chat_event(EventType.CHAT_MESSAGE_SENT, {
        "query_length": len(request.query or ""),
        "answer_style": request.answer_style.value,
    })

    observability.start_trace(
        trace_id=trace_id, query=request.query, collection_id=request.collection_id,
        document_id=request.document_id, mode=request.mode, user_id=identity.user_id,
    )

    # Before the response starts: a refusal is a plain 4xx, not an error frame inside a 200 stream.
    _guard_input(request, identity, access, trace_id, observability)

    def body() -> Iterator[str]:
        try:
            yield from _scoped(_stream_pipeline(
                request, trace_id, settings, store, spell_corrector, rewriter,
                retrieval, reranker, generation, evaluation, mcp, observability,
                workflow, background_tasks,
                evidence_assembler, answer_planner, claim_extractor, claim_verifier,
                answer_repairer, citation_aligner, retrieval_planner, multi_hop_planner,
                access, started_at=started_at,
            ), trace_id)
        except Exception as exc:  # noqa: BLE001 — the stream itself is the error channel now
            # A regular endpoint would let this propagate into a 500; a stream
            # already sent a 200 and a body, so the only way to surface a
            # mid-stream failure to the client is an explicit error frame.
            logger.exception("Streaming chat failed for trace %s", trace_id)
            yield _sse("error", {"detail": "Something went wrong while generating the answer."})
            _chat_event(EventType.CHAT_FAILED, {"stage": "stream"})
            # The stream is a 200, so the middleware never sees this as a failure: close the trace here
            # (a no-op when the pipeline already finalised it) so the failed stage is recorded.
            abort = getattr(observability, "abort_trace", None)
            if abort is not None:
                try:
                    abort(trace_id, type(exc).__name__)
                except Exception:  # noqa: BLE001 - recording a failure must not mask it
                    logger.debug("abort_trace failed for %s", trace_id, exc_info=True)
            from app.telemetry import track_exception

            track_exception(exc, endpoint="/api/chat/stream")

    return StreamingResponse(
        _abort_on_disconnect(body(), http_request, trace_id),
        media_type="text/event-stream",
        # Passed explicitly rather than relying on FastAPI's implicit
        # background-task attachment: when a route returns a Response object
        # directly (as StreamingResponse does), that auto-attachment does not
        # reliably apply, so wiring it here is what actually gets
        # `_evaluate_decide_and_finalize` to run after the stream closes.
        background=background_tasks,
        headers={
            "Cache-Control": "no-cache",
            # Tells nginx-style reverse proxies not to buffer the response,
            # which would silently defeat the entire point of streaming.
            "X-Accel-Buffering": "no",
        },
    )


def _stream_pipeline(
    request: ChatRequest, trace_id: str, settings, store: MetadataStore,
    spell_corrector: SpellCorrector, rewriter: LLMQueryRewriter,
    retrieval: RetrievalService, reranker: LLMReranker, generation: GenerationService,
    evaluation: EvaluationService, mcp: MCPService, observability: ObservabilityService,
    workflow: Optional[WorkflowService], background_tasks: BackgroundTasks,
    evidence_assembler: EvidenceAssembler, answer_planner: AnswerPlanner,
    claim_extractor: ClaimExtractor, claim_verifier: ClaimVerifier,
    answer_repairer: AnswerRepairer, citation_aligner: CitationAligner,
    retrieval_planner: RetrievalPlanner, multi_hop_planner: MultiHopPlanner,
    access=None, started_at: Optional[float] = None,
) -> Iterator[str]:
    # Request start (before auth) when called from chat_stream, so ttft_ms is what the user waits.
    started_at = started_at or time.perf_counter()
    yield _sse("meta", {"trace_id": trace_id})

    routed = _route_to_summary(trace_id, request, store, settings, observability, {}, access)
    if routed is not None:
        yield _sse("sources", {"sources": []})
        yield _sse("delta", {"text": routed.answer})
        yield _sse("done", {
            "trace_id": trace_id, "answer_length": len(routed.answer), "blocked": False,
            "route": routed.route, "latency_ms": routed.latency_ms,
        })
        return

    # --- LangGraph backend: falls back to non-streaming ------------------
    # Self-correction fundamentally needs the full evaluated answer before
    # deciding whether to keep it or retry with different retrieval params —
    # that is incompatible with tokens already having reached the browser on
    # attempt 1. So this runs the existing blocking graph to completion and
    # emits the result as a single delta, giving every client one consistent
    # SSE contract to consume regardless of which backend answered.
    if settings.workflow_backend == "langgraph":
        if workflow is not None:
            # Coarser than the linear pipeline's per-stage events: the graph
            # runs as one blocking call with no yield points this generator
            # can observe mid-flight, so "retrieval" and "generation" are
            # reported running together and done together rather than one
            # after the other.
            yield _sse("plan", {"stages": ["retrieval", "generation", "evaluation", "mcp_gate"]})
            yield _stage_sse("retrieval", "running")
            yield _stage_sse("generation", "running")
            final_state = workflow.run(request, trace_id, access)
            yield _stage_sse("retrieval", "done")
            yield _stage_sse("generation", "done")
            response = _state_to_response(final_state)
            yield _sse("sources", {
                "sources": [s.model_dump(mode="json") for s in response.sources]
            })
            yield _sse("delta", {"text": response.answer})
            yield _sse("done", {
                "trace_id": trace_id,
                "answer_length": len(response.answer or ""),
                "blocked": response.blocked,
                "metrics": response.metrics.model_dump(mode="json") if response.metrics else None,
                "mcp_decision": (
                    response.mcp_decision.model_dump(mode="json") if response.mcp_decision else None
                ),
                "latency_ms": response.latency_ms,
                "grounding": response.grounding.model_dump(mode="json") if response.grounding else None,
                "no_answer_reason": response.no_answer_reason,
                "manifest": response.manifest,
                "top_relevance": response.top_relevance,
                "degraded": list(final_state.get("degraded") or []),
                "cancelled": bool(final_state.get("cancelled")),
            })
            yield _sse("followups", {"followups": response.suggested_followups})
            return
        logger.warning(
            "WORKFLOW_BACKEND=langgraph but the langgraph package is not installed "
            "(pip install -r requirements/workflow.txt); falling back to the linear pipeline."
        )

    # --- Linear pipeline: spellcheck -> retrieval -> rerank ---------------
    top_k = request.top_k or settings.top_k
    strategy = request.strategy or RetrievalStrategy(settings.retrieval_strategy)
    spell_correct_enabled = (
        request.spell_correct if request.spell_correct is not None else settings.spell_correction_enabled
    )
    rerank_enabled = request.rerank if request.rerank is not None else settings.reranking_enabled
    retrieve_k = max(top_k, settings.resolved_hybrid_top_k) if rerank_enabled else top_k
    latency: dict[str, float] = {}

    classification = _classify_query(trace_id, request.query, settings, observability, latency)
    rewrite_enabled = _should_rewrite(settings, request, classification)

    yield _sse("plan", {
        "stages": _planned_stages(spell_correct_enabled, rewrite_enabled, rerank_enabled)
    })

    search_query = request.query
    if spell_correct_enabled:
        yield _stage_sse("spellcheck", "running")
        observability.start_span(trace_id, "spellcheck")
        t0 = time.time()
        search_query = spell_corrector.correct(search_query, _corpus_vocabulary(store, request, access, settings))
        latency["spellcheck_ms"] = round((time.time() - t0) * 1000, 2)
        observability.end_span(
            trace_id, "spellcheck",
            data={
                "original": request.query, "corrected": search_query,
                # A stage that costs 0 ms most of the time and ~1.2 s the rest
                # is unreadable in aggregate without knowing which happened.
                "llm_call_skipped": getattr(spell_corrector, "last_call_skipped", False),
            },
        )
        yield _stage_sse("spellcheck", "done")

    if rewrite_enabled:
        pre_rewrite_query = search_query
        yield _stage_sse("rewrite", "running")
        observability.start_span(trace_id, "rewrite")
        t0 = time.time()
        search_query = rewriter.rewrite(pre_rewrite_query)
        latency["rewrite_ms"] = round((time.time() - t0) * 1000, 2)
        observability.end_span(
            trace_id, "rewrite",
            data={"original": pre_rewrite_query, "rewritten": search_query},
        )
        yield _stage_sse("rewrite", "done")

    if cancellation.is_cancelled(trace_id):
        yield from _stopped_stream(trace_id, observability)
        return

    yield _stage_sse("retrieval", "running")
    # Retrieval planning (optional; Phase 2 §2-6) + parallel retrieval:
    # dense + sparse run concurrently inside RetrievalService for hybrid
    # strategies — see retrieval_service.py's `_dense_and_sparse`. Nothing
    # extra to do here; the concurrency is internal to `run_retrieval`.
    retrieval_plan = _plan_retrieval(
        trace_id, search_query, settings, observability, retrieval_planner, latency,
        classification,
    )

    planned, chunks = _retrieve(
        trace_id, request, search_query, settings, observability, retrieval,
        retrieval_planner, multi_hop_planner, retrieval_plan, retrieve_k,
        strategy, access, latency,
    )
    yield _stage_sse("retrieval", "done")
    result = planned.result
    degraded: list[str] = _degradations(planned, None)
    rerank_info: Optional[dict] = None

    if rerank_enabled:
        yield _stage_sse("rerank", "running")
        chunks = _rerank(trace_id, search_query, chunks, reranker, top_k, observability, latency)
        degraded = _degradations(planned, reranker)
        rerank_info = _rerank_summary(reranker, True)
        yield _stage_sse("rerank", "done")

    chunks = _prefilter_candidates(trace_id, request.query, chunks, settings, observability, latency)
    refusal = _abstain_if_irrelevant(
        trace_id, request, chunks, settings, reranker, rerank_enabled, observability, latency,
    )
    if refusal is not None:
        yield _sse("sources", {"sources": []})
        yield _sse("delta", {"text": refusal.answer})
        yield _sse("done", {
            "trace_id": trace_id, "answer_length": len(refusal.answer), "blocked": False,
            "no_answer_reason": refusal.no_answer_reason,
            "top_relevance": refusal.top_relevance, "latency_ms": latency,
        })
        return

    top_relevance = retrieval_top_score(chunks)

    # --- Evidence manifest (see chat()): nothing supported -> say so, don't generate.
    manifest, manifest_note, insufficient = _assess_evidence(
        trace_id, request, chunks, planned, reranker, rerank_enabled, settings, observability, latency,
    )
    if insufficient is not None:
        yield _sse("sources", {"sources": []})
        yield _sse("delta", {"text": insufficient.answer})
        yield _sse("done", {
            "trace_id": trace_id, "answer_length": len(insufficient.answer), "blocked": False,
            "no_answer_reason": insufficient.no_answer_reason, "manifest": insufficient.manifest,
            "top_relevance": insufficient.top_relevance, "latency_ms": latency,
        })
        return
    manifest_dict = manifest.as_dict() if manifest is not None else None

    # --- Claim verification requires the FULL draft before anything can be
    # sent, so it takes the same buffer-then-emit-as-one-delta path already
    # used above for the LangGraph backend, instead of per-token streaming.
    if getattr(settings, "claim_verification_enabled", False):
        evidence, answer_plan = _assemble_evidence_and_plan(
            trace_id, request.query, chunks, settings, observability,
            evidence_assembler, answer_planner, latency,
        )
        yield _stage_sse("generation", "running")
        observability.start_span(trace_id, "generation")
        t0 = time.time()
        budget_report: dict = {}
        try:
            answer, sources, prompt_sent = generation.generate(
                request.query, chunks, answer_style=request.answer_style,
                evidence=evidence or None, answer_plan=answer_plan, manifest_note=manifest_note,
                **_gen_extras(
                    generation.generate, budget_sink=budget_report,
                    required_chunk_ids=required_chunk_ids(manifest),
                ),
            )
        except Exception as exc:
            _chat_event(EventType.ANSWER_FAILED, {
                "stage": "generation", "error_type": type(exc).__name__,
            })
            _chat_event(EventType.CHAT_FAILED, {"stage": "generation"})
            raise
        latency["generation_ms"] = round((time.time() - t0) * 1000, 2)
        observability.end_span(
            trace_id, "generation",
            data={
                "answer": answer, "prompt": prompt_sent,
                "context_modalities": _modality_counts(chunks), "token_budget": budget_report or None,
            },
        )
        _track_generation_usage(prompt_sent, answer, latency["generation_ms"], generation, settings, trace_id)
        yield _stage_sse("generation", "done")

        grounding = None
        if evidence:
            answer, grounding = _run_claim_pipeline(
                trace_id, request.query, answer, evidence, answer_plan, settings, observability,
                claim_extractor, claim_verifier, answer_repairer, citation_aligner, latency,
                manifest=manifest,
            )
            if abstained(grounding):
                refusal = _validation_abstain_response(
                    trace_id, request, answer, grounding, latency, observability, chunks,
                )
                yield _sse("sources", {"sources": []})
                yield _sse("delta", {"text": refusal.answer})
                yield _sse("done", {
                    "trace_id": trace_id, "answer_length": len(refusal.answer), "blocked": False,
                    "no_answer_reason": ABSTAIN_REASON,
                    "grounding": grounding.model_dump(mode="json"), "latency_ms": latency,
                })
                return

        answer = _guard_output(trace_id, request, answer, chunks, access, observability, latency)
        followup_plan = _plan_followups(request, answer, settings, access, latency, trace_id, observability)
        yield _sse("sources", {"sources": [s.model_dump(mode="json") for s in sources]})
        yield _sse("delta", {"text": answer})
        yield _sse("done", {
            "trace_id": trace_id, "answer_length": len(answer),
            "grounding": grounding.model_dump(mode="json") if grounding else None,
            "top_relevance": top_relevance, "manifest": manifest_dict, "degraded": degraded,
            "rerank": rerank_info,
            "answer_record": build_answer_record(
                answer=answer, grounding=grounding, manifest=manifest_dict, claim_verified=bool(grounding),
            ),
            "followups_status": followup_plan.status,
        })
        yield from followup_plan.tail(settings, latency, degraded)

        background_tasks.add_task(
            _evaluate_scoped,
            trace_id, request, chunks, answer, sources, latency,
            evaluation, mcp, observability, generation, grounding, evidence or None,
            tenant_id=getattr(access, "tenant_id", None),
        )
        return

    # --- Generation: streamed --------------------------------------------
    if cancellation.is_cancelled(trace_id):
        yield from _stopped_stream(trace_id, observability)
        return
    yield _stage_sse("generation", "running")
    observability.start_span(trace_id, "generation")
    t0 = time.time()
    budget_report: dict = {}
    try:
        sources, prompt_sent, deltas = generation.generate_stream(
            request.query, chunks, answer_style=request.answer_style, manifest_note=manifest_note,
            **_gen_extras(
                generation.generate_stream, trace_id=trace_id, budget_sink=budget_report,
                required_chunk_ids=required_chunk_ids(manifest),
            ),
        )
    except Exception as exc:
        _chat_event(EventType.ANSWER_FAILED, {
            "stage": "generation", "error_type": type(exc).__name__,
        })
        _chat_event(EventType.CHAT_FAILED, {"stage": "generation"})
        yield _stage_sse("generation", "error")
        raise

    # Sources are known before any token arrives — they come from context
    # assembly, not from the model — so the client can render citation chips
    # immediately rather than waiting for the answer to finish.
    yield _sse("sources", {"sources": [s.model_dump(mode="json") for s in sources]})

    answer_parts: list[str] = []
    # Output guardrail for a token stream (app/guardrails/streaming.py). `provisional` screens
    # secrets as tokens go out and corrects the whole text at the end if anything else is found;
    # `buffered` holds the answer until it has passed every check.
    stream_policy = get_guardrails().policy_for(getattr(access, "tenant_id", None))
    stream_guard = StreamGuard(stream_policy, known_secret_values(settings)) if stream_policy.enabled else None
    buffered = bool(stream_guard is not None and stream_policy.stream_policy == "buffered")
    try:
        for delta in deltas:
            if cancellation.is_cancelled(trace_id):
                # Stop reading from the model now; closing the generator drops
                # the HTTP stream to the LLM server rather than letting it run on.
                close = getattr(deltas, "close", None)
                if close:
                    close()
                # What was actually sent (secrets already removed), never the raw model text. The
                # held-back tail is released first (screened as a final chunk) so the user sees
                # everything that was generated up to the stop.
                if stream_guard is not None and not buffered:
                    tail = stream_guard.flush()
                    if tail:
                        yield _sse("delta", {"text": tail})
                partial = stream_guard.emitted if stream_guard is not None else "".join(answer_parts)
                latency["generation_ms"] = round((time.time() - t0) * 1000, 2)
                observability.end_span(
                    trace_id, "generation",
                    data={"answer": partial, "prompt": prompt_sent, "cancelled": True},
                )
                yield _stage_sse("generation", "error")
                yield from _stopped_stream(trace_id, observability, partial)
                return
            answer_parts.append(delta)
            if "generation_ttft_ms" not in latency:
                # First token from the model, measured from the start of the generation stage.
                latency["generation_ttft_ms"] = round((time.time() - t0) * 1000, 2)
            if stream_guard is None:
                latency.setdefault("ttft_ms", round((time.perf_counter() - started_at) * 1000, 2))
                yield _sse("delta", {"text": delta})
            elif not buffered:
                safe = stream_guard.feed(delta)
                if safe:
                    latency.setdefault("ttft_ms", round((time.perf_counter() - started_at) * 1000, 2))
                    yield _sse("delta", {"text": safe})
    except Exception as exc:
        # Tokens already reached the client — we cannot un-send them — so the
        # honest thing is to say the answer was interrupted, not to pretend it
        # completed. The trace is finalized as blocked here directly (rather
        # than via the background evaluator, which needs a complete answer to
        # score) so a poller watching this trace_id gets a terminal state
        # instead of spinning forever.
        if stream_guard is not None and not buffered:
            tail = stream_guard.flush()
            if tail:
                yield _sse("delta", {"text": tail})
        partial = stream_guard.emitted if stream_guard is not None else "".join(answer_parts)
        latency["generation_ms"] = round((time.time() - t0) * 1000, 2)
        observability.end_span(
            trace_id, "generation",
            data={"answer": partial, "prompt": prompt_sent, "error": public_error(exc)},
        )
        _chat_event(EventType.ANSWER_FAILED, {
            "stage": "generation_stream", "error_type": type(exc).__name__,
        })
        _chat_event(EventType.CHAT_FAILED, {"stage": "generation_stream"})
        yield _stage_sse("generation", "error")
        yield _sse("error", {"detail": "The answer was interrupted before it finished."})
        try:
            observability.finalize_trace(
                trace_id, answer=partial or FALLBACK_MESSAGE, blocked=True,
            )
        except KeyError:
            pass
        return

    raw_answer = "".join(answer_parts)
    # The finished answer, checked in full. The trace and the post-processing see THIS text.
    answer = _guard_output(trace_id, request, raw_answer, chunks, access, observability, latency)
    latency["generation_ms"] = round((time.time() - t0) * 1000, 2)
    observability.end_span(
        trace_id, "generation",
        data={
            "answer": answer,
            "prompt": prompt_sent,
            "context_modalities": _modality_counts(chunks),
            "token_budget": budget_report or None,
        },
    )
    if stream_guard is None:
        pass
    elif buffered:
        # Buffered policy: the user's first visible token is the whole checked answer.
        latency.setdefault("ttft_ms", round((time.perf_counter() - started_at) * 1000, 2))
        yield _sse("delta", {"text": answer})
    else:
        tail = stream_guard.flush()
        if tail:
            yield _sse("delta", {"text": tail})
        if answer != stream_guard.emitted:
            # The final check found something the running screen could not: tell the client to
            # replace what it is showing with the corrected text.
            yield _sse("replace", {"text": answer, "reason": "output_guardrail"})
    _track_generation_usage(prompt_sent, answer, latency["generation_ms"], generation, settings, trace_id)
    yield _stage_sse("generation", "done")

    followup_plan = _plan_followups(request, answer, settings, access, latency, trace_id, observability)

    # Tokens are already with the client, so a bad citation cannot be edited out;
    # it can be REPORTED, so the UI (or an audit) knows which markers to distrust.
    _checked, citation_report = _validate_default_citations(answer, sources, chunks, settings)
    yield _sse("done", {
        "trace_id": trace_id, "answer_length": len(answer), "top_relevance": top_relevance,
        "manifest": manifest_dict,
        # A token-streamed answer has not been claim-verified; the client must not present it as
        # verified, and (unless buffered) it was shown before its final output check.
        "provisional": not buffered, "claim_verified": False,
        "answer_budget": _answer_budget_note(budget_report, trace_id),
        "degraded": degraded,
        "rerank": rerank_info,
        "answer_record": build_answer_record(
            answer=answer, manifest=manifest_dict, claim_verified=False, provisional=not buffered,
        ),
        "latency_ms": dict(latency),
        "followups_status": followup_plan.status,
        "citation_check": citation_report.telemetry() if citation_report is not None else None,
        "citation_flags": (
            [c.as_dict() for c in citation_report.checks if c.action != "kept" or not c.location_valid]
            if citation_report is not None else None
        ),
    })
    # After `done` so time-to-last-token is unaffected; the client keeps reading
    # until the stream closes.
    yield from followup_plan.tail(settings, latency, degraded)
    latency["stream_total_ms"] = round((time.perf_counter() - started_at) * 1000, 2)

    # --- Asynchronous post-processing -------------------------------------
    # Evaluation (several LLM-judge calls) and the MCP decision never touch
    # the critical path to the user's first — or last — visible token. Reuses
    # the exact function ASYNC mode already schedules this way, so a streamed
    # answer is graded identically to an unstreamed one.
    background_tasks.add_task(
        _evaluate_scoped,
        trace_id, request, chunks, answer, sources, latency,
        evaluation, mcp, observability, generation,
        tenant_id=getattr(access, "tenant_id", None),
    )


# --- LangGraph workflow backend (WORKFLOW_BACKEND=langgraph) ---------------

def _state_to_response(state: WorkflowState) -> ChatResponse:
    latency = dict(state.get("latency", {}))
    latency["retry_count"] = float(state.get("retry_count", 0))

    # The langgraph backend produces its outcome here rather than through
    # _evaluate_decide_and_finalize, so it emits the same aggregate events —
    # otherwise flipping WORKFLOW_BACKEND would silently empty the dashboard.
    metrics_obj = state.get("metrics")
    blocked = bool(state.get("blocked"))
    _chat_event(
        EventType.ANSWER_FAILED if blocked else EventType.ANSWER_GENERATED,
        {
            "blocked": blocked,
            "model": getattr(get_settings(), "llm_model", None),
            "backend": "langgraph",
            "retry_count": state.get("retry_count", 0),
            "retrieved_count": len(state.get("chunks") or []),
            "retrieval_ms": latency.get("retrieval_ms"),
            "rerank_ms": latency.get("rerank_ms"),
            "rerank_used": "rerank_ms" in latency,
            "generation_ms": latency.get("generation_ms"),
            "evaluation_ms": latency.get("evaluation_ms"),
            "answer_length": len(state.get("final_answer") or ""),
            "faithfulness": metrics_obj.faithfulness if metrics_obj else None,
        },
    )
    _chat_event(EventType.CHAT_COMPLETED, {
        "blocked": blocked, "backend": "langgraph",
        "retry_count": state.get("retry_count", 0),
    })

    return ChatResponse(
        trace_id=state["trace_id"], mode=state["mode"],
        answer=state["final_answer"], blocked=state["blocked"],
        sources=state["final_sources"], metrics=state.get("metrics"),
        mcp_decision=state.get("mcp_decision"), latency_ms=latency,
        grounding=state.get("grounding"),
        no_answer_reason=state.get("no_answer_reason"),
        manifest=state["manifest"].as_dict() if state.get("manifest") is not None else None,
        top_relevance=retrieval_top_score(state.get("chunks") or []),
        suggested_followups=(
            [] if blocked else generate_followups(
                state.get("query", ""), state.get("final_answer", ""), get_settings(),
            )
        ),
    )


def _run_langgraph(
    request: ChatRequest, trace_id: str, background_tasks: BackgroundTasks,
    workflow: WorkflowService, observability: ObservabilityService, access=None,
) -> ChatResponse:
    if request.mode == ExecutionMode.SYNC:
        final_state = workflow.run(request, trace_id, access)
        return _state_to_response(final_state)

    # Async mode: today's linear-async returns the first-pass answer
    # immediately and only evaluates/decides in the background, which can't
    # preserve self-correction's premise (don't show an answer until the gate
    # passes or retries are exhausted). So for async+langgraph, the ENTIRE
    # graph — including retries — runs in the background, and the immediate
    # response is a placeholder; the client polls GET /api/traces/{trace_id}
    # for the final answer/metrics/mcp_decision. This is an intentional,
    # documented behavior difference from linear-async, scoped only to this
    # mode+backend combination — the ChatResponse schema is unchanged.
    background_tasks.add_task(_run_langgraph_background, workflow, request, trace_id, access)
    return ChatResponse(
        trace_id=trace_id, mode=request.mode, answer="", blocked=False,
        sources=[], metrics=None, mcp_decision=None, latency_ms={},
    )


def _run_langgraph_background(
    workflow: WorkflowService, request: ChatRequest, trace_id: str, access=None,
) -> None:
    try:
        workflow.run(request, trace_id, access)
    except Exception as exc:
        # Exceptions here can no longer surface as an HTTP 500 (the response
        # already went out), so log prominently rather than losing them
        # silently. Telemetry matters even more for the same reason: this failure
        # is invisible in request analytics, because the request already
        # returned 200.
        logger.exception("Background langgraph workflow run failed for trace %s", trace_id)
        from app.telemetry import track_exception

        _chat_event(EventType.CHAT_FAILED, {"stage": "workflow", "backend": "langgraph"})
        track_exception(exc, endpoint="/api/chat")
