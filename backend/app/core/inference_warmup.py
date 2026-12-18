"""Pay a cold process's first-use costs at startup instead of inside the first user request.

Measured in a fresh process (rerank, one batch, against a local server answering instantly):

    TLS context creation (CA bundle)      0.69 s each, x3 clients    ~2.1 s   (now shared: once)
    tokenizer load (tiktoken)             0.83 s
    context-window probe (HTTP)           0.67 s
    ---------------------------------------------------------------
    first call 2.3-5.1 s   /   second call 0.04 s

All of it happens BEFORE the request leaves, so it is charged to the caller's deadline: the first rerank
after every restart had a 15 s budget minus ~3-5 s, on an endpoint whose fastest possible reply is 12-18 s.

`warm_inference_path()` runs those steps once, in a background thread started by the application. It
never raises and never blocks startup; a step that fails is reported and the first user pays for it as
before.
"""
from __future__ import annotations

import time
from typing import Optional

from app.core.logger import get_logger

logger = get_logger(__name__)


def warm_inference_path(settings=None) -> dict:
    from app.core.config import get_settings

    settings = settings or get_settings()
    steps: dict[str, Optional[float]] = {}

    def timed(name: str, fn) -> None:
        started = time.perf_counter()
        try:
            fn()
            steps[name] = round((time.perf_counter() - started) * 1000, 1)
        except Exception as exc:  # noqa: BLE001
            steps[name] = None
            logger.warning("Inference warm-up step %r failed: %s", name, type(exc).__name__)

    def tokenizer() -> None:
        from app.core.tokens import count_tokens

        count_tokens("warm up the tokenizer " * 50)

    def prompts() -> None:
        import app.core.prompts  # noqa: F401
        import app.core.token_budget  # noqa: F401

    def http_clients() -> None:
        from app.core.llm_providers import shared_client

        verify = getattr(settings, "llm_tls_verify", getattr(settings, "llm_verify_ssl", True))
        for timeout in (120, 180, 60):          # the three timeouts the providers ask for
            shared_client(verify, timeout)

    def window() -> None:
        from app.core.model_context import resolve_context_window

        resolve_context_window(settings)

    timed("tokenizer", tokenizer)
    timed("prompts", prompts)
    timed("http_clients", http_clients)
    timed("context_window", window)
    total = round(sum(v for v in steps.values() if v), 1)
    return {"steps_ms": steps, "total_ms": total}
