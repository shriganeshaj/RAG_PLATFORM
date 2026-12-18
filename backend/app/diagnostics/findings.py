"""What a diagnostic rule returns, and the per-stage knowledge base of likely causes.

Every finding carries the seven things the task requires -- severity, affected trace/stage, observed
evidence, baseline comparison, likely causes, recommended investigation, confidence -- and is ALWAYS
labelled a hypothesis. The rules detect that something CHANGED or is ABNORMAL (a measurement); the
`likely_causes` are candidate explanations ranked by what the rule could observe, not conclusions: a
correlation between two numbers never promotes a cause to "root cause" here. `verified` stays False
until a person records that they confirmed it (there is no code path that sets it).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

SEVERITIES = ("info", "low", "medium", "high", "critical")
CONFIDENCE = ("insufficient_data", "low", "medium", "high")


@dataclass
class Finding:
    rule: str
    title: str
    severity: str
    stage: str = ""
    #: A small sample of affected traces (drill-down), never the full list.
    trace_ids: list[str] = field(default_factory=list)
    evidence: dict = field(default_factory=dict)
    baseline: Optional[dict] = None
    likely_causes: list[str] = field(default_factory=list)
    investigate: list[str] = field(default_factory=list)
    confidence: str = "low"
    #: "regression" (a measured change vs baseline), "anomaly" (abnormal within the window) or
    #: "coverage" (the instrumentation itself is incomplete).
    kind: str = "anomaly"
    samples: dict = field(default_factory=dict)
    #: Always a hypothesis; see module docstring.
    label: str = "hypothesis"
    verified: bool = False

    @property
    def fingerprint(self) -> str:
        return f"{self.rule}:{self.stage or '-'}"

    def as_dict(self) -> dict:
        return {
            "rule": self.rule, "title": self.title, "severity": self.severity, "stage": self.stage,
            "trace_ids": self.trace_ids[:5], "evidence": self.evidence, "baseline": self.baseline,
            "likely_causes": self.likely_causes, "investigate": self.investigate,
            "confidence": self.confidence, "kind": self.kind, "samples": self.samples,
            "label": self.label, "verified": self.verified, "fingerprint": self.fingerprint,
        }


#: stage -> (likely causes, where to look). Phrased as things to CHECK; ordered most to least common
#: for this stack, which is a reading aid, not a probability.
STAGE_HYPOTHESES: dict[str, tuple[list[str], list[str]]] = {
    "embedding": (
        ["The embedding endpoint is slower or queueing (shared endpoint under load).",
         "A different embedding model/version is serving (config or deploy change).",
         "The query-embedding LRU cache is cold after a restart, so more queries pay the full call."],
        ["Compare the embedding model + version on slow vs fast traces (stage config_version).",
         "Check the embedding endpoint's own latency and queue depth.",
         "Compare cold vs warm and cache hit vs miss in the stage split."],
    ),
    "dense_retrieval": (
        ["Filtered vector queries: a document/modality filter makes Chroma scan the matched set.",
         "The index layout or HNSW parameters changed (index_version).",
         "The collection grew, or an index partition is cold."],
        ["Open the stage split: filtered vs unfiltered and cold vs warm.",
         "Compare index_version / embedding_version across slow and fast traces.",
         "Check recall in the benchmark comparison for the same period (a latency change with a recall change points at the index)."],
    ),
    "sparse_retrieval": (
        ["The SQLite FTS5 index grew or fragmented, or was rebuilt.",
         "Query tokenization produces many more terms (longer or differently-phrased queries).",
         "Contention on the metadata database (ingestion running at the same time)."],
        ["Check FTS index size and whether ingestion was running (progress screen).",
         "Compare query length / term counts on slow traces.",
         "Run the BM25 recall check in the benchmark comparison."],
    ),
    "exact_retrieval": (
        ["Exact-identifier phrase queries hitting a large FTS match set."],
        ["Check how often exact retrieval fires and its candidate counts."],
    ),
    "hybrid_fusion": (
        ["Candidate pool sizes changed (retrieval_candidate_k / top_k), so fusion handles more items.",
         "RRF constant or weights changed.",
         "One source returned nothing (fallback), so 'hybrid' degraded to a single source."],
        ["Compare per-source candidate counts and the retriever_version on affected traces.",
         "Check the fallbacks list for source timeouts.",
         "Compare dense / sparse / hybrid hit rates in the benchmark comparison."],
    ),
    "reranking": (
        ["The rerank model endpoint is slow or unavailable (timeouts fall back to retrieval order).",
         "The LLM governor is queueing or shedding rerank calls under load (see queue_ms).",
         "The rerank deadline is shorter than the endpoint's current latency."],
        ["Check the governor snapshot (in-flight caps, breaker state) and the rerank deadline.",
         "Compare queue_ms vs provider_ms for rerank calls in the model-call ledger.",
         "Check the rerank backend / reranker_version on affected traces."],
    ),
    "candidate_filtering": (
        ["The candidate pool composition changed (more duplicates / front matter)."],
        ["Compare removed-by-reason counts before and after."],
    ),
    "context_construction": (
        ["More evidence items or planner calls per request.",
         "Answer planning (an LLM call) is now enabled for more queries."],
        ["Check answer_planning and evidence_manifest settings and call counts."],
    ),
    "compression": (
        ["The token allocator is dropping blocks to fit the model window (prompts grew or the window shrank).",
         "The compression provider failed and fell back."],
        ["Open the generation token_budget on affected traces: blocks_in vs blocks_kept, levers.",
         "Check the context window setting and recent prompt-size growth."],
    ),
    "generation": (
        ["The LLM endpoint is slower (time-to-first-token or decode throughput).",
         "Prompts are larger (more context) or answers longer.",
         "Calls queue behind the governor / gateway before the provider receives them."],
        ["Split TTFT vs decode throughput in the model-call ledger.",
         "Compare prompt_tokens and completion_tokens between slow and fast traces.",
         "Compare queue_ms vs provider_ms."],
    ),
    "claim_verification": (
        ["More claims per answer (longer answers) means more verification calls.",
         "Verifier calls are timing out or retrying.",
         "Repair passes are running more often."],
        ["Check claim counts and repair_attempts on affected traces.",
         "Check the claim_extract / claim_verify rows of the model-call ledger."],
    ),
    "citation_validation": (
        ["The generator emits more invalid citation markers (prompt or model change)."],
        ["Compare invalid_citations_removed over time and the prompt_version."],
    ),
    "evaluation": (
        ["Judge calls are slower or failing (evaluator fails closed and blocks answers).",
         "The judge cache is cold."],
        ["Check evaluation_error codes on failed evaluations and the judge rows of the ledger."],
    ),
    "response_delivery": (
        ["Large responses, proxy buffering, or a saturated worker delaying the send."],
        ["Compare request_ms to pipeline_ms; check the reverse proxy and worker saturation."],
    ),
    "query_validation": (
        ["Guardrail checks (injection scoring) are slower or the guardrail service is failing."],
        ["Check the guardrail latency stats and action counts."],
    ),
    "query_rewriting": (
        ["LLM query rewriting / planning is running for more queries or its model call is slow."],
        ["Check the query_rewrite / retrieval_plan rows of the model-call ledger."],
    ),
}


def hypotheses_for(stage: str) -> tuple[list[str], list[str]]:
    return STAGE_HYPOTHESES.get(stage, (["No stage-specific hypotheses are catalogued."], ["Inspect a slow trace in the drill-down."]))
