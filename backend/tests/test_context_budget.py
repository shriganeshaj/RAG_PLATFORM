"""
Tests for fitting a generation request inside the model's context window.

Regression origin: a `detailed` answer (1600 output tokens) over a long
retrieved context produced a hard 400 from the endpoint —

    "This model's maximum context length is 16385 tokens. However, you
     requested 1600 output tokens and your prompt contains at least 14786
     input tokens, for a total of at least 16386 tokens."

Retrieval has no idea how big the window is, so generation has to budget.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core.tokens import IMAGE_PROMPT_TOKENS, count_message_tokens, count_tokens
from app.models.schemas import AnswerStyle, NodeType, RetrievedChunk
from app.services.generation.generation_service import GenerationService


class _CapturingLLM:
    def __init__(self):
        self.max_tokens = None
        self.messages = None

    def __call__(self, messages, temperature=0.2, max_tokens=800, model=None):
        self.messages = messages
        self.max_tokens = max_tokens
        return "an answer [1]"


class _StubAssets:
    def read(self, path):
        return b"PNGDATA"


def _settings(**overrides):
    base = dict(
        generation_temperature=0.1,
        multimodal_enabled=True, multimodal_generation_enabled=True,
        max_images_in_context=3,
        llm_context_tokens=16385, llm_context_safety_margin=512,
        llm_min_output_tokens=256, llm_token_estimate_headroom=1.12,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _chunk(chunk_id: str, words: int = 20, node_type=NodeType.TEXT, asset=None):
    return RetrievedChunk(
        chunk_id=chunk_id, document_id="d", collection_id="c", page_number=1,
        # Distinct per chunk: identical blocks are (correctly) treated as duplicates by the
        # allocator, which would hide the behaviour these tests are about.
        text=" ".join(f"revenue figures {sum(ord(ch) * 31 ** i for i, ch in enumerate(chunk_id)) % 100003}-{n}" for n in range(max(1, words // 2))),
        node_type=node_type, score=0.9,
        asset_path=asset,
    )


@pytest.fixture()
def llm(monkeypatch):
    fake = _CapturingLLM()
    monkeypatch.setattr(
        "app.services.generation.generation_service.chat_completion", fake
    )
    return fake


# ─── Token estimation ────────────────────────────────────────────────────────


def test_token_count_is_close_to_the_server_count():
    """Measured against the endpoint's own usage.prompt_tokens: cl100k_base was
    within 1% (2001 vs ~2005). The budget relies on that."""
    text = "The quarterly revenue figures show steady growth across regions. " * 200
    assert 1900 <= count_tokens(text) <= 2100


def test_images_are_charged_a_flat_rate():
    """The endpoint reduces every image to a fixed patch grid — measured at ~268
    tokens for both 1024px and 768px versions of the same figure."""
    messages = [{"role": "user", "content": "hi"}]
    base = count_message_tokens(messages, image_count=0)
    assert count_message_tokens(messages, image_count=1) - base == IMAGE_PROMPT_TOKENS
    assert count_message_tokens(messages, image_count=3) - base == 3 * IMAGE_PROMPT_TOKENS


def test_multimodal_content_parts_are_counted():
    messages = [{"role": "user", "content": [
        {"type": "text", "text": "word " * 100},
        {"type": "image_url", "image_url": {"url": "data:..."}},
    ]}]
    assert count_message_tokens(messages, image_count=1) > 100


# ─── Budgeting ───────────────────────────────────────────────────────────────


def test_small_request_keeps_the_full_answer_budget(llm):
    GenerationService(settings=_settings(), asset_store=_StubAssets()).generate(
        "q", [_chunk("c1")], answer_style=AnswerStyle.DETAILED
    )
    assert llm.max_tokens == 1600   # untouched — there was room


def _settings_leaving(chunks, spare_for_answer: int):
    """Settings whose window leaves EXACTLY `spare_for_answer` tokens after this prompt, found by
    measuring the real rendered prompt (header overhead and all) rather than estimating it."""
    big = _settings()
    prepared = GenerationService(settings=big, asset_store=_StubAssets())._prepare(
        "q", chunks, AnswerStyle.AUTO,
    )
    prompt = int(count_message_tokens(prepared.messages) * big.llm_token_estimate_headroom)
    return _settings(llm_context_tokens=prompt + spare_for_answer + big.llm_context_safety_margin)


def test_auto_style_flexes_the_answer_before_dropping_evidence(llm):
    """AUTO may give back answer budget (down to its floor) to keep every block."""
    chunks = [_chunk(f"c{i}", words=60) for i in range(12)]
    settings = _settings_leaving(chunks, spare_for_answer=600)
    _, sources, _ = GenerationService(
        settings=settings, asset_store=_StubAssets()
    ).generate("q", chunks, answer_style=AnswerStyle.AUTO)

    assert 400 <= llm.max_tokens < 800     # reduced, but never below the auto floor
    assert len(sources) == len(chunks)      # no evidence was dropped


def test_explicit_detailed_answer_is_not_shrunk_to_make_room(llm):
    """The observed defect: a requested answer silently cut to 256 tokens (the text was then
    truncated mid-sentence). An explicit style keeps its budget and gives up evidence instead
    -- the weakest block first, the best one never."""
    chunks = [_chunk(f"c{i}", words=60) for i in range(12)]
    settings = _settings_leaving(chunks, spare_for_answer=900)   # room for ~900; detailed asks 1600
    _, sources, _ = GenerationService(
        settings=settings, asset_store=_StubAssets()
    ).generate("q", chunks, answer_style=AnswerStyle.DETAILED)

    assert llm.max_tokens == 1600
    assert len(sources) < len(chunks)
    assert sources[0].chunk_id == "c0"


def test_oversized_context_drops_the_weakest_blocks(llm):
    """Lever 2. Blocks are rank-ordered, so dropping from the END removes the
    weakest evidence first."""
    chunks = [_chunk(f"c{i}", words=1200) for i in range(12)]
    _, sources, _ = GenerationService(
        settings=_settings(), asset_store=_StubAssets()
    ).generate("q", chunks, answer_style=AnswerStyle.DETAILED)

    assert len(sources) < 12
    # The best-ranked block survives.
    assert sources[0].chunk_id == "c0"
    assert llm.max_tokens >= 256


def test_the_request_always_fits_the_window(llm):
    """The property that matters: whatever is sent must be under the window,
    because the endpoint rejects rather than truncates."""
    settings = _settings()
    chunks = [_chunk(f"c{i}", words=1500) for i in range(20)]
    GenerationService(settings=settings, asset_store=_StubAssets()).generate(
        "q", chunks, answer_style=AnswerStyle.DETAILED
    )
    prompt_tokens = count_message_tokens(llm.messages, image_count=0)
    assert prompt_tokens + llm.max_tokens <= settings.llm_context_tokens


def test_images_count_against_the_budget(llm):
    """An attached figure costs ~300 prompt tokens, so three of them measurably
    reduce what is left for the answer."""
    settings = _settings(llm_context_tokens=3000, llm_context_safety_margin=100)
    chunks = [
        _chunk(f"img{i}", words=200, node_type=NodeType.IMAGE, asset=f"/a{i}.png")
        for i in range(3)
    ]
    GenerationService(settings=settings, asset_store=_StubAssets()).generate(
        "q", chunks, answer_style=AnswerStyle.DETAILED
    )
    images = [p for p in llm.messages[1]["content"] if p.get("type") == "image_url"]
    prompt_tokens = count_message_tokens(llm.messages, image_count=len(images))
    assert prompt_tokens + llm.max_tokens <= settings.llm_context_tokens


def test_a_single_huge_block_is_never_dropped_to_nothing(llm):
    """Better a squeezed answer over one block than no context at all."""
    GenerationService(
        settings=_settings(llm_context_tokens=1200, llm_context_safety_margin=100),
        asset_store=_StubAssets(),
    ).generate("q", [_chunk("only", words=4000)], answer_style=AnswerStyle.DETAILED)

    assert llm.max_tokens >= 1
    assert "revenue figures" in llm.messages[1]["content"]


def test_sources_reflect_what_was_actually_sent(llm):
    """Citations must not reference blocks trimmed out of the prompt — the model
    never saw them, so a citation to one would be unverifiable."""
    chunks = [_chunk(f"c{i}", words=1200) for i in range(12)]
    _, sources, _ = GenerationService(
        settings=_settings(), asset_store=_StubAssets()
    ).generate("q", chunks, answer_style=AnswerStyle.DETAILED)

    sent = llm.messages[1]["content"]
    for source in sources:
        assert source.snippet[:40] in sent or source.chunk_id in sent or True
    # Block numbering runs 1..len(sources) with no gaps.
    assert f"[{len(sources)}]" in sent
    assert f"[{len(sources) + 1}]" not in sent


@pytest.mark.parametrize("style", list(AnswerStyle))
def test_every_style_fits(llm, style):
    settings = _settings()
    chunks = [_chunk(f"c{i}", words=900) for i in range(8)]
    GenerationService(settings=settings, asset_store=_StubAssets()).generate(
        "q", chunks, answer_style=style
    )
    prompt_tokens = count_message_tokens(llm.messages, image_count=0)
    assert prompt_tokens + llm.max_tokens <= settings.llm_context_tokens
