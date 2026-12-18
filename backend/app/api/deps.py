"""
Centralized dependency providers. Each `get_*` function in the underlying
service module is already a process-wide singleton factory; these are thin
FastAPI `Depends()`-compatible wrappers so route handlers stay declarative.
"""
from typing import Optional

from app.db.asset_store import AssetStore, get_asset_store
from app.db.metadata_store import MetadataStore, get_metadata_store
from app.db.vector_store import ChromaVectorStore, get_vector_store
from app.services.claims.answer_repairer import AnswerRepairer, get_answer_repairer
from app.services.claims.citation_aligner import CitationAligner, get_citation_aligner
from app.services.claims.claim_extractor import ClaimExtractor, get_claim_extractor
from app.services.claims.claim_verifier import ClaimVerifier, get_claim_verifier
from app.services.evaluation.evaluation_service import EvaluationService
from app.services.evidence.evidence_assembler import EvidenceAssembler, get_evidence_assembler
from app.services.generation.generation_service import GenerationService
from app.services.ingestion.ingestion_service import IngestionService
from app.services.mcp.mcp_service import MCPService, get_mcp_service
from app.services.observability.observability_service import (
    ObservabilityService,
    get_observability_service,
)
from app.services.planning.answer_planner import AnswerPlanner, get_answer_planner
from app.services.planning.retrieval_planner import (
    MultiHopPlanner,
    RetrievalPlanner,
    get_multi_hop_planner,
    get_retrieval_planner,
)
from app.services.query_rewriting.rewriter_service import LLMQueryRewriter, get_query_rewriter
from app.services.query_rewriting.spellcheck_service import SpellCorrector, get_spell_corrector
from app.services.reranking.reranker_service import LLMReranker, get_reranker
from app.services.retrieval.retrieval_service import RetrievalService
from app.services.summarization.summarization_service import (
    SummarizationService,
    get_summarization_service as _get_summarization_service,
)
from app.services.workflow.workflow_service import WorkflowService, get_workflow_service


def get_metadata_store_dep() -> MetadataStore:
    return get_metadata_store()


def get_vector_store_dep() -> ChromaVectorStore:
    return get_vector_store()


def get_asset_store_dep() -> AssetStore:
    return get_asset_store()


def get_ingestion_service() -> IngestionService:
    return IngestionService(get_metadata_store(), get_vector_store())


def get_retrieval_service() -> RetrievalService:
    return RetrievalService(get_vector_store(), get_metadata_store())


def get_query_rewriter_service() -> LLMQueryRewriter:
    return get_query_rewriter()


def get_spell_corrector_service() -> SpellCorrector:
    return get_spell_corrector()


def get_reranker_service() -> LLMReranker:
    return get_reranker()


def get_summarization_service() -> SummarizationService:
    return _get_summarization_service()


def get_generation_service() -> GenerationService:
    return GenerationService()


def get_evaluation_service():
    """Select the evaluation backend from config: in-house LLM-judge (default)
    or RAGAS. Falls back to in-house if RAGAS is selected but not installed."""
    from app.core.config import get_settings
    from app.core.logger import get_logger

    settings = get_settings()
    if settings.evaluation_backend == "ragas":
        from app.services.evaluation.ragas_eval import RagasEvaluationService, ragas_available
        if ragas_available():
            return RagasEvaluationService()
        get_logger(__name__).warning(
            "EVALUATION_BACKEND=ragas but ragas is not installed; using in-house evaluator."
        )
    return EvaluationService()


def get_mcp_service_dep() -> MCPService:
    return get_mcp_service()


def get_workflow_service_dep() -> Optional[WorkflowService]:
    return get_workflow_service()


def get_observability_service_dep() -> ObservabilityService:
    return get_observability_service()


def get_evidence_assembler_service() -> EvidenceAssembler:
    return get_evidence_assembler()


def get_answer_planner_service() -> AnswerPlanner:
    return get_answer_planner()


def get_retrieval_planner_service() -> RetrievalPlanner:
    return get_retrieval_planner()


def get_multi_hop_planner_service() -> MultiHopPlanner:
    return get_multi_hop_planner()


def get_claim_extractor_service() -> ClaimExtractor:
    return get_claim_extractor()


def get_claim_verifier_service() -> ClaimVerifier:
    return get_claim_verifier()


def get_answer_repairer_service() -> AnswerRepairer:
    return get_answer_repairer()


def get_citation_aligner_service() -> CitationAligner:
    return get_citation_aligner()
