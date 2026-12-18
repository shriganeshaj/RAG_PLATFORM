"""Tests for EvidenceAssembler (app.services.evidence.evidence_assembler)."""
from __future__ import annotations

from types import SimpleNamespace

from app.services.evidence.evidence_assembler import EvidenceAssembler
from tests.conftest import make_chunk


def _settings(**overrides):
    base = dict(evidence_max_items=8, evidence_compression_enabled=False, entity_extraction_enabled=False)
    base.update(overrides)
    return SimpleNamespace(**base)


def test_assemble_empty_returns_empty():
    assert EvidenceAssembler(settings=_settings()).assemble([]) == []


def test_assemble_assigns_sequential_evidence_ids():
    chunks = [make_chunk("c1", 0.9), make_chunk("c2", 0.8), make_chunk("c3", 0.7)]
    evidence = EvidenceAssembler(settings=_settings()).assemble(chunks)
    assert [e.evidence_id for e in evidence] == ["E1", "E2", "E3"]
    assert [e.chunk_id for e in evidence] == ["c1", "c2", "c3"]


def test_assemble_content_mirrors_display_text():
    chunk = make_chunk("c1", 0.9, text="hello world")
    evidence = EvidenceAssembler(settings=_settings()).assemble([chunk])
    assert evidence[0].content == "hello world"
    assert evidence[0].to_generation_text() == "hello world"
    assert evidence[0].to_evaluation_text() == "hello world"


def test_assemble_caps_to_evidence_max_items():
    chunks = [make_chunk(f"c{i}", 1.0 - i * 0.01) for i in range(10)]
    evidence = EvidenceAssembler(settings=_settings(evidence_max_items=4)).assemble(chunks)
    assert len(evidence) == 4
    assert [e.chunk_id for e in evidence] == ["c0", "c1", "c2", "c3"]


def test_assemble_dedupes_repeated_chunk_id():
    chunks = [make_chunk("c1", 0.9), make_chunk("c1", 0.9)]
    evidence = EvidenceAssembler(settings=_settings()).assemble(chunks)
    assert len(evidence) == 1


def test_assemble_links_graph_parent_to_evidence_id():
    parent = make_chunk("p1", 0.9)
    child = make_chunk("child1", 0.4)
    child.retrieved_via = "graph"
    child.graph_parent_id = "p1"
    child.graph_rel_type = "caption_of"

    evidence = EvidenceAssembler(settings=_settings()).assemble([parent, child])
    parent_ev, child_ev = evidence[0], evidence[1]
    assert child_ev.parent_evidence_id == parent_ev.evidence_id
    assert child_ev.evidence_id in parent_ev.related_evidence_ids
    assert parent_ev.evidence_id in child_ev.related_evidence_ids
    assert child_ev.retrieval_method == "graph"


def test_assemble_compression_collapses_near_duplicate_content():
    a = make_chunk("c1", 0.9, text="Revenue grew to 120 crore.")
    b = make_chunk("c2", 0.8, text="revenue   grew to 120 crore.")  # same, normalized
    evidence = EvidenceAssembler(settings=_settings(evidence_compression_enabled=True)).assemble([a, b])
    assert len(evidence) == 1
    assert evidence[0].chunk_id == "c1"  # keeps the higher-ranked occurrence


def test_assemble_compression_off_keeps_near_duplicates():
    a = make_chunk("c1", 0.9, text="Revenue grew to 120 crore.")
    b = make_chunk("c2", 0.8, text="revenue   grew to 120 crore.")
    evidence = EvidenceAssembler(settings=_settings(evidence_compression_enabled=False)).assemble([a, b])
    assert len(evidence) == 2


def test_assemble_never_touches_metadata_store_when_entities_disabled():
    class ExplodingStore:
        def get_entities_for_nodes(self, ids):  # pragma: no cover
            raise AssertionError("should never be called")

    evidence = EvidenceAssembler(
        settings=_settings(entity_extraction_enabled=False), metadata_store=ExplodingStore(),
    ).assemble([make_chunk("c1", 0.9)])
    assert evidence[0].entities == []
