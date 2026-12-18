"""First-use costs of the model-call path: shared TLS contexts, no lock deadlock, and the warm-up step."""
from __future__ import annotations

import threading
import time

import pytest

from app.core import llm_providers


@pytest.fixture()
def clean_clients(monkeypatch):
    monkeypatch.setattr(llm_providers, "_CLIENTS", {})
    monkeypatch.setattr(llm_providers, "_SSL_CONTEXTS", {})
    yield


def _within(seconds, fn):
    box = {}

    def run():
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(seconds)
    assert not t.is_alive(), f"hung for more than {seconds}s (deadlock)"
    if "error" in box:
        raise box["error"]
    return box["value"]


@pytest.mark.parametrize("verify", [True, False])
def test_the_first_client_for_any_verify_value_is_created_without_deadlocking(clean_clients, verify):
    """Regression: shared_client held _CLIENTS_LOCK while ssl_context_for took the same non-reentrant lock,
    so the first client for a `verify` value not already cached hung the process forever. It was masked
    whenever an earlier call (e.g. the context-window probe) had cached verify=True."""
    client = _within(20, lambda: llm_providers.shared_client(verify, 60))
    assert client is _within(5, lambda: llm_providers.shared_client(verify, 60)), "second call reuses it"


def test_concurrent_first_use_across_timeouts_and_verify_values_never_hangs(clean_clients):
    combos = [(True, 120), (True, 180), (False, 60), (False, 120), (True, 60)]
    errors = []

    def go(c):
        try:
            llm_providers.shared_client(*c)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=go, args=(c,), daemon=True) for c in combos * 4]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert not any(t.is_alive() for t in threads), "deadlock under concurrent first use"
    assert not errors


def test_clients_with_different_timeouts_share_one_tls_context(clean_clients):
    a = llm_providers.shared_client(True, 120)
    b = llm_providers.shared_client(True, 180)
    assert a is not b
    assert llm_providers.ssl_context_for(True) is llm_providers.ssl_context_for(True)
    assert len(llm_providers._SSL_CONTEXTS) == 1, "one context per verify setting, not one per client"


def test_warmup_reports_every_step_and_never_raises():
    from app.core.inference_warmup import warm_inference_path

    out = warm_inference_path()
    assert set(out["steps_ms"]) == {"tokenizer", "prompts", "http_clients", "context_window"}
    assert out["steps_ms"]["tokenizer"] is not None and out["steps_ms"]["http_clients"] is not None
