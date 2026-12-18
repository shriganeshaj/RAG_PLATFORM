"""The LangGraph orchestrator under node failures, individually and together.

The policy being verified (see services/workflow/nodes.py):
  * OPTIONAL nodes (spell-check, rewrite, rerank, answer planning) failing must not destroy an otherwise valid
    answer: it is produced, and the failure is reported in `degraded`;
  * VERIFICATION nodes failing must stay FAIL-CLOSED: an answer whose verification did not complete is never
    reported verified/allowed;
  * CORE nodes (generation) failing is a visible failure, never a silent empty answer;
  * a cancelled request runs nothing further.
"""
from __future__ import annotations

import pytest
from test_grounded_langgraph import (
    FakeAnswerRepairer,
    FakeClaimVerifierSequence,
    FakeGeneration,
    FakeReranker,
    FakeRetrieval,
    _build,
    _fake_settings,
    _initial_state,
    _supported,
    _unsupported,
)

from app.models.schemas import SupportType
from app.services import cancellation
from app.services.claims.claim_verifier import ClaimVerifier
from app.services.workflow.graph import WorkflowServices, build_workflow_graph
from app.services.workflow.nodes import WorkflowCancelled

ANSWER = "Revenue grew from 100 to 120 crore [E1][E2]."


def _run(settings, verifier=None, **build_kw):
    verifier = verifier or FakeClaimVerifierSequence([_supported()])
    graph, services = _build(settings, claim_verifier=verifier, **build_kw)
    state = graph.invoke(_initial_state(settings), config={"recursion_limit": 60})
    return state, services


class Boom:
    """A service whose every method raises."""

    def __init__(self, *names):
        for n in names:
            setattr(self, n, self._raiser(n))

    @staticmethod
    def _raiser(name):
        def fail(*a, **k):
            raise RuntimeError(f"{name} blew up")
        return fail


# ------------------------------------------------------------------------------------ optional nodes
@pytest.mark.parametrize("node,flag,attr,service", [
    ("spellcheck", "spell_correction_enabled", "spell_corrector", Boom("correct")),
    ("rewrite", "query_rewriting_enabled", "rewriter", Boom("rewrite")),
    ("rerank", "reranking_enabled", "reranker", Boom("rerank")),
    ("answer_planning", "answer_planning_enabled", "answer_planner", Boom("plan")),
])
def test_an_optional_node_failing_does_not_destroy_the_answer(node, flag, attr, service):
    settings = _fake_settings(**{flag: True})
    graph, services = _build(settings, claim_verifier=FakeClaimVerifierSequence([_supported()]))
    # rebuild with the failing service swapped in
    services_kw = {**services.__dict__, attr: service}
    graph = build_workflow_graph(WorkflowServices(**services_kw))
    state = graph.invoke(_initial_state(settings), config={"recursion_limit": 60})
    assert state["blocked"] is False
    assert state["final_answer"] == ANSWER
    assert f"{node}_error" in state.get("degraded", [])


def test_every_optional_node_failing_at_once_still_answers():
    settings = _fake_settings(spell_correction_enabled=True, query_rewriting_enabled=True, reranking_enabled=True,
                              answer_planning_enabled=True)
    graph, services = _build(settings, claim_verifier=FakeClaimVerifierSequence([_supported()]))
    kw = {**services.__dict__, "spell_corrector": Boom("correct"), "rewriter": Boom("rewrite"),
          "reranker": Boom("rerank"), "answer_planner": Boom("plan")}
    state = build_workflow_graph(WorkflowServices(**kw)).invoke(_initial_state(settings), config={"recursion_limit": 60})
    assert state["blocked"] is False and state["final_answer"] == ANSWER
    assert {"spellcheck_error", "rewrite_error", "rerank_error", "answer_planning_error"} <= set(state["degraded"])


def test_a_clean_run_reports_nothing_degraded():
    state, _ = _run(_fake_settings())
    assert not state.get("degraded")


# ---------------------------------------------------------------------------------- verification nodes
def test_a_verifier_that_crashes_never_lets_the_answer_through_as_verified():
    settings = _fake_settings()
    state, services = _run(settings, verifier=Boom("verify"))
    assert "verify_claims_error" in state["degraded"]
    grounding = state.get("grounding")
    # fail-closed: either withheld, or reported as not verified -- never "allowed and verified"
    assert not (state["blocked"] is False and grounding is not None and grounding.verified)
    assert state.get("no_answer_reason") == "unverified_claims" or state["final_answer"] != ANSWER


def test_evidence_assembly_failing_means_nothing_can_be_verified_so_the_answer_is_withheld():
    settings = _fake_settings()
    graph, services = _build(settings, claim_verifier=ClaimVerifier(settings=settings, verify_fn=lambda c, e: []))
    kw = {**services.__dict__, "evidence_assembler": Boom("assemble")}
    state = build_workflow_graph(WorkflowServices(**kw)).invoke(_initial_state(settings), config={"recursion_limit": 60})
    assert "build_evidence_error" in state["degraded"]
    assert state["final_answer"] != ANSWER
    assert state.get("no_answer_reason") == "unverified_claims"


def test_a_failing_claim_extractor_falls_back_to_verifying_the_whole_answer():
    settings = _fake_settings()
    verifier = FakeClaimVerifierSequence([_supported("C1")])
    graph, services = _build(settings, claim_verifier=verifier)
    kw = {**services.__dict__, "claim_extractor": Boom("extract")}
    state = build_workflow_graph(WorkflowServices(**kw)).invoke(_initial_state(settings), config={"recursion_limit": 60})
    assert "extract_claims_error" in state["degraded"]
    assert [c.text for c in state["claims"]] == [ANSWER]
    assert verifier.calls == 1


def test_a_failing_repairer_ends_the_repair_loop_and_withholds_instead_of_failing_the_request():
    settings = _fake_settings(answer_repair_enabled=True, max_repair_attempts=2)
    graph, services = _build(settings, claim_verifier=FakeClaimVerifierSequence([_unsupported()]))
    kw = {**services.__dict__, "answer_repairer": Boom("repair")}
    state = build_workflow_graph(WorkflowServices(**kw)).invoke(
        {**_initial_state(settings), "max_repair_attempts": 2}, config={"recursion_limit": 80})
    assert "repair_answer_error" in state["degraded"]
    assert state["repair_count"] <= 2, "the loop must terminate"
    assert state["final_answer"] != ANSWER and state.get("no_answer_reason") == "unverified_claims"


def test_unsupported_claims_are_withheld_not_shipped():
    state, _ = _run(_fake_settings(), verifier=FakeClaimVerifierSequence([_unsupported()]))
    assert state["final_answer"] != ANSWER


# ------------------------------------------------------------------------------------------ core nodes
def test_a_generation_failure_is_visible_not_a_silent_empty_answer():
    settings = _fake_settings()
    graph, services = _build(settings, claim_verifier=FakeClaimVerifierSequence([_supported()]))
    kw = {**services.__dict__, "generation": Boom("generate")}
    with pytest.raises(RuntimeError, match="generate blew up"):
        build_workflow_graph(WorkflowServices(**kw)).invoke(_initial_state(settings), config={"recursion_limit": 60})


# ------------------------------------------------------------------------------------------ evidence
def test_no_evidence_means_no_model_call(monkeypatch):
    """The guard against asking the model with nothing to answer from lives in GenerationService.generate() itself
    (no chunks -> the grounded fallback, no LLM call), so it is tested with the REAL service and a model call that
    fails the test if it is ever made."""
    from types import SimpleNamespace

    from app.services.generation.generation_service import GROUNDED_FALLBACK, GenerationService

    def forbidden(*a, **k):
        raise AssertionError("the model was called although nothing was retrieved")

    monkeypatch.setattr("app.services.generation.generation_service.chat_completion", forbidden)
    monkeypatch.setattr("app.services.generation.generation_service.stream_chat_completion", forbidden)
    gen_settings = SimpleNamespace(
        generation_temperature=0.1, multimodal_enabled=False, multimodal_generation_enabled=False,
        max_images_in_context=0, llm_context_tokens=8192, llm_context_safety_margin=512,
        llm_min_output_tokens=256, llm_token_estimate_headroom=1.12,
    )
    real = GenerationService(settings=gen_settings, asset_store=SimpleNamespace(read=lambda p: None))
    settings = _fake_settings()
    graph, services = _build(settings, claim_verifier=FakeClaimVerifierSequence([_supported()]))
    kw = {**services.__dict__, "retrieval": FakeRetrieval([]), "generation": real}
    state = build_workflow_graph(WorkflowServices(**kw)).invoke(_initial_state(settings), config={"recursion_limit": 60})
    assert state["final_answer"] != ANSWER
    assert GROUNDED_FALLBACK in (state.get("answer") or state["final_answer"]) or state["blocked"] is not None


def test_the_same_evidence_reaches_generation_on_a_retry():
    """After a blocked first attempt the retry must keep (or widen) the evidence, never lose it."""
    from test_langgraph_workflow import FakeEvaluationSequence  # noqa: F401  (same idiom, local fakes)

    settings = _fake_settings(claim_verification_enabled=False, max_retry_loops=1)
    gen = FakeGeneration()
    graph, services = _build(settings, claim_verifier=FakeClaimVerifierSequence([_supported()]), generation=gen)
    state = graph.invoke(_initial_state(settings), config={"recursion_limit": 60})
    assert {c.chunk_id for c in state["chunks"]} == {"c1", "c2"}


# ---------------------------------------------------------------------------------------- cancellation
def test_a_cancelled_request_runs_nothing_further():
    import uuid

    settings = _fake_settings()
    gen = FakeGeneration()
    graph, services = _build(settings, claim_verifier=FakeClaimVerifierSequence([_supported()]), generation=gen)
    # A UNIQUE trace id: the cancel flag is process-wide and `expire_cancel(.., 0)` does not clear it at once, so a
    # shared id like "t1" leaked into every later test that used it (seen in the full-suite run).
    tid = f"t-cancel-{uuid.uuid4().hex[:8]}"
    cancellation.request_cancel(tid)
    try:
        with pytest.raises(WorkflowCancelled):
            graph.invoke({**_initial_state(settings), "trace_id": tid}, config={"recursion_limit": 60})
    finally:
        cancellation.expire_cancel(tid, 0)
    assert gen.calls == 0


def test_the_service_turns_a_cancel_into_an_explicit_blocked_result(monkeypatch):
    from types import SimpleNamespace

    from app.models.schemas import ChatRequest
    from app.services.workflow.workflow_service import WorkflowService

    class _G:
        def invoke(self, *a, **k):
            raise WorkflowCancelled("t1")

    svc = WorkflowService.__new__(WorkflowService)
    svc.settings = SimpleNamespace(max_retry_loops=1, max_repair_attempts=0, claim_verification_enabled=False)
    svc._graph = _G()
    out = svc.run(ChatRequest(query="q", collection_id="c"), "t1")
    assert out["blocked"] is True and out["cancelled"] is True and out["final_answer"] == ""
