"""
Tests for GenerationService's grounded-synthesis extensions: evidence_id
block labels, the answer-plan addendum, prompt versioning, and
SourceAttribution.evidence_id — layered on top of the existing generation
tests (test_two_phase_and_styles.py, test_multimodal.py), which already
cover the base prompt/context-fitting behavior this must not have changed.
"""
from __future__ import annotations

from types import SimpleNamespace

from app.core.prompts import GENERATION_SYSTEM_PROMPT_V1, GENERATION_SYSTEM_PROMPT_V2
from app.models.schemas import AnswerPlan, EvidenceItem, NodeType, RetrievedChunk, TaskType
from app.services.generation.generation_service import GenerationService


class _FakeLLM:
    def __init__(self, answer="answer text"):
        self.answer = answer
        self.system = None
        self.user = None

    def chat_completion(self, messages, **kw):
        self.system = messages[0]["content"]
        self.user = messages[1]["content"]
        return self.answer


def _settings(**overrides):
    base = dict(
        multimodal_enabled=True, multimodal_generation_enabled=True, max_images_in_context=2,
        llm_context_tokens=16385, llm_context_safety_margin=512, llm_min_output_tokens=256,
        llm_token_estimate_headroom=1.0, generation_temperature=0.1,
        generation_prompt_version="v2", entity_extraction_enabled=False,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _chunk(chunk_id="c1", text="Revenue was 100 crore.") -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id, document_id="doc_1", collection_id="col_1", page_number=1,
        text=text, score=0.9,
    )


def _evidence_for(chunks: list[RetrievedChunk]) -> list[EvidenceItem]:
    return [
        EvidenceItem(
            evidence_id=f"E{i}", chunk_id=c.chunk_id, document_id=c.document_id,
            page_number=c.page_number, node_type=c.node_type, content=c.text, source_type="text",
        )
        for i, c in enumerate(chunks, start=1)
    ]


def _wire(monkeypatch, answer="answer text"):
    llm = _FakeLLM(answer)
    monkeypatch.setattr("app.services.generation.generation_service.chat_completion", llm.chat_completion)
    return llm


def test_without_evidence_uses_positional_citation_labels(monkeypatch):
    llm = _wire(monkeypatch)
    chunks = [_chunk("c1"), _chunk("c2")]
    GenerationService(settings=_settings()).generate("q", chunks)
    assert "[1] type=text" in llm.user
    assert "[2] type=text" in llm.user


def test_with_evidence_uses_evidence_id_citation_labels(monkeypatch):
    llm = _wire(monkeypatch)
    chunks = [_chunk("c1"), _chunk("c2")]
    evidence = _evidence_for(chunks)
    GenerationService(settings=_settings()).generate("q", chunks, evidence=evidence)
    assert "[E1] type=text" in llm.user
    assert "[E2] type=text" in llm.user
    assert "[1] type=text" not in llm.user


def test_source_attribution_gets_evidence_id_when_evidence_given(monkeypatch):
    _wire(monkeypatch)
    chunks = [_chunk("c1")]
    evidence = _evidence_for(chunks)
    _, sources, _ = GenerationService(settings=_settings()).generate("q", chunks, evidence=evidence)
    assert sources[0].evidence_id == "E1"


def test_source_attribution_evidence_id_none_without_evidence(monkeypatch):
    _wire(monkeypatch)
    chunks = [_chunk("c1")]
    _, sources, _ = GenerationService(settings=_settings()).generate("q", chunks)
    assert sources[0].evidence_id is None


def test_mismatched_evidence_length_is_ignored_not_fatal(monkeypatch):
    """A caller bug (evidence list not matching chunks) must degrade to the
    plain positional-label path, never crash generation."""
    llm = _wire(monkeypatch)
    chunks = [_chunk("c1"), _chunk("c2")]
    evidence = _evidence_for([chunks[0]])  # only one evidence item for two chunks
    answer, sources, _ = GenerationService(settings=_settings()).generate("q", chunks, evidence=evidence)
    assert "[1] type=text" in llm.user
    assert sources[0].evidence_id is None


def test_answer_plan_addendum_included_when_plan_given(monkeypatch):
    llm = _wire(monkeypatch)
    chunks = [_chunk("c1")]
    plan = AnswerPlan(task_type=TaskType.COMPARISON, required_operations=["extract", "compare"], answer_structure=["direct_answer", "comparison"])
    GenerationService(settings=_settings()).generate("q", chunks, answer_plan=plan)
    assert "ANSWER PLAN" in llm.system
    assert "comparison" in llm.system
    assert "extract, compare" in llm.system


def test_no_answer_plan_addendum_when_plan_not_given(monkeypatch):
    llm = _wire(monkeypatch)
    GenerationService(settings=_settings()).generate("q", [_chunk("c1")])
    assert "ANSWER PLAN" not in llm.system


def test_generation_prompt_v2_is_default_and_allows_synthesis_language(monkeypatch):
    llm = _wire(monkeypatch)
    GenerationService(settings=_settings(generation_prompt_version="v2")).generate("q", [_chunk("c1")])
    assert "You MAY paraphrase and summarize evidence" in llm.system
    assert GENERATION_SYSTEM_PROMPT_V2.split("\n")[0] in llm.system


def test_generation_prompt_v1_selectable_for_rollback(monkeypatch):
    llm = _wire(monkeypatch)
    GenerationService(settings=_settings(generation_prompt_version="v1")).generate("q", [_chunk("c1")])
    assert "Do NOT infer, assume, guess, calculate, or extrapolate" in llm.system
    assert GENERATION_SYSTEM_PROMPT_V1.split("\n")[0] in llm.system


def test_unknown_prompt_version_falls_back_to_v2(monkeypatch):
    llm = _wire(monkeypatch)
    GenerationService(settings=_settings(generation_prompt_version="v99-typo")).generate("q", [_chunk("c1")])
    assert "You MAY paraphrase and summarize evidence" in llm.system


def test_v2_prompt_allows_calculation_language():
    """The removed 'Do NOT infer, assume, guess, calculate' restriction is
    gone from v2, and deterministic calculation is explicitly permitted."""
    assert "Do NOT infer, assume, guess, calculate" not in GENERATION_SYSTEM_PROMPT_V2
    assert "deterministic calculation" in GENERATION_SYSTEM_PROMPT_V2
    assert "I don't know based on the available information." in GENERATION_SYSTEM_PROMPT_V2
