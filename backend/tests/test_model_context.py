"""
Dynamic model context-window resolution.

The bug these guard against is real and was found by measurement: the platform
shipped LLM_CONTEXT_TOKENS=16385 while its endpoint answers oversized prompts
with "This model's maximum context length is 8192 tokens". Budgeting against a
window twice the real size produces 400s and silently truncated answers.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core.model_context import (
    ContextWindow,
    learn_from_error,
    registry_lookup,
    reset_cache,
    resolve_context_window,
)

#: Verbatim from the deployed endpoint — see the module docstring.
REAL_ERROR = (
    '{"error":{"message":"This model\'s maximum context length is 8192 tokens. '
    "However, you requested 50 output tokens and your prompt contains at least "
    "8143 input tokens, for a total of at least 8193 tokens. Please reduce the "
    'length of the input prompt or the number of requested output tokens.",'
    '"type":"BadRequestError","param":"input_tokens","code":400}}'
)


@pytest.fixture(autouse=True)
def _clean_cache():
    reset_cache()
    yield
    reset_cache()


def _settings(**overrides):
    base = dict(
        llm_model="google/gemma-4-E4B-it",
        llm_context_tokens=16385,
        llm_context_auto_detect=True,
        llm_provider="openai_compatible",
        llm_url="",  # no probe target: keeps these tests offline
        llm_api_key="",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


# ── Learning from the provider's own error ──────────────────────────────────

def test_learns_the_real_limit_from_the_deployments_actual_error():
    assert learn_from_error("google/gemma-4-E4B-it", REAL_ERROR) == 8192


def test_a_learned_limit_overrides_an_over_declared_config():
    """The exact production bug: config says 16385, the server says 8192."""
    settings = _settings()
    assert resolve_context_window(settings).total_tokens == 8192  # via registry (gemma)

    learn_from_error("google/gemma-4-E4B-it", REAL_ERROR)
    resolved = resolve_context_window(settings)
    assert resolved == ContextWindow(8192, "learned", "google/gemma-4-E4B-it")


def test_unrelated_400s_are_not_mistaken_for_a_window_declaration():
    assert learn_from_error("m", '{"error":{"message":"Invalid image payload"}}') is None
    assert learn_from_error("m", "you requested 50 output tokens") is None
    assert learn_from_error("m", "") is None


def test_implausible_limits_are_rejected():
    assert learn_from_error("m", "maximum context length is 12 tokens") is None
    assert learn_from_error("m", "maximum context length is 99999999999 tokens") is None


def test_comma_formatted_limits_parse():
    assert learn_from_error("m", "maximum context length is 128,000 tokens") == 128000


# ── Registry ────────────────────────────────────────────────────────────────

def test_registry_matches_the_longest_key_first():
    """"gpt-4o-mini" must not be resolved by the "gpt-4" entry."""
    assert registry_lookup("gpt-4o-mini") == 128_000
    assert registry_lookup("gpt-4") == 8_192
    assert registry_lookup("gemma-3-27b-it") == 128_000
    assert registry_lookup("google/gemma-2-9b") == 8_192


def test_unknown_model_falls_back_to_the_configured_value():
    settings = _settings(llm_model="some-private-model", llm_context_tokens=4096)
    resolved = resolve_context_window(settings)
    assert resolved.total_tokens == 4096
    assert resolved.source == "configured"


def test_the_smaller_of_registry_and_config_wins():
    """Over-declaring produces 400s; under-declaring only costs context. When
    the two disagree, take the safe side."""
    assert resolve_context_window(_settings(llm_context_tokens=16385)).total_tokens == 8192
    # ...but an operator who configured a SMALLER window keeps it.
    assert resolve_context_window(_settings(llm_context_tokens=4000)).total_tokens == 4000


def test_auto_detect_off_pins_the_configured_value():
    learn_from_error("google/gemma-4-E4B-it", REAL_ERROR)
    resolved = resolve_context_window(_settings(llm_context_auto_detect=False))
    assert resolved == ContextWindow(16385, "override", "google/gemma-4-E4B-it")


def test_resolution_does_not_leak_between_settings_objects():
    """A cache keyed only on the model name would answer one settings object's
    question with another's answer — the exact defect this cache was reworked
    to avoid."""
    assert resolve_context_window(_settings(llm_context_tokens=3000)).total_tokens == 3000
    assert resolve_context_window(_settings(llm_context_tokens=5000)).total_tokens == 5000


# ── Generation actually uses it ─────────────────────────────────────────────

def test_generation_budgets_against_the_resolved_window(monkeypatch):
    """End-to-end: the resolver's number, not the config number, is what the
    prompt is fitted to."""
    from app.core.tokens import count_message_tokens
    from app.models.schemas import AnswerStyle, RetrievedChunk
    from app.services.generation import generation_service as gs

    captured = {}

    def _fake_chat(messages, temperature, max_tokens, **kwargs):
        captured["messages"] = messages
        captured["max_tokens"] = max_tokens
        return "answer"

    monkeypatch.setattr(gs, "chat_completion", _fake_chat)

    settings = SimpleNamespace(
        llm_model="google/gemma-4-E4B-it",
        llm_context_tokens=16385,       # over-declared, as shipped
        llm_context_auto_detect=True,
        llm_provider="openai_compatible", llm_url="", llm_api_key="",
        llm_context_safety_margin=512, llm_min_output_tokens=256,
        llm_token_estimate_headroom=1.12,
        generation_temperature=0.1,
        multimodal_enabled=False, multimodal_generation_enabled=False,
        max_images_in_context=0,
    )
    learn_from_error("google/gemma-4-E4B-it", REAL_ERROR)

    chunks = [
        RetrievedChunk(
            chunk_id=f"c{i}", document_id="d", collection_id="c", page_number=1,
            text="lorem ipsum dolor sit amet " * 120, score=1.0,
        )
        for i in range(12)
    ]
    gs.GenerationService(settings=settings, asset_store=SimpleNamespace(read=lambda p: None)).generate(
        "q", chunks, answer_style=AnswerStyle.DETAILED
    )

    prompt_tokens = count_message_tokens(captured["messages"])
    assert prompt_tokens + captured["max_tokens"] <= 8192, (
        "prompt was fitted to the configured 16385, not the real 8192"
    )
