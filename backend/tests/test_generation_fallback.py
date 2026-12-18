"""Tests for the LLM-generated low-confidence (blocked-response) message."""
from __future__ import annotations

from app.services.generation import generation_service as gen_mod
from app.services.generation.generation_service import GROUNDED_FALLBACK, GenerationService


def test_generate_fallback_returns_llm_message(monkeypatch):
    captured = {}

    def fake_chat(messages, **kw):
        captured["messages"] = messages
        return "I couldn't find a confident answer in the documents. Try rephrasing your question."

    monkeypatch.setattr(gen_mod, "chat_completion", fake_chat)
    out = GenerationService().generate_fallback("what is the refund policy?")
    assert "confident" in out
    # Safety: the question is included, but no answer/context is passed in.
    user_msg = captured["messages"][-1]["content"]
    assert "refund policy" in user_msg


def test_generate_fallback_empty_response_uses_static(monkeypatch):
    monkeypatch.setattr(gen_mod, "chat_completion", lambda messages, **kw: "   ")
    assert GenerationService().generate_fallback("q") == GROUNDED_FALLBACK


def test_generate_fallback_on_error_uses_static(monkeypatch):
    def boom(messages, **kw):
        raise RuntimeError("LLM down")

    monkeypatch.setattr(gen_mod, "chat_completion", boom)
    assert GenerationService().generate_fallback("q") == GROUNDED_FALLBACK
