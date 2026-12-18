"""The stage catalogue: the fifteen pipeline stages an operator reasons about, and how the
spans, retrieval timings and model-call ledger that already exist map onto them.

Nothing here measures anything. It is the single table that says "the `rerank` span IS the
reranking stage" so that the linear path, the streaming path and the LangGraph path (which name
their spans slightly differently, with `_attempt_N` / `_repair_N` suffixes) all land on the same
stage key, and so a new span nobody has mapped yet still shows up (as its own stage) instead of
vanishing.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class StageStatus(str, Enum):
    SUCCESS = "success"
    DEGRADED = "degraded"     # ran, but its result is weaker than designed (a fallback was used)
    FAILED = "failed"         # did not deliver its output (error, timeout, unclosed)
    SKIPPED = "skipped"       # deliberately did not run / nothing to do
    CANCELLED = "cancelled"   # the request was stopped while it ran

    @property
    def rank(self) -> int:
        """Severity order used when several records collapse into one stage."""
        return {"success": 0, "skipped": 0, "degraded": 1, "cancelled": 2, "failed": 3}[self.value]


#: Order matters: it is the order a request passes through them, and the order the UI shows.
#: (key, human label, is one of the fifteen required stages)
STAGES: tuple[tuple[str, str, bool], ...] = (
    ("query_validation", "Query validation", True),
    ("query_rewriting", "Query normalization & rewriting", True),
    ("summary_route", "Summary shortcut", False),
    ("retrieval", "Retrieval (end-to-end)", False),
    ("document_routing", "Document routing", False),
    ("embedding", "Embedding generation", True),
    ("dense_retrieval", "Dense retrieval", True),
    ("sparse_retrieval", "Sparse (BM25) retrieval", True),
    ("exact_retrieval", "Exact identifier retrieval", True),
    ("hybrid_fusion", "Hybrid fusion", True),
    ("retrieval_expansion", "Graph / neighbour expansion", False),
    ("retrieval_dedup", "Dedup & diversity selection", False),
    ("retrieval_hydrate", "Chunk hydration", False),
    ("retrieval_fan_out", "Planned sub-query fan-out (wall time)", False),
    ("reranking", "Reranking", True),
    ("candidate_filtering", "Candidate filtering", True),
    ("context_construction", "Context construction", True),
    ("compression", "Compression & token allocation", True),
    ("generation", "LLM generation", True),
    ("claim_verification", "Claim extraction & verification", True),
    ("citation_validation", "Citation validation", True),
    ("output_guard", "Output guardrail", False),
    ("evaluation", "Answer evaluation", False),
    ("quality_gate", "Quality gate", False),
    ("response_delivery", "Final response delivery", True),
)

REQUIRED_STAGES = tuple(k for k, _, req in STAGES if req)
STAGE_LABEL = {k: label for k, label, _ in STAGES}
STAGE_ORDER = {k: i for i, (k, _, _) in enumerate(STAGES)}

#: Span names (after stripping retry suffixes) -> the stage they feed. Several spans may feed one
#: stage (their durations are summed, their statuses collapse to the worst).
SPAN_TO_STAGE: dict[str, str] = {
    "guardrail_input": "query_validation",
    "spellcheck": "query_rewriting",
    "query_classification": "query_rewriting",
    "rewrite": "query_rewriting",
    "retrieval_planning": "query_rewriting",
    "retrieval": "retrieval",
    "rerank": "reranking",
    "candidate_filter": "candidate_filtering",
    "evidence_assembly": "context_construction",
    "evidence_manifest": "context_construction",
    "answer_planning": "context_construction",
    "generation": "generation",
    "claim_extraction": "claim_verification",
    "claim_verification": "claim_verification",
    "answer_repair": "claim_verification",
    "citation_alignment": "citation_validation",
    "citation_validation": "citation_validation",
    "summary_route": "summary_route",
    "guardrail_output": "output_guard",
    "evaluation": "evaluation",
    "gate": "quality_gate",
    "mcp_gate": "quality_gate",
}

#: `RetrievalResult.timings` keys -> sub-stage. These have a duration (and counts) but no wall-clock
#: timestamps of their own, and dense / sparse / exact run in parallel in a thread pool.
RETRIEVAL_TIMING_TO_STAGE: dict[str, str] = {
    "query_embedding": "embedding",
    "vector_search": "dense_retrieval",
    "bm25_search": "sparse_retrieval",
    "exact_search": "exact_retrieval",
    "fusion": "hybrid_fusion",
    "document_routing": "document_routing",
    "expansion": "retrieval_expansion",
    "dedup_diversity": "retrieval_dedup",
    "hydrate": "retrieval_hydrate",
    # Wall time of the planned multi-sub-query retrieval (comparison / multi-hop questions fan out into several
    # searches). It CONTAINS the other sub-stages of those searches, so it is a parent-level figure, not an addend.
    "planned_fan_out": "retrieval_fan_out",
}

#: Retrieval fallback code prefix -> sub-stage it names (`bm25_timeout` -> sparse_retrieval).
FALLBACK_PREFIX_TO_STAGE: dict[str, str] = {
    "embedding": "embedding", "vector": "dense_retrieval", "bm25": "sparse_retrieval",
    "exact": "exact_retrieval",
}

#: Ledger `purpose` -> the stage whose cost the call belongs to. Purposes not listed (follow-ups,
#: summarization, ingestion-time vision, ...) are real model calls but not part of a chat stage; they
#: stay in the ledger view and are simply not attributed to a stage.
PURPOSE_TO_STAGE: dict[str, str] = {
    "generation": "generation", "generation_fallback": "generation",
    "rerank": "reranking",
    "claim_extract": "claim_verification", "claim_verify": "claim_verification",
    "answer_repair": "claim_verification",
    "answer_plan": "context_construction",
    "query_rewrite": "query_rewriting", "spellcheck": "query_rewriting", "retrieval_plan": "query_rewriting",
    "judge": "evaluation", "ragas": "evaluation",
    "guardrail": "query_validation",
}

_TAIL_PATTERNS = (re.compile(r"_attempt_\d+$"), re.compile(r"_repair_\d+$"), re.compile(r"_\d+$"))


def base_span_name(name: str) -> str:
    """`rerank_attempt_2` -> `rerank`, `claim_verification_repair_1` -> `claim_verification`,
    `answer_repair_2` -> `answer_repair`.

    A suffix is only stripped if what remains is a span name the catalogue knows (or a further
    suffix-strip gets there), so `answer_repair_2` loses the `_2` and not the `_repair_2`."""
    if name in SPAN_TO_STAGE or name in _EXTRA_BASES:
        return name
    for pattern in _TAIL_PATTERNS:
        stripped = pattern.sub("", name)
        if stripped != name:
            resolved = base_span_name(stripped)
            if resolved in SPAN_TO_STAGE or resolved in _EXTRA_BASES:
                return resolved
    # nothing known: still drop retry-attempt suffixes so repeated attempts of an unmapped span group together
    return _TAIL_PATTERNS[0].sub("", name)


#: span names that are accounting, not stages, but must not be mangled by suffix stripping
_EXTRA_BASES = frozenset({"llm_calls"})


def stage_for_span(name: str) -> str:
    base = base_span_name(name)
    return SPAN_TO_STAGE.get(base, base)


@dataclass
class StageRecord:
    """One stage of one request, in the shape that is stored and served."""

    trace_id: str
    stage: str
    status: StageStatus
    #: Wall-clock bounds. For a sub-stage that has only a duration (embedding, dense, ...) these are
    #: the PARENT span's start and start+duration and `ts_basis` says so; never presented as measured.
    start_ts: Optional[float] = None
    end_ts: Optional[float] = None
    duration_ms: Optional[float] = None
    #: "measured" (span start/end), "approximate" (sub-stage placed inside its parent),
    #: "duration_only" (a duration with no placement), "derived" (computed from other measurements).
    ts_basis: str = "measured"
    parent: str = ""
    input_count: Optional[int] = None
    output_count: Optional[int] = None
    #: Time spent waiting before the work started (model-call admission, rate-limit slot, ...).
    queue_ms: Optional[float] = None
    #: duration - queue, when both are known; else the duration itself for a stage with no queue.
    execution_ms: Optional[float] = None
    #: Retry back-off sleeping, separate from queue time (needs ledger `retry_ms`).
    retry_ms: Optional[float] = None
    model_calls: int = 0
    retries: int = 0
    timed_out: bool = False
    deadline_ms: Optional[float] = None
    fallback_reason: str = ""
    cache: str = ""            # "hit" | "miss" | "" (not applicable / not measured)
    model: str = ""
    config_version: str = ""
    #: Small, non-textual extras (counts, outcome codes). Never prompts, answers or passages.
    detail: dict = field(default_factory=dict)
    sources: list[str] = field(default_factory=list)   # the span names / timing keys that fed it

    def as_dict(self) -> dict:
        return {
            "trace_id": self.trace_id, "stage": self.stage, "label": STAGE_LABEL.get(self.stage, self.stage),
            "status": self.status.value, "start_ts": self.start_ts, "end_ts": self.end_ts,
            "duration_ms": self.duration_ms, "ts_basis": self.ts_basis, "parent": self.parent,
            "input_count": self.input_count, "output_count": self.output_count,
            "queue_ms": self.queue_ms, "execution_ms": self.execution_ms, "retry_ms": self.retry_ms,
            "model_calls": self.model_calls, "retries": self.retries, "timed_out": self.timed_out,
            "deadline_ms": self.deadline_ms, "fallback_reason": self.fallback_reason, "cache": self.cache,
            "model": self.model, "config_version": self.config_version, "detail": self.detail,
            "sources": self.sources,
        }
