"""
Service wrapper around the compiled LangGraph workflow. `WorkflowService` is
directly constructible with injected fakes for testing (same pattern as every
other service in this codebase); `get_workflow_service()` is the process-wide
singleton used by the FastAPI dependency in app/api/deps.py, returning None
(with a one-time warning) if the optional langgraph package isn't installed
so callers can gracefully fall back to the linear pipeline.
"""
from __future__ import annotations

from typing import Optional

from app.core.config import get_settings
from app.core.logger import get_logger
from app.models.schemas import ChatRequest
from app.services.workflow.state import WorkflowState

logger = get_logger(__name__)


# Hard ceilings on how often the graph may revisit itself, whatever the settings say: a mistaken
# MAX_RETRY_LOOPS=10000 would otherwise be 10000 retrieve+generate+evaluate passes per question.
MAX_GRAPH_LOOPS = 5
MAX_REPAIR_PASSES = 5


def clamp_loops(value, ceiling: int) -> int:
    try:
        return max(0, min(int(value), ceiling))
    except (TypeError, ValueError):
        return 0


def recursion_limit_for(settings) -> int:
    loops = clamp_loops(getattr(settings, "max_retry_loops", 0), MAX_GRAPH_LOOPS)
    repairs = clamp_loops(getattr(settings, "max_repair_attempts", 0), MAX_REPAIR_PASSES)
    return (loops + 1) * (repairs + 1) * 15


def workflow_available() -> bool:
    """True if the optional langgraph + langchain-core stack is importable."""
    try:
        import langgraph  # noqa: F401
        return True
    except Exception:
        return False


class WorkflowService:
    def __init__(
        self, spell_corrector, rewriter, retrieval, reranker, generation, evaluation, mcp,
        observability, settings=None,
        evidence_assembler=None, answer_planner=None, claim_extractor=None,
        claim_verifier=None, answer_repairer=None, citation_aligner=None,
        retrieval_planner=None, multi_hop_planner=None,
    ):
        self.settings = settings or get_settings()
        from app.services.workflow.graph import WorkflowServices, build_workflow_graph

        self._graph = build_workflow_graph(WorkflowServices(
            spell_corrector=spell_corrector, rewriter=rewriter, retrieval=retrieval, reranker=reranker,
            generation=generation, evaluation=evaluation, mcp=mcp,
            observability=observability, settings=self.settings,
            evidence_assembler=evidence_assembler, answer_planner=answer_planner,
            claim_extractor=claim_extractor, claim_verifier=claim_verifier,
            answer_repairer=answer_repairer, citation_aligner=citation_aligner,
            retrieval_planner=retrieval_planner, multi_hop_planner=multi_hop_planner,
        ))

    def run(self, request: ChatRequest, trace_id: str, access=None) -> WorkflowState:
        """Run the graph for one request.

        `access` is the `AccessScope` the ENDPOINT already resolved. It is
        required for document-level authorization to apply on this backend:
        passing None means "no per-document restriction", which is correct only
        when the caller genuinely has none. Defaulted rather than mandatory so
        existing callers and tests keep working, but `app/api/chat.py` always
        supplies it — see the `access` note in WorkflowState.
        """
        initial_state: WorkflowState = {
            "trace_id": trace_id, "query": request.query, "collection_id": request.collection_id,
            "document_id": request.document_id, "ground_truth": request.ground_truth, "mode": request.mode,
            "request_top_k": request.top_k, "request_strategy": request.strategy,
            "request_spell_correct": request.spell_correct,
            "request_rewrite": request.rewrite, "request_rerank": request.rerank,
            "modalities": request.modalities, "expand_graph": request.expand_graph,
            "expand_entities": request.expand_entities,
            "answer_style": request.answer_style,
            "access": access,
            "max_retry_loops": clamp_loops(self.settings.max_retry_loops, MAX_GRAPH_LOOPS),
            "max_repair_attempts": clamp_loops(getattr(self.settings, "max_repair_attempts", 0), MAX_REPAIR_PASSES),
            "retry_count": 0, "repair_count": 0, "latency": {}, "retrieval_hops": [],
        }
        # LangGraph's default recursion_limit (25 "supersteps") is too tight
        # once a retry loop revisits ~7 nodes per attempt; size explicitly so
        # raising max_retry_loops doesn't silently start hitting
        # GraphRecursionError. The grounded-synthesis stretch adds up to ~8
        # more node visits per pass, further multiplied by the nested
        # repair loop (max_repair_attempts) when claim_verification_enabled.
        recursion_limit = recursion_limit_for(self.settings)
        from app.services.workflow.nodes import WorkflowCancelled

        try:
            return self._graph.invoke(initial_state, config={"recursion_limit": recursion_limit})
        except WorkflowCancelled:
            # Stopped between nodes (client stop / disconnect): nothing further ran. An explicit, empty,
            # blocked result -- never a half-built answer.
            return {
                "trace_id": trace_id, "query": request.query, "final_answer": "", "final_sources": [],
                "blocked": True, "cancelled": True, "no_answer_reason": "cancelled", "latency": {}, "degraded": [],
                "retry_count": 0,
            }


_workflow_service: Optional[WorkflowService] = None
_warned_missing = False


def get_workflow_service() -> Optional[WorkflowService]:
    global _workflow_service, _warned_missing
    if _workflow_service is None and workflow_available():
        from app.api.deps import get_evaluation_service
        from app.db.metadata_store import get_metadata_store
        from app.db.vector_store import get_vector_store
        from app.services.claims.answer_repairer import get_answer_repairer
        from app.services.claims.citation_aligner import get_citation_aligner
        from app.services.claims.claim_extractor import get_claim_extractor
        from app.services.claims.claim_verifier import get_claim_verifier
        from app.services.evidence.evidence_assembler import get_evidence_assembler
        from app.services.generation.generation_service import GenerationService
        from app.services.mcp.mcp_service import get_mcp_service
        from app.services.observability.observability_service import get_observability_service
        from app.services.planning.answer_planner import get_answer_planner
        from app.services.planning.retrieval_planner import get_multi_hop_planner, get_retrieval_planner
        from app.services.query_rewriting.rewriter_service import get_query_rewriter
        from app.services.query_rewriting.spellcheck_service import get_spell_corrector
        from app.services.reranking.reranker_service import get_reranker
        from app.services.retrieval.retrieval_service import RetrievalService

        _workflow_service = WorkflowService(
            spell_corrector=get_spell_corrector(),
            rewriter=get_query_rewriter(),
            retrieval=RetrievalService(get_vector_store(), get_metadata_store()),
            reranker=get_reranker(),
            generation=GenerationService(),
            evaluation=get_evaluation_service(),
            mcp=get_mcp_service(),
            observability=get_observability_service(),
            evidence_assembler=get_evidence_assembler(),
            answer_planner=get_answer_planner(),
            claim_extractor=get_claim_extractor(),
            claim_verifier=get_claim_verifier(),
            answer_repairer=get_answer_repairer(),
            citation_aligner=get_citation_aligner(),
            retrieval_planner=get_retrieval_planner(),
            multi_hop_planner=get_multi_hop_planner(),
        )
    elif _workflow_service is None and not _warned_missing:
        _warned_missing = True
        logger.warning(
            "WORKFLOW_BACKEND=langgraph requested but the langgraph package is not "
            "installed (pip install -r requirements/workflow.txt)."
        )
    return _workflow_service
