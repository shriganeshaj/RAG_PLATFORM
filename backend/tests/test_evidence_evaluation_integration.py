"""
Regression tests for Phase 2 §1: EvaluationService and GenerationService must
both read the SAME text off an EvidenceItem (via to_evaluation_text() /
to_generation_text()) when one is supplied, never independently re-deriving
context from RetrievedChunk.text/.display_text.

Each test below deliberately makes chunk.text and the EvidenceItem's content
DIFFERENT strings ("poisoned") so a silent reintroduction of direct
RetrievedChunk.text access is caught immediately — the poisoned string would
leak into a judge/generation prompt instead of the canonical one.
"""
from __future__ import annotations

from types import SimpleNamespace

from app.models.schemas import EvidenceItem, NodeType, RetrievedChunk
from app.services.evaluation import evaluation_service as eval_mod
from app.services.evaluation.evaluation_service import EvaluationService, _judge_text
from app.services.generation import generation_service as gen_mod
from app.services.generation.generation_service import GenerationService


def _poisoned_chunk_and_evidence(chunk_id="c1", eid="E1"):
    """A RetrievedChunk whose .text is a POISON string, paired with an
    EvidenceItem whose content is the CANONICAL string — the two must never
    be confused by either service."""
    chunk = RetrievedChunk(
        chunk_id=chunk_id, document_id="doc_1", collection_id="col_1", page_number=3,
        text="POISON: raw chunk text that must never reach a prompt when evidence exists",
        score=0.9,
    )
    evidence = EvidenceItem(
        evidence_id=eid, chunk_id=chunk_id, document_id="doc_1", page_number=3,
        node_type=NodeType.TEXT, content="CANONICAL: the evidence item's own text",
        source_type="text",
    )
    return chunk, evidence


def test_judge_text_prefers_evidence_item_over_chunk():
    chunk, evidence = _poisoned_chunk_and_evidence()
    assert _judge_text(evidence) == "CANONICAL: the evidence item's own text"
    assert _judge_text(chunk) == chunk.text  # bare RetrievedChunk still falls back correctly


def test_evaluate_with_evidence_never_leaks_chunk_text_into_judge_prompts(monkeypatch):
    chunk, evidence = _poisoned_chunk_and_evidence()
    captured_prompts: list[str] = []

    def fake_chat(messages, **kw):
        captured_prompts.append(messages[-1]["content"])
        prompt = messages[-1]["content"]
        if "relevance_array" in prompt:
            return '{"relevance_array": [true]}'
        if "recall_score" in prompt:
            return '{"recall_score": 0.9}'
        if "supported_claims" in prompt:
            return '{"supported_claims": 1, "total_claims": 1}'
        return '{}'

    monkeypatch.setattr(eval_mod, "chat_completion", fake_chat)
    EvaluationService().evaluate("q", [chunk], "an answer", evidence=[evidence])

    joined = "\n".join(captured_prompts)
    assert "CANONICAL" in joined
    assert "POISON" not in joined


def test_evaluate_without_evidence_falls_back_to_chunk_text(monkeypatch):
    """Backward compatibility: every pre-existing caller that never built an
    EvidenceItem set must see IDENTICAL behavior to before this change."""
    chunk, _evidence = _poisoned_chunk_and_evidence()
    captured_prompts: list[str] = []

    def fake_chat(messages, **kw):
        captured_prompts.append(messages[-1]["content"])
        return '{"relevance_array": [true]}'

    monkeypatch.setattr(eval_mod, "chat_completion", fake_chat)
    EvaluationService()._evaluate_ranking("q", [chunk])
    assert "POISON" in "\n".join(captured_prompts)


def test_generation_block_body_prefers_evidence_item_over_chunk_display_text(monkeypatch):
    """Same poison test, on the generation side: when evidence is supplied,
    the rendered context block must come from EvidenceItem.to_generation_text(),
    not chunk.display_text — even though EvidenceAssembler normally sets them
    equal, generation must not independently re-derive the value."""
    chunk, evidence = _poisoned_chunk_and_evidence()
    llm = SimpleNamespace(system=None, user=None)

    def fake_chat(messages, **kw):
        llm.system = messages[0]["content"]
        llm.user = messages[1]["content"]
        return "answer"

    monkeypatch.setattr(gen_mod, "chat_completion", fake_chat)
    settings = SimpleNamespace(
        multimodal_enabled=True, multimodal_generation_enabled=True, max_images_in_context=2,
        llm_context_tokens=16385, llm_context_safety_margin=512, llm_min_output_tokens=256,
        llm_token_estimate_headroom=1.0, generation_temperature=0.1,
        generation_prompt_version="v2", entity_extraction_enabled=False,
    )
    GenerationService(settings=settings).generate("q", [chunk], evidence=[evidence])
    assert "CANONICAL" in llm.user
    assert "POISON" not in llm.user


def test_evidence_item_serialization_methods_are_the_single_source():
    """to_generation_text() and to_evaluation_text() must return identical
    text for a plain TEXT item — the spec's requirement that generation and
    evaluation see the SAME representation is only meaningful if these two
    methods don't quietly diverge for the common case."""
    item = EvidenceItem(
        evidence_id="E1", chunk_id="c1", document_id="doc_1", page_number=1,
        node_type=NodeType.TEXT, content="shared text", source_type="text",
    )
    assert item.to_generation_text() == item.to_evaluation_text() == "shared text"


def test_evidence_item_table_serialization_prefers_markdown_in_both_methods():
    item = EvidenceItem(
        evidence_id="E1", chunk_id="c1", document_id="doc_1", page_number=1,
        node_type=NodeType.TABLE, content="indexed table blob (search-oriented)",
        source_type="table", table_markdown="| a | b |\n|---|---|\n| 1 | 2 |",
    )
    assert item.to_generation_text() == "| a | b |\n|---|---|\n| 1 | 2 |"
    assert item.to_evaluation_text() == item.to_generation_text()
