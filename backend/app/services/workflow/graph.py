"""
Builds the LangGraph StateGraph for the self-correcting workflow backend.

Linear edges: plan -> [rewrite?] -> retrieve -> [rerank?] -> generate ->
evaluate -> gate. The gate's conditional edge is the self-correction loop:
allow -> finalize_allow, blocked-with-retries-remaining -> back to plan,
retries-exhausted -> finalize_fallback.

When grounded_pipeline_enabled (Settings.claim_verification_enabled), a
second, optional stretch of nodes is spliced in between rerank and evaluate:
[rerank?] -> build_evidence -> [answer_plan?] -> generate -> extract_claims ->
verify_claims -> (pass -> align_citations | repair -> repair_answer ->
extract_claims) -> align_citations -> evaluate. When the flag is off, routing
skips straight past all of it — rerank/retrieve -> generate -> evaluate,
IDENTICAL to the pre-upgrade graph, so this ships inert by default. This is a
SEPARATE loop (repair_count) nested inside one pass of the retry_count loop
above; see WorkflowState's docstring for why they use different counters.
"""
from __future__ import annotations

from dataclasses import dataclass

from langgraph.graph import END, StateGraph

from app.services.workflow.nodes import (
    guard_core,
    guard_optional,
    guard_verification,
    stand_in_evidence,
    stand_in_extract,
    stand_in_repair,
    stand_in_verify,
    align_citations_node_factory,
    answer_plan_node_factory,
    assess_evidence_node_factory,
    build_evidence_node_factory,
    evaluate_node_factory,
    extract_claims_node_factory,
    finalize_abstain_node_factory,
    finalize_allow_node_factory,
    finalize_fallback_node_factory,
    finalize_insufficient_node_factory,
    gate_node_factory,
    generate_node_factory,
    plan_node_factory,
    plan_retrieval_node_factory,
    repair_answer_node_factory,
    rerank_node_factory,
    retrieve_node_factory,
    rewrite_node_factory,
    spellcheck_node_factory,
    verify_claims_node_factory,
)
from app.services.workflow.state import WorkflowState


@dataclass
class WorkflowServices:
    spell_corrector: object
    rewriter: object
    retrieval: object
    reranker: object
    generation: object
    evaluation: object
    mcp: object
    observability: object
    settings: object
    # Optional: constructed only when needed by callers (see
    # workflow_service.py's get_workflow_service) — the graph builds the new
    # nodes below regardless, since routing skips them entirely when
    # grounded_pipeline_enabled/retrieval_routing_enabled are False, but the
    # node factories still need SOME instance to close over even if unused
    # at runtime.
    evidence_assembler: object = None
    answer_planner: object = None
    claim_extractor: object = None
    claim_verifier: object = None
    answer_repairer: object = None
    citation_aligner: object = None
    retrieval_planner: object = None
    multi_hop_planner: object = None


def _pre_retrieve_target(state: WorkflowState) -> str:
    """Shared by every router that used to go straight to "retrieve":
    classify the query BEFORE retrieval only when retrieval_routing_enabled
    (Phase 2 §2-6); otherwise go straight to retrieve, exactly as the
    pre-Phase-2 graph did."""
    return "plan_retrieval" if state.get("retrieval_routing_enabled") else "retrieve"


def route_after_plan(state: WorkflowState) -> str:
    if state.get("spell_correct_enabled"):
        return "spellcheck"
    return "rewrite" if state["rewrite_enabled"] else _pre_retrieve_target(state)


def route_after_spellcheck(state: WorkflowState) -> str:
    return "rewrite" if state["rewrite_enabled"] else _pre_retrieve_target(state)


def route_after_rewrite(state: WorkflowState) -> str:
    return _pre_retrieve_target(state)


def _post_rerank_target(state: WorkflowState) -> str:
    """Shared by route_after_retrieve (when rerank is skipped) and
    route_after_rerank: enter the grounded-synthesis stretch only when it's
    enabled for this request; otherwise go straight to generate, exactly as
    the pre-upgrade graph did."""
    if state.get("evidence_manifest_enabled"):
        return "assess_evidence"
    return "build_evidence" if state.get("grounded_pipeline_enabled") else "generate"


def route_after_assess(state: WorkflowState) -> str:
    """The evidence manifest found nothing at all to answer from: stop, honestly."""
    from app.services.evidence.manifest import INSUFFICIENT_REASON

    if state.get("no_answer_reason") == INSUFFICIENT_REASON and state.get("manifest") is not None:
        return "insufficient"
    return "build_evidence" if state.get("grounded_pipeline_enabled") else "generate"


def route_after_retrieve(state: WorkflowState) -> str:
    if state["rerank_enabled"]:
        return "rerank"
    return _post_rerank_target(state)


def route_after_rerank(state: WorkflowState) -> str:
    return _post_rerank_target(state)


def route_after_build_evidence(state: WorkflowState) -> str:
    # Node id is "answer_planning", NOT "answer_plan" — LangGraph forbids a
    # node name that collides with a state key, and WorkflowState.answer_plan
    # is the AnswerPlan the node produces.
    return "answer_planning" if state.get("answer_planning_enabled") else "generate"


def route_after_generate(state: WorkflowState) -> str:
    # A cached answer was verified when it was stored and re-validated against this request's evidence when it was
    # served (services/answer_cache.py): it skips extraction/verification/repair/alignment, but still goes through
    # evaluation and the quality gate on the current thresholds.
    if state.get("answer_cache_hit"):
        return "evaluate"
    return "extract_claims" if state.get("grounded_pipeline_enabled") else "evaluate"


def route_after_verify_claims(state: WorkflowState) -> str:
    """PASS when every extracted claim is supported (trivially true when
    there were no claims at all — a purely conversational answer, or the
    "I don't know..." fallback, makes no checkable claim to fail). REPAIR
    only while the repair budget remains; once exhausted, falls through to
    align_citations/evaluate/gate with whatever unsupported claims remain —
    the existing MCP faithfulness gate is still the final backstop, exactly
    as it is for a request that never enabled claim verification at all."""
    verifications = state.get("claim_verifications") or []
    if all(v.supported for v in verifications):
        return "pass"
    if (
        state.get("answer_repair_enabled")
        and state.get("repair_count", 0) < state.get("max_repair_attempts", 0)
    ):
        return "repair"
    return "pass"


def route_after_align(state: WorkflowState) -> str:
    """A draft the validation step withheld goes straight to its own terminal
    node, skipping evaluation and the MCP gate."""
    from app.services.claims.validation import abstained

    return "abstain" if abstained(state.get("grounding")) else "evaluate"


def route_after_gate(state: WorkflowState) -> str:
    if state["mcp_decision"].allow:
        return "allow"
    if state.get("retrieval_exhausted"):
        return "fallback"
    if state["retry_count"] <= state["max_retry_loops"]:
        return "retry"
    return "fallback"


def build_workflow_graph(services: WorkflowServices):
    base = StateGraph(WorkflowState)
    obs = services.observability

    class _Guarded:
        """`add_node` with a failure policy applied (see nodes.py): optional / verification / core."""

        def __init__(self, graph):
            self._g = graph

        def add_node(self, name, node, policy="core", stand_in=None):
            if policy == "optional":
                node = guard_optional(name, node, obs)
            elif policy == "verification":
                node = guard_verification(name, node, obs, stand_in)
            else:
                node = guard_core(name, node)
            self._g.add_node(name, node)

        def __getattr__(self, item):
            return getattr(self._g, item)

    g = _Guarded(base)

    g.add_node("plan", plan_node_factory(services.settings))
    g.add_node("spellcheck", spellcheck_node_factory(services.spell_corrector, services.observability), policy="optional")
    g.add_node("rewrite", rewrite_node_factory(services.rewriter, services.observability), policy="optional")
    g.add_node("plan_retrieval", plan_retrieval_node_factory(services.retrieval_planner, services.observability, services.settings), policy="optional")
    g.add_node(
        "retrieve",
        retrieve_node_factory(
            services.retrieval, services.observability, services.settings,
            multi_hop_planner=services.multi_hop_planner,
        ),
    )
    g.add_node("rerank", rerank_node_factory(services.reranker, services.observability), policy="optional")
    g.add_node(
        "assess_evidence",
        assess_evidence_node_factory(services.reranker, services.observability, services.settings),
    )
    g.add_node("finalize_insufficient", finalize_insufficient_node_factory(services.observability))
    g.add_node("build_evidence", build_evidence_node_factory(services.evidence_assembler, services.observability), policy="verification", stand_in=stand_in_evidence)
    # Node id "answer_planning" (not "answer_plan" — that's the state key
    # this node writes to; LangGraph forbids a node name/state key collision).
    g.add_node("answer_planning", answer_plan_node_factory(services.answer_planner, services.observability), policy="optional")
    g.add_node("generate", generate_node_factory(services.generation, services.observability, services.settings))
    g.add_node("extract_claims", extract_claims_node_factory(services.claim_extractor, services.observability), policy="verification", stand_in=stand_in_extract)
    g.add_node("verify_claims", verify_claims_node_factory(services.claim_verifier, services.observability), policy="verification", stand_in=stand_in_verify)
    g.add_node("repair_answer", repair_answer_node_factory(services.answer_repairer, services.observability), policy="verification", stand_in=stand_in_repair)
    g.add_node(
        "align_citations",
        align_citations_node_factory(services.citation_aligner, services.observability, services.settings),
    )
    g.add_node("finalize_abstain", finalize_abstain_node_factory(services.observability))
    g.add_node("evaluate", evaluate_node_factory(services.evaluation, services.observability))
    g.add_node("gate", gate_node_factory(services.mcp, services.observability))
    g.add_node("finalize_allow", finalize_allow_node_factory(services.observability))
    g.add_node(
        "finalize_fallback",
        finalize_fallback_node_factory(services.generation, services.observability, services.settings),
    )

    g.set_entry_point("plan")
    g.add_conditional_edges(
        "plan", route_after_plan,
        {"spellcheck": "spellcheck", "rewrite": "rewrite", "plan_retrieval": "plan_retrieval", "retrieve": "retrieve"},
    )
    g.add_conditional_edges(
        "spellcheck", route_after_spellcheck,
        {"rewrite": "rewrite", "plan_retrieval": "plan_retrieval", "retrieve": "retrieve"},
    )
    g.add_conditional_edges(
        "rewrite", route_after_rewrite, {"plan_retrieval": "plan_retrieval", "retrieve": "retrieve"},
    )
    g.add_edge("plan_retrieval", "retrieve")
    g.add_conditional_edges(
        "retrieve", route_after_retrieve,
        {"rerank": "rerank", "assess_evidence": "assess_evidence", "build_evidence": "build_evidence", "generate": "generate"},
    )
    g.add_conditional_edges(
        "rerank", route_after_rerank,
        {"assess_evidence": "assess_evidence", "build_evidence": "build_evidence", "generate": "generate"},
    )
    g.add_conditional_edges(
        "assess_evidence", route_after_assess,
        {"insufficient": "finalize_insufficient", "build_evidence": "build_evidence", "generate": "generate"},
    )
    g.add_edge("finalize_insufficient", END)
    g.add_conditional_edges(
        "build_evidence", route_after_build_evidence, {"answer_planning": "answer_planning", "generate": "generate"},
    )
    g.add_edge("answer_planning", "generate")
    g.add_conditional_edges(
        "generate", route_after_generate, {"extract_claims": "extract_claims", "evaluate": "evaluate"},
    )
    g.add_edge("extract_claims", "verify_claims")
    g.add_conditional_edges(
        "verify_claims", route_after_verify_claims, {"pass": "align_citations", "repair": "repair_answer"},
    )
    g.add_edge("repair_answer", "extract_claims")
    g.add_conditional_edges(
        "align_citations", route_after_align, {"abstain": "finalize_abstain", "evaluate": "evaluate"},
    )
    g.add_edge("finalize_abstain", END)
    g.add_edge("evaluate", "gate")
    g.add_conditional_edges(
        "gate", route_after_gate, {"allow": "finalize_allow", "retry": "plan", "fallback": "finalize_fallback"},
    )
    g.add_edge("finalize_allow", END)
    g.add_edge("finalize_fallback", END)

    return g.compile()
