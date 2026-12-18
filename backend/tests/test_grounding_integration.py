"""Step 4 end to end: the evidence manifest and citation validation through the real
endpoints (linear chat, streaming) and the LangGraph workflow.

The unit tests cover each rule on its own; these pin the wiring -- that a request
with nothing to answer from never reaches the generator, that the generator is told
what was NOT found, that a made-up citation cannot reach the client, and that the
two orchestrators agree.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.main import app
from app.models.schemas import (
    EvaluationMetrics, ExecutionMode, MCPDecisionResult, RetrievedChunk, SourceAttribution,
)
from app.services.mcp.mcp_service import MCPService, MCPThresholds
from app.services.workflow.graph import WorkflowServices, build_workflow_graph


def _chunk(cid, text, doc="doc_1", name="quillon_stream_datasheet.pdf", score=0.9):
    return RetrievedChunk(chunk_id=cid, document_id=doc, collection_id="col_1", page_number=1,
                          text=text, score=score, document_name=name)


# -- fakes ---------------------------------------------------------------------------------------

class _Store:
    def get_collection(self, collection_id):
        return {"id": collection_id}


class _Observability:
    def __init__(self):
        self.spans: dict[str, dict] = {}
        self.finalized: list[tuple] = []

    def start_trace(self, **kw): pass
    def start_span(self, *a, **kw): pass
    def end_span(self, trace_id, name, data=None): self.spans[name] = data or {}
    def set_metrics(self, *a, **kw): pass
    def set_mcp_decision(self, *a, **kw): pass
    def finalize_trace(self, trace_id, answer, blocked, retry_count=0): self.finalized.append((answer, blocked))


class _Retrieval:
    def __init__(self, chunks):
        self.chunks = chunks

    def retrieve(self, query, collection_id, top_k, document_id=None, strategy=None):
        return [c.model_copy(deep=True) for c in self.chunks]


class _Passthrough:
    def correct(self, q, known_word=None): return q
    def rewrite(self, q): return q


class _Reranker:
    def rerank(self, query, chunks, top_k=None):
        return chunks if top_k is None else chunks[:top_k]


class _Generation:
    """Records what the generator was asked, and returns a scripted answer."""

    def __init__(self, answer="Quillon Stream costs 0.18 USD per million events [1]."):
        self.answer = answer
        self.calls: list[dict] = []

    def _sources(self, chunks):
        return [SourceAttribution(document_id=c.document_id, page_number=c.page_number, chunk_id=c.chunk_id,
                                  snippet=c.text[:50], document_name=c.document_name) for c in chunks]

    def generate(self, query, chunks, **kwargs):
        self.calls.append({"query": query, **kwargs})
        return self.answer, self._sources(chunks), "PROMPT"

    def generate_stream(self, query, chunks, **kwargs):
        self.calls.append({"query": query, **kwargs})
        words = self.answer.split(" ")
        return self._sources(chunks), "PROMPT", iter([w + " " for w in words])

    def generate_fallback(self, query):
        return "fallback"


class _Evaluation:
    def evaluate(self, query, chunks, answer, ground_truth=None, evidence=None):
        return EvaluationMetrics(context_precision=1, context_recall=1, faithfulness=1, answer_relevance=1,
                                 hit_rate=1, mrr=1, ndcg=1)


class _MCP:
    def decide(self, metrics):
        return MCPDecisionResult(allow=True, reason="", thresholds_applied={})


@pytest.fixture
def client():
    yield TestClient(app)
    app.dependency_overrides.clear()


def _wire(chunks, generation):
    observability = _Observability()
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: _Store()
    app.dependency_overrides[deps.get_observability_service_dep] = lambda: observability
    app.dependency_overrides[deps.get_spell_corrector_service] = lambda: _Passthrough()
    app.dependency_overrides[deps.get_query_rewriter_service] = lambda: _Passthrough()
    app.dependency_overrides[deps.get_retrieval_service] = lambda: _Retrieval(chunks)
    app.dependency_overrides[deps.get_reranker_service] = lambda: _Reranker()
    app.dependency_overrides[deps.get_generation_service] = lambda: generation
    app.dependency_overrides[deps.get_evaluation_service] = lambda: _Evaluation()
    app.dependency_overrides[deps.get_mcp_service_dep] = lambda: _MCP()
    app.dependency_overrides[deps.get_workflow_service_dep] = lambda: None
    return observability


def _post(client, query, **extra):
    return client.post("/api/chat", json={"query": query, "collection_id": "col_1", "mode": "sync", **extra})


# -- linear chat -----------------------------------------------------------------------------------------

def test_nothing_to_answer_from_ends_in_an_explicit_message_and_never_calls_the_generator(client):
    near_miss = _chunk("c1", "ERR_KQ_4031 key revoked or expired. ERR_KQ_4013 partition key missing.", name="runbook.pdf")
    generation = _Generation(answer="ERR_KQ_9999 means the sky is falling.")
    observability = _wire([near_miss], generation)

    body = _post(client, "What does error code ERR_KQ_9999 mean?").json()

    assert generation.calls == [], "no evidence for the question: generating would be inventing"
    assert body["no_answer_reason"] == "insufficient_evidence"
    assert "couldn't find evidence" in body["answer"] and "sky" not in body["answer"]
    assert body["sources"] == [] and body["manifest"]["status"] == "insufficient_evidence"
    assert body["manifest"]["facts"][0]["status"] == "unsupported"
    assert observability.spans["evidence_manifest"]["status"] == "insufficient_evidence"
    assert observability.finalized and observability.finalized[-1][1] is False


def test_the_generator_is_told_which_subject_has_no_evidence(client):
    chunks = [_chunk("q1", "Quillon Stream price: 0.18 USD per million events. Delivery guarantee: at-least-once.")]
    generation = _Generation(answer="Quillon Stream costs 0.18 USD [1]. The sources contain nothing about Zephyr Mesh.")
    _wire(chunks, generation)

    body = _post(client, "Compare Quillon Stream and Zephyr Mesh on price.").json()

    note = generation.calls[0]["manifest_note"]
    assert "No evidence was retrieved for: Zephyr Mesh" in note
    assert "contain nothing about Zephyr Mesh" in body["answer"]
    statuses = {f["text"]: f["status"] for f in body["manifest"]["facts"]}
    assert list(statuses.values()) == ["supported", "unsupported"]
    assert body["manifest"]["status"] == "partially_grounded"


def test_a_fully_supported_question_adds_nothing_to_the_generators_instructions(client):
    chunks = [_chunk("q1", "Quillon Stream price: 0.18 USD per million events.")]
    generation = _Generation()
    _wire(chunks, generation)
    body = _post(client, "What is the Quillon Stream price?").json()
    assert "manifest_note" not in generation.calls[0] or not generation.calls[0]["manifest_note"]
    assert body["manifest"]["status"] == "grounded"


def test_a_citation_to_a_source_that_does_not_exist_never_reaches_the_client(client):
    chunks = [_chunk("q1", "Quillon Stream price: 0.18 USD per million events.")]
    generation = _Generation(answer="Quillon Stream costs 0.18 USD per million events [1] and also has a free tier [7].")
    _wire(chunks, generation)
    answer = _post(client, "What is the Quillon Stream price?").json()["answer"]
    assert "[1]" in answer and "[7]" not in answer


def test_a_citation_pointing_at_the_wrong_passage_is_repointed_or_dropped(client):
    chunks = [_chunk("q1", "Quillon Stream price: 0.18 USD per million events.", name="quillon.pdf"),
              _chunk("v1", "Vessel Batch delivery guarantee: exactly-once. Job latency up to 15 minutes.", doc="doc_2", name="vessel.pdf")]
    generation = _Generation(answer="Vessel Batch offers an exactly-once delivery guarantee with job latency up to 15 minutes [1].")
    _wire(chunks, generation)
    answer = _post(client, "What does Vessel Batch guarantee?").json()["answer"]
    assert "[2]" in answer and "[1]" not in answer, "the claim is in the second passage, so that is what it must cite"


# -- streaming -------------------------------------------------------------------------------------------------

def _events(text):
    out = []
    for frame in text.strip().split("\n\n"):
        lines = frame.strip().split("\n")
        event = next(l[7:] for l in lines if l.startswith("event: "))
        out.append((event, json.loads(next(l[6:] for l in lines if l.startswith("data: ")))))
    return out


def test_streaming_with_nothing_supported_emits_the_explicit_message_and_no_tokens_from_the_model(client):
    generation = _Generation()
    _wire([_chunk("c1", "ERR_KQ_4031 key revoked or expired", name="runbook.pdf")], generation)
    resp = client.post("/api/chat/stream", json={"query": "What does ERR_KQ_9999 mean?", "collection_id": "col_1"})
    events = _events(resp.text)
    kinds = [k for k, _ in events]
    assert generation.calls == [] and "sources" in kinds
    delta = next(d for k, d in events if k == "delta")
    done = next(d for k, d in events if k == "done")
    assert "couldn't find evidence" in delta["text"]
    assert done["no_answer_reason"] == "insufficient_evidence" and done["manifest"]["status"] == "insufficient_evidence"


def test_the_streaming_contract_is_unchanged_and_done_gains_additive_fields(client):
    _wire([_chunk("q1", "Quillon Stream price: 0.18 USD per million events.")], _Generation())
    resp = client.post("/api/chat/stream", json={"query": "What is the Quillon Stream price?", "collection_id": "col_1"})
    events = _events(resp.text)
    core = [k for k, _ in events if k not in ("plan", "stage", "followups")]
    assert core[0] == "meta" and core[1] == "sources" and core[-1] == "done"
    assert all(k == "delta" for k in core[2:-1])
    done = next(d for k, d in events if k == "done")
    assert done["manifest"]["status"] == "grounded" and "answer_length" in done and "trace_id" in done


def test_a_dangling_citation_in_a_streamed_answer_is_reported_in_done(client):
    """Streamed tokens are already with the client, so the marker cannot be edited
    out; the report tells the UI which markers to distrust."""
    _wire([_chunk("q1", "Quillon Stream price: 0.18 USD per million events.")],
          _Generation(answer="Quillon Stream costs 0.18 USD [1] and has a free tier [9]."))
    resp = client.post("/api/chat/stream", json={"query": "What is the Quillon Stream price?", "collection_id": "col_1"})
    done = next(d for k, d in _events(resp.text) if k == "done")
    assert done["citation_check"]["removed"] == 1
    assert [f["marker"] for f in done["citation_flags"]] == ["9"]


# -- LangGraph parity -------------------------------------------------------------------------------------------------

def _graph_state(query):
    return {
        "trace_id": "t1", "query": query, "collection_id": "col_1", "document_id": None, "ground_truth": None,
        "mode": ExecutionMode.SYNC, "request_top_k": None, "request_strategy": None, "request_spell_correct": None,
        "request_rewrite": None, "request_rerank": None, "modalities": None, "expand_graph": None,
        "expand_entities": None, "answer_style": "auto", "max_retry_loops": 1, "max_repair_attempts": 0,
        "retry_count": 0, "repair_count": 0, "latency": {},
    }


def _graph_settings(**kw):
    base = dict(
        top_k=5, retrieval_strategy="dense", spell_correction_enabled=False, query_rewriting_enabled=False,
        reranking_enabled=False, rerank_input_k=20, retrieval_candidate_k=20, llm_fallback_message_enabled=False,
        embedding_version="v", max_retry_loops=1, workflow_backend="langgraph", claim_verification_enabled=False,
        retrieval_routing_enabled=False, evidence_manifest_enabled=True, citation_validation_enabled=True,
        manifest_supported_min=0.5, manifest_partial_min=0.2,
    )
    base.update(kw)
    return SimpleNamespace(**base)


class _GraphRetrieval:
    def __init__(self, chunks):
        self.chunks = chunks

    def retrieve_multimodal(self, query, collection_id, top_k, **kwargs):
        from app.services.retrieval.retrieval_service import RetrievalResult
        return RetrievalResult(chunks=[c.model_copy(deep=True) for c in self.chunks])


def _run_graph(chunks, generation, query, **settings):
    settings_obj = _graph_settings(**settings)
    services = WorkflowServices(
        spell_corrector=_Passthrough(), rewriter=_Passthrough(), retrieval=_GraphRetrieval(chunks),
        reranker=_Reranker(), generation=generation, evaluation=_Evaluation(),
        mcp=MCPService(MCPThresholds(context_precision_min=0.0, faithfulness_min=0.5)),
        observability=_Observability(), settings=settings_obj,
    )
    return build_workflow_graph(services).invoke(_graph_state(query), config={"recursion_limit": 60})


def test_the_graph_also_stops_when_nothing_is_supported():
    generation = _Generation()
    final = _run_graph([_chunk("c1", "ERR_KQ_4031 key revoked or expired", name="runbook.pdf")], generation,
                       "What does ERR_KQ_9999 mean?")
    assert generation.calls == []
    assert final["no_answer_reason"] == "insufficient_evidence" and "couldn't find evidence" in final["final_answer"]
    assert final["final_sources"] == [] and final["blocked"] is False
    assert final["manifest"].overall == "insufficient_evidence"


def test_the_graph_passes_the_coverage_note_to_the_generator_and_validates_citations():
    chunks = [_chunk("q1", "Quillon Stream price: 0.18 USD per million events.")]
    generation = _Generation(answer="Quillon Stream costs 0.18 USD [1], with a made-up extra [8]. Nothing on Zephyr Mesh.")
    final = _run_graph(chunks, generation, "Compare Quillon Stream and Zephyr Mesh on price.",
                       query_classification_enabled=True, deterministic_planning_enabled=True)
    assert "No evidence was retrieved for: Zephyr Mesh" in generation.calls[0]["manifest_note"]
    assert "[8]" not in final["final_answer"] and "[1]" in final["final_answer"]


def test_the_graph_without_the_manifest_flag_behaves_as_before():
    generation = _Generation()
    final = _run_graph([_chunk("c1", "unrelated", name="a.pdf")], generation, "What does ERR_KQ_9999 mean?",
                       evidence_manifest_enabled=False)
    assert generation.calls, "with the manifest off the old behaviour stands: the generator runs"
    assert final.get("no_answer_reason") is None
