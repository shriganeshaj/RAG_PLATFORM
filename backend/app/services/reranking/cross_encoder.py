"""
Local cross-encoder scorer for the reranker (RERANK_BACKEND=cross_encoder).

The listwise LLM reranker puts every candidate into one prompt, so its cost is
one full LLM round-trip that grows with candidate text (measured ~5-7 s for 20
candidates, and the prompt can exceed the 8K window). A cross-encoder scores
each (query, passage) pair independently in one batched forward pass on the API
host, with no network hop and no output tokens to generate.

It plugs into LLMReranker as its `score_fn`, so the timeout, cache, overflow,
held-out attached nodes, min-score filter and fallback behaviour are unchanged.

The model is loaded once per process (thread-safe, lazily or via `warm_up()`)
and kept in memory; loading per request would cost seconds every time.
Scores are sigmoid(logit) in 0-1, the convention BGE rerankers are trained for.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Optional

from app.core.llm_governor import (
    LLMCancelled,
    LLMDeadlineExceeded,
    LLMOverloaded,
    deadline_expired,
    is_cancelled,
    remaining_seconds,
)
from app.core.logger import get_logger
from app.models.schemas import RetrievedChunk

logger = get_logger(__name__)


def _check_budget(what: str) -> None:
    """A local forward pass cannot be interrupted mid-batch, so cancellation is cooperative: the
    deadline / cancel token is checked BETWEEN batches. Without this an abandoned rerank kept the CPU
    busy to the end of the pool, starving the next request's rerank."""
    if is_cancelled():
        raise LLMCancelled(f"{what}: cancelled")
    if deadline_expired():
        raise LLMDeadlineExceeded(f"{what}: deadline passed")


#: Bounds CPU-bound scoring so concurrent requests queue (briefly) instead of oversubscribing the cores.
_SCORE_GATE: Optional[threading.BoundedSemaphore] = None
_SCORE_GATE_SIZE = 0
_SCORE_GATE_LOCK = threading.Lock()


def _gate(size: int) -> threading.BoundedSemaphore:
    global _SCORE_GATE, _SCORE_GATE_SIZE
    size = max(1, int(size))
    with _SCORE_GATE_LOCK:
        if _SCORE_GATE is None or _SCORE_GATE_SIZE != size:
            _SCORE_GATE, _SCORE_GATE_SIZE = threading.BoundedSemaphore(size), size
        return _SCORE_GATE


class _gated:
    """`with _gated(n):` waits for a scoring slot, bounded by the caller's deadline."""

    def __init__(self, size: int):
        self._sem = _gate(size)
        self._held = False

    def __enter__(self):
        while not self._held:
            _check_budget("cross-encoder queue")
            left = remaining_seconds()
            self._held = self._sem.acquire(timeout=0.2 if left is None else max(0.01, min(0.2, left)))
        return self

    def __exit__(self, *exc):
        if self._held:
            self._sem.release()
            self._held = False


class CrossEncoderScorer:
    def __init__(self, model_name: str, max_length: int = 512, batch_size: int = 16, threads: int = 0):
        self.model_name = model_name
        self.max_length = max_length
        self.batch_size = max(1, batch_size)
        self.threads = threads
        self._lock = threading.Lock()
        self._model = None
        self._tokenizer = None
        self._device = "cpu"
        self.load_seconds: Optional[float] = None

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        with self._lock:
            if self._model is not None:
                return
            started = time.perf_counter()
            import torch
            from transformers import AutoModelForSequenceClassification, AutoTokenizer

            if self.threads > 0:
                torch.set_num_threads(self.threads)
            self._device = "cuda" if torch.cuda.is_available() else "cpu"
            tokenizer = AutoTokenizer.from_pretrained(self.model_name)
            model = AutoModelForSequenceClassification.from_pretrained(self.model_name)
            model.eval().to(self._device)
            self._tokenizer, self._model = tokenizer, model
            self.load_seconds = time.perf_counter() - started
            logger.info(
                "Cross-encoder %s loaded on %s in %.1fs.", self.model_name, self._device, self.load_seconds,
            )

    def warm_up(self) -> None:
        self._ensure_loaded()
        self.score_texts("warm up", ["warm up"])

    def score_texts(self, query: str, passages: list[str]) -> list[float]:
        if not passages:
            return []
        self._ensure_loaded()
        import torch

        scores: list[float] = []
        for start in range(0, len(passages), self.batch_size):
            _check_budget("cross-encoder")
            batch = passages[start:start + self.batch_size]
            enc = self._tokenizer(
                [query] * len(batch), batch, padding=True, truncation="only_second",
                max_length=self.max_length, return_tensors="pt",
            ).to(self._device)
            with torch.inference_mode():
                logits = self._model(**enc).logits
            logits = logits.view(-1) if logits.shape[-1] == 1 else logits[:, -1]
            scores.extend(torch.sigmoid(logits.float()).tolist())
        return scores

    def __call__(self, query: str, chunks: list[RetrievedChunk]) -> list[float]:
        from app.services.reranking.reranker_service import _describe_candidate

        return self.score_texts(query, [_describe_candidate(c) for c in chunks])


_scorers: dict[tuple, object] = {}
_scorers_lock = threading.Lock()


def get_cross_encoder(settings):
    """The configured local scorer, built once per process and reused by every request (the model is
    never loaded per request)."""
    if getattr(settings, "rerank_backend", "") == "onnx":
        from app.services.reranking.onnx_cross_encoder import OnnxCrossEncoderScorer

        okey = (
            "onnx", settings.rerank_cross_encoder_model, settings.rerank_cross_encoder_max_length,
            settings.rerank_cross_encoder_batch_size, settings.rerank_cross_encoder_threads,
            bool(getattr(settings, "rerank_onnx_quantize", True)),
            str(getattr(settings, "rerank_onnx_cache_dir", "") or ""),
            int(getattr(settings, "rerank_local_concurrency", 2)),
        )
        with _scorers_lock:
            if okey not in _scorers:
                _scorers[okey] = OnnxCrossEncoderScorer(*okey[1:])
            return _scorers[okey]
    key = (
        settings.rerank_cross_encoder_model, settings.rerank_cross_encoder_max_length,
        settings.rerank_cross_encoder_batch_size, settings.rerank_cross_encoder_threads,
    )
    with _scorers_lock:
        if key not in _scorers:
            _scorers[key] = CrossEncoderScorer(*key)
        return _scorers[key]
