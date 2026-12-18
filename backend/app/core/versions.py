"""
The version bundle stamped on every request — §27's reproducibility contract.

The question this answers is the one that gets asked after a deploy: "this
answer used to be right, what changed?" Without a recorded bundle the only way
to find out is to diff configuration by hand against a memory of what it was.
With one, the trace says which component moved.

Each entry names one thing capable of changing an answer:

    embedding_model / embedding_version  -> which vectors exist at all
    chunker_version                      -> what a chunk IS
    retriever_version                    -> which chunks come back
    reranker_version                     -> in what order
    index_version                        -> which physical index served them
    prompt_version / generator_model      -> what the model was asked
    generation_config_version            -> with what decoding settings
    compression_version                  -> what was dropped before sending
    pipeline_version                     -> ingestion settings at index time

Kept as one flat dict of short strings so it can go straight onto a trace span
and into a telemetry row without a schema change per component.
"""
from __future__ import annotations

import hashlib
from typing import Optional


def _digest(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]


def chunker_version(settings) -> str:
    """What a chunk IS. Changing any of these invalidates comparisons against
    previously-indexed content, because the units being retrieved differ."""
    return _digest(
        getattr(settings, "chunk_strategy", ""),
        getattr(settings, "chunk_size", ""),
        getattr(settings, "chunk_overlap", ""),
        getattr(settings, "ingest_clean_enabled", ""),
        getattr(settings, "structure_detection_enabled", ""),
        getattr(settings, "chunk_min_tokens", ""),
    )


def generation_config_version(settings) -> str:
    """Decoding and context-budget settings. Separate from prompt_version
    because the same prompt at a different temperature is a different
    generator, and operators change these independently."""
    return _digest(
        getattr(settings, "generation_temperature", ""),
        getattr(settings, "llm_context_tokens", ""),
        getattr(settings, "llm_context_auto_detect", ""),
        getattr(settings, "llm_context_safety_margin", ""),
        getattr(settings, "llm_min_output_tokens", ""),
        getattr(settings, "llm_token_estimate_headroom", ""),
        getattr(settings, "max_images_in_context", ""),
    )


def compression_version(settings) -> str:
    """Everything that changes WHAT TEXT reaches the model after retrieval has
    chosen which items do. The provider is in here because the extractive and
    Headroom compressors produce materially different text from the same
    evidence, so an answer that changed across a provider switch has to be
    attributable to it."""
    return _digest(
        getattr(settings, "evidence_compression_enabled", ""),
        getattr(settings, "compression_provider", ""),
        getattr(settings, "compression_mode", ""),
        getattr(settings, "compression_min_item_tokens", ""),
        getattr(settings, "compression_target_tokens", ""),
        getattr(settings, "evidence_max_items", ""),
        getattr(settings, "near_duplicate_threshold", ""),
    )


def index_version(settings) -> str:
    """Which physical index layout served the query. Included because the
    partitioned and legacy layouts measurably differ in BOTH latency and
    recall on this stack — an answer that changed across that switch changed
    for a reason worth being able to name."""
    return _digest(
        getattr(settings, "vector_index_partitioned", ""),
        getattr(settings, "hnsw_space", ""),
        getattr(settings, "hnsw_m", ""),
        getattr(settings, "hnsw_construction_ef", ""),
        getattr(settings, "hnsw_search_ef", ""),
    )


def prompt_digest() -> str:
    """Content hash of EVERY prompt template (core/prompts.py). `prompt_version` is only a label
    someone has to remember to bump; editing a template in place without bumping it was invisible in
    traces. A changed digest on a trace means the prompts really differ -- including a modification
    nobody announced, which is why it is stamped on every trace."""
    import hashlib

    from app.core import prompts

    h = hashlib.sha256()
    for name in sorted(dir(prompts)):
        value = getattr(prompts, name)
        if name.startswith("_") or not name.isupper():
            continue
        if isinstance(value, (str, int, float, bool)):
            h.update(name.encode()); h.update(repr(value).encode())
        elif isinstance(value, dict):
            h.update(name.encode()); h.update(repr(sorted(value.items(), key=lambda kv: str(kv[0]))).encode())
    return h.hexdigest()[:16]


def rag_versions(settings, context_source: Optional[str] = None) -> dict:
    """The full bundle. `getattr` defaults throughout, matching the convention
    the rest of this codebase uses for settings objects that may be partial —
    a version stamp must never be the thing that fails a request."""
    return {
        "embedding_model": getattr(settings, "embedding_model", ""),
        "embedding_version": getattr(settings, "embedding_version", ""),
        "chunker_version": chunker_version(settings),
        "retriever_version": getattr(settings, "retrieval_version", ""),
        "reranker_version": getattr(settings, "reranker_version", ""),
        "index_version": index_version(settings),
        "prompt_version": getattr(settings, "generation_prompt_version", ""),
        "prompt_digest": prompt_digest(),
        "generator_model": getattr(settings, "llm_model", ""),
        "generation_config_version": generation_config_version(settings),
        "compression_version": compression_version(settings),
        "pipeline_version": getattr(settings, "ingestion_pipeline_version", ""),
        "app_version": getattr(settings, "app_version", ""),
        **({"context_window_source": context_source} if context_source else {}),
    }
