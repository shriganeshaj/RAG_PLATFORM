"""
Node factories for the LangGraph self-correcting workflow. Each factory takes
the already-constructed service instance(s) it needs and returns a plain
`(WorkflowState) -> dict` callable (LangGraph's node contract) — no logic is
reimplemented here that already lives in retrieval/reranking/generation/
evaluation/mcp services; nodes only orchestrate those existing calls and
record the same observability spans the linear chat.py path records.
"""
from __future__ import annotations

import functools
import time
from typing import Callable

from app.core.config import get_settings
from app.core.llm_client import current_chat_model
from app.core.logger import get_logger
from app.core.tokens import count_tokens
from app.models.schemas import RetrievalStrategy
from app.services import answer_cache
from app.services.claims.grounding import build_grounding_info
from app.services.mcp.mcp_service import FALLBACK_MESSAGE
from app.services.claims.citations import validate_and_repair
from app.services.evidence.manifest import INSUFFICIENT_REASON, build_manifest, reconcile
from app.services.reranking.coverage_rerank import rerank_with_coverage
from app.services.response.enrichment import reranker_scored
from app.services.retrieval.planned_retrieval import run_planned_retrieval
from app.services.retrieval.query_classifier import get_query_classifier
from app.services.workflow.state import WorkflowState
from app.telemetry import track_usage

logger = get_logger(__name__)

NodeFn = Callable[[WorkflowState], dict]


class WorkflowCancelled(Exception):
    """The request was cancelled between two nodes; nothing further should run."""


# --- failure policy -------------------------------------------------------------------------------------
# Every node is wrapped once, in graph.py, with ONE of these policies:
#
#   core          no swallowing. retrieve / generate / evaluate / gate failing means there is no answer to
#                 give; the error propagates (and the request fails visibly) exactly as before.
#   optional      spell-check, rewrite, rerank, retrieval planning, answer planning. They only IMPROVE an
#                 answer. A failure is logged, noted in `degraded`, and the pipeline continues with what it
#                 had, so one flaky helper cannot destroy an otherwise valid answer.
#   verification  evidence building, claim extraction / verification, repair. These decide whether an answer
#                 may be shown, so a failure must never read as "verified": each has a FAIL-CLOSED stand-in
#                 below (claims unsupported, evidence empty, answer left unrepaired) that sends the answer
#                 down the existing abstain path instead of letting it through.
#
# All policies check for cancellation first, so a stopped request does not start another model call.

def _check_cancelled(state: WorkflowState) -> None:
    trace_id = state.get("trace_id")
    if trace_id:
        from app.services import cancellation

        if cancellation.is_cancelled(trace_id):
            raise WorkflowCancelled(trace_id)


def _record_failure(name: str, state: WorkflowState, observability, exc: BaseException) -> list[str]:
    from app.services.ingestion.limits import public_error

    logger.warning("Workflow node %r failed (%s); continuing under its failure policy.", name, type(exc).__name__, exc_info=True)
    try:
        span = _span_name(name, state.get("retry_count", 0))
        observability.end_span(state["trace_id"], span, data={"error": public_error(exc), "skipped": True})
    except Exception:  # noqa: BLE001 - the span may never have been opened
        pass
    return [*(state.get("degraded") or []), f"{name}_error"]


def guard_core(name: str, node: NodeFn) -> NodeFn:
    @functools.wraps(node)
    def guarded(state: WorkflowState) -> dict:
        _check_cancelled(state)
        return node(state)

    return guarded


def guard_optional(name: str, node: NodeFn, observability) -> NodeFn:
    @functools.wraps(node)
    def guarded(state: WorkflowState) -> dict:
        _check_cancelled(state)
        try:
            return node(state)
        except WorkflowCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - optional by definition
            return {"degraded": _record_failure(name, state, observability, exc)}

    return guarded


def guard_verification(name: str, node: NodeFn, observability, stand_in: Callable[[WorkflowState], dict]) -> NodeFn:
    @functools.wraps(node)
    def guarded(state: WorkflowState) -> dict:
        _check_cancelled(state)
        try:
            return node(state)
        except WorkflowCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - FAIL CLOSED: the stand-in can only make the answer less trusted
            update = dict(stand_in(state))
            update["degraded"] = _record_failure(name, state, observability, exc)
            return update

    return guarded


def stand_in_extract(state: WorkflowState) -> dict:
    """Extraction failed: verify the answer as ONE claim (what ClaimExtractor itself does on failure)."""
    from app.models.schemas import Claim

    return {"claims": [Claim(claim_id="C1", text=state.get("answer") or "")]}


def stand_in_verify(state: WorkflowState) -> dict:
    """Verification failed: no claim is supported. Never a pass."""
    from app.models.schemas import ClaimVerification, SupportType

    return {"claim_verifications": [
        ClaimVerification(
            claim_id=c.claim_id, claim_text=c.text, supported=False, support_type=SupportType.AMBIGUOUS,
            evidence_ids=[], confidence=0.0, note="Verification did not complete.",
        )
        for c in (state.get("claims") or [])
    ]}


def stand_in_repair(state: WorkflowState) -> dict:
    """Repair failed: keep the draft, but count the attempt so the loop still terminates (unverified -> abstain)."""
    return {"repair_count": state.get("repair_count", 0) + 1}


def stand_in_evidence(state: WorkflowState) -> dict:
    """Evidence assembly failed: nothing to verify against, so every claim will be unsupported."""
    return {"evidence": []}


def _modality_counts(chunks) -> dict[str, int]:
    """Per-modality tally recorded on retrieval/rerank/generation spans, so a
    langgraph trace explains its context set the same way the linear one does."""
    counts: dict[str, int] = {}
    for chunk in chunks:
        key = chunk.node_type.value
        counts[key] = counts.get(key, 0) + 1
    graph_added = sum(1 for c in chunks if c.retrieved_via == "graph")
    if graph_added:
        counts["from_graph"] = graph_added
    return counts


def _span_name(base: str, retry_count: int) -> str:
    """First pass keeps today's linear-path span/latency-key names exactly;
    retries get a distinct suffix so ObservabilityService.start_span's plain
    dict write (`trace.spans[name] = ...`) doesn't silently overwrite an
    earlier attempt's data."""
    return base if retry_count == 0 else f"{base}_attempt_{retry_count + 1}"


def escalate_params(
    top_k: int,
    strategy: RetrievalStrategy,
    rewrite_enabled: bool,
    rerank_enabled: bool,
    reason: str,
) -> tuple[int, RetrievalStrategy, bool, bool]:
    """Deterministic, network-free escalation ladder used by plan_node on a
    retry. Exactly one new lever is engaged per call (so traces show which
    lever a given retry attempt tried), in a fixed priority order:

      1. turn on query rewriting  (fixes ambiguous/underspecified queries)
      2. switch to HYBRID_RRF     (fixes single-source blind spots)
      3. turn on reranking        (fixes noisy top-k ordering)

    If a lever is already engaged, fall through to the next. If all three are
    already engaged, params are returned unchanged — plan_node widens the
    candidate pool as the last-resort lever in that case.

    `reason` (the MCPDecisionResult.reason that triggered this retry) is
    accepted but not yet used to vary the ladder — v1 uses one shared ladder
    regardless of whether the block was "low_faithfulness" or
    "low_context_precision". A future refinement could reorder levers per
    reason (e.g. precision-driven blocks might rationally want reranking
    before rewriting, since precision is about retrieval noise, not query
    ambiguity).
    """
    if not rewrite_enabled:
        return top_k, strategy, True, rerank_enabled
    if strategy != RetrievalStrategy.HYBRID_RRF:
        return top_k, RetrievalStrategy.HYBRID_RRF, rewrite_enabled, rerank_enabled
    if not rerank_enabled:
        return top_k, strategy, rewrite_enabled, True
    return top_k, strategy, rewrite_enabled, rerank_enabled


def _widened_pool(prev_retrieve_k: int, settings) -> int:
    """Last-resort lever once the escalation ladder is exhausted: widen the
    candidate pool fed into retrieval/fusion."""
    return prev_retrieve_k + settings.retrieval_candidate_k


def plan_node_factory(settings) -> NodeFn:
    def plan_node(state: WorkflowState) -> dict:
        retry_count = state.get("retry_count", 0)
        if retry_count == 0:
            top_k = state["request_top_k"] or settings.top_k
            strategy = state["request_strategy"] or RetrievalStrategy(settings.retrieval_strategy)
            spell_correct_enabled = (
                state["request_spell_correct"]
                if state["request_spell_correct"] is not None
                else settings.spell_correction_enabled
            )
            rewrite_enabled = (
                state["request_rewrite"]
                if state["request_rewrite"] is not None
                else settings.query_rewriting_enabled
            )
            rerank_enabled = (
                state["request_rerank"]
                if state["request_rerank"] is not None
                else settings.reranking_enabled
            )
            retrieve_k = max(top_k, settings.rerank_input_k) if rerank_enabled else top_k
        else:
            spell_correct_enabled = state.get("spell_correct_enabled", False)
            prev_strategy = state["strategy"]
            prev_rewrite = state["rewrite_enabled"]
            prev_rerank = state["rerank_enabled"]
            mcp_decision = state.get("mcp_decision")
            reason = mcp_decision.reason if mcp_decision is not None else ""
            top_k, strategy, rewrite_enabled, rerank_enabled = escalate_params(
                top_k=state["top_k"], strategy=prev_strategy,
                rewrite_enabled=prev_rewrite, rerank_enabled=prev_rerank, reason=reason,
            )
            base_retrieve_k = max(top_k, settings.rerank_input_k) if rerank_enabled else top_k
            ladder_exhausted = prev_rewrite and prev_strategy == RetrievalStrategy.HYBRID_RRF and prev_rerank
            if ladder_exhausted:
                retrieve_k = _widened_pool(state.get("retrieve_k", base_retrieve_k), settings)
            else:
                retrieve_k = base_retrieve_k
        return {
            "top_k": top_k, "strategy": strategy,
            "spell_correct_enabled": spell_correct_enabled,
            "rewrite_enabled": rewrite_enabled, "rerank_enabled": rerank_enabled,
            "retrieve_k": retrieve_k, "search_query": state["query"],
            # Config-driven only (no per-request/escalation dependence), so
            # recomputed identically every pass rather than special-cased to
            # pass 0 — see WorkflowState.grounded_pipeline_enabled.
            "grounded_pipeline_enabled": bool(getattr(settings, "claim_verification_enabled", False)),
            "answer_planning_enabled": bool(getattr(settings, "answer_planning_enabled", False)),
            "answer_repair_enabled": bool(getattr(settings, "answer_repair_enabled", False)),
            # The graph visits plan_retrieval when the LLM planner is on OR the free
            # deterministic plan is (see plan_retrieval_node for which one runs).
            "evidence_manifest_enabled": bool(getattr(settings, "evidence_manifest_enabled", False)),
            "retrieval_routing_enabled": bool(
                getattr(settings, "retrieval_routing_enabled", False)
                or getattr(settings, "deterministic_planning_enabled", False)
            ),
        }

    return plan_node


def spellcheck_node_factory(spell_corrector, observability) -> NodeFn:
    def spellcheck_node(state: WorkflowState) -> dict:
        trace_id = state["trace_id"]
        retry_count = state.get("retry_count", 0)
        span = _span_name("spellcheck", retry_count)
        observability.start_span(trace_id, span)
        t0 = time.time()
        corrected = spell_corrector.correct(state["search_query"])
        latency = {**state.get("latency", {}), f"{span}_ms": round((time.time() - t0) * 1000, 2)}
        observability.end_span(
            trace_id, span, data={"original": state["search_query"], "corrected": corrected},
        )
        return {"search_query": corrected, "latency": latency}

    return spellcheck_node


def rewrite_node_factory(rewriter, observability) -> NodeFn:
    def rewrite_node(state: WorkflowState) -> dict:
        trace_id = state["trace_id"]
        retry_count = state.get("retry_count", 0)
        span = _span_name("rewrite", retry_count)
        observability.start_span(trace_id, span)
        t0 = time.time()
        pre_rewrite_query = state["search_query"]
        search_query = rewriter.rewrite(pre_rewrite_query)
        latency = {**state.get("latency", {}), f"{span}_ms": round((time.time() - t0) * 1000, 2)}
        observability.end_span(
            trace_id, span, data={"original": pre_rewrite_query, "rewritten": search_query},
        )
        return {"search_query": search_query, "latency": latency}

    return rewrite_node


def retrieve_node_factory(retrieval, observability, settings, multi_hop_planner=None) -> NodeFn:
    def retrieve_node(state: WorkflowState) -> dict:
        trace_id = state["trace_id"]
        retry_count = state.get("retry_count", 0)
        span = _span_name("retrieval", retry_count)
        observability.start_span(trace_id, span)
        t0 = time.time()
        planned = run_planned_retrieval(
            retrieval, retrieval_plan=state.get("retrieval_plan"), multi_hop_planner=multi_hop_planner,
            query=state["search_query"], collection_id=state["collection_id"],
            top_k=state["retrieve_k"], document_id=state.get("document_id"),
            strategy=state["strategy"], modalities=state.get("modalities"),
            expand_graph=state.get("expand_graph"),
            expand_entities=state.get("expand_entities"),
            # The caller's authorization scope, pushed into the stores as a
            # pre-filter exactly as the linear backend does. Omitting it is what
            # made restricted documents reachable on this backend.
            access=state.get("access"),
        )
        result = planned.result
        chunks = result.chunks
        latency = {**state.get("latency", {}), f"{span}_ms": round((time.time() - t0) * 1000, 2)}
        # Per-stage retrieval latency, for parity with the linear backend.
        # Prefixed with the retry-aware span name so attempt 1 and attempt 2
        # report separately rather than overwriting each other.
        for stage, value in (result.timings or {}).items():
            latency[f"{span}_{stage}_ms"] = round(value, 2)
        pre_rerank_ids = [c.chunk_id for c in chunks]
        span_data = {
                "strategy": state["strategy"].value,
                "top_k": state["retrieve_k"],
                "embedding_version": getattr(settings, "embedding_version", None),
                "filters": {
                    "collection_id": state["collection_id"],
                    "document_id": state.get("document_id"),
                    "modalities": [m.value for m in (state.get("modalities") or [])] or None,
                },
                "chunk_count": len(chunks),
                "chunk_ids": pre_rerank_ids,
                "scores": [round(c.score, 6) for c in chunks],
                "modality_counts": _modality_counts(chunks),
                "query_intent": (
                    {
                        "preferred_modalities": [
                            m.value for m in result.intent.preferred_modalities
                        ],
                        "reason": result.intent.reason,
                    }
                    if result.intent and result.intent.has_preference else None
                ),
                "graph_expansion": result.expansion or None,
                "hops": planned.hops,
                "planning": planned.telemetry() if hasattr(planned, "telemetry") else None,
                # Escalated params, so a retried retrieval span is visibly
                # different from attempt 1's in the trace.
                "rewrite_enabled": state["rewrite_enabled"],
                "rerank_enabled": state["rerank_enabled"],
                "retry_count": retry_count,
        }
        # Counts, cache hit, fallbacks, routing and diversity statistics.
        span_data.update(result.telemetry())
        access = state.get("access")
        if access is not None and hasattr(access, "telemetry"):
            span_data["authorization"] = access.telemetry()
        observability.end_span(trace_id, span, data=span_data)
        return {
            "chunks": chunks, "pre_rerank_chunk_ids": pre_rerank_ids, "latency": latency,
            "retrieval_hops": state.get("retrieval_hops", []) + planned.hops,
            "planned_subqueries": list(getattr(planned, "subqueries", None) or []),
            "retrieval_fallbacks": list(result.fallbacks or []),
        }

    return retrieve_node


def plan_retrieval_node_factory(retrieval_planner, observability, settings=None) -> NodeFn:
    def plan_retrieval_node(state: WorkflowState) -> dict:
        trace_id = state["trace_id"]
        retry_count = state.get("retry_count", 0)
        span = _span_name("retrieval_planning", retry_count)
        observability.start_span(trace_id, span)
        t0 = time.time()
        # Same gating as the linear pipeline (api/chat.py::_plan_retrieval): the
        # deterministic classifier settles what it can at no cost; the LLM planner
        # runs only when it is enabled AND the classifier cannot decide.
        node_settings = settings if settings is not None else get_settings()
        routing_enabled = bool(getattr(node_settings, "retrieval_routing_enabled", False))
        classifier = get_query_classifier()
        classification = (
            classifier.classify(state["query"])
            if getattr(node_settings, "query_classification_enabled", False) else None
        )
        if classification is not None and (not routing_enabled or not classifier.needs_llm_plan(classification)):
            plan = classification.to_plan()
            planner_used = "deterministic"
        elif routing_enabled:
            plan = retrieval_planner.plan(state["search_query"])
            planner_used = "llm"
        else:
            plan = None
            planner_used = "none"
        latency = {**state.get("latency", {}), f"{span}_ms": round((time.time() - t0) * 1000, 2)}
        data = {"planner": planner_used}
        if plan is not None:
            data.update({
                "task_type": plan.task_type.value,
                "retrieval_strategy": plan.retrieval_strategy.value,
                "comparison_entities": plan.comparison_entities,
                "requires_multi_hop": plan.requires_multi_hop,
                "requires_calculation": plan.requires_calculation,
            })
        observability.end_span(trace_id, span, data=data)
        return {"retrieval_plan": plan, "latency": latency}

    return plan_retrieval_node


def rerank_node_factory(reranker, observability) -> NodeFn:
    def rerank_node(state: WorkflowState) -> dict:
        trace_id = state["trace_id"]
        retry_count = state.get("retry_count", 0)
        span = _span_name("rerank", retry_count)
        observability.start_span(trace_id, span)
        t0 = time.time()
        chunks, coverage = rerank_with_coverage(
            reranker, state["search_query"], state["chunks"], state["top_k"],
        )
        latency = {**state.get("latency", {}), f"{span}_ms": round((time.time() - t0) * 1000, 2)}
        pre_rerank_ids = state.get("pre_rerank_chunk_ids", [])
        span_data = {
            "candidates_in": len(pre_rerank_ids),
            "pre_order": pre_rerank_ids,
            "post_order": [c.chunk_id for c in chunks],
            "scores": [round(c.score, 6) for c in chunks],
            "modality_counts": _modality_counts(chunks),
        }
        if coverage is not None:
            span_data["coverage"] = coverage.telemetry()
        # The reranker's own measurement (scored count, its latency, cache hit,
        # timeouts). Reranking is the most expensive stage on either backend, so
        # it has to be as measurable here as it is on the linear path.
        stats = getattr(reranker, "last_stats", None)
        if stats is not None:
            span_data.update(stats.as_dict())
        observability.end_span(trace_id, span, data=span_data)
        return {"chunks": chunks, "latency": latency}

    return rerank_node


def generate_node_factory(generation, observability, settings=None) -> NodeFn:
    def generate_node(state: WorkflowState) -> dict:
        trace_id = state["trace_id"]
        retry_count = state.get("retry_count", 0)
        span = _span_name("generation", retry_count)
        observability.start_span(trace_id, span)
        t0 = time.time()
        if answer_cache.enabled() and state.get("grounded_pipeline_enabled"):
            # Off by default. A hit has re-proved that it still applies (see services/answer_cache.py); it replaces
            # generation, claim verification, repair and alignment, and nothing after them.
            hit = answer_cache.get_answer_cache().lookup(state)
            if hit is not None:
                latency = {**state.get("latency", {}), f"{span}_ms": round((time.time() - t0) * 1000, 2)}
                observability.end_span(trace_id, span, data={"answer": hit.answer, "prompt": "", "answer_cache": "hit"})
                return {
                    "answer": hit.answer, "sources": hit.sources, "prompt_sent": "", "latency": latency,
                    "answer_cache_hit": True, "claims": [], "claim_verifications": [],
                    # The CURRENT evidence is attached; the stored entry holds none.
                    "grounding": hit.grounding.model_copy(update={"evidence": list(state.get("evidence") or [])}),
                }
        extra = {"manifest_note": state["manifest_note"]} if state.get("manifest_note") else {}
        answer, sources, prompt_sent = generation.generate(
            state["query"], state["chunks"],
            answer_style=state.get("answer_style") or "auto",
            evidence=state.get("evidence"),
            answer_plan=state.get("answer_plan"),
            **extra,
        )
        if (
            not state.get("grounded_pipeline_enabled")
            and getattr(settings, "citation_validation_enabled", False) and sources
        ):
            # No claim verification on this path: markers are positional, so
            # check them against the sources actually returned.
            by_id = {c.chunk_id: c for c in state["chunks"]}
            ordered = [by_id[s.chunk_id] for s in sources if s.chunk_id in by_id]
            if len(ordered) == len(sources):
                answer, _ = validate_and_repair(
                    answer, ordered, positional=True,
                    repair=bool(getattr(settings, "citation_support_check_enabled", False)),
                )
        generation_ms = round((time.time() - t0) * 1000, 2)
        latency = {**state.get("latency", {}), f"{span}_ms": generation_ms}
        observability.end_span(
            trace_id, span,
            data={
                "answer": answer, "prompt": prompt_sent,
                "context_modalities": _modality_counts(state["chunks"]),
            },
        )
        # Estimated token counts (see TelemetryUsage's docstring) — each
        # retry in this graph really did cost real tokens/latency, so each
        # attempt gets its own usage row rather than only the last one.
        # Wrapped: usage tracking must never break the generation node.
        try:
            compression = getattr(generation, "last_compression", None)
            track_usage(
                model=current_chat_model(get_settings()),
                input_tokens=count_tokens(prompt_sent or ""),
                output_tokens=count_tokens(answer or ""),
                latency_ms=generation_ms,
                compression_ratio=compression.ratio if compression else None,
                tokens_saved=(
                    max(0, compression.tokens_before - compression.tokens_after)
                    if compression else None
                ),
                trace_id=trace_id,
            )
        except Exception:  # noqa: BLE001
            logger.debug("Usage tracking failed for this generation node.", exc_info=True)
        out = {"answer": answer, "sources": sources, "prompt_sent": prompt_sent, "latency": latency}
        if state.get("answer_cache_hit"):
            out["answer_cache_hit"] = False      # a retry after a blocked cached answer generates for real
        return out

    return generate_node


def build_evidence_node_factory(evidence_assembler, observability) -> NodeFn:
    def build_evidence_node(state: WorkflowState) -> dict:
        trace_id = state["trace_id"]
        retry_count = state.get("retry_count", 0)
        span = _span_name("evidence_assembly", retry_count)
        observability.start_span(trace_id, span)
        t0 = time.time()
        evidence = evidence_assembler.assemble(state["chunks"])
        latency = {**state.get("latency", {}), f"{span}_ms": round((time.time() - t0) * 1000, 2)}
        observability.end_span(
            trace_id, span,
            data={"evidence_count": len(evidence), "evidence_ids": [e.evidence_id for e in evidence]},
        )
        return {"evidence": evidence, "latency": latency}

    return build_evidence_node


def answer_plan_node_factory(answer_planner, observability) -> NodeFn:
    def answer_plan_node(state: WorkflowState) -> dict:
        trace_id = state["trace_id"]
        retry_count = state.get("retry_count", 0)
        span = _span_name("answer_planning", retry_count)
        observability.start_span(trace_id, span)
        t0 = time.time()
        plan = answer_planner.plan(state["query"], state.get("evidence") or [])
        latency = {**state.get("latency", {}), f"{span}_ms": round((time.time() - t0) * 1000, 2)}
        observability.end_span(
            trace_id, span,
            data={
                "task_type": plan.task_type.value,
                "required_operations": plan.required_operations,
                "answer_structure": plan.answer_structure,
            },
        )
        return {"answer_plan": plan, "latency": latency}

    return answer_plan_node


def extract_claims_node_factory(claim_extractor, observability) -> NodeFn:
    def extract_claims_node(state: WorkflowState) -> dict:
        trace_id = state["trace_id"]
        repair_count = state.get("repair_count", 0)
        span = "claim_extraction" if repair_count == 0 else f"claim_extraction_repair_{repair_count}"
        observability.start_span(trace_id, span)
        t0 = time.time()
        claims = claim_extractor.extract(state["query"], state["answer"])
        latency = {**state.get("latency", {}), f"{span}_ms": round((time.time() - t0) * 1000, 2)}
        observability.end_span(trace_id, span, data={"claim_count": len(claims)})
        return {"claims": claims, "latency": latency}

    return extract_claims_node


def verify_claims_node_factory(claim_verifier, observability) -> NodeFn:
    def verify_claims_node(state: WorkflowState) -> dict:
        trace_id = state["trace_id"]
        repair_count = state.get("repair_count", 0)
        span = "claim_verification" if repair_count == 0 else f"claim_verification_repair_{repair_count}"
        observability.start_span(trace_id, span)
        t0 = time.time()
        verifications = claim_verifier.verify(state.get("claims") or [], state.get("evidence") or [])
        latency = {**state.get("latency", {}), f"{span}_ms": round((time.time() - t0) * 1000, 2)}
        supported = sum(1 for v in verifications if v.supported)
        unsupported = sum(1 for v in verifications if v.support_type.value == "unsupported")
        contradicted = sum(1 for v in verifications if v.support_type.value == "contradicted")
        observability.end_span(
            trace_id, span,
            data={
                "claim_count": len(verifications), "supported": supported,
                "unsupported": unsupported, "contradicted": contradicted,
            },
        )
        return {"claim_verifications": verifications, "latency": latency}

    return verify_claims_node


def repair_answer_node_factory(answer_repairer, observability) -> NodeFn:
    """The single place `repair_count` increments — mirrors gate_node's role
    for `retry_count`. Loops back to extract_claims (not straight to
    verify_claims) because the repaired text is different prose: its claims
    must be re-identified, not re-verified as the pre-repair claim objects —
    see graph.py's edge for this node."""

    def repair_answer_node(state: WorkflowState) -> dict:
        trace_id = state["trace_id"]
        repair_count = state.get("repair_count", 0)
        span = f"answer_repair_{repair_count + 1}"
        observability.start_span(trace_id, span)
        t0 = time.time()
        repaired = answer_repairer.repair(
            state["query"], state["answer"], state.get("evidence") or [],
            state.get("claim_verifications") or [],
        )
        latency = {**state.get("latency", {}), f"{span}_ms": round((time.time() - t0) * 1000, 2)}
        observability.end_span(trace_id, span, data={"answer": repaired})
        return {"answer": repaired, "repair_count": repair_count + 1, "latency": latency}

    return repair_answer_node


def align_citations_node_factory(citation_aligner, observability, settings) -> NodeFn:
    from app.services.claims.validation import apply_validation
    def align_citations_node(state: WorkflowState) -> dict:
        trace_id = state["trace_id"]
        span = "citation_alignment"
        observability.start_span(trace_id, span)
        t0 = time.time()
        evidence = state.get("evidence") or []
        answer = state["answer"]
        verifications = state.get("claim_verifications") or []
        citation_mappings = []
        if getattr(settings, "citation_alignment_enabled", False):
            answer, citation_mappings = citation_aligner.align_per_claim(answer, evidence, verifications)
        plan = state.get("answer_plan")
        grounding = build_grounding_info(
            verifications=verifications,
            evidence=evidence,
            task_type=plan.task_type if plan else None,
            repair_attempts=state.get("repair_count", 0),
            generation_prompt_version=getattr(settings, "generation_prompt_version", ""),
            claim_verifier_prompt_version=getattr(settings, "claim_verifier_prompt_version", ""),
            citation_mappings=citation_mappings,
            answer=answer,
        )
        manifest = state.get("manifest")
        if manifest is not None:
            manifest.bind_evidence_ids(evidence)
            reconcile(manifest, verifications, answer)
        # Citation validation + the verdict (may replace the draft with an abstention).
        answer, grounding = apply_validation(answer, grounding, settings, manifest)
        latency = {**state.get("latency", {}), f"{span}_ms": round((time.time() - t0) * 1000, 2)}
        observability.end_span(
            trace_id, span,
            data={
                "verified": grounding.verified, "claim_support_rate": grounding.claim_support_rate,
                "verdict": grounding.verdict, "verdict_reason": grounding.verdict_reason,
                "invalid_citations_removed": grounding.invalid_citations_removed,
            },
        )
        return {"answer": answer, "grounding": grounding, "latency": latency}

    return align_citations_node


def finalize_abstain_node_factory(observability) -> NodeFn:
    """Terminal node for a draft the validation step withheld. No evaluation and
    no MCP gate: there is no draft to score, and retrying retrieval would not
    make an unverifiable claim verifiable."""
    from app.services.claims.validation import ABSTAIN_REASON

    def finalize_abstain_node(state: WorkflowState) -> dict:
        observability.finalize_trace(
            state["trace_id"], answer=state["answer"], blocked=False,
            retry_count=state.get("retry_count", 0),
        )
        return {
            "final_answer": state["answer"], "final_sources": [], "blocked": False,
            "no_answer_reason": ABSTAIN_REASON,
        }

    return finalize_abstain_node


def assess_evidence_node_factory(reranker, observability, settings) -> NodeFn:
    """Parity with the linear pipeline's `_assess_evidence`: before generating,
    work out which parts of the question the retrieved evidence supports. When
    NOTHING is supported the graph ends here with an explicit insufficient-evidence
    answer rather than generating one."""

    def assess_evidence_node(state: WorkflowState) -> dict:
        trace_id = state["trace_id"]
        retry_count = state.get("retry_count", 0)
        span = _span_name("evidence_manifest", retry_count)
        t0 = time.time()
        manifest = build_manifest(
            state["query"], state.get("chunks") or [], state.get("planned_subqueries") or [],
            calibrated=bool(state.get("rerank_enabled") and reranker_scored(reranker)),
            supported_min=float(getattr(settings, "manifest_supported_min", 0.5)),
            partial_min=float(getattr(settings, "manifest_partial_min", 0.2)),
        )
        latency = {**state.get("latency", {}), f"{span}_ms": round((time.time() - t0) * 1000, 2)}
        observability.start_span(trace_id, span)
        observability.end_span(trace_id, span, data=manifest.telemetry())
        update: dict = {"manifest": manifest, "manifest_note": manifest.prompt_note(), "latency": latency}
        if manifest.nothing_supported:
            update["answer"] = manifest.insufficient_message()
            update["no_answer_reason"] = INSUFFICIENT_REASON
        return update

    return assess_evidence_node


def finalize_insufficient_node_factory(observability) -> NodeFn:
    """Terminal node for a question none of whose required facts has evidence. As
    with an abstention there is no draft to score and retrying retrieval would not
    conjure evidence the knowledge base does not hold."""

    def finalize_insufficient_node(state: WorkflowState) -> dict:
        observability.finalize_trace(
            state["trace_id"], answer=state["answer"], blocked=False,
            retry_count=state.get("retry_count", 0),
        )
        return {
            "final_answer": state["answer"], "final_sources": [], "blocked": False,
            "no_answer_reason": INSUFFICIENT_REASON,
        }

    return finalize_insufficient_node


def evaluate_node_factory(evaluation, observability) -> NodeFn:
    def evaluate_node(state: WorkflowState) -> dict:
        trace_id = state["trace_id"]
        retry_count = state.get("retry_count", 0)
        span = _span_name("evaluation", retry_count)
        observability.start_span(trace_id, span)
        t0 = time.time()
        metrics = evaluation.evaluate(
            query=state["query"], chunks=state["chunks"], answer=state["answer"],
            ground_truth=state.get("ground_truth"), evidence=state.get("evidence"),
        )
        latency = {**state.get("latency", {}), f"{span}_ms": round((time.time() - t0) * 1000, 2)}
        observability.end_span(trace_id, span, data={"metrics": metrics.model_dump()})
        observability.set_metrics(trace_id, metrics)
        return {"metrics": metrics, "latency": latency}

    return evaluate_node


def gate_node_factory(mcp, observability) -> NodeFn:
    """Calls MCPService.decide() and is the single place `retry_count`
    increments (+1 on block, unchanged on allow). Kept here rather than in a
    graph.py routing function, since LangGraph conditional-edge routers must
    stay pure `(state) -> str` and cannot themselves emit state updates."""

    def gate_node(state: WorkflowState) -> dict:
        trace_id = state["trace_id"]
        retry_count = state.get("retry_count", 0)
        span = _span_name("gate", retry_count)
        observability.start_span(trace_id, span)
        tenant_id = getattr(state.get("access"), "tenant_id", None)
        try:
            decision = mcp.decide(state["metrics"], tenant_id=tenant_id)
        except TypeError:                       # a gate without per-tenant thresholds (older/substituted)
            decision = mcp.decide(state["metrics"])
        observability.set_mcp_decision(trace_id, decision)
        new_retry_count = retry_count if decision.allow else retry_count + 1
        observability.end_span(
            trace_id, span,
            data={"allow": decision.allow, "reason": decision.reason, "retry_count": new_retry_count},
        )
        if decision.allow:
            logger.info("MCP ALLOWED the response (attempt %d).", retry_count + 1)
        else:
            logger.warning(
                "MCP BLOCKED the response (attempt %d). Metrics: %s",
                retry_count + 1, state["metrics"].model_dump(),
            )
        # A retry only helps if it can change what the model is shown. If the
        # attempt that was just blocked was generated from EXACTLY the chunks the
        # attempt before it was, another pass retrieves the same evidence and asks
        # the same question: a repeat, not a retry. Remember what this attempt saw.
        final_ids = [c.chunk_id for c in (state.get("chunks") or [])]
        previous_ids = state.get("previous_final_chunk_ids")
        exhausted = bool(
            not decision.allow and previous_ids is not None and set(final_ids) == set(previous_ids)
        )
        if exhausted:
            logger.warning(
                "Retry produced the same %d chunk(s) as the blocked attempt before it; "
                "retrieval is exhausted, falling back instead of repeating it.", len(final_ids),
            )
        return {
            "mcp_decision": decision, "retry_count": new_retry_count,
            "previous_final_chunk_ids": final_ids, "retrieval_exhausted": exhausted,
        }

    return gate_node


def finalize_allow_node_factory(observability) -> NodeFn:
    def finalize_allow_node(state: WorkflowState) -> dict:
        # The same output guardrail the linear pipeline applies: this is where this backend's
        # answer becomes final, so it is checked here, before the trace stores it.
        from app.guardrails.pipeline import apply_output_guard

        answer = apply_output_guard(
            observability, state["trace_id"], state.get("query", ""), state["answer"],
            state.get("chunks") or [], state.get("access"),
        )
        observability.finalize_trace(
            state["trace_id"], answer=answer, blocked=False,
            retry_count=state.get("retry_count", 0),
        )
        if answer_cache.enabled():
            # The one point where a complete, verified, gated, guarded answer exists -- never earlier, so no partial
            # or streaming output can reach the cache. Refusals, degraded and unverified answers are rejected inside.
            try:
                answer_cache.get_answer_cache().store_answer({**state, "blocked": False}, answer)
            except Exception:  # noqa: BLE001 -- a cache problem must never fail an answer that is already final
                logger.debug("Answer cache store failed.", exc_info=True)
        return {"final_answer": answer, "final_sources": state["sources"], "blocked": False}

    return finalize_allow_node


def finalize_fallback_node_factory(generation, observability, settings) -> NodeFn:
    def finalize_fallback_node(state: WorkflowState) -> dict:
        if settings.llm_fallback_message_enabled:
            final_answer = generation.generate_fallback(state["query"])
        else:
            final_answer = FALLBACK_MESSAGE
        observability.finalize_trace(
            state["trace_id"], answer=final_answer, blocked=True,
            retry_count=state.get("retry_count", 0),
        )
        return {"final_answer": final_answer, "final_sources": [], "blocked": True}

    return finalize_fallback_node
