"""Tests for whole-document map-reduce summarization."""
from __future__ import annotations

from types import SimpleNamespace

from app.models.schemas import Chunk
from app.services.summarization.summarization_service import (
    EMPTY_MESSAGE,
    SummarizationService,
)


def _chunk(cid, text, page=1):
    return Chunk(chunk_id=cid, document_id="d1", collection_id="c1", page_number=page, text=text)


def _svc(budget, complete_fn, concurrency=1, map_max_tokens=900, reduce_max_tokens=1200):
    return SummarizationService(
        settings=SimpleNamespace(
            summarize_batch_chars=budget, summarize_max_concurrency=concurrency,
            summarize_map_max_tokens=map_max_tokens, summarize_reduce_max_tokens=reduce_max_tokens,
        ),
        complete_fn=complete_fn,
    )


def test_empty_document_returns_message():
    svc = _svc(1000, lambda s, u, m: "x")
    assert svc.summarize([]) == EMPTY_MESSAGE


def test_single_batch_returns_map_output_without_reduce():
    calls = []

    def fake(system, user, max_tokens):
        calls.append(user)
        return "ONLY SUMMARY"

    svc = _svc(10_000, fake)  # large budget => one batch
    out = svc.summarize([_chunk("a", "short text"), _chunk("b", "more text")])
    assert out == "ONLY SUMMARY"
    assert len(calls) == 1  # map only, no reduce


def test_multi_batch_maps_then_single_reduce():
    map_calls, reduce_calls = [], []

    def fake(system, user, max_tokens):
        if "Section 1:" in user:        # reduce call
            reduce_calls.append(user)
            return "FINAL"
        map_calls.append(user)
        return "P"

    # Budget 5 forces each 4-char chunk into its own batch -> 3 map calls; the
    # 3 short partials fit one reduce group -> a single reduce.
    svc = _svc(5, fake)
    out = svc.summarize([
        _chunk("a", "aaaa", page=1),
        _chunk("b", "bbbb", page=2),
        _chunk("c", "cccc", page=3),
    ])
    assert out == "FINAL"
    assert len(map_calls) == 3
    assert len(reduce_calls) == 1


def test_hierarchical_reduce_keeps_each_call_within_budget():
    # Many large partials must NOT be combined in one giant reduce call (that is
    # what overflows the model context -> 400). The tree should do several
    # smaller reduces and still converge to a single summary.
    reduce_inputs = []

    def fake(system, user, max_tokens):
        if "Section 1:" in user:        # reduce call
            reduce_inputs.append(user)
            return "R"                   # each reduce output is short
        return "PPPP"                    # each map output is 4 chars

    svc = _svc(3, fake, concurrency=1)   # tiny budget forces hierarchy
    chunks = [_chunk(str(i), "xxxx", page=i) for i in range(6)]
    out = svc.summarize(chunks)
    assert out == "R"                    # converged to a single summary
    assert len(reduce_inputs) >= 2       # needed multiple reduce calls (hierarchical)


def test_chunks_summarized_in_page_order():
    seen = []

    def fake(system, user, max_tokens):
        seen.append(user)
        return "s"

    svc = _svc(3, fake)  # tiny budget => one chunk per batch, preserving order
    svc.summarize([
        _chunk("a", "AAA", page=3),
        _chunk("b", "BBB", page=1),
        _chunk("c", "CCC", page=2),
    ])
    # Map prompts should appear in page order: BBB(1), CCC(2), AAA(3).
    map_prompts = seen[:3]
    assert map_prompts[0].find("BBB") != -1
    assert map_prompts[1].find("CCC") != -1
    assert map_prompts[2].find("AAA") != -1


def test_failed_section_is_skipped_not_fatal():
    n = {"i": 0}

    def fake(system, user, max_tokens):
        n["i"] += 1
        if "Section 1:" in user:        # reduce call
            return "FINAL"
        if n["i"] == 2:                  # second map call drops its connection
            raise RuntimeError("Server disconnected")
        return "ok"

    svc = _svc(3, fake, concurrency=1)
    out = svc.summarize([_chunk("a", "AAA", 1), _chunk("b", "BBB", 2), _chunk("c", "CCC", 3)])
    # The failed section was skipped and the reduce still ran, but the result must
    # SAY it is incomplete rather than silently presenting itself as whole.
    assert out.startswith("FINAL")
    assert "1 section(s) could not be summarized" in out


def test_map_and_reduce_calls_use_configured_max_tokens():
    # Regression test for a real bug: max_tokens was hardcoded (500 for map,
    # 900 for reduce), silently truncating a section summary mid-word once
    # the model's output happened to exceed that cap. Both limits must now
    # come from settings.
    captured = {}

    def fake(system, user, max_tokens):
        if "Section 1:" in user:        # reduce call
            captured["reduce_max_tokens"] = max_tokens
            return "FINAL"
        captured["map_max_tokens"] = max_tokens
        return "P"

    # Budget 5 forces "aaaa" and "bbbb" into separate batches -> 2 map calls,
    # then a single reduce combining both partials.
    svc = _svc(5, fake, map_max_tokens=777, reduce_max_tokens=888)
    svc.summarize([_chunk("a", "aaaa", page=1), _chunk("b", "bbbb", page=2)])
    assert captured["map_max_tokens"] == 777
    assert captured["reduce_max_tokens"] == 888


def test_parallel_map_preserves_page_order_in_reduce():
    captured = {}

    def fake(system, user, max_tokens):
        if "Section 1:" in user:        # reduce call
            captured["reduce"] = user
            return "FINAL"
        tag = user.split("Section:")[1].strip()[:3]  # first 3 chars of section text
        return f"SUM[{tag}]"

    # Two chunks (out of page order) summarized in parallel; both partials fit a
    # single reduce, so its input must list them in page order: AAA(p1) < BBB(p2).
    svc = _svc(5, fake, concurrency=2)
    out = svc.summarize([_chunk("a", "BBB", 2), _chunk("b", "AAA", 1)])
    assert out == "FINAL"
    p = captured["reduce"]
    assert p.index("AAA") < p.index("BBB")
