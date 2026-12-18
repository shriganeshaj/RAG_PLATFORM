"""Tests for the reranking stage and its eval-harness integration."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.models.schemas import RetrievalStrategy, RetrievedChunk
from app.services.evaluation import retrieval_eval as re_eval
from app.services.reranking.reranker_service import LLMReranker


def _chunk(chunk_id: str, document_id: str = "doc_1", score: float = 0.0) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id, document_id=document_id, collection_id="col_1",
        page_number=1, text=chunk_id, score=score,
    )


def _settings(min_score: float = 0.0):
    """Most reordering/clamping tests care about relative order, not the
    min-score filter, so they disable it (min_score=0.0) to test that in
    isolation. Filter-specific tests below set a real threshold."""
    return SimpleNamespace(rerank_min_score=min_score)


def _ids(chunks):
    return [c.chunk_id for c in chunks]


# -- Core reranking behavior ----------------------------------------------

def test_rerank_reorders_by_injected_scores():
    chunks = [_chunk("A"), _chunk("B"), _chunk("C")]
    reranker = LLMReranker(score_fn=lambda q, cs: [0.1, 0.9, 0.5], settings=_settings())
    out = reranker.rerank("q", chunks)
    assert _ids(out) == ["B", "C", "A"]
    assert out[0].score == pytest.approx(0.9)


def test_rerank_truncates_to_top_k():
    chunks = [_chunk("A"), _chunk("B"), _chunk("C")]
    reranker = LLMReranker(score_fn=lambda q, cs: [0.1, 0.9, 0.5], settings=_settings())
    out = reranker.rerank("q", chunks, top_k=2)
    assert _ids(out) == ["B", "C"]


def test_rerank_clamps_scores():
    chunks = [_chunk("A"), _chunk("B"), _chunk("C")]
    reranker = LLMReranker(score_fn=lambda q, cs: [2.0, -1.0, 0.5], settings=_settings())
    out = reranker.rerank("q", chunks)
    assert _ids(out) == ["A", "C", "B"]
    assert out[0].score == 1.0 and out[-1].score == 0.0


def test_rerank_stable_on_ties():
    chunks = [_chunk("A"), _chunk("B"), _chunk("C")]
    reranker = LLMReranker(score_fn=lambda q, cs: [0.5, 0.5, 0.5], settings=_settings())
    assert _ids(reranker.rerank("q", chunks)) == ["A", "B", "C"]


def test_rerank_empty_returns_empty():
    assert LLMReranker(score_fn=lambda q, cs: [], settings=_settings()).rerank("q", []) == []


# -- Min-score filtering ----------------------------------------------------

def test_rerank_filters_candidates_below_min_score():
    chunks = [_chunk("A"), _chunk("B"), _chunk("C")]
    reranker = LLMReranker(score_fn=lambda q, cs: [0.9, 0.05, 0.5], settings=_settings(min_score=0.15))
    out = reranker.rerank("q", chunks)
    # B (0.05) is below the 0.15 threshold and gets dropped, not padded in.
    assert _ids(out) == ["A", "C"]


def test_rerank_keeps_at_least_one_when_all_below_threshold():
    chunks = [_chunk("A"), _chunk("B"), _chunk("C")]
    reranker = LLMReranker(score_fn=lambda q, cs: [0.05, 0.02, 0.1], settings=_settings(min_score=0.15))
    out = reranker.rerank("q", chunks)
    # A pessimistic/miscalibrated rerank pass must never zero out the context.
    assert _ids(out) == ["C"]  # the single best-scoring survivor


def test_rerank_min_score_zero_disables_filtering():
    chunks = [_chunk("A"), _chunk("B"), _chunk("C")]
    reranker = LLMReranker(score_fn=lambda q, cs: [0.9, 0.0, 0.5], settings=_settings(min_score=0.0))
    out = reranker.rerank("q", chunks)
    assert _ids(out) == ["A", "C", "B"]  # all 3 kept, legacy behavior


# -- Robustness: failures fall back to original order ----------------------

def test_rerank_wrong_score_count_keeps_original_order():
    chunks = [_chunk("A"), _chunk("B"), _chunk("C")]
    reranker = LLMReranker(score_fn=lambda q, cs: [0.5])  # too few
    assert _ids(reranker.rerank("q", chunks)) == ["A", "B", "C"]


def test_rerank_scorer_exception_keeps_original_order():
    chunks = [_chunk("A"), _chunk("B")]

    def boom(q, cs):
        raise RuntimeError("LLM down")

    reranker = LLMReranker(score_fn=boom)
    assert _ids(reranker.rerank("q", chunks, top_k=2)) == ["A", "B"]


# -- LLM scorer parsing (chat_completion mocked) --------------------------

def test_llm_scores_parses_noisy_reply(monkeypatch):
    chunks = [_chunk("A"), _chunk("B")]
    monkeypatch.setattr(
        "app.services.reranking.reranker_service.chat_completion",
        lambda **kw: 'noise {"scores": [0.2, 0.8]} trailing',
    )
    assert LLMReranker()._llm_scores("q", chunks) == [0.2, 0.8]


def test_short_reply_is_a_failure_not_zero_padded(monkeypatch):
    """A passage the model did not score is unknown. Padding it with 0.0 read as 'irrelevant'
    and the min-score filter then deleted it from the context."""
    monkeypatch.setattr(
        "app.services.reranking.reranker_service.chat_completion",
        lambda **kw: '{"scores": [0.2]}',                 # always one score, however many passages
    )
    with pytest.raises(ValueError):
        LLMReranker()._llm_scores("q", [_chunk("A"), _chunk("B"), _chunk("C")])


def test_parse_scores_accepts_numbered_object_other_key_and_cut_off_reply():
    from app.services.reranking.reranker_service import _parse_scores
    assert _parse_scores('{"1": 0.9, "2": 0.1}', 2) == [0.9, 0.1]
    assert _parse_scores('{"relevance": [0.3, 0.6]}', 2) == [0.3, 0.6]
    assert _parse_scores('{"scores": [0.1, 0.2, 0.3' + ", 0.0" * 30, 3) == [0.1, 0.2, 0.3]   # runaway, cut by cap
    assert _parse_scores('```json\n{"scores": [1, 0]}\n```', 2) == [1.0, 0.0]


@pytest.mark.parametrize("raw", ['{"answer": "x"}', "no json at all", '{"scores": ["high", "low"]}', '{"scores": [0.5]}'])
def test_parse_scores_rejects_unusable_replies(raw):
    from app.services.reranking.reranker_service import _parse_scores
    with pytest.raises(ValueError):
        _parse_scores(raw, 2)


def test_llm_scores_raises_without_json(monkeypatch):
    reranker = LLMReranker()
    monkeypatch.setattr(
        "app.services.reranking.reranker_service.chat_completion",
        lambda **kw: "no json here",
    )
    with pytest.raises(ValueError):
        reranker._llm_scores("q", [_chunk("A")])


# -- Window-aware batching (a single prompt of every candidate overflowed the window) ------

def _big_chunk(chunk_id: str, words: int = 300) -> RetrievedChunk:
    c = _chunk(chunk_id)
    c.text = " ".join(f"{chunk_id}w{i}" for i in range(words))
    return c


def _small_window(monkeypatch, window: int):
    from app.core.token_budget import TokenBudget
    monkeypatch.setattr(
        TokenBudget, "from_settings", classmethod(lambda cls, s, model=None: cls(window=window)),
    )


def _fake_llm(monkeypatch, seen: list):
    """Score each passage by the number embedded in its first word, e.g. 'c7w0' -> 0.07."""
    import re as _re

    def fake(**kw):
        prompt = kw["messages"][1]["content"]
        seen.append(prompt)
        ids = _re.findall(r"\[\d+\][^\n]*\n?(c\d+)w0", prompt)
        return '{"scores": [%s]}' % ", ".join(str(int(i[1:]) / 100) for i in ids)

    monkeypatch.setattr("app.services.reranking.reranker_service.chat_completion", fake)


def test_oversized_pool_is_split_into_window_sized_batches_and_nothing_is_dropped(monkeypatch):
    _small_window(monkeypatch, 3000)
    chunks = [_big_chunk(f"c{i}") for i in range(10)]
    seen: list = []
    _fake_llm(monkeypatch, seen)
    reranker = LLMReranker(settings=SimpleNamespace(rerank_min_score=0.0))

    scores = reranker._llm_scores("q", chunks)

    assert len(seen) > 1                                   # it really was split
    assert scores == [i / 100 for i in range(10)]          # every candidate scored, in order
    assert all(f"[{len(chunks) + 1}]" not in p for p in seen)  # numbering restarts per batch


def test_each_batch_fits_the_window(monkeypatch):
    from app.core.token_budget import TokenBudget
    from app.core.tokens import count_tokens
    _small_window(monkeypatch, 3000)
    seen: list = []
    _fake_llm(monkeypatch, seen)
    LLMReranker(settings=SimpleNamespace(rerank_min_score=0.0))._llm_scores(
        "q", [_big_chunk(f"c{i}") for i in range(10)])
    assert max(count_tokens(p) for p in seen) < TokenBudget(window=3000).window


def test_single_candidate_larger_than_a_call_is_truncated_not_skipped(monkeypatch):
    _small_window(monkeypatch, 1500)
    chunks = [_big_chunk("c1", words=4000), _big_chunk("c2")]
    seen: list = []
    _fake_llm(monkeypatch, seen)
    scores = LLMReranker(settings=SimpleNamespace(rerank_min_score=0.0))._llm_scores("q", chunks)
    assert scores == [0.01, 0.02]


def test_small_pool_stays_a_single_call(monkeypatch):
    seen: list = []
    _fake_llm(monkeypatch, seen)
    reranker = LLMReranker(settings=SimpleNamespace(rerank_min_score=0.0))
    out = reranker.rerank("q", [_big_chunk(f"c{i}", words=20) for i in range(5)])
    assert len(seen) == 1
    assert reranker.last_stats.batches == 1
    assert _ids(out) == ["c4", "c3", "c2", "c1", "c0"]


def test_failed_batch_is_retried_once(monkeypatch):
    _small_window(monkeypatch, 3000)
    calls = {"n": 0}
    real: list = []
    _fake_llm(monkeypatch, real)
    inner = __import__("app.services.reranking.reranker_service", fromlist=["x"]).chat_completion

    def flaky(**kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient")
        return inner(**kw)

    monkeypatch.setattr("app.services.reranking.reranker_service.chat_completion", flaky)
    reranker = LLMReranker(settings=SimpleNamespace(rerank_min_score=0.0))
    scores = reranker._llm_scores("q", [_big_chunk(f"c{i}") for i in range(10)])
    assert scores == [i / 100 for i in range(10)]


def test_batched_rerank_reports_batch_count_and_orders_across_batches(monkeypatch):
    _small_window(monkeypatch, 3000)
    _fake_llm(monkeypatch, [])
    reranker = LLMReranker(settings=SimpleNamespace(rerank_min_score=0.0))
    out = reranker.rerank("q", [_big_chunk(f"c{i}") for i in range(10)])
    assert reranker.last_stats.batches > 1
    assert reranker.last_stats.fallbacks == []
    assert _ids(out) == [f"c{i}" for i in range(9, -1, -1)]


# -- Eval-harness integration: measurable before/after --------------------

class _FakeRetriever:
    def __init__(self, mapping):
        self.mapping = mapping

    def retrieve(self, query, collection_id, top_k, document_id=None, strategy=None):
        return self.mapping[query][:top_k]


def test_evaluate_strategy_reranking_improves_ranking():
    # docA is the relevant doc but retrieval puts it at rank 2.
    items = [
        re_eval.BenchmarkItem(
            id="q1", question="q1", collection_id="col_1", relevant_document_ids=["docA"]
        )
    ]
    service = _FakeRetriever({"q1": [_chunk("c1", "docB"), _chunk("c2", "docA")]})
    # Reranker that promotes the docA chunk to the top.
    reranker = LLMReranker(
        score_fn=lambda q, cs: [1.0 if c.document_id == "docA" else 0.0 for c in cs]
    )

    base = re_eval.evaluate_strategy(service, items, RetrievalStrategy.HYBRID_RRF, k=5)
    reranked = re_eval.evaluate_strategy(
        service, items, RetrievalStrategy.HYBRID_RRF, k=5, reranker=reranker
    )

    assert base.mean_metrics["mrr"] == pytest.approx(0.5)   # docA at rank 2
    assert reranked.mean_metrics["mrr"] == pytest.approx(1.0)  # promoted to rank 1
    assert reranked.mean_metrics["mrr"] > base.mean_metrics["mrr"]


def test_rejected_oversized_batch_is_retried_as_halves(monkeypatch):
    _small_window(monkeypatch, 100000)               # plan thinks everything fits in few calls
    inner_seen: list = []
    _fake_llm(monkeypatch, inner_seen)
    import app.services.reranking.reranker_service as rs
    fake = rs.chat_completion
    state = {"n": 0}

    def reject_big(**kw):
        state["n"] += 1
        prompt = kw["messages"][1]["content"]
        if prompt.count("w0") > 4:                    # the endpoint refuses long prompts
            raise RuntimeError("HTTP 400 context length")
        return fake(**kw)

    monkeypatch.setattr(rs, "chat_completion", reject_big)
    reranker = LLMReranker(settings=SimpleNamespace(rerank_min_score=0.0))
    scores = reranker._llm_scores("q", [_big_chunk(f"c{i}", words=20) for i in range(8)])
    assert scores == [i / 100 for i in range(8)]


def test_planned_calls_stay_under_the_call_cap_even_with_a_huge_window(monkeypatch):
    from app.services.reranking import reranker_service as rs
    _small_window(monkeypatch, 200000)
    reranker = LLMReranker(settings=SimpleNamespace(rerank_min_score=0.0))
    chunks = [_big_chunk(f"c{i}") for i in range(20)]
    batches, texts = reranker._plan_batches("q", chunks)
    assert len(batches) > 1
    assert sorted(i for b in batches for i in b) == list(range(20))     # nothing dropped
