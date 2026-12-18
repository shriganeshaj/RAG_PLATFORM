"""
Evidence compression (§19).

The two invariants are what make compression safe to put in front of a grounded,
citation-verified generator, so most of this file asserts them rather than
asserting a compression ratio:

  1. an evidence ITEM is never removed, reordered, or re-identified;
  2. tables, figures and short items are passed through untouched.

Plus the property that makes the output auditable: every span the extractive
compressor keeps is a VERBATIM substring of the source, and a gap between two
kept spans is marked, so the output never implies a false adjacency.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core.tokens import count_tokens
from app.models.schemas import EvidenceItem, NodeType
from app.services.compression.compression_service import (
    ELISION_MARKER,
    CompressionService,
    ExtractiveCompressor,
    HeadroomCompressor,
    _SENTENCE,
)

# Realistic shape: a few load-bearing sentences buried in connective prose.
FACTS = [
    "Artificial Intelligence was coined as a term by John McCarthy in 1956.",
    "The expert system MYCIN diagnosed bacterial infections of the blood.",
    "Unit I covers breadth-first search and depth-first search.",
]
FILLER = (
    "This passage continues at some length without introducing any new fact. "
    "It restates context, offers transitions, and generally pads the material. "
)


def _long_text() -> str:
    parts = []
    for fact in FACTS:
        parts.append(fact)
        parts.append(FILLER)
        parts.append(FILLER)
    return "\n\n".join(parts)


def _distinct_text(i: int) -> str:
    """The long text with every third word made specific to item `i`, so no two items are
    near-duplicates (the allocator rightly drops those first, which would hide what a test about
    compression-before-dropping is checking)."""
    return " ".join(f"{w}{i}" if n % 3 == 0 else w for n, w in enumerate(_long_text().split(" ")))


def _item(evidence_id="E1", content=None, node_type=NodeType.TEXT, **kwargs) -> EvidenceItem:
    return EvidenceItem(
        evidence_id=evidence_id, chunk_id=f"chunk_{evidence_id}", document_id="doc_1",
        page_number=1, node_type=node_type, content=content if content is not None else _long_text(),
        **kwargs,
    )


def _settings(**overrides):
    base = dict(
        evidence_compression_enabled=True, compression_provider="extractive",
        compression_min_item_tokens=50, compression_target_tokens=60,
        compression_mode="always",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _service(**overrides) -> CompressionService:
    return CompressionService(settings=_settings(**overrides), compressor=ExtractiveCompressor())


# ── Invariant 1: items are never removed ────────────────────────────────────

def test_item_count_order_and_ids_are_preserved():
    """Removing an item is retrieval's job, not compression's — and an
    evidence_id that vanished after the answer plan was built would break
    citation alignment."""
    items = [_item(f"E{i}") for i in range(1, 6)]
    out, stats = _service().compress_evidence("McCarthy 1956", items)
    assert len(out) == len(items)
    assert [i.evidence_id for i in out] == [i.evidence_id for i in items]
    assert [i.chunk_id for i in out] == [i.chunk_id for i in items]
    assert stats.items_in == 5


def test_compression_actually_reduces_tokens():
    items = [_item()]
    out, stats = _service().compress_evidence("Who coined Artificial Intelligence?", items)
    assert stats.items_compressed == 1
    assert stats.tokens_after < stats.tokens_before
    assert 0.0 < stats.ratio < 1.0
    assert count_tokens(out[0].content) < count_tokens(items[0].content)


def test_compressed_items_are_flagged_with_their_original_size():
    out, _ = _service().compress_evidence("McCarthy", [_item()])
    assert out[0].compressed is True
    assert out[0].original_token_count == count_tokens(_long_text())


# ── Invariant 2: structure and short items pass through ─────────────────────

def test_tables_are_never_compressed():
    """A table's value is in its structure; dropping rows to save tokens would
    destroy exactly what makes it answerable."""
    item = _item(node_type=NodeType.TABLE, table_markdown="| a | b |\n|---|---|\n| 1 | 2 |")
    out, stats = _service().compress_evidence("q", [item])
    assert out[0].content == item.content
    assert out[0].compressed is False
    assert stats.items_skipped == 1


def test_figure_descriptions_are_never_compressed():
    """A vision description is already a compression of something else."""
    item = _item(node_type=NodeType.IMAGE)
    out, stats = _service().compress_evidence("q", [item])
    assert out[0].content == item.content
    assert stats.items_skipped == 1


def test_short_items_are_left_alone():
    item = _item(content="A single short sentence that carries one fact.")
    out, stats = _service().compress_evidence("fact", [item])
    assert out[0].content == item.content
    assert stats.items_skipped == 1


def test_disabled_service_is_a_pass_through():
    items = [_item()]
    out, stats = _service(evidence_compression_enabled=False).compress_evidence("q", items)
    assert out is items
    assert stats.items_compressed == 0
    assert stats.provider == "none"


# ── The verbatim / elision property ─────────────────────────────────────────

def test_every_kept_span_is_verbatim():
    """An abstractive summary cannot be checked against its source; this must be
    extraction, so each kept span has to appear in the original byte for byte."""
    original = _long_text()
    out, _ = _service().compress_evidence("Who coined Artificial Intelligence?", [_item()])
    for span in (s.strip() for s in _SENTENCE.split(out[0].content) if s.strip()):
        if span == ELISION_MARKER:
            continue
        assert span in original, f"non-verbatim span: {span!r}"


def test_a_gap_between_kept_spans_is_marked():
    """Joining non-adjacent passages with a plain space made them read as one
    continuous statement — a false adjacency in a system built on citation.

    The query deliberately matches the FIRST and LAST facts, which sit at
    opposite ends of the passage, so a gap necessarily exists between the spans
    that survive.
    """
    out, _ = _service(compression_target_tokens=45).compress_evidence(
        "McCarthy 1956 and breadth-first search", [_item()]
    )
    assert ELISION_MARKER in out[0].content


def test_repeated_boilerplate_is_kept_only_once():
    """Headers, footers and standing disclaimers repeat verbatim in real
    documents; spending budget on the second copy buys nothing."""
    out, _ = _service(compression_target_tokens=120).compress_evidence(
        "Who coined Artificial Intelligence?", [_item()]
    )
    spans = [
        s.strip() for s in _SENTENCE.split(out[0].content)
        if s.strip() and s.strip() != ELISION_MARKER
    ]
    assert len(spans) == len(set(spans)), f"duplicate span kept: {spans}"


def test_a_named_entity_outranks_pure_filler():
    """A sentence matching none of the query's terms used to score 0 whether it
    named a system or was padding, so the tiebreak kept whichever padding sat
    next to the best hit."""
    from app.services.compression.compression_service import _proper_noun_count

    assert _proper_noun_count("The expert system MYCIN diagnosed infections.") >= 1
    assert _proper_noun_count("This passage continues at some length.") == 0


def test_no_marker_when_nothing_was_elided():
    text = "\n\n".join(FACTS * 2)
    out, _ = _service(compression_target_tokens=10_000).compress_evidence("search", [_item(content=text)])
    # Everything fit, so nothing was removed and no gap exists to mark.
    assert ELISION_MARKER not in out[0].content


def test_the_query_relevant_sentence_survives():
    out, _ = _service().compress_evidence("Who coined Artificial Intelligence in 1956?", [_item()])
    assert "McCarthy" in out[0].content and "1956" in out[0].content


def test_compression_is_deterministic():
    """A regression test can only assert on it if it is."""
    first, _ = _service().compress_evidence("McCarthy 1956", [_item()])
    second, _ = _service().compress_evidence("McCarthy 1956", [_item()])
    assert first[0].content == second[0].content


def test_a_single_sentence_item_is_returned_unchanged():
    compressor = ExtractiveCompressor()
    text = "One sentence only, with no boundary to split on"
    assert compressor.compress("q", text, 5) == text


# ── Budget sharing ──────────────────────────────────────────────────────────

def test_an_explicit_budget_is_shared_across_eligible_items():
    items = [_item(f"E{i}") for i in range(1, 5)]
    out, stats = _service().compress_evidence("McCarthy", items, token_budget=400)
    assert stats.tokens_after <= 400 * 1.5, stats.as_dict()
    assert stats.items_compressed == 4


def test_a_failed_compression_keeps_the_original():
    """Compression must never be able to empty or inflate an item."""
    class _Broken:
        name = "broken"

        def compress(self, query, text, target_tokens):
            return ""

    service = CompressionService(settings=_settings(), compressor=_Broken())
    items = [_item()]
    out, stats = service.compress_evidence("q", items)
    assert out[0].content == items[0].content
    assert stats.items_skipped == 1


def test_a_raising_compressor_never_fails_the_request():
    class _Exploding:
        name = "exploding"

        def compress(self, query, text, target_tokens):
            raise RuntimeError("compressor is down")

    service = CompressionService(settings=_settings(), compressor=_Exploding())
    out, stats = service.compress_evidence("q", [_item()])
    assert out[0].content == _long_text()
    assert "compress_error" in stats.fallbacks


# ── Provider selection ──────────────────────────────────────────────────────

def test_headroom_absent_falls_back_to_extractive_without_failing():
    """An optional dependency that is not installed must degrade, not raise."""
    if HeadroomCompressor.available():
        pytest.skip("headroom is installed in this environment")
    service = CompressionService(settings=_settings(compression_provider="headroom"))
    compressor = service.compressor
    assert compressor.name == "extractive"
    _, stats = service.compress_evidence("q", [_item()])
    assert "headroom_not_installed" in stats.fallbacks


def test_an_unknown_provider_is_rejected_at_config_load():
    from pydantic import ValidationError

    from app.core.config import Settings

    with pytest.raises(ValidationError):
        Settings(compression_provider="magic")


def test_an_unknown_mode_is_rejected_at_config_load():
    from pydantic import ValidationError

    from app.core.config import Settings

    with pytest.raises(ValidationError):
        Settings(compression_mode="whenever")


# ── Position in the pipeline (§19) ──────────────────────────────────────────

def test_on_demand_mode_does_not_compress_a_request_that_already_fits():
    """Compression is a cheaper alternative to DROPPING evidence, so by default
    it should cost nothing when there is room to spare."""
    from app.models.schemas import AnswerStyle, RetrievedChunk
    from app.services.generation.generation_service import GenerationService

    captured = {}

    def _fake_chat(messages, temperature, max_tokens, **kwargs):
        captured["messages"] = messages
        return "answer"

    import app.services.generation.generation_service as module

    original = module.chat_completion
    module.chat_completion = _fake_chat
    try:
        settings = SimpleNamespace(
            llm_model="gpt-4o", llm_context_tokens=128_000, llm_context_auto_detect=False,
            llm_context_safety_margin=512, llm_min_output_tokens=256,
            llm_token_estimate_headroom=1.12, generation_temperature=0.1,
            multimodal_enabled=False, multimodal_generation_enabled=False,
            max_images_in_context=0,
            evidence_compression_enabled=True, compression_provider="extractive",
            compression_min_item_tokens=50, compression_target_tokens=60,
            compression_mode="on_demand",
        )
        chunks = [
            RetrievedChunk(
                chunk_id=f"chunk_E{i}", document_id="doc_1", collection_id="c",
                page_number=1, text=_long_text(), score=1.0,
            )
            for i in range(1, 3)
        ]
        evidence = [_item(f"E{i}") for i in range(1, 3)]
        service = GenerationService(
            settings=settings, asset_store=SimpleNamespace(read=lambda p: None)
        )
        service.generate("q", chunks, answer_style=AnswerStyle.BRIEF, evidence=evidence)
        assert service.last_compression is None, "nothing should be compressed with room to spare"
    finally:
        module.chat_completion = original


def test_compression_runs_before_evidence_is_dropped():
    """§19 ordering: shortening a source beats losing it, so compression has to
    be tried before the drop loop."""
    from app.models.schemas import AnswerStyle, RetrievedChunk
    from app.services.generation.generation_service import GenerationService

    import app.services.generation.generation_service as module

    original = module.chat_completion
    module.chat_completion = lambda messages, temperature, max_tokens, **kw: "answer"
    try:
        settings = SimpleNamespace(
            llm_model="gpt-4o", llm_context_tokens=2900, llm_context_auto_detect=False,
            llm_context_safety_margin=100, llm_min_output_tokens=256,
            llm_token_estimate_headroom=1.12, generation_temperature=0.1,
            multimodal_enabled=False, multimodal_generation_enabled=False,
            max_images_in_context=0,
            evidence_compression_enabled=True, compression_provider="extractive",
            compression_min_item_tokens=50, compression_target_tokens=60,
            compression_mode="on_demand",
        )
        chunks = [
            RetrievedChunk(
                chunk_id=f"chunk_E{i}", document_id="doc_1", collection_id="c",
                page_number=1, text=_distinct_text(i), score=1.0,
            )
            for i in range(1, 6)
        ]
        evidence = [_item(f"E{i}", content=_distinct_text(i)) for i in range(1, 6)]
        service = GenerationService(
            settings=settings, asset_store=SimpleNamespace(read=lambda p: None)
        )
        _, sources, _ = service.generate(
            "Who coined Artificial Intelligence?", chunks,
            answer_style=AnswerStyle.DETAILED, evidence=evidence,
        )
        assert service.last_compression is not None, "compression should have engaged"
        assert service.last_compression.items_compressed > 0
        # Compression reclaimed room, so fewer sources were dropped than the
        # uncompressed prompt would have forced.
        assert len(sources) == 5, f"evidence was dropped anyway: {len(sources)}"
    finally:
        module.chat_completion = original
