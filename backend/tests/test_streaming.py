"""
Tests for the four TTFT/streaming/parallel-retrieval/async-post-processing
changes:

  1. stream_chat_completion — SSE parsing, retry-before-first-byte only
  2. GenerationService.generate_stream — shares _prepare with generate()
  3. RetrievalService._dense_and_sparse — dense+sparse run concurrently,
     fusion output is unchanged by the concurrency
  4. POST /api/chat/stream — the SSE contract, background post-processing,
     the langgraph fallback, and mid-stream failure handling

All offline: httpx.Client is faked at the level stream_chat_completion calls
it, so nothing here makes a network request.
"""
from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.main import app
from app.models.schemas import (
    AnswerStyle,
    EvaluationMetrics,
    MCPDecisionResult,
    NodeType,
    RetrievedChunk,
    SourceAttribution,
)
from app.services.generation.generation_service import (
    GROUNDED_FALLBACK,
    GenerationService,
)


# ─── stream_chat_completion ──────────────────────────────────────────────────

class _FakeStreamResponse:
    """Stands in for the object `client.stream(...).__enter__()` returns."""

    def __init__(self, status_code: int, lines: list[bytes], body: bytes = b""):
        self.status_code = status_code
        self._lines = lines
        self._body = body or b"".join(lines)

    def iter_lines(self):
        for raw in self._lines:
            yield raw.decode("utf-8") if isinstance(raw, bytes) else raw

    def read(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"{self.status_code} error", request=httpx.Request("POST", "https://example/"),
                response=httpx.Response(self.status_code, request=httpx.Request("POST", "https://example/")),
            )


class _FakeStreamCM:
    def __init__(self, response):
        self._response = response

    def __enter__(self):
        return self._response

    def __exit__(self, *exc):
        return False


def _sse_lines(*deltas: str, done: bool = True) -> list[bytes]:
    out = []
    for d in deltas:
        out.append(
            f'data: {json.dumps({"choices": [{"delta": {"content": d}}]})}\n\n'.encode()
        )
    if done:
        out.append(b"data: [DONE]\n\n")
    return out


class _FakeHttpxClient:
    """Replaces httpx.Client for the duration of a test. `responses` is either
    one _FakeStreamResponse (every call gets it) or a list consumed in order
    (to test retry-then-succeed)."""

    calls = 0

    def __init__(self, responses):
        self._responses = responses if isinstance(responses, list) else [responses]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def stream(self, method, url, headers=None, json=None):
        idx = min(_FakeHttpxClient.calls, len(self._responses) - 1)
        item = self._responses[idx]
        _FakeHttpxClient.calls += 1
        if isinstance(item, Exception):
            raise item
        return _FakeStreamCM(item)


@pytest.fixture(autouse=True)
def _reset_call_counter():
    _FakeHttpxClient.calls = 0
    yield


def _patch_httpx_client(monkeypatch, responses):
    monkeypatch.setattr(
        "app.core.llm_client.httpx.Client", lambda *a, **kw: _FakeHttpxClient(responses)
    )


def _configured_settings(monkeypatch, **overrides):
    from types import SimpleNamespace

    base = dict(
        llm_api_key="key", llm_url="https://example/gemma/", llm_model="m",
        llm_max_retries=2, llm_retry_backoff=0.001,
    )
    base.update(overrides)
    settings = SimpleNamespace(**base)
    monkeypatch.setattr("app.core.llm_client.get_settings", lambda: settings)
    return settings


def test_stream_chat_completion_yields_deltas_in_order(monkeypatch):
    from app.core.llm_client import stream_chat_completion

    _configured_settings(monkeypatch)
    _patch_httpx_client(monkeypatch, _FakeStreamResponse(200, _sse_lines("Hel", "lo", " world")))

    out = list(stream_chat_completion([{"role": "user", "content": "hi"}]))
    assert out == ["Hel", "lo", " world"]


def test_stream_chat_completion_stops_at_done_sentinel(monkeypatch):
    from app.core.llm_client import stream_chat_completion

    _configured_settings(monkeypatch)
    lines = _sse_lines("a", done=False) + [b"data: [DONE]\n\n", b"data: {\"should\":\"not appear\"}\n\n"]
    _patch_httpx_client(monkeypatch, _FakeStreamResponse(200, lines))

    assert list(stream_chat_completion([{"role": "user", "content": "hi"}])) == ["a"]


def test_stream_chat_completion_skips_malformed_and_keepalive_lines(monkeypatch):
    from app.core.llm_client import stream_chat_completion

    _configured_settings(monkeypatch)
    lines = [
        b": keep-alive\n\n",
        b"data: not-json\n\n",
        f'data: {json.dumps({"choices": [{"delta": {}}]})}\n\n'.encode(),  # no content key
        f'data: {json.dumps({"choices": [{"delta": {"content": "ok"}}]})}\n\n'.encode(),
        b"data: [DONE]\n\n",
    ]
    _patch_httpx_client(monkeypatch, _FakeStreamResponse(200, lines))

    assert list(stream_chat_completion([{"role": "user", "content": "hi"}])) == ["ok"]


def test_stream_chat_completion_raises_on_http_error_status(monkeypatch):
    from app.core.llm_client import stream_chat_completion

    _configured_settings(monkeypatch, llm_max_retries=0)
    body = json.dumps({"error": {"message": "context too long"}}).encode()
    resp = _FakeStreamResponse(400, [], body=body)
    _patch_httpx_client(monkeypatch, resp)

    with pytest.raises(httpx.HTTPStatusError):
        list(stream_chat_completion([{"role": "user", "content": "hi"}]))


def test_stream_chat_completion_retries_a_connection_failure_before_any_delta(monkeypatch):
    """The connection itself failed before a single byte reached the caller —
    safe to retry."""
    from app.core.llm_client import stream_chat_completion

    _configured_settings(monkeypatch, llm_max_retries=2, llm_retry_backoff=0.001)
    responses = [httpx.ConnectError("down"), _FakeStreamResponse(200, _sse_lines("recovered"))]
    _patch_httpx_client(monkeypatch, responses)

    assert list(stream_chat_completion([{"role": "user", "content": "hi"}])) == ["recovered"]
    assert _FakeHttpxClient.calls == 2


def test_stream_chat_completion_does_not_retry_after_a_delta_was_yielded(monkeypatch):
    """Once output has reached the caller, a mid-stream drop must propagate —
    silently restarting could duplicate or corrupt what a client already
    rendered."""
    from app.core.llm_client import stream_chat_completion

    _configured_settings(monkeypatch, llm_max_retries=2, llm_retry_backoff=0.001)

    class _DroppedMidStream:
        status_code = 200

        def iter_lines(self):
            yield 'data: {"choices": [{"delta": {"content": "partial"}}]}\n\n'
            raise httpx.ReadError("connection dropped")

        def read(self):
            return b""

    _patch_httpx_client(monkeypatch, _DroppedMidStream())

    gen = stream_chat_completion([{"role": "user", "content": "hi"}])
    assert next(gen) == "partial"
    with pytest.raises(httpx.ReadError):
        next(gen)
    assert _FakeHttpxClient.calls == 1  # no retry attempted


def test_stream_chat_completion_requires_an_api_key(monkeypatch):
    from app.core.llm_client import stream_chat_completion

    _configured_settings(monkeypatch, llm_api_key="")
    with pytest.raises(RuntimeError, match="LLM_API_KEY"):
        list(stream_chat_completion([{"role": "user", "content": "hi"}]))


# ─── GenerationService.generate_stream ────────────────────────────────────────

def _chunk(cid="c1"):
    return RetrievedChunk(
        chunk_id=cid, document_id="d", collection_id="c", page_number=1,
        text="grounded context text", node_type=NodeType.TEXT, score=0.9,
    )


def _gen_settings():
    from types import SimpleNamespace

    return SimpleNamespace(
        generation_temperature=0.1, multimodal_enabled=False,
        multimodal_generation_enabled=False, max_images_in_context=2,
    )


def test_generate_stream_returns_sources_before_consuming_deltas(monkeypatch):
    """Sources come from context assembly, not from the model, so the caller
    must get them without having iterated a single token yet — that's what
    lets the SSE endpoint emit a `sources` event before the first `delta`."""
    calls = []

    def fake_stream(messages, temperature=0.2, max_tokens=800, model=None):
        calls.append("stream_chat_completion called")
        yield "tok1"
        yield "tok2"

    monkeypatch.setattr(
        "app.services.generation.generation_service.stream_chat_completion", fake_stream
    )
    service = GenerationService(settings=_gen_settings())
    sources, prompt, deltas = service.generate_stream("q", [_chunk()])

    assert len(sources) == 1
    assert "grounded context text" in prompt
    assert calls == []  # the LLM has not been called yet — nothing consumed

    assert list(deltas) == ["tok1", "tok2"]
    assert calls == ["stream_chat_completion called"]


def test_generate_stream_with_no_chunks_yields_the_grounded_fallback():
    service = GenerationService(settings=_gen_settings())
    sources, prompt, deltas = service.generate_stream("q", [])
    assert sources == []
    assert list(deltas) == [GROUNDED_FALLBACK]


def test_generate_stream_and_generate_build_the_identical_request(monkeypatch):
    """Both entry points share `_prepare`; this pins that they cannot silently
    diverge (context budget, grounding rules, style directive)."""
    captured = {}

    def fake_blocking(messages, temperature=0.2, max_tokens=800, model=None):
        captured["blocking"] = (messages, max_tokens)
        return "answer"

    def fake_streaming(messages, temperature=0.2, max_tokens=800, model=None):
        captured["streaming"] = (messages, max_tokens)
        yield "answer"

    monkeypatch.setattr(
        "app.services.generation.generation_service.chat_completion", fake_blocking
    )
    monkeypatch.setattr(
        "app.services.generation.generation_service.stream_chat_completion", fake_streaming
    )
    service = GenerationService(settings=_gen_settings())
    chunks = [_chunk("a"), _chunk("b")]

    service.generate("q", chunks, answer_style=AnswerStyle.BRIEF)
    _, _, deltas = service.generate_stream("q", chunks, answer_style=AnswerStyle.BRIEF)
    list(deltas)  # force the streaming call to actually happen

    assert captured["blocking"] == captured["streaming"]


# ─── Parallel retrieval ────────────────────────────────────────────────────────

class _SlowVectorStore:
    def __init__(self, delay, results):
        self.delay = delay
        self.results = results

    def search(self, **kwargs):
        time.sleep(self.delay)
        return list(self.results)


class _SlowMetadataStore:
    def __init__(self, delay, results):
        self.delay = delay
        self.results = results

    def search_fts(self, **kwargs):
        time.sleep(self.delay)
        return list(self.results)


def _retrieval_settings():
    from types import SimpleNamespace

    return SimpleNamespace(
        retrieval_strategy="hybrid_rrf", retrieval_candidate_k=20, rrf_k=60,
        dense_weight=0.5, sparse_weight=0.5, modality_boost=0.0,
        multimodal_enabled=False, graph_expansion_enabled=False,
        embedding_version="v1",
    )


def test_dense_and_sparse_run_concurrently(monkeypatch):
    """Each takes ~150ms; run sequentially that is ~300ms, run concurrently it
    is ~150ms. A generous margin keeps this stable under CI/scheduler jitter."""
    from app.services.retrieval.retrieval_service import RetrievalService

    monkeypatch.setattr(
        "app.services.retrieval.retrieval_service.embed_text", lambda q: [0.1, 0.2]
    )
    dense_hit = RetrievedChunk(
        chunk_id="d1", document_id="doc", collection_id="col", page_number=1,
        text="dense hit", score=0.9,
    )
    sparse_hit = RetrievedChunk(
        chunk_id="s1", document_id="doc", collection_id="col", page_number=1,
        text="sparse hit", score=1.5,
    )
    service = RetrievalService(
        vector_store=_SlowVectorStore(0.15, [dense_hit]),
        metadata_store=_SlowMetadataStore(0.15, [sparse_hit]),
        settings=_retrieval_settings(),
    )

    t0 = time.perf_counter()
    result = service.retrieve_multimodal(query="q", collection_id="col", top_k=5)
    elapsed = time.perf_counter() - t0

    assert elapsed < 0.28, f"dense+sparse took {elapsed:.2f}s — not running concurrently"
    ids = {c.chunk_id for c in result.chunks}
    assert ids == {"d1", "s1"}


def test_parallel_retrieval_fusion_output_matches_sequential_semantics(monkeypatch):
    """The concurrency change must not alter WHAT is returned — same RRF fusion,
    same ordering — only how fast dense/sparse are gathered."""
    from app.services.retrieval.retrieval_service import RetrievalService

    monkeypatch.setattr(
        "app.services.retrieval.retrieval_service.embed_text", lambda q: [0.1, 0.2]
    )
    shared = RetrievedChunk(
        chunk_id="shared", document_id="doc", collection_id="col", page_number=1,
        text="in both", score=1.0,
    )
    only_dense = RetrievedChunk(
        chunk_id="dense_only", document_id="doc", collection_id="col", page_number=1,
        text="dense only", score=0.8,
    )
    service = RetrievalService(
        vector_store=_SlowVectorStore(0.0, [shared, only_dense]),
        metadata_store=_SlowMetadataStore(0.0, [shared]),
        settings=_retrieval_settings(),
    )
    result = service.retrieve_multimodal(query="q", collection_id="col", top_k=5)
    # RRF gives the item present in BOTH sources the top rank.
    assert result.chunks[0].chunk_id == "shared"
    assert {c.chunk_id for c in result.chunks} == {"shared", "dense_only"}


def test_a_slow_dense_search_does_not_block_a_fast_sparse_result_from_being_used(monkeypatch):
    """Regression guard for the fusion still combining both sources correctly
    when their latencies are very different (the deployment's actual shape:
    dense ~700ms, sparse ~17ms)."""
    from app.services.retrieval.retrieval_service import RetrievalService

    monkeypatch.setattr(
        "app.services.retrieval.retrieval_service.embed_text", lambda q: [0.1, 0.2]
    )
    dense_hit = RetrievedChunk(
        chunk_id="slow_dense", document_id="doc", collection_id="col", page_number=1,
        text="x", score=0.9,
    )
    sparse_hit = RetrievedChunk(
        chunk_id="fast_sparse", document_id="doc", collection_id="col", page_number=1,
        text="y", score=1.2,
    )
    service = RetrievalService(
        vector_store=_SlowVectorStore(0.1, [dense_hit]),
        metadata_store=_SlowMetadataStore(0.0, [sparse_hit]),
        settings=_retrieval_settings(),
    )
    result = service.retrieve_multimodal(query="q", collection_id="col", top_k=5)
    assert {c.chunk_id for c in result.chunks} == {"slow_dense", "fast_sparse"}


# ─── POST /api/chat/stream ────────────────────────────────────────────────────

class _FakeStore:
    def get_collection(self, collection_id):
        return {"id": collection_id}


class _FakeObservability:
    def __init__(self):
        self.finalized = []
        self.metrics_set = []
        self.decisions_set = []

    def start_trace(self, **kw): pass
    def start_span(self, *a, **kw): pass
    def end_span(self, *a, **kw): pass
    def set_metrics(self, trace_id, metrics): self.metrics_set.append((trace_id, metrics))
    def set_mcp_decision(self, trace_id, decision): self.decisions_set.append((trace_id, decision))
    def finalize_trace(self, trace_id, answer, blocked, retry_count=0):
        self.finalized.append((trace_id, answer, blocked))


class _FakeRetrieval:
    def __init__(self, chunks):
        self._chunks = chunks

    def retrieve(self, query, collection_id, top_k, document_id=None, strategy=None):
        return list(self._chunks)


class _FakeRewriter:
    def rewrite(self, query):
        return query


class _FakeSpellCorrector:
    def correct(self, query, known_word=None):
        return query


class _FakeReranker:
    def rerank(self, query, chunks, top_k=None):
        return chunks if top_k is None else chunks[:top_k]


class _StreamingFakeGeneration:
    """Real GenerationService-shaped fake whose generate_stream yields
    controlled deltas, so the SSE contract can be tested end to end."""

    def __init__(self, deltas=None, sources=None, raise_before_first=None, raise_mid_stream=None):
        self._deltas = deltas if deltas is not None else ["Hello", " world"]
        self._sources = sources if sources is not None else []
        self._raise_before_first = raise_before_first
        self._raise_mid_stream = raise_mid_stream

    def generate(self, query, chunks, **kwargs):
        return "".join(self._deltas), self._sources, "PROMPT"

    def generate_stream(self, query, chunks, **kwargs):
        if self._raise_before_first:
            raise self._raise_before_first

        def _iter():
            for i, d in enumerate(self._deltas):
                if self._raise_mid_stream and i == 1:
                    raise self._raise_mid_stream
                yield d
        return self._sources, "PROMPT", _iter()

    def generate_fallback(self, query):
        return "fallback"


class _FakeEvaluation:
    def __init__(self, metrics):
        self._metrics = metrics
        self.calls = []

    def evaluate(self, query, chunks, answer, ground_truth=None, evidence=None):
        self.calls.append((query, answer))
        return self._metrics


class _RecordingMCP:
    def __init__(self, allow=True):
        self.allow = allow
        self.decide_calls = 0

    def decide(self, metrics):
        self.decide_calls += 1
        return MCPDecisionResult(
            allow=self.allow, reason="" if self.allow else "low_faithfulness",
            thresholds_applied={},
        )


def _passing_metrics():
    return EvaluationMetrics(
        context_precision=1.0, context_recall=1.0, faithfulness=1.0,
        answer_relevance=1.0, hit_rate=1.0, mrr=1.0, ndcg=1.0,
    )


def _chunk_for_stream(cid="c1"):
    return RetrievedChunk(
        chunk_id=cid, document_id="doc_1", collection_id="col_1",
        page_number=1, text="context", score=0.9,
    )


@pytest.fixture
def client():
    yield TestClient(app)
    app.dependency_overrides.clear()


def _wire_stream(chunks, generation=None, metrics=None, mcp_allow=True):
    observability = _FakeObservability()
    evaluation = _FakeEvaluation(metrics or _passing_metrics())
    mcp = _RecordingMCP(allow=mcp_allow)
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: _FakeStore()
    app.dependency_overrides[deps.get_observability_service_dep] = lambda: observability
    app.dependency_overrides[deps.get_spell_corrector_service] = lambda: _FakeSpellCorrector()
    app.dependency_overrides[deps.get_query_rewriter_service] = lambda: _FakeRewriter()
    app.dependency_overrides[deps.get_retrieval_service] = lambda: _FakeRetrieval(chunks)
    app.dependency_overrides[deps.get_reranker_service] = lambda: _FakeReranker()
    app.dependency_overrides[deps.get_generation_service] = lambda: generation or _StreamingFakeGeneration()
    app.dependency_overrides[deps.get_evaluation_service] = lambda: evaluation
    app.dependency_overrides[deps.get_mcp_service_dep] = lambda: mcp
    app.dependency_overrides[deps.get_workflow_service_dep] = lambda: None
    return observability, evaluation, mcp


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for frame in text.strip().split("\n\n"):
        if not frame.strip():
            continue
        lines = frame.strip().split("\n")
        event = next(l[len("event: "):] for l in lines if l.startswith("event: "))
        data_line = next(l[len("data: "):] for l in lines if l.startswith("data: "))
        events.append((event, json.loads(data_line)))
    return events


def test_stream_endpoint_emits_meta_sources_deltas_and_done(client):
    _wire_stream([_chunk_for_stream()], generation=_StreamingFakeGeneration(
        deltas=["The", " answer", " is", " grounded."],
        sources=[SourceAttribution(document_id="doc_1", page_number=1, chunk_id="c1", snippet="ctx")],
    ))
    resp = client.post("/api/chat/stream", json={"query": "q", "collection_id": "col_1"})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")

    events = _parse_sse(resp.text)
    kinds = [e for e, _ in events]
    assert kinds[0] == "meta"
    assert kinds[1] == "plan"
    # "plan"/"stage" are the live pipeline tracker (see _stream_pipeline's
    # docstring) — interleaved with the core meta/sources/delta/done contract
    # rather than part of it, so they're filtered out before asserting the
    # sequence every other test in this file still relies on.
    core_kinds = [k for k in kinds if k not in ("plan", "stage", "followups")]
    assert core_kinds[0] == "meta"
    assert core_kinds[1] == "sources"
    assert core_kinds[2:-1] == ["delta", "delta", "delta", "delta"]
    assert core_kinds[-1] == "done"

    deltas = [d for e, d in events if e == "delta"]
    assert "".join(d["text"] for d in deltas) == "The answer is grounded."

    sources_event = next(d for e, d in events if e == "sources")
    assert sources_event["sources"][0]["chunk_id"] == "c1"

    done_event = next(d for e, d in events if e == "done")
    assert done_event["answer_length"] == len("The answer is grounded.")
    assert "trace_id" in done_event

    plan_event = next(d for e, d in events if e == "plan")
    # "retrieval" and "generation" always run; which optional stages
    # (spellcheck/rewrite/rerank) precede them depends on fixture config, so
    # only the parts guaranteed regardless of that config are asserted here.
    assert "retrieval" in plan_event["stages"]
    assert "generation" in plan_event["stages"]
    assert plan_event["stages"][-2:] == ["evaluation", "mcp_gate"]

    stage_kinds = [(d["stage"], d["status"]) for e, d in events if e == "stage"]
    assert ("retrieval", "running") in stage_kinds
    assert ("retrieval", "done") in stage_kinds
    assert ("generation", "running") in stage_kinds
    assert ("generation", "done") in stage_kinds


def test_stream_endpoint_sends_sources_before_any_delta(client):
    """The whole point: citations render before the reader has to wait for the
    full answer."""
    _wire_stream([_chunk_for_stream()], generation=_StreamingFakeGeneration(
        deltas=["x"], sources=[SourceAttribution(document_id="d", page_number=1, chunk_id="c1", snippet="s")],
    ))
    resp = client.post("/api/chat/stream", json={"query": "q", "collection_id": "col_1"})
    events = [e for e, _ in _parse_sse(resp.text)]
    assert events.index("sources") < events.index("delta")


def test_stream_endpoint_404s_before_streaming_when_collection_is_missing(client):
    """Must fail as a normal 404 — not as a 200 stream containing an error
    frame — since nothing has started yet at that point."""
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: type(
        "S", (), {"get_collection": lambda self, cid: None}
    )()
    resp = client.post("/api/chat/stream", json={"query": "q", "collection_id": "missing"})
    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/json")


def test_stream_endpoint_schedules_evaluation_as_background_post_processing(client):
    """The async-post-processing requirement: evaluation/MCP must not run on
    the path that produces the streamed tokens, but MUST still run — reusing
    the exact background pipeline ASYNC-mode /api/chat already uses. With
    TestClient, background tasks execute synchronously after the response body
    is fully read, so by the time we've consumed the stream, this has fired."""
    observability, evaluation, mcp = _wire_stream(
        [_chunk_for_stream()],
        generation=_StreamingFakeGeneration(deltas=["answer"], sources=[]),
    )
    resp = client.post("/api/chat/stream", json={"query": "q", "collection_id": "col_1"})
    _ = resp.text  # force full consumption, including the background task

    assert evaluation.calls == [("q", "answer")]
    assert mcp.decide_calls == 1
    assert len(observability.finalized) == 1
    trace_id, final_answer, blocked = observability.finalized[0]
    assert final_answer == "answer"
    assert blocked is False


def test_stream_endpoint_flags_after_the_fact_when_mcp_blocks(client):
    """This is the safety semantics the user chose: tokens already streamed
    cannot be un-sent, so a block can only finalize the TRACE as blocked
    (which the existing polling UI picks up), not withhold the tokens."""
    observability, evaluation, mcp = _wire_stream(
        [_chunk_for_stream()],
        generation=_StreamingFakeGeneration(deltas=["a shaky answer"], sources=[]),
        mcp_allow=False,
    )
    resp = client.post("/api/chat/stream", json={"query": "q", "collection_id": "col_1"})
    events = _parse_sse(resp.text)

    # The raw tokens were still sent to the client — streaming already happened.
    deltas = [d["text"] for e, d in events if e == "delta"]
    assert "".join(deltas) == "a shaky answer"

    # But the background pass marks the TRACE as blocked (asynchronously).
    _, final_answer, blocked = observability.finalized[0]
    assert blocked is True
    assert final_answer != "a shaky answer"  # swapped for the fallback message


def test_stream_endpoint_generation_failure_before_first_token_yields_error_event(client):
    _wire_stream([_chunk_for_stream()], generation=_StreamingFakeGeneration(
        raise_before_first=RuntimeError("LLM endpoint unreachable")
    ))
    resp = client.post("/api/chat/stream", json={"query": "q", "collection_id": "col_1"})
    assert resp.status_code == 200  # headers already committed by the time this is known
    events = _parse_sse(resp.text)
    assert events[-1][0] == "error"


def test_stream_endpoint_mid_stream_failure_sends_error_and_finalizes_as_blocked(client):
    observability, evaluation, mcp = _wire_stream(
        [_chunk_for_stream()],
        generation=_StreamingFakeGeneration(
            deltas=["partial", "never sent"],
            raise_mid_stream=httpx.ReadError("dropped"),
        ),
    )
    resp = client.post("/api/chat/stream", json={"query": "q", "collection_id": "col_1"})
    events = _parse_sse(resp.text)

    kinds = [e for e, _ in events]
    assert "error" in kinds
    assert "done" not in kinds  # never claims completion it didn't reach

    delta_text = "".join(d["text"] for e, d in events if e == "delta")
    assert delta_text == "partial"  # only what was actually sent before the drop

    # Finalized directly (not via the background evaluator, which needs a
    # complete answer) so a trace-poller gets a terminal state, not a hang.
    assert observability.finalized[-1][2] is True  # blocked=True
    assert evaluation.calls == []  # never asked to score a known-partial answer


def test_stream_endpoint_falls_back_to_linear_when_langgraph_unavailable(client, monkeypatch):
    """WORKFLOW_BACKEND=langgraph but the package/service isn't available: the
    endpoint must behave exactly like the linear-only case, not error out."""
    from types import SimpleNamespace
    import app.api.chat as chat_module

    fake_settings = SimpleNamespace(
        workflow_backend="langgraph", top_k=5,
        retrieval_strategy="hybrid_rrf", rerank_input_k=20,
        spell_correction_enabled=False, query_rewriting_enabled=False,
        reranking_enabled=False, embedding_version="v1",
    )
    monkeypatch.setattr(chat_module, "get_settings", lambda: fake_settings)
    _wire_stream([_chunk_for_stream()], generation=_StreamingFakeGeneration(deltas=["ok"]))
    # get_workflow_service_dep already overridden to return None by _wire_stream.

    resp = client.post("/api/chat/stream", json={"query": "q", "collection_id": "col_1"})
    events = [e for e, _ in _parse_sse(resp.text)]
    assert "delta" in events and "done" in events
