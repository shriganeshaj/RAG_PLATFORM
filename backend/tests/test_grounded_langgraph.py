"""
Tests for the grounded-synthesis LangGraph node stretch (build_evidence,
answer_planning, extract_claims, verify_claims, repair_answer,
align_citations), spliced into the workflow graph between rerank and
evaluate. Mirrors test_langgraph_workflow.py's fake/fixture style (each test
file in this suite keeps its own local fakes rather than sharing across
files — see e.g. test_evaluate_compare.py's distinct _FakeGeneration).
"""
from __future__ import annotations

from types import SimpleNamespace

from app.models.schemas import (
    AnswerPlan,
    Claim,
    ClaimVerification,
    EvaluationMetrics,
    EvidenceItem,
    ExecutionMode,
    RetrievalStrategy,
    SourceAttribution,
    SupportType,
    TaskType,
)
from app.services.mcp.mcp_service import MCPService, MCPThresholds
from app.services.workflow.graph import WorkflowServices, build_workflow_graph
from tests.conftest import make_chunk


def _metrics(faithfulness: float = 1.0) -> EvaluationMetrics:
    return EvaluationMetrics(
        context_precision=1.0, context_recall=1.0, faithfulness=faithfulness,
        answer_relevance=1.0, hit_rate=1.0, mrr=1.0, ndcg=1.0,
    )


def _fake_settings(**overrides):
    base = dict(
        top_k=5, retrieval_strategy=RetrievalStrategy.DENSE.value,
        spell_correction_enabled=False, query_rewriting_enabled=False,
        reranking_enabled=False, rerank_input_k=20, retrieval_candidate_k=20,
        llm_fallback_message_enabled=False, embedding_version="test-model@1024",
        max_retry_loops=1, workflow_backend="langgraph",
        claim_verification_enabled=True, answer_planning_enabled=False,
        answer_repair_enabled=False, citation_alignment_enabled=False,
        generation_prompt_version="v2", claim_verifier_prompt_version="v1",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


class FakeObservability:
    def __init__(self):
        self.spans_started: list[str] = []

    def start_trace(self, **kw):
        pass

    def start_span(self, trace_id, name):
        self.spans_started.append(name)

    def end_span(self, trace_id, name, data):
        pass

    def set_metrics(self, trace_id, metrics):
        pass

    def set_mcp_decision(self, trace_id, decision):
        pass

    def finalize_trace(self, trace_id, answer, blocked, retry_count=0):
        pass


class FakePassthrough:
    def correct(self, query, known_word=None):
        return query

    def rewrite(self, query):
        return query


class FakeRetrieval:
    def __init__(self, chunks):
        self._chunks = chunks

    def retrieve(self, query, collection_id, top_k, document_id=None, strategy=None):
        return list(self._chunks)


class FakeReranker:
    def rerank(self, query, chunks, top_k=None):
        return chunks if top_k is None else chunks[:top_k]


class FakeGeneration:
    def __init__(self, answer="Revenue grew from 100 to 120 crore [E1][E2]."):
        self._answer = answer
        self.calls = 0
        self.last_evidence = None
        self.last_answer_plan = None

    def generate(self, query, chunks, **kwargs):
        self.calls += 1
        self.last_evidence = kwargs.get("evidence")
        self.last_answer_plan = kwargs.get("answer_plan")
        sources = [
            SourceAttribution(document_id=c.document_id, page_number=c.page_number, chunk_id=c.chunk_id, snippet=c.text[:50])
            for c in chunks
        ]
        return self._answer, sources, "PROMPT"

    def generate_fallback(self, query):
        return "LLM low-confidence message."


class FakeEvaluation:
    def evaluate(self, query, chunks, answer, ground_truth=None, evidence=None):
        return _metrics(1.0)


class FakeEvidenceAssembler:
    def assemble(self, chunks):
        return [
            EvidenceItem(
                evidence_id=f"E{i}", chunk_id=c.chunk_id, document_id=c.document_id,
                page_number=c.page_number, node_type=c.node_type, content=c.text, source_type="text",
            )
            for i, c in enumerate(chunks, start=1)
        ]


class FakeAnswerPlanner:
    def plan(self, query, evidence):
        return AnswerPlan(task_type=TaskType.SYNTHESIS, required_operations=["extract"], answer_structure=["direct_answer"])


class FakeClaimExtractor:
    def extract(self, query, answer):
        return [Claim(claim_id="C1", text=answer)]


class FakeClaimVerifierSequence:
    """Returns verifications from a fixed sequence, one per call (same idiom
    as test_langgraph_workflow.py's FakeEvaluationSequence)."""

    def __init__(self, sequence: list[list[ClaimVerification]]):
        self._seq = sequence
        self.calls = 0

    def verify(self, claims, evidence):
        self.calls += 1
        idx = min(self.calls - 1, len(self._seq) - 1)
        return self._seq[idx]


class FakeAnswerRepairer:
    def __init__(self):
        self.calls = 0

    def repair(self, query, answer, evidence, verifications):
        self.calls += 1
        return f"Repaired ({self.calls}): Revenue grew from 100 to 120 crore [E1][E2]."


class FakeCitationAligner:
    def __init__(self):
        self.calls = 0

    def align(self, answer, evidence):
        self.calls += 1
        return answer

    def align_per_claim(self, answer, evidence, verifications):
        self.calls += 1
        return answer, []


def _supported(claim_id="C1") -> list[ClaimVerification]:
    return [ClaimVerification(claim_id=claim_id, supported=True, support_type=SupportType.DIRECT, evidence_ids=["E1", "E2"], confidence=0.95)]


def _unsupported(claim_id="C1") -> list[ClaimVerification]:
    return [ClaimVerification(claim_id=claim_id, supported=False, support_type=SupportType.UNSUPPORTED, evidence_ids=[], confidence=0.1)]


def _build(settings, claim_verifier, answer_repairer=None, citation_aligner=None, generation=None, chunks=None):
    generation = generation or FakeGeneration()
    services = WorkflowServices(
        spell_corrector=FakePassthrough(), rewriter=FakePassthrough(),
        retrieval=FakeRetrieval(chunks or [make_chunk("c1", 0.9), make_chunk("c2", 0.8)]),
        reranker=FakeReranker(), generation=generation, evaluation=FakeEvaluation(),
        mcp=MCPService(MCPThresholds(context_precision_min=0.0, faithfulness_min=0.5)),
        observability=FakeObservability(), settings=settings,
        evidence_assembler=FakeEvidenceAssembler(), answer_planner=FakeAnswerPlanner(),
        claim_extractor=FakeClaimExtractor(), claim_verifier=claim_verifier,
        answer_repairer=answer_repairer or FakeAnswerRepairer(),
        citation_aligner=citation_aligner or FakeCitationAligner(),
    )
    return build_workflow_graph(services), services


def _initial_state(settings):
    return {
        "trace_id": "t1", "query": "how did revenue change?", "collection_id": "col_1",
        "document_id": None, "ground_truth": None, "mode": ExecutionMode.SYNC,
        "request_top_k": None, "request_strategy": None, "request_spell_correct": None,
        "request_rewrite": None, "request_rerank": None,
        "max_retry_loops": settings.max_retry_loops,
        "max_repair_attempts": getattr(settings, "max_repair_attempts", 0),
        "retry_count": 0, "repair_count": 0, "latency": {},
    }


def test_grounded_pipeline_off_by_default_matches_pre_upgrade_span_list():
    """Zero-behavior-change guarantee: with claim_verification_enabled off,
    none of the new nodes run, even though the services are wired in."""
    settings = _fake_settings(claim_verification_enabled=False)
    graph, services = _build(settings, claim_verifier=FakeClaimVerifierSequence([_supported()]))
    final_state = graph.invoke(_initial_state(settings), config={"recursion_limit": 50})
    assert final_state["blocked"] is False
    observability = services.observability
    # Guardrail spans (guardrail_output, ...) are recorded alongside the pipeline stages; this asserts the stages.
    assert [n for n in observability.spans_started if not n.startswith("guardrail_")] == ["retrieval", "generation", "evaluation", "gate"]
    assert "evidence_assembly" not in observability.spans_started
    assert "claim_extraction" not in observability.spans_started


def test_grounded_pipeline_pass_path_when_all_claims_supported():
    settings = _fake_settings(citation_alignment_enabled=True)
    verifier = FakeClaimVerifierSequence([_supported()])
    aligner = FakeCitationAligner()
    graph, services = _build(settings, claim_verifier=verifier, citation_aligner=aligner)
    final_state = graph.invoke(_initial_state(settings), config={"recursion_limit": 50})

    assert final_state["blocked"] is False
    assert final_state["repair_count"] == 0
    assert verifier.calls == 1
    assert aligner.calls == 1
    grounding = final_state["grounding"]
    assert grounding.verified is True
    assert grounding.claim_count == 1
    assert grounding.supported_claim_count == 1
    observability = services.observability
    assert "evidence_assembly" in observability.spans_started
    assert "claim_extraction" in observability.spans_started
    assert "claim_verification" in observability.spans_started
    assert "citation_alignment" in observability.spans_started
    assert not any(s.startswith("answer_repair") for s in observability.spans_started)


def test_grounded_pipeline_repair_path_recovers():
    settings = _fake_settings(answer_repair_enabled=True, max_repair_attempts=1)
    verifier = FakeClaimVerifierSequence([_unsupported(), _supported()])
    repairer = FakeAnswerRepairer()
    graph, services = _build(settings, claim_verifier=verifier, answer_repairer=repairer)
    final_state = graph.invoke(_initial_state(settings), config={"recursion_limit": 50})

    assert final_state["repair_count"] == 1
    assert repairer.calls == 1
    assert verifier.calls == 2  # once pre-repair, once post-repair
    assert final_state["grounding"].verified is True
    assert final_state["answer"].startswith("Repaired (1):")


def test_grounded_pipeline_stops_repairing_once_budget_exhausted():
    settings = _fake_settings(answer_repair_enabled=True, max_repair_attempts=1)
    # ALWAYS unsupported — the repair loop must still terminate.
    verifier = FakeClaimVerifierSequence([_unsupported()])
    repairer = FakeAnswerRepairer()
    graph, services = _build(settings, claim_verifier=verifier, answer_repairer=repairer)
    final_state = graph.invoke(_initial_state(settings), config={"recursion_limit": 50})

    assert final_state["repair_count"] == 1  # exactly max_repair_attempts, not unbounded
    assert repairer.calls == 1
    assert verifier.calls == 2
    assert final_state["grounding"].verified is False
    assert final_state["grounding"].failure_reason == "insufficient_evidence"
    # The existing MCP gate still runs regardless — grounding failing does
    # not itself block; faithfulness=1.0 here means it still allows.
    assert final_state["blocked"] is False


def test_grounded_pipeline_repair_disabled_never_calls_repairer():
    settings = _fake_settings(answer_repair_enabled=False, max_repair_attempts=1)
    verifier = FakeClaimVerifierSequence([_unsupported()])
    repairer = FakeAnswerRepairer()
    graph, services = _build(settings, claim_verifier=verifier, answer_repairer=repairer)
    final_state = graph.invoke(_initial_state(settings), config={"recursion_limit": 50})

    assert repairer.calls == 0
    assert final_state["repair_count"] == 0
    assert final_state["grounding"].verified is False


def test_answer_planning_enabled_passes_plan_into_generation():
    settings = _fake_settings(answer_planning_enabled=True)
    generation = FakeGeneration()
    verifier = FakeClaimVerifierSequence([_supported()])
    graph, services = _build(settings, claim_verifier=verifier, generation=generation)
    graph.invoke(_initial_state(settings), config={"recursion_limit": 50})

    assert generation.last_answer_plan is not None
    assert generation.last_answer_plan.task_type == TaskType.SYNTHESIS
    assert generation.last_evidence is not None
    assert [e.evidence_id for e in generation.last_evidence] == ["E1", "E2"]


def test_answer_planning_disabled_skips_planning_node():
    settings = _fake_settings(answer_planning_enabled=False)
    generation = FakeGeneration()
    verifier = FakeClaimVerifierSequence([_supported()])
    graph, services = _build(settings, claim_verifier=verifier, generation=generation)
    graph.invoke(_initial_state(settings), config={"recursion_limit": 50})

    assert generation.last_answer_plan is None
    assert "answer_planning" not in services.observability.spans_started
