"""Pre-inference validation of the complete serialized prompt (token_budget.preflight)."""
from types import SimpleNamespace

import pytest

from app.core import llm_client, model_context
from app.core.token_budget import GLOBAL_STATS, BudgetStats, OverBudgetError, preflight


@pytest.fixture(autouse=True)
def _fresh_stats(monkeypatch):
    stats = BudgetStats()
    monkeypatch.setattr("app.core.token_budget.GLOBAL_STATS", stats)
    model_context.reset_cache()
    yield stats
    model_context.reset_cache()


def _settings(mode="warn", window=1000, margin=100, **kw):
    return SimpleNamespace(
        llm_budget_guard=mode, llm_context_tokens=window, llm_guard_margin_tokens=margin,
        llm_context_auto_detect=False, llm_model="m", llm_max_retries=0, llm_retry_backoff=0.0, **kw,
    )


def _msgs(words: int):
    return [{"role": "system", "content": "be brief"}, {"role": "user", "content": "word " * words}]


def test_a_prompt_that_fits_passes_in_every_mode(_fresh_stats):
    for mode in ("warn", "enforce"):
        assert preflight(_settings(mode), _msgs(50), max_tokens=100) > 0
    assert _fresh_stats.over_budget == 0 and _fresh_stats.calls == 2


def test_off_does_nothing_at_all(_fresh_stats):
    assert preflight(_settings("off"), _msgs(5000), max_tokens=100) == 0
    assert _fresh_stats.calls == 0


def test_warn_mode_records_and_sends_anyway(_fresh_stats):
    n = preflight(_settings("warn"), _msgs(2000), max_tokens=100)    # ~2000 tokens in a 1000 window
    assert n > 1000
    assert _fresh_stats.over_budget == 1 and _fresh_stats.rejected == 0


def test_enforce_mode_refuses_instead_of_sending(_fresh_stats):
    with pytest.raises(OverBudgetError) as ei:
        preflight(_settings("enforce"), _msgs(2000), max_tokens=100)
    assert ei.value.window == 1000
    assert _fresh_stats.rejected == 1 and _fresh_stats.over_budget == 1


def test_the_output_reservation_and_the_margin_both_count():
    s = _settings("enforce", window=1000, margin=100)
    # ~300 prompt tokens: fits with a 100-token reservation, not with a 700 one.
    preflight(s, _msgs(280), max_tokens=100)
    with pytest.raises(OverBudgetError):
        preflight(s, _msgs(280), max_tokens=700)
    # And the margin matters at the boundary: same prompt, tighter margin passes.
    boundary_prompt = preflight(_settings("warn"), _msgs(280), max_tokens=0)
    tight = _settings("enforce", window=boundary_prompt + 50, margin=0)
    preflight(tight, _msgs(280), max_tokens=50)
    with pytest.raises(OverBudgetError):
        preflight(_settings("enforce", window=boundary_prompt + 50, margin=10), _msgs(280), max_tokens=50)


def test_attached_images_are_part_of_the_prompt():
    with_image = [{"role": "user", "content": [
        {"type": "text", "text": "what is this?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
    ]}]
    plain = [{"role": "user", "content": "what is this?"}]
    s = _settings("warn")
    assert preflight(s, with_image, 10) - preflight(s, plain, 10) >= 250   # ~300 per image


def test_near_limit_and_peak_utilisation_are_tracked(_fresh_stats):
    preflight(_settings("warn"), _msgs(50), max_tokens=10)                 # far from the limit
    preflight(_settings("warn", window=350), _msgs(300), max_tokens=10)    # >90% of a 350 window
    snap = _fresh_stats.snapshot()
    assert snap["near_limit"] >= 1 and snap["calls"] == 2
    assert snap["peak_utilization"] is not None and snap["peak_utilization"] > 0.9


def test_provider_reported_context_overflows_are_counted(_fresh_stats):
    from app.core.llm_providers import _learn_context_limit

    _learn_context_limit("m", "This model's maximum context length is 8192 tokens, however you requested 9000")
    assert _fresh_stats.overflow_errors == 1
    _learn_context_limit("m", "invalid image format")                      # not about context
    assert _fresh_stats.overflow_errors == 1


def test_checking_the_window_never_starts_a_network_probe(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("preflight must not probe the provider")

    monkeypatch.setattr(model_context, "probe_provider", boom)
    s = SimpleNamespace(llm_budget_guard="warn", llm_context_tokens=8192, llm_model="m",
                        llm_url="http://127.0.0.1:9", llm_context_auto_detect=True)
    assert preflight(s, _msgs(10), 100) > 0
    assert model_context.peek_context_window(s).total_tokens == 8192


def test_a_limit_the_server_stated_is_honoured_by_the_check(monkeypatch):
    model_context.learn_from_error("m", "maximum context length is 2048 tokens")
    s = SimpleNamespace(llm_budget_guard="enforce", llm_context_tokens=8192, llm_model="m",
                        llm_guard_margin_tokens=0, llm_context_auto_detect=True)
    with pytest.raises(OverBudgetError) as ei:
        preflight(s, _msgs(2500), 10)
    assert ei.value.window == 2048


def test_chat_completion_refuses_before_any_network_call_in_enforce_mode(monkeypatch):
    called = []

    class _Provider:
        def chat(self, *a, **k):
            called.append(1)
            return "ok"

    s = _settings("enforce")
    monkeypatch.setattr(llm_client, "get_settings", lambda: s)
    monkeypatch.setattr(llm_client, "_get_chat_provider", lambda settings: _Provider())
    with pytest.raises(OverBudgetError):
        llm_client.chat_completion(_msgs(3000), max_tokens=100)
    assert called == []                                                     # nothing was sent
    assert llm_client.chat_completion(_msgs(20), max_tokens=100) == "ok"    # a fitting prompt still goes
    assert called == [1]
