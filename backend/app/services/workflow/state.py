"""
State schema for the LangGraph self-correcting workflow (WORKFLOW_BACKEND=
langgraph). A TypedDict, not a Pydantic model: LangGraph nodes return partial
dicts of the keys they update, which the runtime shallow-merges (last-write-
wins per key) into the running state — that maps directly onto
`TypedDict(total=False)`. Individual values (chunks, metrics, mcp_decision)
stay the existing Pydantic models from app.models.schemas; only the outer
container is a TypedDict.

Every node must return NEW dict/list objects for any key it updates (e.g.
`{**state["latency"], "retrieval_ms": x}`), never mutate `state["latency"]`/
`state["chunks"]` in place and rely on the reference — in-place mutation only
happens to work today because `.invoke()` runs synchronously in-process; it
is not the semantics LangGraph documents and would break under a future
checkpointer/distributed executor.
"""
from __future__ import annotations

from typing import Optional, TypedDict

from app.models.schemas import (
    AnswerPlan,
    Claim,
    ClaimVerification,
    EvaluationMetrics,
    EvidenceItem,
    ExecutionMode,
    GroundingInfo,
    MCPDecisionResult,
    RetrievalPlan,
    RetrievalStrategy,
    RetrievedChunk,
    SourceAttribution,
)


class WorkflowState(TypedDict, total=False):
    # --- Immutable inputs: set once before graph.invoke(), never mutated ---
    trace_id: str
    query: str                              # original user query
    collection_id: str
    document_id: Optional[str]
    ground_truth: Optional[str]
    mode: ExecutionMode
    request_top_k: Optional[int]
    request_strategy: Optional[RetrievalStrategy]
    request_spell_correct: Optional[bool]
    request_rewrite: Optional[bool]
    request_rerank: Optional[bool]
    # Explicit modality filter and graph-expansion override, passed straight
    # through from the request — the escalation ladder never changes them, so
    # a caller asking for "tables only" gets tables only on every retry too.
    modalities: Optional[list]
    expand_graph: Optional[bool]
    # Entity-graph expansion override. Present for parity with the linear
    # backend, which has always forwarded it; this backend silently dropped it,
    # so `expand_entities=true` on a request was honoured on one backend and
    # ignored on the other.
    expand_entities: Optional[bool]
    # Answer shape; the escalation ladder never changes it, so a caller
    # asking for one line gets one line on every retry too.
    answer_style: Optional[str]
    # The caller's resolved authorization scope
    # (app.auth.authorization.AccessScope), set once by WorkflowService.run
    # from what the endpoint already authorized. It is an IMMUTABLE input: the
    # escalation ladder widens retrieval parameters on retry, and it must never
    # be able to widen who the caller is — so no node returns this key.
    #
    # It is in the state at all because retrieve_node has to push it into the
    # stores. Without it the LangGraph backend performed the collection-level
    # check at the endpoint and then retrieved with NO document-level filter,
    # so a restricted document was reachable on this backend while being
    # correctly hidden on the linear one.
    access: Optional[object]
    max_retry_loops: int
    # Ignored unless grounded_pipeline_enabled — see plan_node_factory.
    max_repair_attempts: int

    # --- Effective, mutable pipeline params: (re)computed by plan_node ---
    top_k: int
    strategy: RetrievalStrategy
    spell_correct_enabled: bool
    rewrite_enabled: bool
    rerank_enabled: bool
    retrieve_k: int
    search_query: str
    # Set ONCE by plan_node's pass-0 branch (config-driven, not escalated on
    # retry — see that factory) and left untouched on every later pass, since
    # an unreturned TypedDict key simply persists across the merge. When
    # False, generate/gate route straight past every node below exactly as
    # the pre-upgrade graph did — see route_after_rerank/route_after_generate
    # in graph.py.
    grounded_pipeline_enabled: bool
    answer_planning_enabled: bool
    answer_repair_enabled: bool
    retrieval_routing_enabled: bool
    # Config-driven like the flags above: assess the retrieved evidence against
    # what the question requires before generating (services/evidence/manifest.py).
    evidence_manifest_enabled: bool

    # --- Pipeline outputs: overwritten wholesale each pass ---
    chunks: list[RetrievedChunk]
    pre_rerank_chunk_ids: list[str]
    # Sources that failed or timed out during the latest retrieval ("bm25_timeout", ...). An answer built on a degraded
    # retrieval is never put in the answer cache.
    retrieval_fallbacks: list[str]
    # True when `answer` was served from the answer cache (services/answer_cache.py) rather than generated.
    answer_cache_hit: bool
    # Set by plan_retrieval_node when retrieval_routing_enabled — read by
    # retrieve_node to route dual_entity/multi_hop retrieval (Phase 2 §2-6).
    retrieval_plan: Optional[RetrievalPlan]
    retrieval_hops: list[dict]
    # The decomposition retrieve_node used (index-aligned with
    # RetrievedChunk.subqueries), the evidence manifest built from it, and the
    # note the generator is given. `manifest` is an EvidenceManifest.
    planned_subqueries: list
    # The chunks the previous gated attempt was generated from, and whether the
    # attempt just blocked saw exactly the same ones (see gate_node_factory).
    previous_final_chunk_ids: list[str]
    retrieval_exhausted: bool
    manifest: Optional[object]
    manifest_note: str
    answer: str
    sources: list[SourceAttribution]
    prompt_sent: str
    metrics: Optional[EvaluationMetrics]
    mcp_decision: Optional[MCPDecisionResult]

    # --- Grounded synthesis / claim verification (optional; see
    # grounded_pipeline_enabled above) ---
    evidence: list[EvidenceItem]
    answer_plan: Optional[AnswerPlan]
    claims: list[Claim]
    claim_verifications: list[ClaimVerification]
    grounding: Optional[GroundingInfo]

    # --- Loop control ---
    retry_count: int
    # Separate counter for the claim-verification repair loop (verify_claims
    # <-> repair_answer), nested INSIDE one pass of the retry_count loop
    # above — the two loops guard different things and must not share a
    # counter.
    repair_count: int

    # Set by the validation step when it withholds the draft (see
    # services/claims/validation.py); carried to ChatResponse.no_answer_reason.
    no_answer_reason: Optional[str]

    # --- Terminal result: set only by the finalize_* nodes ---
    final_answer: str
    final_sources: list[SourceAttribution]
    blocked: bool

    # --- Bookkeeping ---
    # Optional stages that failed and were skipped ("rerank_error", ...): the answer was still produced, with
    # less than the full pipeline behind it. Surfaced to the client like the linear path's `degraded`.
    degraded: list[str]
    # Set when the request was cancelled between nodes (client stop / disconnect): nothing further ran.
    cancelled: bool
    latency: dict[str, float]
